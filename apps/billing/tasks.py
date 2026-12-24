"""Celery-beat биллинга: жизненный цикл подписок + напоминания о триале.

Tenant — SHARED (public-схема), поэтому задача работает по Tenant.objects
напрямую, без schema_context (в отличие от per-tenant задач promotions). Все
смены статуса — через SubscriptionSM.apply() (идемпотентно). Чистая логика
вынесена в roll_subscription_lifecycle / enqueue_trial_reminders — их и тестируем.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from apps.core.jobs import idempotent_task
from apps.tenants.models import Tenant

from . import subscription_sync
from .state_machine import PAST_DUE, SUSPENDED, TRIAL, TRIAL_EXPIRED, SubscriptionSM

logger = logging.getLogger(__name__)

# Дни до конца триала, когда шлём напоминание (триал 14д → дни 11/13/14).
_REMINDER_DAYS = (3, 1, 0)


def _apply_safely(sm, tenant, dst) -> bool:
    """SM11: ошибка перехода у одного бизнеса пишется в лог и не останавливает обход
    (просрочки/блокировки остальных и напоминания о триале)."""
    try:
        sm.apply(tenant, dst)
    except Exception:  # noqa: BLE001
        logger.exception("Подписка %s → %s: ошибка", tenant.schema_name, dst)
        return False
    return True


#: 34b: Stripe не ответил столько раз подряд — остальных сегодня не спрашиваем (вопрос — до 10 с).
_MAX_SYNC_FAILURES = 3


class _PaidCheck:
    """34b: перед приостановкой спросить Stripe. Закрываем, только если он ответил «не платит»."""

    def __init__(self):
        self.failures = 0

    def may_suspend(self, tenant) -> bool:
        if not tenant.stripe_customer_id:
            return True  # у Stripe о бизнесе спрашивать нечего
        if self.failures >= _MAX_SYNC_FAILURES:
            logger.warning("Подписка %s: Stripe недоступен, не закрываем", tenant.schema_name)
            return False
        try:
            verdict = subscription_sync.sync(tenant, closes=False)
        except subscription_sync.SyncRetry:
            self.failures += 1
            return False
        except Exception:  # noqa: BLE001 — SM11: один бизнес не останавливает обход
            logger.exception("Подписка %s: сверка со Stripe не удалась", tenant.schema_name)
            return False
        self.failures = 0
        return verdict in (subscription_sync.UNPAID, subscription_sync.PENDING)


def roll_subscription_lifecycle(now=None) -> dict:
    """Просрочка триалов и past_due (public-схема). Возвращает счётчики переходов."""
    now = now or timezone.now()
    grace = timedelta(days=settings.BILLING_GRACE_DAYS)
    sm = SubscriptionSM()
    trial_expired = suspended = 0

    # Триал истёк → trial_expired (день 14).
    for tenant in Tenant.objects.filter(
        subscription_status=TRIAL, trial_ends_at__isnull=False, trial_ends_at__lte=now
    ):
        if _apply_safely(sm, tenant, TRIAL_EXPIRED):
            trial_expired += 1

    # trial_expired без оплаты дольше grace → suspended (день 21).
    for tenant in Tenant.objects.filter(
        subscription_status=TRIAL_EXPIRED,
        trial_ends_at__isnull=False,
        trial_ends_at__lte=now - grace,
    ):
        if _apply_safely(sm, tenant, SUSPENDED):
            suspended += 1

    # past_due дольше grace → suspended, если Stripe подтвердил, что не платит (34b).
    check = _PaidCheck()
    for tenant in Tenant.objects.filter(
        subscription_status=PAST_DUE,
        subscription_ends_at__isnull=False,
        subscription_ends_at__lte=now - grace,
    ):
        if check.may_suspend(tenant) and _apply_safely(sm, tenant, SUSPENDED):
            suspended += 1

    return {"trial_expired": trial_expired, "suspended": suspended}


@idempotent_task()
def send_trial_reminder(*, tenant_id, days_left):
    """Письмо-напоминание владельцу об окончании триала."""
    tenant = Tenant.objects.filter(id=tenant_id).first()
    if tenant is None or not tenant.owner_email:
        return {"skipped": True}
    from django.utils import translation
    from django.utils.translation import gettext as _

    with translation.override(getattr(tenant, "default_locale", "") or "de"):
        when = _("heute") if days_left == 0 else _("in %(n)s Tagen") % {"n": days_left}
        subject = _("Ihre Testphase endet bald")
        message = _(
            "Ihre Testphase endet %(when)s. Aktivieren Sie Ihr Abo, "
            "um ohne Unterbrechung weiterzuarbeiten."
        ) % {"when": when}
    send_mail(
        subject=subject,
        message=message,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[tenant.owner_email],
    )
    return {"sent": True, "tenant_id": tenant_id, "days_left": days_left}


def enqueue_trial_reminders(now=None) -> int:
    """Поставить напоминания для триалов на днях 11/13/14 (dedupe по tenant+day)."""
    now = now or timezone.now()
    count = 0
    for tenant in Tenant.objects.filter(
        subscription_status=TRIAL, trial_ends_at__isnull=False, trial_ends_at__gte=now
    ):
        days_left = (tenant.trial_ends_at - now).days
        if days_left in _REMINDER_DAYS:
            send_trial_reminder.delay(
                dedupe_key=f"trial_reminder:{tenant.id}:{days_left}",
                tenant_id=tenant.id,
                days_left=days_left,
            )
            count += 1
    return count


@idempotent_task()
def roll_subscriptions():
    """Beat: ежедневный жизненный цикл подписок + напоминания (public-схема)."""
    now = timezone.now()
    result = roll_subscription_lifecycle(now)
    result["reminders"] = enqueue_trial_reminders(now)
    return result


@idempotent_task()
def bill_usage_fees():
    """Beat (раз в сутки): Nutzungsgebühr за прошлый месяц (вариант B, P2.5-fee).

    Идём по активным арендаторам, выставляем плату за завершённый месяц. Период
    бьётся один раз (UsageFeeRecord по tenant+период), поэтому ежедневный запуск
    безопасен. При проценте 0 (текущая настройка) — ничего не начисляем.
    """
    from django_tenants.utils import get_public_schema_name

    from .state_machine import ACTIVE
    from .usage import bill_tenant, previous_period

    period = previous_period()
    billed = 0
    for tenant in Tenant.objects.filter(subscription_status=ACTIVE).exclude(
        schema_name=get_public_schema_name()
    ):
        try:
            if bill_tenant(tenant, period) == "billed":
                billed += 1
        except Exception:  # noqa: BLE001 — SM11: один бизнес не останавливает биллинг остальных
            logger.exception("Биллинг использования: ошибка у %s", tenant.schema_name)
    return {"period": period, "billed": billed}

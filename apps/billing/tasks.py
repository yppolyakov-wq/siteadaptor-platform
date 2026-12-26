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
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.audit.services import audit_event
from apps.core.jobs import idempotent_task
from apps.tenants.models import Tenant

from . import closing, subscription_sync
from .state_machine import (
    ACTIVE,
    PAST_DUE,
    SUSPENDED,
    TRIAL,
    TRIAL_EXPIRED,
    SubscriptionSM,
    lock_tenant,
)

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
#: Stripe ответил полностью, и живой подписки нет.
_NOT_PAYING = frozenset({subscription_sync.UNPAID, subscription_sync.PENDING})
#: Журнал: о каком бизнесе и сроке владельцу платформы уже написали (в админке — готовый список).
_UNCONFIRMED = "subscription.unconfirmed"
_UNWARNED = "subscription.unwarned"


class _PaidCheck:
    """34b: вопросы суточного прохода к Stripe. Неответ — `None`: решать по нему нельзя."""

    def __init__(self):
        self.failures = 0

    def ask(self, tenant, *, closes=False) -> str | None:
        if self.failures >= _MAX_SYNC_FAILURES:
            logger.warning("Подписка %s: Stripe недоступен, пропускаем", tenant.schema_name)
            return None
        try:
            verdict = subscription_sync.sync(tenant, closes=closes)
        except subscription_sync.SyncRetry as exc:
            # 34-AR: «нет такого клиента» — это ответ; три таких бизнеса не останавливают проход
            self.failures = 0 if exc.answered else self.failures + 1
            return None
        except Exception:  # noqa: BLE001 — SM11: один бизнес не останавливает обход
            logger.exception("Подписка %s: сверка со Stripe не удалась", tenant.schema_name)
            return None
        self.failures = 0
        return verdict

    def may_suspend(self, tenant) -> bool:
        """Закрываем, только если Stripe ответил «не платит»."""
        if not tenant.stripe_customer_id:
            return True  # у Stripe о бизнесе спрашивать нечего
        return self.ask(tenant) in _NOT_PAYING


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

    # trial_expired без оплаты дольше grace → suspended (день 21), если Stripe подтвердил, что не
    # платит (34-AR: событие об оплате могло потеряться; открывает такой бизнес только событие).
    check = _PaidCheck()
    for tenant in Tenant.objects.filter(
        subscription_status=TRIAL_EXPIRED,
        trial_ends_at__isnull=False,
        trial_ends_at__lte=now - grace,
    ):
        if check.may_suspend(tenant) and _apply_safely(sm, tenant, SUSPENDED):
            suspended += 1

    # Просрочен или сам отменил дольше своей отсрочки → suspended, если Stripe подтвердил, что не
    # платит (34b). День закрытия — `closing.closes_at`, его же видят письма и плашка (34b4).
    for status in closing.CLOSING_STATUSES:
        for tenant in closing.overdue(status, now):
            if (
                _time_is_up(tenant, now)
                and check.may_suspend(tenant)
                and _apply_safely(sm, tenant, SUSPENDED)
            ):
                suspended += 1

    # 34b3: просроченные до этого среза — дата стоит на конце неоплаченного периода (у годовых —
    # через год). Пересчитываем только по ответу Stripe; не ответил — дата прежняя.
    for tenant in Tenant.objects.filter(
        Q(subscription_ends_at__isnull=True) | Q(subscription_ends_at__gt=now),
        subscription_status=PAST_DUE,
    ).exclude(stripe_customer_id=""):
        check.ask(tenant, closes=True)

    return {"trial_expired": trial_expired, "suspended": suspended}


def _time_is_up(tenant, now) -> bool:
    """34-BR: письмо о закрытии ушло и три дня прошли. Не узнать — не закрываем (SM11)."""
    try:
        return closing.closes_at(tenant, now) <= now
    except Exception:  # noqa: BLE001
        logger.exception("Подписка %s: день закрытия не прочитан", tenant.schema_name)
        return False


def queue_unpaid_notice(tenant) -> bool:
    """34b4: поставить письмо о неоплате, если оно сейчас положено. Очередь недоступна — в журнал:
    вебхук не падает, письмо поставит суточный проход."""
    try:
        key = closing.notice_key(tenant, timezone.now())
        if key is None:
            return False
        send_unpaid_notice.delay(dedupe_key=key, tenant_id=tenant.pk)
    except Exception:  # noqa: BLE001 — любой отказ очереди
        logger.exception("Подписка %s: unpaid notice not queued", tenant.schema_name)
        return False
    return True


@idempotent_task()
def send_unpaid_notice(*, tenant_id):
    """34b4 (решение владельца 2026-12-25): письмо бизнесу «подписка не оплачена» — первое или, за
    `closing.LAST_NOTICE_DAYS` дня до закрытия, последнее; какое — решает день закрытия сейчас.

    По одному на случай — уникальный ключ `Notification` в схеме бизнеса. Статус перечитан под
    блокировкой: оплатил, пока письмо стояло в очереди, — не пишем."""
    from django_tenants.utils import schema_context

    from apps.notifications.services import notify
    from apps.notifications.tasks import requeue_given_up

    tenant = Tenant.objects.filter(pk=tenant_id).first()
    if tenant is None:
        return {"skipped": True}
    with transaction.atomic():
        lock_tenant(tenant, "subscription_status", "subscription_ends_at", "is_active")
        now = timezone.now()
        key = closing.notice_key(tenant, now)
        if key is None:
            return {"skipped": True}
        subject, body = _unpaid_letter(tenant, now)
        with schema_context(tenant.schema_name):
            row = notify(
                dedupe_key=key,
                type="subscription_unpaid",
                recipient=tenant.owner_email,
                subject=subject,
                body=body,
            )
            sent = row is not None or requeue_given_up(
                key, recipient=tenant.owner_email, subject=subject, body=body
            )
    return {"queued": sent, "tenant_id": str(tenant_id)}


def _unpaid_letter(tenant, now) -> tuple[str, str]:
    from django.template.loader import render_to_string
    from django.urls import reverse
    from django.utils import translation

    from apps.tenants.services import site_url_for

    ctx = {
        "business": tenant.name,
        "day": closing.closes_on(tenant, now),
        "last": closing.is_last_notice(tenant, now),
        "url": site_url_for(tenant) + reverse("billing"),
    }
    with translation.override(getattr(tenant, "default_locale", "") or "de"):
        subject = render_to_string("emails/subscription_unpaid_subject.txt", ctx)
        body = render_to_string("emails/subscription_unpaid.txt", ctx)
    return " ".join(subject.split()), body


def _notice_wanted(tenant, now) -> bool:
    """Письмо положено и ещё не ушло: строки нет либо доставка исчерпала попытки."""
    from django_tenants.utils import schema_context

    from apps.notifications.models import Notification
    from apps.notifications.tasks import gave_up

    key = closing.notice_key(tenant, now)
    if key is None:
        return False
    with schema_context(tenant.schema_name):
        row = Notification.objects.filter(dedupe_key=key).first()
    return row is None or gave_up(row, now)


def remind_unpaid(now=None, *, queued=None) -> int:
    """34b4: суточный проход писем о неоплате — второе письмо и то, что не ушло сразу.

    Перед письмом спрашиваем Stripe: платит (событие потерялось) — `sync` вернёт статус, письма нет;
    не ответил — завтра; «сам отменил», записанный до 34b4 просроченным, — разберёт `sync`.
    `queued` — сюда складываем, кому письмо поставлено. → сколько таких."""
    now = now or timezone.now()
    check, queued = _PaidCheck(), set() if queued is None else queued
    for tenant in Tenant.objects.filter(
        subscription_status=PAST_DUE, is_active=True, is_demo=False
    ).exclude(owner_email=""):
        try:
            if not _notice_wanted(tenant, now):
                continue
            if tenant.stripe_customer_id and check.ask(tenant, closes=True) not in _NOT_PAYING:
                continue
            if queue_unpaid_notice(tenant):
                queued.add(tenant.pk)
        except Exception:  # noqa: BLE001 — SM11: один бизнес не останавливает обход
            logger.exception("Подписка %s: письмо о неоплате не поставлено", tenant.schema_name)
    return len(queued)


def check_paid_businesses(now=None, *, queued=frozenset()) -> dict:
    """34b: бизнес числится оплаченным, а срок прошёл — спросить Stripe.

    Решение владельца (2026-12-24): подписки нет — только сообщить ему списком, статус не менять;
    об одном бизнесе с одним сроком — один раз. Живая подписка — дату обновит `sync`. 34-BR: тем же
    письмом — кого пора закрывать за неоплату, а предупредить не удаётся (остаётся открытым)."""
    from django_tenants.utils import get_public_schema_name

    now = now or timezone.now()
    check, found = _PaidCheck(), []
    for tenant in Tenant.objects.filter(
        subscription_status=ACTIVE, subscription_ends_at__lte=now
    ).exclude(schema_name=get_public_schema_name()):
        if check.ask(tenant) in _NOT_PAYING and not _already_reported(_UNCONFIRMED, tenant):
            found.append(tenant)
    unwarned = _unwarned(now, queued)
    if (found or unwarned) and _mail_platform(found, unwarned):
        for action, tenants in ((_UNCONFIRMED, found), (_UNWARNED, unwarned)):
            for tenant in tenants:
                audit_event(
                    action=action,
                    resource_type="tenant",
                    resource_id=tenant.pk,
                    tenant_schema=tenant.schema_name,
                    context={"ends_at": tenant.subscription_ends_at.isoformat()},
                )
    return {"unconfirmed": len(found), **({"unwarned": len(unwarned)} if unwarned else {})}


def _unwarned(now, queued) -> list:
    found = []
    for tenant in closing.overdue(PAST_DUE, now):
        try:
            if closing.cannot_be_warned(
                tenant, now, queued=tenant.pk in queued
            ) and not _already_reported(_UNWARNED, tenant):
                found.append(tenant)
        except Exception:  # noqa: BLE001 — SM11: один бизнес не останавливает обход
            logger.exception("Подписка %s: письма о неоплате не прочитаны", tenant.schema_name)
    return found


def _already_reported(action, tenant) -> bool:
    return AuditEvent.objects.filter(
        action=action,
        resource_type="tenant",
        resource_id=str(tenant.pk),
        context__ends_at=tenant.subscription_ends_at.isoformat(),
    ).exists()


def _mail_platform(unconfirmed, unwarned) -> bool:
    """Одно письмо владельцу платформы (внутреннее, по-русски). Не ушло — `False`: завтра попробуем снова."""
    from apps.support.services import one_line, platform_address, platform_url

    def rows(tenants):
        return "\n".join(
            f"- {one_line(t.name)} ({t.schema_name}), {t.subscription_ends_at:%d.%m.%Y}: "
            f"{platform_url()}/admin/tenants/tenant/{t.pk}/change/"
            for t in tenants
        )

    subjects, parts = [], []
    if unconfirmed:
        subjects.append(f"оплачены, но подписки у Stripe нет ({len(unconfirmed)})")
        parts.append(
            "Эти бизнесы числятся оплаченными, но оплаченный срок прошёл, а действующей "
            "подписки у Stripe нет. Статус не менялся — решение за вами.\n\n" + rows(unconfirmed)
        )
    if unwarned:
        subjects.append(f"не оплачены, предупредить не удаётся ({len(unwarned)})")
        parts.append(
            "Эти бизнесы не оплатили подписку, и срок закрытия прошёл, но письмо о закрытии не "
            "уходит: адреса владельца нет, почта его не принимает или Stripe не отвечает о подписке "
            "(подробности — в журнале). Сайты остаются открытыми, "
            "пока письмо не уйдёт. Проверьте адрес или свяжитесь с владельцем иначе.\n\n"
            + rows(unwarned)
        )
    to = platform_address()
    if not to:
        logger.error("Подписки — %s: адрес платформы не задан", "; ".join(subjects))
        return False
    try:
        send_mail(
            subject="siteadaptor: " + "; ".join(subjects),
            message="\n\n".join(parts),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[to],
        )
    except Exception:  # noqa: BLE001 — письмо повторится завтра, проход не падает
        logger.exception("Подписки — %s: письмо платформе не ушло", "; ".join(subjects))
        return False
    return True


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
    queued = set()
    try:
        result["unpaid_notices"] = remind_unpaid(now, queued=queued)
    except Exception:  # noqa: BLE001 — письма не отменяют сделанное проходом
        logger.exception("Письма о неоплате подписки не поставлены")
    try:
        result.update(check_paid_businesses(now, queued=queued))
    except Exception:  # noqa: BLE001 — сверка не отменяет сделанное проходом
        logger.exception("Сверка оплаченных бизнесов со Stripe не удалась")
    return result


@idempotent_task()
def bill_usage_fees():
    """Beat (раз в сутки): Nutzungsgebühr за прошлый месяц (вариант B, P2.5-fee).

    Идём по активным арендаторам, выставляем плату за завершённый месяц. Период
    бьётся один раз (UsageFeeRecord по tenant+период), поэтому ежедневный запуск
    безопасен. При проценте 0 (текущая настройка) — ничего не начисляем.
    """
    from django_tenants.utils import get_public_schema_name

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

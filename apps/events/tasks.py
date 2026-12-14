"""R9: beat-задачи событий — pre/post-event drip-письма.

Зеркало apps.stays.tasks (E3/G2): по одному письму на билет (поле *_sent_at +
БД-дедуп Notification). Дата-гранулярность → ежедневный прогон по всем схемам.
"""

import logging

from celery import shared_task
from django.conf import settings
from django.db.models.functions import Coalesce
from django.utils import timezone
from django_tenants.utils import get_tenant_model, schema_context

from apps.core import tenant_iter

from .models import Event, Ticket
from .notifications import enqueue_ticket_email

logger = logging.getLogger(__name__)


def _iter_tenant_schemas():
    return tenant_iter.schemas()


def _iter_tenant_billing():
    """[(schema, connect_id)] арендаторов с подключённой оплатой (R10c)."""
    with schema_context("public"):
        return list(
            get_tenant_model()
            .objects.exclude(schema_name="public")
            .exclude(provisioning_status=get_tenant_model().PROVISIONING_FAILED)
            .filter(payments_enabled=True)
            .exclude(stripe_connect_id="")
            .values_list("schema_name", "stripe_connect_id")
        )


def send_due_event_reminders(now=None) -> int:
    """Напоминание за N дней до события — ровно одно на подтверждённый билет."""
    now = now or timezone.now()
    horizon = now + timezone.timedelta(days=getattr(settings, "EVENT_REMINDER_DAYS", 7))
    due = Ticket.objects.filter(
        status=Ticket.STATUS_CONFIRMED,
        reminder_sent_at__isnull=True,
        event__status=Event.STATUS_PUBLISHED,
        event__starts_at__gte=now,
        event__starts_at__lte=horizon,
    ).select_related("event", "customer")
    sent = 0
    for ticket in due:
        enqueue_ticket_email(ticket, "reminder")
        ticket.reminder_sent_at = timezone.now()
        ticket.save(update_fields=["reminder_sent_at", "updated_at"])
        sent += 1
    return sent


def send_due_post_event(now=None) -> int:
    """Post-event письмо (благодарность + отзыв) после окончания — одно на билет.
    Окно [конец ≥ N+7 дней назад … конец ≤ N дней назад], только состоявшиеся."""
    now = now or timezone.now()
    days = getattr(settings, "EVENT_POSTEVENT_DAYS", 1)
    upper = now - timezone.timedelta(days=days)  # закончилось хотя бы N дней назад
    lower = upper - timezone.timedelta(days=7)  # окно подхвата пропусков
    due = (
        Ticket.objects.filter(
            status__in=(Ticket.STATUS_CONFIRMED, Ticket.STATUS_ATTENDED),
            post_event_sent_at__isnull=True,
        )
        .exclude(event__status=Event.STATUS_CANCELLED)  # KA-H8: отменённое не «оценивают»
        .annotate(end_ref=Coalesce("event__ends_at", "event__starts_at"))
        .filter(end_ref__gte=lower, end_ref__lte=upper)
        .select_related("event", "customer")
    )
    sent = 0
    for ticket in due:
        enqueue_ticket_email(ticket, "post_event")
        ticket.post_event_sent_at = timezone.now()
        ticket.save(update_fields=["post_event_sent_at", "updated_at"])
        sent += 1
    return sent


@shared_task
def send_event_reminders():
    """Beat (раз в сутки): pre-event напоминания по всем схемам арендаторов."""
    total = 0
    for schema in _iter_tenant_schemas():
        with tenant_iter.isolated(schema, "send_event_reminders"):
            total += send_due_event_reminders()
    return total


@shared_task
def send_event_post_event():
    """Beat (раз в сутки): post-event письма по всем схемам арендаторов."""
    total = 0
    for schema in _iter_tenant_schemas():
        with tenant_iter.isolated(schema, "send_event_post_event"):
            total += send_due_post_event()
    return total


@shared_task
def charge_installments():
    """Beat (раз в сутки, R10c): off-session списания наступивших долей рассрочки.

    Только по арендаторам с подключённой оплатой (Stripe Connect). Безопасно при
    отсутствии Stripe: список пуст → ничего не делает."""
    from . import payments

    totals = {"charged": 0, "failed": 0}
    for schema, connect_id in _iter_tenant_billing():
        r = {"charged": 0, "failed": 0}
        with tenant_iter.isolated(schema, "charge_installments") as outcome:
            r = payments.charge_due_installments(connect_id)
        if outcome.failed:
            totals.setdefault("failed_tenants", []).append(schema)
        totals["charged"] += r["charged"]
        totals["failed"] += r["failed"]
    return totals


def send_due_payment_reminders(now=None) -> int:
    """B2.3: платный билет создан, оплата не пришла N часов — одно напоминание."""
    from .services import not_started_q

    now = now or timezone.now()
    hours = getattr(settings, "EVENTS_PAYREMIND_HOURS", 6)
    upper = now - timezone.timedelta(hours=hours)
    lower = upper - timezone.timedelta(days=7)
    due = Ticket.objects.filter(
        not_started_q(now, prefix="event__"),  # FB-33 26c: одно правило
        status=Ticket.STATUS_PENDING,
        payment_state=Ticket.PAYMENT_PENDING,
        payment_reminder_sent_at__isnull=True,
        created_at__gte=lower,
        created_at__lte=upper,
    )
    sent = 0
    for ticket in due:
        enqueue_ticket_email(ticket, "payment_reminder")
        ticket.payment_reminder_sent_at = timezone.now()
        ticket.save(update_fields=["payment_reminder_sent_at", "updated_at"])
        sent += 1
    return sent


@shared_task
def send_ticket_payment_reminders():
    """Beat (раз в час): напоминания о неоплаченном билете по всем схемам."""
    total = 0
    for schema in _iter_tenant_schemas():
        with tenant_iter.isolated(schema, "send_ticket_payment_reminders"):
            total += send_due_payment_reminders()
    return total


@shared_task(name="apps.events.tasks.cancel_event_tickets")
def cancel_event_tickets(
    *, tenant_schema, event_id, actor_id=None, pass_no=1, failed=(), carry=None
):
    """KA-H8: отмена события → отмена его активных билетов (возврат, письмо, стоп
    рассрочки) по одному через `apply_action`. Повтор безопасен: билет перечитывается
    под блокировкой, возврат захватывается условным UPDATE (refunds.py).

    FB-33 27d: проход — не больше `REFUND_CALLS_MAX` билетов; остаток — эта же задача через
    `CANCEL_PASS_COUNTDOWN` с номером прохода, упавшими и накопленной сводкой."""
    from django.contrib.auth import get_user_model

    from . import services

    with schema_context("public"):
        tenant = get_tenant_model().objects.filter(schema_name=tenant_schema).first()
    if tenant is None:
        return {"skipped": True}
    # Настоящий тенант (а не FakeTenant schema_context): без stripe_connect_id
    # возвраты молча не прошли бы.
    from django_tenants.utils import tenant_context

    def schedule(next_kw):
        cancel_event_tickets.apply_async(
            kwargs={
                "tenant_schema": tenant_schema,
                "event_id": event_id,
                "actor_id": actor_id,
                **next_kw,
            },
            countdown=services.CANCEL_PASS_COUNTDOWN,
        )

    with tenant_context(tenant):
        event = Event.objects.filter(pk=event_id).first()
        if event is None or event.status != Event.STATUS_CANCELLED:
            return {"skipped": True}
        actor = get_user_model().objects.filter(pk=actor_id).first() if actor_id else None
        try:
            return services.cancel_event_tickets_pass(
                event,
                actor=actor,
                tenant=tenant,
                pass_no=pass_no,
                failed=list(failed or ()),
                carry=carry,
                schedule=schedule,
            )
        except Exception:  # noqa: BLE001 — ревью 27-A2: цепочка не обрывается молча
            # Проход упал вне перехвата по билету (БД, реестр статусов): повтор безопасен —
            # билет перечитывается под блокировкой, возврат захватывается условным UPDATE.
            # Номер прохода растёт — потолок держит; на потолке — сводка с остатком.
            logger.error("event cancel: pass %s crashed event=%s", pass_no, event_id, exc_info=True)
            next_kw = {"pass_no": pass_no + 1, "failed": list(failed or ()), "carry": carry}
            if pass_no < services.CANCEL_PASSES_MAX:
                try:
                    schedule(next_kw)
                    return {"requeued": True}
                except Exception:  # noqa: BLE001 — брокер недоступен
                    logger.error("event cancel: retry not queued event=%s", event_id, exc_info=True)
            services.finish_with_rest(event, tenant, failed=failed, carry=carry)
            return {"crashed": True}


def check_due_min_participants(now=None) -> int:
    """KA-12 T-3: за `min_deadline_days` до старта — письмо владельцу, если минимум
    участников не набран. Отмену владелец делает сам (О-1); повтор письма гасит дедуп."""
    from .notifications import enqueue_min_participants_owner

    now = now or timezone.now()
    candidates = Event.objects.filter(
        status=Event.STATUS_PUBLISHED,
        min_participants__gt=0,
        starts_at__gt=now,
        starts_at__lte=now + timezone.timedelta(days=366),
    )
    sent = 0
    for event in candidates:
        if event.starts_at - timezone.timedelta(days=event.min_deadline_days) > now:
            continue  # срок проверки ещё не наступил
        if event.min_missing and enqueue_min_participants_owner(event):
            sent += 1
    return sent


@shared_task
def check_min_participants():
    """Beat (раз в сутки): минимум участников по всем схемам арендаторов."""
    total = 0
    for schema in _iter_tenant_schemas():
        with tenant_iter.isolated(schema, "check_min_participants"):
            total += check_due_min_participants()
    return total


@shared_task
def purge_participant_answers():
    """SEC-G3: ответы анкеты (данные здоровья) — 30 дней после события, дальше стёрты."""
    from .retention import purge_all_tenants

    return {"purged": purge_all_tenants()}

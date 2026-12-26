"""Онлайн-Anzahlung за смету Handwerker (A7c) — Stripe Connect, зеркало P2.5b.

Checkout создаётся НА connected account бизнеса (деньги ему напрямую; вариант B —
application_fee=0). Подтверждение оплаты ставит вебхук на public-схеме
(apps.billing.webhooks → mark_deposit_paid), кросс-схемно через schema_context
(смета живёт в TENANT-схеме). Оплата депозита = клиент принял Angebot →
quoted→accepted.
"""

import logging

from apps.billing import connect

logger = logging.getLogger(__name__)


def deposit_checkout_url(job, tenant, *, success_url: str, cancel_url: str) -> str:
    """URL Stripe-оплаты Anzahlung за смету (на connected account бизнеса)."""
    return connect.connected_checkout_session(
        connect_id=tenant.stripe_connect_id,
        amount_cents=job.deposit_cents,
        product_name=f"Anzahlung {job.reference_code}",
        metadata={
            "kind": "job_deposit",
            "tenant_schema": tenant.schema_name,
            "job_id": str(job.id),
        },
        success_url=success_url,
        cancel_url=cancel_url,
        business_type=getattr(tenant, "business_type", ""),
        payment_method_types=getattr(tenant, "stripe_payment_methods", None),
    )


def _known_payment(job, intent: str) -> bool:
    """Платёж уже записан: главный у заявки или строкой дат (`folio.record_job_payment`)."""
    from apps.core import folio

    if job.payment_state == job.PAYMENT_REFUNDED and not job.stripe_payment_intent:
        # номер возвращённого платежа не записан — отличить повтор нечем (ревью A-7: тихо)
        logger.warning("job %s: payment on a refunded job, its own payment is unknown", job.pk)
        return True
    return job.stripe_payment_intent == intent or folio.has_payment("job", job, intent)


def mark_deposit_paid(*, tenant_schema: str, job_id: str, payment_intent: str = "") -> bool:
    """Вебхук: Anzahlung оплачена → payment_state=paid + принять смету
    (quoted→accepted). Кросс-схемно, идемпотентно."""
    from django.utils import timezone
    from django_tenants.utils import schema_context

    from apps.core.fsm import IllegalTransition

    from .models import Job
    from .state_machine import JobSM

    if not tenant_schema or not job_id:
        return False
    with schema_context(tenant_schema):
        job = Job.objects.filter(id=job_id).first()
        if job is None:
            return False
        # Ревью A-7: повторная доставка вебхука после отказа/отмены не должна
        # вернуть «оплачено» возвращённой или отменённой заявке.
        if job.payment_state == Job.PAYMENT_REFUNDED or job.status in (
            Job.STATUS_CANCELLED,
            Job.STATUS_DECLINED,
        ):
            # 34b2: НОВЫЕ деньги к закрытой заявке не записаны никуда — False: вебхук пишет
            # ERROR и письмо владельцу. Известный платёж (повтор) — тихо.
            if job.payment_state not in (Job.PAYMENT_REFUNDED, Job.PAYMENT_PAID):
                return False
            return not payment_intent or _known_payment(job, payment_intent)
        fields = []
        if job.payment_state != Job.PAYMENT_PAID:
            from apps.core import folio

            # B2-8d: дата поступления для среза УСт (ДО смены состояния).
            folio.record_job_payment(
                job,
                amount_cents=job.deposit_cents or int(round(job.payable_gross * 100)),
                purpose="deposit" if job.deposit_cents else "full",
                method="stripe",
                source="webhook",
                intent=payment_intent,
            )
            job.payment_state = Job.PAYMENT_PAID
            fields.append("payment_state")
        if payment_intent and job.stripe_payment_intent != payment_intent:
            job.stripe_payment_intent = payment_intent
            fields.append("stripe_payment_intent")
        if fields:
            fields.append("updated_at")
            job.save(update_fields=fields)
        # Оплата депозита = принятие сметы (если ещё quoted).
        if job.status == Job.STATUS_QUOTED:
            try:
                JobSM().apply(job, Job.STATUS_ACCEPTED, online=True)  # A-7: клиент сам
                job.accepted_at = timezone.now()
                job.save(update_fields=["accepted_at", "updated_at"])
            except IllegalTransition:
                pass
        from apps.finance.advance import sync_advance_paid

        sync_advance_paid("job", job)  # B2-8b: депозит пришёл → предоплата оплачена
    return True

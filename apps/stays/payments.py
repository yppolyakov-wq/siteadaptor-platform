"""Онлайн-депозит за date-range-бронь через Stripe Connect (Track E / E4).

Checkout создаётся НА connected account бизнеса (деньги идут ему; вариант B —
application_fee=0). Подтверждение оплаты ставит вебхук на public-схеме
(apps.billing.webhooks → mark_stay_paid), кросс-схемно через schema_context
(бронь живёт в TENANT-схеме). Зеркало apps.booking.payments (P2.5b).
"""

from apps.billing import connect
from apps.core.payment_holds import start_online_hold


def stay_deposit_checkout_url(booking, tenant, *, success_url: str, cancel_url: str) -> str:
    """URL Stripe-оплаты депозита за бронь (на connected account бизнеса)."""
    return connect.connected_checkout_session(
        connect_id=tenant.stripe_connect_id,
        amount_cents=booking.deposit_cents,
        product_name=f"Anzahlung {booking.reference_code}",
        metadata={
            "kind": "stay_deposit",
            "tenant_schema": tenant.schema_name,
            "booking_id": str(booking.id),
        },
        success_url=success_url,
        cancel_url=cancel_url,
        business_type=getattr(tenant, "business_type", ""),
        payment_method_types=getattr(tenant, "stripe_payment_methods", None),
        # KA-P6: брошенная оплата не держит ресурс бессрочно (expire_payment_holds).
        expires_at=start_online_hold(booking),
    )


def mark_stay_paid(
    *,
    tenant_schema: str,
    booking_id: str,
    payment_intent: str = "",
    amount_cents: int | None = None,
    payer_email=None,
) -> bool:
    """Вебхук: депозит оплачен → payment_state=paid + авто-confirm (если юнит не
    требует ручного подтверждения). Кросс-схемно, идемпотентно.

    FB-33 D3: тело — одно на запись, номер, билет (`payment_holds.mark_deal_paid`);
    здесь — различия вида. B2-8b: депозит пришёл → предоплата оплачена."""
    from apps.core import payment_holds

    return payment_holds.mark_deal_paid(
        "stay",
        tenant_schema=tenant_schema,
        deal_id=booking_id,
        payment_intent=payment_intent,
        amount_cents=amount_cents,
        payer_email=payer_email,  # FB-33 25e: адрес плательщика (M2i-7)
        target=payment_holds.deposit_target,
        manual_confirm=_manual_confirm,
        after_paid=_sync_advance,
    )


def _manual_confirm(booking) -> bool:
    return booking.unit.require_manual_confirm


def _sync_advance(booking) -> None:
    from apps.finance.advance import sync_advance_paid

    sync_advance_paid("stay", booking)  # B2-8b: депозит пришёл → предоплата оплачена

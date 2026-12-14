"""Онлайн-оплата записи: депозит через Stripe Connect (P2.5b).

Checkout создаётся НА connected account бизнеса (деньги идут ему напрямую;
вариант B — application_fee=0). Подтверждение оплаты ставит вебхук на
public-схеме (apps.billing.webhooks → mark_deposit_paid), кросс-схемно через
schema_context (бронь живёт в TENANT-схеме).
"""

from apps.billing import connect
from apps.core.payment_holds import start_online_hold


def deposit_checkout_url(booking, tenant, *, success_url: str, cancel_url: str) -> str:
    """URL Stripe-оплаты депозита за бронь (на connected account бизнеса)."""
    return connect.connected_checkout_session(
        connect_id=tenant.stripe_connect_id,
        amount_cents=booking.deposit_cents,
        product_name=f"Anzahlung {booking.reference_code}",
        metadata={
            "kind": "booking_deposit",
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


def mark_deposit_paid(
    *,
    tenant_schema: str,
    booking_id: str,
    payment_intent: str = "",
    amount_cents: int | None = None,
    payer_email=None,
) -> bool:
    """Вебхук: депозит оплачен → payment_state=paid + авто-confirm (если ресурс
    не требует ручного подтверждения). Кросс-схемно, идемпотентно.

    FB-33 D3: тело — одно на запись, номер, билет (`payment_holds.mark_deal_paid`);
    здесь — различия вида. KA-12 GA-1: Gruppenanfrage подтверждает только владелец
    (`table_rules.needs_manual_confirm`); B2-8b: депозит пришёл → предоплата оплачена."""
    from apps.core import payment_holds

    from .table_rules import needs_manual_confirm

    return payment_holds.mark_deal_paid(
        "booking",
        tenant_schema=tenant_schema,
        deal_id=booking_id,
        payment_intent=payment_intent,
        amount_cents=amount_cents,
        payer_email=payer_email,  # FB-33 25e: адрес плательщика (M2i-7)
        target=payment_holds.deposit_target,
        manual_confirm=needs_manual_confirm,
        after_paid=_sync_advance,
    )


def _sync_advance(booking) -> None:
    from apps.finance.advance import sync_advance_paid

    sync_advance_paid("booking", booking)  # B2-8b: депозит пришёл → предоплата оплачена

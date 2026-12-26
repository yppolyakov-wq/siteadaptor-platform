"""Онлайн-продажа Mehrfachkarte через Stripe Connect (A3) — зеркало P2.5b.

Клиент покупает абонемент (PassPlan) на публичной странице → Checkout на
connected account бизнеса → вебхук (public-схема) выпускает Pass клиенту в
TENANT-схеме и шлёт код письмом. Идемпотентность — по payment_intent на Pass.
"""

from apps.billing import connect


def pass_checkout_url(plan, tenant, *, name, email, success_url, cancel_url) -> str:
    """URL Stripe-оплаты абонемента (на connected account бизнеса)."""
    return connect.connected_checkout_session(
        connect_id=tenant.stripe_connect_id,
        amount_cents=plan.price_cents,
        product_name=plan.label,
        metadata={
            "kind": "pass_purchase",
            "tenant_schema": tenant.schema_name,
            "plan_id": str(plan.id),
            "name": (name or "")[:120],
            "email": (email or "")[:200],
        },
        success_url=success_url,
        cancel_url=cancel_url,
        customer_email=email,  # FB-33 25g: квитанция Stripe на адрес письма с кодом
        business_type=getattr(tenant, "business_type", ""),
        payment_method_types=getattr(tenant, "stripe_payment_methods", None),
    )


def purchase_pass(*, tenant_schema, plan_id, name, email, payment_intent="") -> bool:
    """Вебхук: оплата абонемента → выпустить Pass + письмо с кодом. Кросс-схемно,
    идемпотентно (по payment_intent).

    34b2: карта и выручка — одной транзакцией; повтор догоняет письмо. Две доставки сразу
    ждут друг друга на строке тарифа: у платежа тариф один, своей строки до карты у него нет."""
    from datetime import timedelta

    from django.db import transaction
    from django.utils import timezone
    from django_tenants.utils import schema_context

    from . import services
    from .models import Pass, PassPlan

    if not tenant_schema or not plan_id:
        return False
    with schema_context(tenant_schema), transaction.atomic():
        plan = PassPlan.objects.select_for_update(no_key=True).filter(id=plan_id).first()
        if payment_intent:
            issued = Pass.objects.filter(stripe_payment_intent=payment_intent).first()
            if issued is not None:
                _email_code(issued)  # уже выпущен (повтор вебхука); дубль письма гасит ключ
                return True
        if plan is None:
            return False
        valid_until = (
            timezone.localdate() + timedelta(days=plan.valid_days) if plan.valid_days else None
        )
        card = services.issue_pass(
            name=name or "Kunde",
            email=email,
            label=plan.label,
            credits=plan.credits,
            valid_until=valid_until,
            service=plan.service,
            stripe_payment_intent=payment_intent,
        )
        # MX-7: абонемент — цифровая Вещь; деньги в журнал (идемпотентно по карте).
        if plan.price_cents:
            from decimal import Decimal as _D

            from apps.finance.services import record_revenue

            record_revenue(
                source="pass",
                source_ref=str(card.pk),
                amount=_D(plan.price_cents) / 100,
                note=f"{plan.label} · {card.code}"[:200],
            )
        _email_code(card)
    return True


def _email_code(card) -> None:
    """Письмо клиенту с кодом купленной карты (без шаблона — короткий текст)."""
    from django.utils import translation
    from django.utils.translation import gettext as _

    from apps.notifications.services import email_locale, notify

    email = getattr(card.customer, "email", "")
    if not email:
        return
    # I18N-13: письмо клиенту — в локали получателя, а не в языке кабинета.
    with translation.override(email_locale()):
        subject = _("Ihre Mehrfachkarte %(code)s") % {"code": card.code}
        body = _(
            "Hallo %(name)s,\n\n"
            "vielen Dank! Ihre %(label)s ist aktiv.\n"
            "Code: %(code)s — %(credits)s Besuche.\n"
            "Geben Sie den Code bei der Online-Buchung an.\n"
        ) % {
            "name": card.customer,
            "label": card.label,
            "code": card.code,
            "credits": card.credits_total,
        }
    notify(
        dedupe_key=f"pass:{card.id}:issued",
        type="pass_issued",
        recipient=email,
        subject=subject,
        body=body,
    )

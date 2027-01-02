"""B1.1: витринные вьюхи Geschenkgutscheine — перенос из stays (G1) 1:1.

Гейт вместо stays-модуля — модуль `gift` (реестр apps/core/modules.py) И
онлайн-оплата (payments_enabled + Connect), как было. Движок покупки/оплаты/
выпуска не тронут (loyalty.gift + billing.webhooks + connect).
"""

import stripe
from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _

from apps.billing import connect
from apps.core import ratelimit

#: Границы и начальное значение поля суммы (шаблон `gift_voucher.html`).
GIFT_MIN_EUR, GIFT_MAX_EUR, GIFT_DEFAULT_EUR = 10, 2000, 100
GIFT_PRESETS_CENTS = (5000, 10000, 15000, 20000)  # 50/100/150/200 €
RL_LIMIT = 5  # попыток покупки на IP
RL_WINDOW = 600  # за 10 минут


def gift_purchase_active(tenant) -> bool:
    """Продажа гутшайнов доступна: модуль gift активен И онлайн-оплата настроена."""
    if tenant is None or not tenant.is_module_active("gift"):
        return False
    return bool(getattr(tenant, "payments_enabled", False)) and connect.is_connect_configured()


def _require_gift_active(request):
    if not gift_purchase_active(getattr(request, "tenant", None)):
        raise Http404


def _asked_euros(raw) -> int:
    """Целые евро из адреса в границах поля; остальное — прежние 100."""
    raw = str(raw or "")
    asked = int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 4 else 0
    return asked if GIFT_MIN_EUR <= asked <= GIFT_MAX_EUR else GIFT_DEFAULT_EUR


def gutschein_index(request):
    _require_gift_active(request)
    return render(
        request,
        "storefront/gift_voucher.html",
        {
            "presets_eur": [c // 100 for c in GIFT_PRESETS_CENTS],
            # FB-34.50.11: сумма со страницы процедуры — подсказка в поле, её проверяет покупка
            "amount_eur": _asked_euros(request.GET.get("betrag")),
        },
    )


def gutschein_buy(request):
    _require_gift_active(request)
    if request.method != "POST":
        return redirect("storefront-gutschein")
    if request.POST.get("website"):  # honeypot
        return redirect("storefront-gutschein")
    from apps.core import readiness

    # AIS W4-5d: сертификат — денежная продажа без своего направления: только база.
    if not readiness.sell_allowed(request.tenant, ""):
        messages.error(request, readiness.NEUTRAL_MESSAGE)
        return redirect("storefront-gutschein")
    if ratelimit.hit("gift", ratelimit.client_ip(request), limit=RL_LIMIT, window=RL_WINDOW):
        return HttpResponse(status=429)

    from apps.core.money import lenient_cents
    from apps.loyalty import gift

    # UX-D D6.0b: «1.234,50» → 1234,50 € (раньше 0 → «сумма вне диапазона»).
    amount_cents = lenient_cents(request.POST.get("amount_eur"))
    try:
        gv = gift.create_gift_voucher(
            buyer_name=request.POST.get("name", ""),
            buyer_email=request.POST.get("email", ""),
            amount_cents=amount_cents,
            recipient_name=request.POST.get("recipient", ""),
            message=request.POST.get("message", ""),
        )
    except ValueError:
        messages.error(request, _("Please enter your name, email and a valid amount."))
        return redirect("storefront-gutschein")

    tenant = request.tenant
    ok_url = request.build_absolute_uri(reverse("storefront-gutschein-ok"))
    cancel_url = request.build_absolute_uri(reverse("storefront-gutschein"))
    try:
        url = connect.connected_checkout_session(
            connect_id=tenant.stripe_connect_id,
            amount_cents=gv.amount_cents,
            product_name=f"Geschenkgutschein {gv.amount_eur:.0f} €",
            metadata={
                "kind": "gift_voucher",
                "tenant_schema": tenant.schema_name,
                "gift_id": str(gv.id),
            },
            success_url=ok_url,
            cancel_url=cancel_url,
            customer_email=gv.buyer_email,  # FB-33 25g: квитанция Stripe на адрес письма с кодом
            business_type=getattr(tenant, "business_type", ""),
            payment_method_types=getattr(tenant, "stripe_payment_methods", None),
        )
    except stripe.error.StripeError as exc:
        connect.log_checkout_error("gift_voucher", gv.pk, exc)
        messages.error(request, _("Payment is temporarily unavailable. Please try again later."))
        return redirect("storefront-gutschein")
    return redirect(url)


def gutschein_confirmation(request):
    _require_gift_active(request)
    return render(request, "storefront/gift_voucher_ok.html", {})

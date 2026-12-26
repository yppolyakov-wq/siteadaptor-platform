"""Billing-вьюхи кабинета владельца: страница подписки, Checkout, Customer Portal.

Живут в схеме арендатора (под логином). Внешние вызовы Stripe — в services
(в тестах патчатся). Маршруты `/dashboard/billing*` остаются доступны даже при
gated-статусе (см. middleware), чтобы владелец мог оплатить.
"""

import logging
import secrets

import stripe
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, pgettext_lazy
from django.views.decorators.http import require_POST

from . import connect, services, subscription_sync
from .state_machine import ACTIVE, CANCELED, PAST_DUE, SUSPENDED, TRIAL, TRIAL_EXPIRED

logger = logging.getLogger(__name__)

#: 34-S: статус подписки словами (на экране стоял код «past_due»).
STATUS_LABELS = {
    TRIAL: gettext_lazy("Testphase"),
    TRIAL_EXPIRED: gettext_lazy("Abgelaufen"),
    ACTIVE: gettext_lazy("Aktiv"),
    PAST_DUE: gettext_lazy("Nicht bezahlt"),
    SUSPENDED: gettext_lazy("Geschlossen"),
    CANCELED: gettext_lazy("Beendet"),
}

#: 34-Z: Stripe ответил отказом (клиент удалён, ключ, права) — повтор через пару минут не поможет.
_STRIPE_REFUSALS = (
    stripe.error.InvalidRequestError,
    stripe.error.AuthenticationError,
    stripe.error.PermissionError,
)


@login_required
def billing(request):
    return render(
        request,
        "billing/billing.html",
        {
            "nav": "billing",
            "status_label": STATUS_LABELS.get(request.tenant.subscription_status, ""),
            "price_configured": bool(settings.STRIPE_PRICE_ID),
            "checkout_status": request.GET.get("status", ""),
        },
    )


def _absolute(request, name: str) -> str:
    return request.build_absolute_uri(reverse(name))


def stripe_failed(request, exc, to="billing"):
    """Stripe не ответил или отказал: сообщение на экране `to`, а не 500 (`27c-checkout-500`)."""
    if isinstance(exc, stripe.error.StripeError):
        logger.error(
            "billing: Stripe refused (tenant=%s, %s, code=%s)",
            request.tenant.pk,
            type(exc).__name__,
            getattr(exc, "code", None) or "-",
        )
    # Stripe ответил, но платить негде: повтор не поможет
    if getattr(exc, "answered", False) or isinstance(exc, _STRIPE_REFUSALS):
        text = _("Die Zahlung lässt sich gerade nicht öffnen. Bitte schreiben Sie uns.")
    else:
        text = _(
            "Stripe antwortet gerade nicht. Bitte versuchen Sie es in ein paar Minuten noch einmal."
        )
    messages.error(request, text)
    return redirect(to)


@login_required
@require_POST
def checkout(request):
    """«Оплатить подписку». Куда — решает ответ Stripe (34-BR, `subscription_sync.payable_customer`):
    незакрытая подписка → портал, все закончились → новая, живая есть → платить нечего."""
    tenant, page = request.tenant, _absolute(request, "billing")
    try:
        verdict, customer = subscription_sync.payable_customer(tenant)
        if verdict == subscription_sync.PAYING:
            return _already_paying(request)
        if customer:
            url = services.create_billing_portal_session(tenant, return_url=page, customer=customer)
        elif not settings.STRIPE_PRICE_ID:
            messages.error(request, _("Billing is not configured yet."))
            return redirect("billing")
        else:
            url = services.create_checkout_session(
                tenant, success_url=page + "?status=success", cancel_url=page + "?status=cancel"
            )
    except (subscription_sync.SyncRetry, stripe.error.StripeError) as exc:
        return stripe_failed(request, exc)
    return redirect(url)


def _already_paying(request):
    """У Stripe подписка живая, а кабинет просит платить: событие потерялось. Статус догоняет ответ;
    закрытый бизнес открывает только событие об оплате, поэтому о нём — в журнал и человеку."""
    tenant = request.tenant
    subscription_sync.sync(tenant)
    tenant.refresh_from_db(fields=["subscription_status", "is_active"])
    if tenant.is_active:
        # пробный: событие об оплате ещё в пути — статус поставит оно
        messages.success(request, _("Ihr Abo ist bezahlt. Sie müssen nichts weiter tun."))
    else:
        logger.error("billing: tenant=%s pays at Stripe but stays closed", tenant.pk)
        messages.error(
            request,
            _(
                "Ihr Abo ist bezahlt, aber Ihre Website ist noch abgeschaltet. Bitte schreiben Sie uns."
            ),
        )
    return redirect("billing")


@login_required
@require_POST
def portal(request):
    if not request.tenant.stripe_customer_id:
        messages.error(request, _("No billing account yet — start a subscription first."))
        return redirect("billing")
    try:
        url = services.create_billing_portal_session(
            request.tenant, return_url=_absolute(request, "billing")
        )
    except stripe.error.StripeError as exc:
        return stripe_failed(request, exc)
    return redirect(url)


# ---------------------------------------------------------------------------
# Приём оплаты от клиентов через Stripe Connect (P2.5a, Standard/OAuth)
# ---------------------------------------------------------------------------


# E7-3: платёжный микс DACH в Stripe Checkout. Пустой выбор = параметр не
# передаём (дефолт Stripe Dashboard бизнеса). Способ должен быть активирован
# в Stripe Dashboard — иначе Stripe вернёт ошибку (у флоу есть фолбэки).
STRIPE_METHOD_CHOICES = [
    # «Karte» — омоним: список блюд («Меню») и карта города. Здесь — банковская карта.
    ("card", pgettext_lazy("payment method", "Karte")),
    ("paypal", _("PayPal")),
    ("klarna", _("Klarna (u. a. Kauf auf Rechnung)")),
    ("sepa_debit", _("SEPA-Lastschrift")),
]


@login_required
def payments(request):
    """Статус приёма оплаты клиентов + подключение Stripe (Connect, Standard)."""
    tenant = request.tenant
    return render(
        request,
        "billing/payments.html",
        {
            "nav": "billing",
            "connect_configured": connect.is_connect_configured(),
            "connected": bool(tenant.stripe_connect_id),
            "payments_enabled": tenant.payments_enabled,
            "fee_percent": connect.application_fee_percent(tenant.business_type),
            "status": request.GET.get("status", ""),
            # E7-3: способы для Stripe Checkout (payment_method_types).
            "method_choices": STRIPE_METHOD_CHOICES,
            "selected_methods": set(getattr(tenant, "stripe_payment_methods", None) or []),
        },
    )


def save_stripe_methods(tenant, request) -> None:
    """W4-3: сохранить выбор способов для Stripe Checkout (payment_method_types).
    Извлечено из payments_methods без изменения семантики — переиспользует единый
    экран «Zahlung & Versand» (core.payment_settings)."""
    allowed = {code for code, _label in STRIPE_METHOD_CHOICES}
    tenant.stripe_payment_methods = [m for m in request.POST.getlist("methods") if m in allowed]
    tenant.save(update_fields=["stripe_payment_methods", "updated_at"])


@login_required
def payments_methods(request):
    """W7a: легаси-эндпоинт. Форма выбора Stripe-методов переехала на единый экран
    «Zahlung & Versand» (W4-3); живой приёмник без формы обнулял
    stripe_payment_methods пустым POST — теперь ничего не пишет."""
    return redirect("payment-settings")


@login_required
@require_POST
def payments_connect(request):
    """Старт Connect OAuth: state в сессию → редирект на Stripe."""
    if not connect.is_connect_configured():
        messages.error(request, _("Online payments are not available yet."))
        return redirect("billing-payments")
    state = secrets.token_urlsafe(24)
    request.session["stripe_connect_state"] = state
    url = connect.oauth_authorize_url(
        state=state, redirect_uri=_absolute(request, "billing-payments-callback")
    )
    return redirect(url)


@login_required
def payments_callback(request):
    """Возврат из Stripe OAuth: проверяем state, меняем code на account id."""
    if request.GET.get("error"):
        messages.error(request, _("Connection was cancelled."))
        return redirect("billing-payments")
    expected = request.session.pop("stripe_connect_state", None)
    code = request.GET.get("code", "")
    if not code or not expected or request.GET.get("state", "") != expected:
        messages.error(request, _("Invalid response — please try connecting again."))
        return redirect("billing-payments")
    try:
        account_id = connect.complete_oauth(code)
    except stripe.error.StripeError:
        # FB-33 27c (план 27k): отказ/недоступность Stripe не глотать молча.
        logger.warning(
            "billing: Stripe OAuth exchange failed tenant=%s", request.tenant.pk, exc_info=True
        )
        messages.error(request, _("Could not connect Stripe — please try again."))
        return redirect("billing-payments")
    tenant = request.tenant
    # Standard-аккаунт после OAuth обычно сразу charges_enabled; вебхук
    # account.updated держит payments_enabled в синхроне.
    tenant.stripe_connect_id = account_id
    tenant.payments_enabled = True
    tenant.save(update_fields=["stripe_connect_id", "payments_enabled", "updated_at"])
    messages.success(request, _("Stripe connected — you can now accept customer payments."))
    return redirect(reverse("billing-payments") + "?status=connected")


@staff_member_required
def platform_bi(request):
    """R5: платформенная BI-панель (MRR/churn/LTV/usage-fee/регистрации) на
    ПУБЛИЧНОМ домене — только суперадмин (staff). Снимок из SHARED-данных."""
    from . import analytics

    return render(request, "billing/platform_bi.html", {"m": analytics.platform_metrics()})

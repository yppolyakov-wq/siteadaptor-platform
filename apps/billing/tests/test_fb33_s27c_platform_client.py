"""FB-33 27c (roadmap `25a-rest`, план стопки 27 §1.1; ответ владельца 9 — поздний возврат
в Celery — следующей стопкой).

Подписка платформы (`apps/billing/services.py`) зовёт Stripe своим клиентом
`connect._platform_client()` (таймаут, ограниченные повторы), а не общим `stripe.*` с глобальным
`api_key`; ответы — объекты SDK (`StripeObject`, без `.get`), читаются `connect._val`. Мёртвый
`connect._client` снят.
"""

import ast
from pathlib import Path

import pytest
import stripe

from apps.billing import connect, services
from apps.tenants.tests.factories import TenantFactory

SERVICES = Path(services.__file__)


class _Svc:
    def __init__(self, log, name, obj):
        self.log, self.name, self.obj = log, name, obj

    def create(self, params=None, options=None):
        self.log.append((self.name, params or {}, options or {}))
        return stripe.StripeObject.construct_from(self.obj, "sk_test")


def fake_platform(monkeypatch, log=None):
    """Подмена `connect._platform_client`: ответы — `StripeObject`, вызовы — в `log`."""
    log = [] if log is None else log

    class _NS:
        pass

    v1 = _NS()
    v1.customers = _Svc(log, "customers", {"id": "cus_p"})
    v1.checkout = _NS()
    v1.checkout.sessions = _Svc(log, "checkout", {"id": "cs_1", "url": "https://co"})
    v1.billing_portal = _NS()
    v1.billing_portal.sessions = _Svc(log, "portal", {"id": "bps_1", "url": "https://portal"})
    v1.invoice_items = _Svc(log, "invoice_items", {"id": "ii_1"})
    client = _NS()
    client.v1 = v1
    monkeypatch.setattr(connect, "_platform_client", lambda: client)
    return log


@pytest.fixture
def no_global_stripe(monkeypatch):
    def refuse(*a, **k):
        pytest.fail("вызов через общий клиент stripe.*")

    for target in (
        stripe.Customer,
        stripe.checkout.Session,
        stripe.billing_portal.Session,
        stripe.InvoiceItem,
    ):
        monkeypatch.setattr(target, "create", refuse)


def test_services_has_no_global_api_key():
    src = SERVICES.read_text(encoding="utf-8")
    assert "stripe.api_key" not in src
    tree = ast.parse(src)
    bad = [
        ast.unparse(n)
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "get"
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id in {"customer", "session", "item"}
    ]
    assert not bad, bad


def test_connect_dead_client_removed():
    assert not hasattr(connect, "_client")


@pytest.mark.django_db
def test_subscription_calls_go_through_platform_client(monkeypatch, no_global_stripe, settings):
    settings.STRIPE_PRICE_ID = "price_1"
    log = fake_platform(monkeypatch)
    tenant = TenantFactory(stripe_customer_id="")
    assert services.ensure_stripe_customer(tenant) == "cus_p"
    tenant.refresh_from_db()
    assert tenant.stripe_customer_id == "cus_p"
    assert services.create_checkout_session(tenant, success_url="s", cancel_url="c") == (
        "https://co"
    )
    assert services.create_billing_portal_session(tenant, return_url="r") == "https://portal"
    assert services.create_usage_invoice_item(tenant, amount_cents=500, description="Mai") == "ii_1"
    names = [n for n, _p, _o in log]
    assert names == ["customers", "checkout", "portal", "invoice_items"]
    _n, params, options = log[-1]
    assert params["amount"] == 500 and params["customer"] == "cus_p"
    assert options == {"idempotency_key": f"usage-fee:{tenant.pk}:Mai"}


@pytest.mark.django_db
def test_partner_coupon_refused_retries_without_discount(monkeypatch, no_global_stripe):
    calls = []

    class _Sessions:
        def create(self, params=None, options=None):
            calls.append(params)
            if "discounts" in params:
                raise stripe.error.InvalidRequestError("No such coupon", param="coupon")
            return stripe.StripeObject.construct_from({"url": "https://plain"}, "sk_test")

    fake_platform(monkeypatch)
    monkeypatch.setattr(connect._platform_client().v1.checkout, "sessions", _Sessions())
    monkeypatch.setattr(services, "_partner_discounts", lambda t: {"discounts": [{"coupon": "x"}]})
    tenant = TenantFactory(stripe_customer_id="cus_have")
    url = services.create_checkout_session(tenant, success_url="s", cancel_url="c")
    assert url == "https://plain"
    assert len(calls) == 2 and "discounts" not in calls[1]


@pytest.mark.django_db
def test_featured_checkout_through_platform_client(monkeypatch, no_global_stripe):
    from apps.billing.featured import get_plans

    log = fake_platform(monkeypatch)
    tenant = TenantFactory(stripe_customer_id="cus_have")
    days = get_plans()[0].days
    url = services.create_featured_checkout_session(
        tenant,
        listing_kind="stay",
        source_ref="1",
        days=days,
        title="T",
        success_url="s",
        cancel_url="c",
    )
    assert url == "https://co"
    assert log[0][0] == "checkout" and log[0][1]["mode"] == "payment"


@pytest.mark.django_db
def test_oauth_callback_stripe_error_logged(monkeypatch, rf, caplog):
    """План 27k: `billing/views.py::payments_callback` — `StripeError` не глотается молча."""
    from django.contrib.messages.storage.fallback import FallbackStorage
    from django.contrib.sessions.backends.db import SessionStore

    from apps.billing import views

    def boom(code):
        raise stripe.error.APIConnectionError("down")

    monkeypatch.setattr(connect, "complete_oauth", boom)
    request = rf.get("/billing/payments/callback/", {"code": "c", "state": "s"})
    request.session = SessionStore()
    request.session["stripe_connect_state"] = "s"
    request._messages = FallbackStorage(request)
    request.user = type("U", (), {"is_authenticated": True})()
    request.tenant = TenantFactory()
    with caplog.at_level("WARNING", logger="apps.billing.views"):
        resp = views.payments_callback(request)
    assert resp.status_code == 302
    rec = [r for r in caplog.records if r.name == "apps.billing.views"]
    assert rec and rec[0].exc_info, "StripeError без лога"

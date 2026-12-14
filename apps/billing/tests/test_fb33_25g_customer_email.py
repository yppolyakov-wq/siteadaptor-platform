"""FB-33 25g (M2i-7b, вариант A по §3.1 п.1): адрес из формы покупки Mehrfachkarte и сертификата —
в Checkout Stripe (`customer_email`: предзаполнение и квитанция на тот же адрес, что и письмо с кодом).

Параметр передаётся, только если адрес проходит `payment_holds.clean_payer_email` — тот же фильтр,
что у адреса из Stripe; иначе Stripe отклонил бы сессию и покупка встала бы.
"""

from types import SimpleNamespace

import pytest

from apps.billing import connect

BASE = dict(
    connect_id="acct_1",
    amount_cents=500,
    product_name="Karte",
    metadata={"kind": "pass_purchase"},
    success_url="https://s",
    cancel_url="https://c",
)


@pytest.fixture
def captured(monkeypatch):
    seen = {}

    def client(connect_id):
        def create(params=None, options=None):
            seen.update(params or {})
            return {"url": "https://checkout/x", "id": "cs_1"}

        sessions = SimpleNamespace(create=create)
        return SimpleNamespace(v1=SimpleNamespace(checkout=SimpleNamespace(sessions=sessions)))

    monkeypatch.setattr(connect, "_payment_client", client)
    return seen


def test_valid_email_goes_to_checkout(captured):
    connect.connected_checkout_session(**BASE, customer_email="  kim@test.de ")
    assert captured["customer_email"] == "kim@test.de"


@pytest.mark.parametrize(
    "bad", ["", "kein-adresse", "a@b.de\nBcc: x@y.de", "x" * 250 + "@t.de", None]
)
def test_invalid_email_is_not_sent(captured, bad):
    connect.connected_checkout_session(**BASE, customer_email=bad)
    assert "customer_email" not in captured


def test_without_email_params_stay_as_before(captured):
    connect.connected_checkout_session(**BASE)
    assert "customer_email" not in captured


def test_pass_checkout_passes_the_form_email(monkeypatch):
    from apps.booking import pass_payments

    seen = {}
    monkeypatch.setattr(
        connect,
        "connected_checkout_session",
        lambda **kw: seen.update(kw) or "https://stripe.test/s",
    )
    plan = SimpleNamespace(id=1, price_cents=9000, label="10er Karte")
    tenant = SimpleNamespace(stripe_connect_id="acct_1", schema_name="t1")
    pass_payments.pass_checkout_url(
        plan, tenant, name="Kim", email="kim@test.de", success_url="s", cancel_url="c"
    )
    assert seen["customer_email"] == "kim@test.de"


@pytest.mark.django_db
def test_gift_checkout_passes_the_buyer_email(monkeypatch, settings):
    from django.contrib.messages.middleware import MessageMiddleware
    from django.contrib.sessions.middleware import SessionMiddleware
    from django.test import RequestFactory

    from apps.loyalty import public_views
    from apps.tenants.tests.factories import TenantFactory

    settings.ROOT_URLCONF = "config.urls_tenant"
    seen = {}
    monkeypatch.setattr(connect, "is_connect_configured", lambda: True)
    monkeypatch.setattr(
        connect,
        "connected_checkout_session",
        lambda **kw: seen.update(kw) or "https://stripe.test/s",
    )
    data = {"name": "Kim", "email": "kim@test.de", "amount_eur": "75"}
    request = RequestFactory().post("/gutschein/", data)
    request.META["REMOTE_ADDR"] = "10.78.25.7"
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = TenantFactory.build(
        payments_enabled=True, business_type="other", stripe_connect_id="acct_1"
    )
    resp = public_views.gutschein_buy(request)
    assert resp.status_code == 302
    assert seen["customer_email"] == "kim@test.de"

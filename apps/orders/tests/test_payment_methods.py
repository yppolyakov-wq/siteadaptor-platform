"""E-7 (платёжный микс DACH), E7-1: `Order.payment_method` проставляется в обоих
checkout-флоу; настройки Vorkasse (тумблер + реквизиты) сохраняются и нормализуются.
План — docs/e7-payments-plan-2026-07-02.md."""

import uuid
from decimal import Decimal

import pytest
import stripe
from django.contrib.auth import get_user_model
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory

from apps.catalog.tests.factories import ProductFactory
from apps.orders import public_views, views
from apps.orders.models import Order
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _tenant_urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _pub_req(data=None, tenant=None, session=None):
    request = RequestFactory().post("/warenkorb/bestellen/", data or {})
    request.META["REMOTE_ADDR"] = f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.8"
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    if session:
        request.session.update(session)
    request.tenant = tenant if tenant is not None else TenantFactory.build()
    return request


def _cab_req(data=None):
    request = RequestFactory().post("/dashboard/orders/x/", data or {})
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    owner = uuid.uuid4().hex[:8]
    request.user = get_user_model().objects.create_user(
        username=f"o-{owner}", email=f"o-{owner}@test.de", password="pw12345678"
    )
    return request


def _configure(settings):
    settings.STRIPE_LIVE_MODE = False
    settings.STRIPE_TEST_SECRET_KEY = "sk_test_x"
    settings.STRIPE_CONNECT_CLIENT_ID = "ca_x"


def _prepay_tenant():
    return TenantFactory.build(
        orders_prepay=True, payments_enabled=True, stripe_connect_id="acct_1"
    )


def _cart_page(tenant=None, session=None):
    request = RequestFactory().get("/warenkorb/")
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    if session:
        request.session.update(session)
    request.tenant = tenant if tenant is not None else TenantFactory.build()
    return public_views.cart_view(request).content.decode()


def test_checkout_form_parity_single_method():
    """E7-2 шаг 0 (характеризационный замок): у тенанта с ОДНИМ способом оплаты
    checkout-форма байт-в-байт прежняя — пикера payment нет, набор полей тот же."""
    import re

    product = ProductFactory(base_price=Decimal("10.00"))
    body = _cart_page(session={"cart": {str(product.pk): 1}})
    forms = re.findall(r"<form[^>]*>.*?</form>", body, flags=re.S)
    checkout = [f for f in forms if 'id="checkout-form"' in f[: f.index(">")]]
    assert len(checkout) == 1
    names = set(re.findall(r'name="([^"]+)"', checkout[0]))
    assert names == {
        "csrfmiddlewaretoken",
        "website",
        "fulfillment",
        "name",
        "email",
        "phone",
        "note",
    }


def test_checkout_default_sets_on_site():
    product = ProductFactory(base_price=Decimal("10.00"))
    request = _pub_req({"name": "Kunde"}, session={"cart": {str(product.pk): 1}})
    public_views.checkout(request)
    assert Order.objects.get().payment_method == Order.METHOD_ON_SITE


def test_checkout_prepay_sets_stripe(monkeypatch, settings):
    _configure(settings)
    product = ProductFactory(base_price=Decimal("10.00"))
    monkeypatch.setattr(
        public_views.order_payments, "order_checkout_url", lambda o, t, **kw: "https://stripe/x"
    )
    request = _pub_req(
        {"name": "Kunde", "email": "k@t.de"},
        tenant=_prepay_tenant(),
        session={"cart": {str(product.pk): 1}},
    )
    resp = public_views.checkout(request)
    assert resp.url == "https://stripe/x"
    assert Order.objects.get().payment_method == Order.METHOD_STRIPE


def test_checkout_stripe_error_keeps_online_payment(monkeypatch, settings):
    """Stripe временно недоступен → заказ остаётся ОНЛАЙН-оплатой (кнопка «Jetzt bezahlen»),
    а не молча «на месте» (аудит безопасности 2026-11-01, тихий сбой)."""
    _configure(settings)
    product = ProductFactory(base_price=Decimal("10.00"))

    def _boom(*a, **kw):
        raise stripe.error.StripeError("down")

    monkeypatch.setattr(public_views.order_payments, "order_checkout_url", _boom)
    request = _pub_req(
        {"name": "Kunde", "email": "k@t.de"},
        tenant=_prepay_tenant(),
        session={"cart": {str(product.pk): 1}},
    )
    resp = public_views.checkout(request)
    order = Order.objects.get()
    assert resp.url.endswith(f"/bestellung/{order.reference_code}/")
    assert order.payment_method == Order.METHOD_STRIPE
    assert order.payment_state != "paid"


def test_online_payment_needs_a_valid_email_only_if_one_was_typed(monkeypatch, settings):
    """FB-33 M2i-7 (решение владельца 2026-11-21, снято M2i-3a): без e-mail онлайн-оплата
    оформляется — адрес придёт из оплаты (вебхук Stripe). Введённый, но невалидный адрес —
    отказ: заказ не создаётся, гость — в корзину."""
    _configure(settings)
    product = ProductFactory(base_price=Decimal("10.00"))
    monkeypatch.setattr(
        public_views.order_payments, "order_checkout_url", lambda o, t, **kw: "https://stripe/x"
    )
    for email, url in (("kein-email", "/warenkorb/"), ("", "https://stripe/x")):
        request = _pub_req(
            {"name": "Kunde", "email": email},
            tenant=_prepay_tenant(),
            session={"cart": {str(product.pk): 1}},
        )
        resp = public_views.checkout(request)
        assert resp.url.endswith(url), email
    assert Order.objects.get().customer.email == ""


def test_pay_on_site_still_works_without_email():
    product = ProductFactory(base_price=Decimal("10.00"))
    request = _pub_req({"name": "Kunde"}, session={"cart": {str(product.pk): 1}})
    public_views.checkout(request)
    assert Order.objects.get().payment_method == Order.METHOD_ON_SITE


def _vorkasse_tenant(**over):
    over.setdefault("vorkasse_enabled", True)
    over.setdefault("bank_holder", "Bäckerei Sonne")
    over.setdefault("bank_iban", "DE89370400440532013000")
    over.setdefault("bank_bic", "COBADEFFXXX")
    return TenantFactory.build(**over)


def test_cart_shows_payment_picker_when_multiple_methods():
    """E7-2: пикер способа — только при >1 доступного (vorkasse+IBAN → 2 способа)."""
    product = ProductFactory(base_price=Decimal("10.00"))
    body = _cart_page(tenant=_vorkasse_tenant(), session={"cart": {str(product.pk): 1}})
    assert 'name="payment"' in body
    assert 'value="vorkasse"' in body and 'value="on_site"' in body
    assert "Vorkasse (Überweisung)" in body


def test_vorkasse_enabled_without_iban_not_offered():
    product = ProductFactory(base_price=Decimal("10.00"))
    tenant = _vorkasse_tenant(bank_iban="")
    body = _cart_page(tenant=tenant, session={"cart": {str(product.pk): 1}})
    assert 'name="payment"' not in body  # guard: без IBAN способа нет → один способ


def test_checkout_vorkasse_sets_method_and_email_has_bank_details():
    """Выбор Vorkasse: без Stripe-redirect; письмо created несёт реквизиты и
    Verwendungszweck = код заказа."""
    from django.db import connection

    from apps.notifications.models import Notification

    product = ProductFactory(base_price=Decimal("10.00"))
    tenant = _vorkasse_tenant(schema_name=connection.schema_name)
    tenant.save()  # notifications._tenant(schema) читает Tenant из БД
    request = _pub_req(
        {"name": "Kunde", "email": "k@test.de", "payment": "vorkasse"},
        tenant=tenant,
        session={"cart": {str(product.pk): 1}},
    )
    resp = public_views.checkout(request)
    order = Order.objects.get()
    assert resp.url.endswith(f"/bestellung/{order.reference_code}/")  # без Stripe
    assert order.payment_method == Order.METHOD_VORKASSE
    n = Notification.objects.get(dedupe_key=f"order:{order.id}:created:customer")
    body = n.payload["body"]
    assert "DE89370400440532013000" in body
    assert f"Verwendungszweck: {order.reference_code}" in body
    assert "Bezahlt wird bei der Abholung" not in body


def test_checkout_invalid_payment_falls_back_to_default():
    product = ProductFactory(base_price=Decimal("10.00"))
    request = _pub_req(
        {"name": "Kunde", "payment": "bitcoin"}, session={"cart": {str(product.pk): 1}}
    )
    public_views.checkout(request)
    assert Order.objects.get().payment_method == Order.METHOD_ON_SITE


def test_checkout_vorkasse_not_available_ignored():
    """POST payment=vorkasse у тенанта БЕЗ vorkasse → дефолт (подделка формы)."""
    product = ProductFactory(base_price=Decimal("10.00"))
    request = _pub_req(
        {"name": "Kunde", "payment": "vorkasse"}, session={"cart": {str(product.pk): 1}}
    )
    public_views.checkout(request)
    assert Order.objects.get().payment_method == Order.METHOD_ON_SITE


def test_confirmation_page_shows_bank_details_for_vorkasse():
    from apps.orders import services

    tenant = _vorkasse_tenant()
    order = services.create_order(
        items=[(ProductFactory(base_price=Decimal("12.00")), 1)],
        name="Kunde",
        payment_method=Order.METHOD_VORKASSE,
    )
    request = RequestFactory().get(f"/bestellung/{order.reference_code}/")
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = tenant
    body = public_views.order_confirmation(request, code=order.reference_code).content.decode()
    assert "DE89370400440532013000" in body
    assert order.reference_code in body
    assert "Verwendungszweck" in body


def test_vorkasse_settings_save_and_normalize():
    tenant = TenantFactory()
    request = _cab_req(
        {
            "form": "vorkasse",
            "vorkasse_enabled": "on",
            "bank_holder": "  Bäckerei Sonne GmbH ",
            "bank_iban": "de89 3704 0044 0532 0130 00",
            "bank_bic": "cobadeffxxx",
        }
    )
    request.tenant = tenant
    from apps.core.models import Membership

    Membership.objects.create(user=request.user, role=Membership.ROLE_OWNER)  # KA-H2
    # W7a: легаси-ветка vorkasse в order_settings удалена — семантику сохранения
    # держит helper (его зовёт единый экран «Zahlung & Versand»).
    views.save_vorkasse(tenant, request)
    tenant.refresh_from_db()
    assert tenant.vorkasse_enabled is True
    assert tenant.bank_holder == "Bäckerei Sonne GmbH"
    assert tenant.bank_iban == "DE89370400440532013000"  # без пробелов, верхний регистр
    assert tenant.bank_bic == "COBADEFFXXX"


def test_vorkasse_settings_do_not_clobber_prepay():
    tenant = TenantFactory(orders_prepay=True)
    request = _cab_req({"form": "vorkasse", "vorkasse_enabled": "on", "bank_iban": "DE1"})
    request.tenant = tenant
    views.save_vorkasse(tenant, request)  # W7a: см. комментарий выше
    tenant.refresh_from_db()
    assert tenant.orders_prepay is True  # соседняя форма не сброшена
    assert tenant.vorkasse_enabled is True


def test_online_payment_error_keeps_what_the_guest_typed(settings):
    """FB-33 M2i (ревью): ошибка «невалидный e-mail» (M2i-7) не стирает имя, телефон и заметку."""
    _configure(settings)
    product = ProductFactory(base_price=Decimal("10.00"))
    data = {"name": "Kunde Kim", "email": "kim@", "phone": "0171 2", "note": "Ohne Nüsse"}
    request = _pub_req(data, tenant=_prepay_tenant(), session={"cart": {str(product.pk): 1}})
    public_views.checkout(request)
    assert not Order.objects.exists()
    kept = request.session[public_views.CHECKOUT_INPUT_KEY]
    assert kept == {**data, "_err": ["email"]}  # 28e: поле с ошибкой
    cart = RequestFactory().get("/warenkorb/")
    cart.session = request.session
    MessageMiddleware(lambda r: None).process_request(cart)
    cart.tenant = request.tenant
    html = public_views.cart_view(cart).content.decode()
    assert 'value="Kunde Kim"' in html and "Ohne Nüsse</textarea>" in html
    assert public_views.CHECKOUT_INPUT_KEY not in cart.session  # один раз

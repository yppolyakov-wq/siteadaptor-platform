"""FB-34.D3: подарочная упаковка в корзине — цена магазина, текст открытки, сумма и НДС заказа."""

import re
import uuid
from decimal import Decimal

import pytest
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages import get_messages
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory

from apps.catalog.tests.factories import ProductFactory
from apps.orders import gift_wrap, public_views
from apps.orders.models import Order
from apps.tenants.siteconfig import normalize
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _tenant_urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _req(method="post", data=None, session=None, tenant=None):
    request = getattr(RequestFactory(), method)("/warenkorb/", data or {})
    request.META["REMOTE_ADDR"] = f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.5"
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    if session:
        request.session.update(session)
    request.tenant = tenant
    return request


def _shop(cents=490, **cfg):
    config = {**cfg, "gift_wrap": {"price_cents": cents}} if cents is not None else cfg
    return TenantFactory.build(site_config=config)


def _cart(price="20.00", **kw):
    product = ProductFactory(base_price=Decimal(price), name={"de": "Mütze"}, **kw)
    return {"cart": {f"{product.pk}:": 1}}


def _page(tenant, session):
    req = _req("get", session=session, tenant=tenant)
    return public_views.cart_view(req).content.decode(), req


def _buy(tenant, session, **data):
    req = _req(
        data={"name": "Eva", "fulfillment": "pickup", **data}, session=session, tenant=tenant
    )
    return public_views.checkout(req), req


def _errors(req):
    return [str(m) for m in get_messages(req)]


# --- настройка ---


def test_config_is_kept_clamped_and_absent_by_default():
    assert "gift_wrap" not in normalize({})
    assert normalize({"gift_wrap": {"price_cents": 490}})["gift_wrap"] == {"price_cents": 490}
    assert normalize({"gift_wrap": {"price_cents": 0}})["gift_wrap"] == {"price_cents": 0}
    for junk in (
        None,
        [],
        "ja",
        {},
        {"price_cents": -5},
        {"price_cents": "x"},
        {"price_cents": True},
    ):
        assert "gift_wrap" not in normalize({"gift_wrap": junk})


def _save(tenant, **post):
    from apps.orders.views import save_gift_wrap

    return save_gift_wrap(tenant, _req(data=post, tenant=tenant))


def test_owner_switches_it_on_with_a_price_and_off():
    tenant = TenantFactory(site_config={"about_text": "Wir"})
    assert _save(tenant, gift_wrap_on="1", gift_wrap_price="4,90") == []
    tenant.refresh_from_db()
    assert tenant.site_config == {"about_text": "Wir", "gift_wrap": {"price_cents": 490}}
    assert _save(tenant, gift_wrap_on="1", gift_wrap_price="0") == []
    tenant.refresh_from_db()
    assert tenant.site_config["gift_wrap"] == {"price_cents": 0}
    assert _save(tenant, gift_wrap_price="4,90") == []
    tenant.refresh_from_db()
    assert tenant.site_config == {"about_text": "Wir"}


def test_broken_price_is_an_error_and_keeps_the_old_one():
    tenant = TenantFactory(site_config={"gift_wrap": {"price_cents": 490}})
    for raw in ("", "vier", "-1", "4,905", "100000"):
        assert _save(tenant, gift_wrap_on="1", gift_wrap_price=raw)
        tenant.refresh_from_db()
        assert tenant.site_config["gift_wrap"] == {"price_cents": 490}


def test_payment_screen_saves_only_with_its_own_sentinel():
    from apps.core.views import save_payment_settings

    tenant = TenantFactory(site_config={"gift_wrap": {"price_cents": 490}})
    save_payment_settings(_req(data={"tab": "lieferung"}, tenant=tenant))
    tenant.refresh_from_db()
    assert tenant.site_config["gift_wrap"] == {"price_cents": 490}
    save_payment_settings(_req(data={"sec_gift_wrap": "1"}, tenant=tenant))
    tenant.refresh_from_db()
    assert "gift_wrap" not in tenant.site_config


# --- корзина ---


def test_cart_without_the_setting_has_no_trace_of_it():
    body, _ = _page(_shop(None), {**_cart(), gift_wrap.SESSION_KEY: True})
    assert "data-gift-wrap" not in body and "gift_card" not in body
    assert 'data-grand-cents="2000"' in body


def test_offer_names_the_price_and_does_not_charge_yet():
    body, _ = _page(_shop(), _cart())
    assert "data-gift-wrap" in body and "4,90" in body
    assert 'data-grand-cents="2000"' in body
    assert 'name="gift_card"' not in body
    body, _ = _page(_shop(0), _cart())
    assert "kostenlos" in body[body.index("data-gift-wrap data-kt-row") :][:2500]


def test_toggle_adds_the_price_to_the_sum_and_opens_the_card_field():
    tenant, session = _shop(), _cart()
    req = _req(data={"on": "1"}, session=session, tenant=tenant)
    assert public_views.cart_gift_wrap(req).status_code == 302
    session = {**session, gift_wrap.SESSION_KEY: req.session[gift_wrap.SESSION_KEY]}
    body, _ = _page(tenant, session)
    assert 'data-grand-cents="2490"' in body
    assert "data-gift-wrap-line" in body
    field = re.search(r"<textarea[^>]*name=\"gift_card\"[^>]*>", body).group(0)
    assert 'form="checkout-form"' in field and 'maxlength="300"' in field
    assert re.search(r'name="gift_wrap_seen" value="490"', body)
    req = _req(data={"on": "0"}, session=session, tenant=tenant)
    public_views.cart_gift_wrap(req)
    assert gift_wrap.SESSION_KEY not in req.session


def test_empty_cart_forgets_the_choice():
    _, req = _page(_shop(), {gift_wrap.SESSION_KEY: True})
    assert gift_wrap.SESSION_KEY not in req.session


def test_request_cart_and_table_order_offer_no_wrapping():
    body, _ = _page(_shop(quote_cart=True), {**_cart(), gift_wrap.SESSION_KEY: True})
    assert "data-gift-wrap" not in body
    body, _ = _page(_shop(), {**_cart(), gift_wrap.SESSION_KEY: True, "table": "4"})
    assert "data-gift-wrap" not in body and 'data-grand-cents="2000"' in body


# --- заказ ---


def _wrapped(**kw):
    return {**_cart(**kw), gift_wrap.SESSION_KEY: True}


def test_order_has_a_line_and_the_card_text():
    resp, req = _buy(
        _shop(),
        _wrapped(vat_rate=Decimal("7")),
        gift_wrap_seen="490",
        gift_card=" Alles Liebe!\r\nEva ",
    )
    order = Order.objects.get()
    assert resp.status_code == 302 and order.total == Decimal("24.90")
    line = order.items.get(product__isnull=True)
    assert (line.title_snapshot, line.qty, line.unit_price) == (gift_wrap.TITLE, 1, Decimal("4.90"))
    assert line.vat_rate == Decimal("7")
    from apps.core import form_answers

    assert form_answers.rows(order.custom_answers) == [(gift_wrap.CARD_LABEL, "Alles Liebe!\nEva")]
    assert gift_wrap.SESSION_KEY not in req.session


def test_mixed_rates_take_the_highest_like_shipping():
    seven, nineteen = (
        ProductFactory(base_price=Decimal("10.00"), vat_rate=Decimal(r)) for r in ("7", "19")
    )
    session = {"cart": {f"{p.pk}:": 1 for p in (seven, nineteen)}, gift_wrap.SESSION_KEY: True}
    _buy(_shop(), session, gift_wrap_seen="490")
    assert Order.objects.get().items.get(product__isnull=True).vat_rate == Decimal("19")


def test_free_wrapping_is_still_a_line_the_shop_sees():
    _buy(_shop(0), _wrapped(), gift_wrap_seen="0")
    order = Order.objects.get()
    assert order.total == Decimal("20.00")
    assert order.items.filter(title_snapshot=gift_wrap.TITLE, unit_price=0).count() == 1
    assert order.custom_answers == {}


def test_card_text_without_wrapping_is_dropped_and_long_text_is_cut():
    _buy(_shop(), _cart(), gift_card="Hallo")
    order = Order.objects.get()
    assert order.custom_answers == {} and order.items.count() == 1
    _buy(_shop(), _wrapped(), gift_wrap_seen="490", gift_card="x" * 900)
    other = Order.objects.exclude(pk=order.pk).get()
    assert len(other.custom_answers[gift_wrap.CARD_ID]["value"]) == gift_wrap.CARD_MAX


@pytest.mark.parametrize(
    "cents,on,seen",
    [
        (690, True, "490"),  # цена выросла
        (490, True, "0"),
        (None, True, "490"),  # магазин выключил
        (490, False, "490"),  # снял в другой вкладке
        (490, True, ""),  # включил в другой вкладке: доплаты на экране не было
    ],
)
def test_changed_offer_never_charges_silently(cents, on, seen):
    session = _wrapped() if on else _cart()
    resp, req = _buy(
        _shop(cents), session, gift_wrap_seen=seen, gift_card="Für Oma", email="a@b.de"
    )
    assert not Order.objects.exists()
    assert resp.url == "/warenkorb/" and _errors(req)
    kept = req.session[public_views.CHECKOUT_INPUT_KEY]
    assert kept["gift_card"] == "Für Oma" and kept["email"] == "a@b.de"


def test_kept_card_text_comes_back_into_the_field():
    session = {**_wrapped(), public_views.CHECKOUT_INPUT_KEY: {"gift_card": "Für <Oma>"}}
    body, _ = _page(_shop(), session)
    assert "Für &lt;Oma&gt;</textarea>" in body


def test_no_goods_no_order_of_wrapping_alone():
    _, req = _buy(_shop(), {gift_wrap.SESSION_KEY: True}, gift_wrap_seen="490")
    assert not Order.objects.exists() and _errors(req)


def test_voucher_counts_the_same_in_cart_and_order():
    from apps.loyalty.models import Voucher

    fields = {f.name for f in Voucher._meta.get_fields()}
    assert "discount_percent" in fields
    voucher = Voucher.objects.create(code="ZEHN", discount_percent=10)
    session = {**_wrapped(), public_views.PROMO_SESSION_KEY: voucher.code}
    body, _ = _page(_shop(), session)
    shown = int(re.search(r'data-grand-cents="(\d+)"', body).group(1))
    seen = re.search(r'name="price_seen" value="([^"]+)"', body).group(1)
    _buy(_shop(), session, gift_wrap_seen="490", price_seen=seen)
    assert Order.objects.get().total * 100 == shown == 2241


def test_focus_returns_unless_the_order_form_itself_asks_for_it():
    """Стенд: `autofocus` окна поиска выключал возврат фокуса после «+», «−» и упаковки."""
    script = open("templates/storefront/katalog/_cart_script.html", encoding="utf8").read()
    assert '"#checkout-form [autofocus]"' in script and '"[autofocus]"' not in script


# --- находки ревью ---


def test_refused_price_stays_in_the_owners_form():
    """Пустая цена — не подарок, а ошибка; введённое и галочка ждут владельца один раз."""
    from apps.core.views import payment_settings_context, save_payment_settings

    tenant = TenantFactory(site_config={})
    req = _req(
        data={"sec_gift_wrap": "1", "gift_wrap_on": "1", "gift_wrap_price": "vier"}, tenant=tenant
    )
    req.user = AnonymousUser()
    assert save_payment_settings(req)
    req.method = "GET"
    ctx = payment_settings_context(req)
    assert ctx["gift_wrap_input"] == "vier"
    assert payment_settings_context(req)["gift_wrap_input"] is None


@pytest.mark.parametrize("cents,there", [(490, True), (None, False)])
def test_any_design_with_wrapping_gets_the_script_that_keeps_the_form(cents, there):
    body, _ = _page(_shop(cents), _cart())
    assert ("data-kt-cart-live" in body) is there


def test_choosing_what_the_shop_no_longer_offers_is_said():
    req = _req(data={"on": "1"}, session=_cart(), tenant=_shop(None))
    public_views.cart_gift_wrap(req)
    assert _errors(req) and gift_wrap.SESSION_KEY not in req.session


def test_every_refusal_of_the_order_keeps_what_was_typed(monkeypatch):
    """Отказ доставки (адрес не введён): имя и текст открытки ждут в корзине."""
    tenant = _shop()
    tenant.delivery_enabled = True
    _, req = _buy(tenant, _wrapped(), fulfillment="delivery", gift_wrap_seen="490", gift_card="Oma")
    assert not Order.objects.exists() and _errors(req)
    kept = req.session[public_views.CHECKOUT_INPUT_KEY]
    assert kept["gift_card"] == "Oma" and kept["name"] == "Eva"


def test_no_bare_redirect_after_the_form_was_read():
    import inspect

    body = inspect.getsource(public_views.checkout)
    body = body[body.index("items = _cart_items(request)") : body.index("create_order(")]
    assert 'redirect("storefront-cart")' not in body
    for at in re.finditer(r'redirect\("storefront-combo"', body):
        assert "_keep_checkout_input(" in body[at.start() - 160 : at.start()]


def test_card_text_waits_while_the_field_is_not_on_the_page():
    kept = {public_views.CHECKOUT_INPUT_KEY: {"name": "Eva", "gift_card": "Oma"}}
    _, req = _page(_shop(), {**_cart(), **kept})
    draft = {gift_wrap.CARD_SESSION_KEY: "Oma"}
    assert req.session[gift_wrap.CARD_SESSION_KEY] == "Oma"
    body, req = _page(_shop(), {**_wrapped(), **draft})
    assert ">Oma</textarea>" in body and gift_wrap.CARD_SESSION_KEY not in req.session
    _, req = _page(_shop(), draft)  # пустая корзина не хранит
    assert gift_wrap.CARD_SESSION_KEY not in req.session


def test_card_text_has_no_order_changing_marks_or_stretching_gaps():
    raw = "A\u202eB\u2066C\u0085D\ud800E\n\n\n\n \n\nF 👩\u200d👧"
    assert gift_wrap.card_text(raw) == "A B C D E\n\nF 👩\u200d👧"


def test_no_hidden_field_right_after_a_card_legend():
    """`fieldset.ui-card > legend + *` снимает обтекание: скрытое поле первым — и подпись галочки
    уезжала вправо за край карточки."""
    html = open("templates/tenant/_payment_fields.html", encoding="utf8").read()
    assert not re.search(r'</legend>\s*<input type="hidden"', html)

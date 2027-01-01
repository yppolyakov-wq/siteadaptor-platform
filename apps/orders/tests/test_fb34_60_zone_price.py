"""FB-34.60.6: курьер с зонами — корзина и заказ называют одну цену.

Раньше корзина показывала общую цену способа, а заказ брал цену зоны: гость видел 23,90, платил
29,90. Теперь до индекса — «ab», таблица зон рядом (работает и без JS), после индекса — цена зоны;
если показанный сбор успел измениться, заказ не создаётся."""

import html as htmllib
import json
import re
import uuid
from decimal import Decimal

import pytest
from django.contrib.messages import get_messages
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.utils import translation

from apps.catalog.tests.factories import ProductFactory
from apps.orders import delivery_choice, public_views, shipping
from apps.orders.models import Order, ShippingMethod
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

ZONES = [
    {"plz": "42651, 42653", "fee_cents": 990, "free_cents": 5000, "min_cents": 1500},
    {"plz": "426", "fee_cents": 490},
    {"plz": "4265", "fee_cents": 0},
    "junk",
]


@pytest.fixture(autouse=True)
def _setup(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    with translation.override("de"):
        yield


def _courier(**kw):
    kw = {"fee_cents": 390, "min_order_cents": 1000, "zones": ZONES, **kw}
    return ShippingMethod.objects.create(kind="courier", **kw)


def _req(method, path, data, cart):
    request = getattr(RequestFactory(), method)(path, data)
    request.META["REMOTE_ADDR"] = f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.8"
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.session["cart"] = cart
    request.tenant = TenantFactory.build()
    return request


def _cart(price="20.00"):
    return {str(ProductFactory(base_price=Decimal(price)).pk): 1}


def _shown(prices, plz, subtotal):
    """То же правило, что у скрипта страницы: самый длинный префикс, иначе «остальные»."""
    best, size = prices["rest"], 0
    for row in prices["zones"]:
        for prefix in row["p"]:
            if plz.startswith(prefix) and len(prefix) > size:
                best, size = row, len(prefix)
    if best is None:
        return None
    return 0 if best["free"] and subtotal >= best["free"] else best["fee"]


@pytest.mark.parametrize("restrict", [False, True])
@pytest.mark.parametrize("plz", ["42651", "42653", "42655", "42699", "50667"])
@pytest.mark.parametrize("subtotal", [1200, 2000, 6000])
def test_page_prices_equal_the_order_price(restrict, plz, subtotal):
    method = _courier(restrict_to_zones=restrict)
    quote = shipping.quote(method, subtotal, plz)
    shown = _shown(shipping.zone_prices(method), plz, subtotal)
    assert shown == (quote["fee_cents"] if quote["deliverable"] else None)


def test_method_without_zones_has_no_zone_prices():
    assert shipping.zone_prices(_courier(zones=[])) is None
    assert shipping.zone_prices(_courier(zones=["junk", {"plz": ""}])) is None


def test_cart_says_from_and_lists_the_zones():
    _courier()
    page = public_views.cart_view(_req("get", "/warenkorb/", {}, _cart())).content.decode()
    box = page[page.index("data-ship-zones=") :]
    prices = json.loads(htmllib.unescape(re.search(r'data-zones="([^"]*)"', box)[1]))
    assert prices["rest"] == {"fee": 390, "free": 0, "min": 1000}
    assert prices["zones"][0]["p"] == ["42651", "42653"]
    table = box[box.index("<details") : box.index("</details>")]
    assert "42651, 42653" in table and "9,90" in table and "15,00" in table and "50,00" in table
    assert "ab 0,00 €" in page  # самая низкая цена, а не общая 3,90 без «ab»


def test_method_without_zones_keeps_its_plain_price():
    _courier(zones=[])
    page = public_views.cart_view(_req("get", "/warenkorb/", {}, _cart())).content.decode()
    assert "data-ship-zones=" not in page and "3,90 €" in page


def _order(seen=None, **zone):
    method = _courier()
    data = {
        "name": "K",
        "fulfillment": str(method.pk),
        "street": "Weg 1",
        "plz": "42651",
        "city": "Solingen",
    }
    if seen is not None:
        data["zone_fee_seen"] = seen
    request = _req("post", "/warenkorb/bestellen/", data, _cart())
    public_views.checkout(request)
    return Order.objects.first(), " ".join(str(m) for m in get_messages(request))


def test_order_takes_the_shown_zone_price():
    order, _said = _order("990")
    assert order.shipping_cents == 990 and order.total == Decimal("29.90")


@pytest.mark.parametrize("seen", ["", "abc", None, "²"])
def test_page_without_script_still_orders(seen):
    order, _said = _order(seen)
    assert order.shipping_cents == 990


@pytest.mark.parametrize("seen", ["390", "0"])
def test_higher_price_is_told_instead_of_charged(seen):
    """«0» — страница писала «kostenlos», а порог с тех пор подняли или товар убрали."""
    order, said = _order(seen)
    assert order is None
    assert "9,90" in said and "42651" in said


def test_lower_price_is_simply_taken():
    order, _said = _order("1200")
    assert order.shipping_cents == 990


def test_page_that_still_says_from_does_not_sell():
    order, said = _order("open")
    assert order is None and "vollständige Postleitzahl" in said


def test_courier_that_cannot_carry_the_goods_is_not_offered():
    ShippingMethod.objects.create(kind="pickup")
    _courier(max_weight_g=1000)
    tenant = TenantFactory.build()

    def kinds(grams):
        parcel = shipping.Parcel(known_g=grams)
        return [
            o["kind"] for o in delivery_choice.context(tenant, 0, parcel=parcel)["shipping_options"]
        ]

    assert kinds(500) == ["pickup", "courier"]
    assert kinds(5000) == ["pickup"]


def test_refusal_keeps_the_name_but_not_the_address():
    """Имя и контакты ждут в корзине; адрес и индекс в сессию не попадают."""
    method = _courier(restrict_to_zones=True)
    data = {"name": "Karla", "phone": "0170 1", "fulfillment": str(method.pk)}
    data |= {"street": "Weg 17", "plz": "10115", "city": "Berlin"}
    request = _req("post", "/warenkorb/bestellen/", data, _cart())
    public_views.checkout(request)
    kept = json.dumps(dict(request.session.items()), default=str)
    assert "Karla" in kept
    assert "10115" not in kept and "Weg 17" not in kept


def test_free_threshold_counts_the_goods_before_the_code(monkeypatch):
    """Порог «kostenlos ab» заказ сравнивает с суммой до кода — корзина обязана так же."""
    _courier(zones=[], free_from_cents=3000)
    monkeypatch.setattr(
        public_views,
        "cart_sum",
        lambda request, _real=public_views.cart_sum: {**_real(request), "discount": Decimal("5")},
    )
    page = public_views.cart_view(_req("get", "/warenkorb/", {}, _cart("32.00"))).content.decode()
    assert 'data-grand-cents="2700"' in page
    assert "var goods = 3200" in page
    assert 'id="free-shipping-hint"' not in page


def test_two_methods_note_names_the_zone_rule():
    ShippingMethod.objects.create(kind="pickup")
    _courier()
    ctx = delivery_choice.context(TenantFactory.build(), 2000)
    page = render_to_string("storefront/_fulfillment_choice.html", ctx)
    note = page[page.index('id="ship-fee-note"') :].split("</p>")[0]
    assert "ab 0,00 €" in note and "Preis je nach Postleitzahl" in note


def test_shipping_page_names_minimum_and_threshold_of_a_zone():
    _courier()
    page = public_views.shipping_info(_req("get", "/versand/", {}, {})).content.decode()
    row = page[page.index("42651, 42653") :].split("</span>")[0]
    assert "9,90 €" in row and "15,00" in row and "50,00" in row


def test_shipping_page_does_not_promise_a_threshold_that_no_zone_has():
    _courier(restrict_to_zones=True, free_from_cents=3000, zones=[ZONES[0]])
    page = public_views.shipping_info(_req("get", "/versand/", {}, {})).content.decode()
    card = page[page.index('data-shipping-row="courier"') :].split("</li>")[0]
    assert "9,90 €" in card
    assert "30,00" not in card and "10,00" not in card


@pytest.mark.parametrize(
    ("cents", "line"), [(990, "Lieferung: 9,90 EUR\n"), (0, "Lieferung: kostenlos\n")]
)
def test_mail_names_the_delivery_price_and_where_to_pay(cents, line):
    order = Order(
        fulfillment=Order.FULFILLMENT_DELIVERY,
        shipping_cents=cents,
        total=Decimal("29.90"),
        payment_method=Order.METHOD_ON_SITE,
    )
    mail = render_to_string("emails/order_created.txt", {"order": order, "items": []})
    assert line + "Gesamt: 29,90 EUR\n" in mail
    assert "Bezahlt wird bei der Lieferung." in mail and "Abholung im Laden" not in mail
    ready = render_to_string("emails/order_ready.txt", {"order": order, "items": []})
    assert "Bezahlt wird bei der Lieferung." in ready


def test_mail_of_a_pickup_order_stays_as_it_was():
    order = Order(total=Decimal("20.00"), payment_method=Order.METHOD_ON_SITE)
    mail = render_to_string("emails/order_created.txt", {"order": order, "items": []})
    assert "Lieferung" not in mail and "Bezahlt wird bei der Abholung im Laden." in mail


def test_new_delivery_price_drops_the_cached_pages(monkeypatch, django_capture_on_commit_callbacks):
    """Раньше сбрасывался ключ «Имя (схема)»: сайт показывал старую цену до конца срока кэша."""
    from apps.core import pagecache
    from apps.orders import shipping_admin

    bumped = []
    monkeypatch.setattr(pagecache, "bump_storefront_cache", bumped.append)
    tenant = TenantFactory()
    ShippingMethod.objects.create(kind="pickup")
    method = _courier()
    with django_capture_on_commit_callbacks(execute=True):
        shipping_admin.set_active(tenant, method, False)
    assert tenant.schema_name in bumped
    assert all(isinstance(schema, str) for schema in bumped)

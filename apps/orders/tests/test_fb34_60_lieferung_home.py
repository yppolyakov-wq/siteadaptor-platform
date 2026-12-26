"""FB-34.60.6b: первый экран «Lieferung» — цены до корзины те же, что в корзине; индекс не уходит на сервер."""

import html as htmllib
import json
import re
from decimal import Decimal

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache import cache
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import translation

from apps.catalog import menu_card
from apps.catalog.tests.factories import ProductFactory
from apps.orders import delivery_start, shipping
from apps.orders.models import ShippingMethod
from apps.promotions import public_views
from apps.tenants import sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db
ZONES = [{"plz": "42651", "fee_cents": 990, "min_cents": 1500}, {"plz": "426", "fee_cents": 490}]


@pytest.fixture(autouse=True)
def _setup(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    with translation.override("de"):
        yield


def _tenant(layout=True, **kw):
    tenant = TenantFactory(business_type="restaurant", **kw)
    if layout:
        sitetemplates.apply_bundle(tenant, "lieferung")
        tenant.refresh_from_db()
    shipping.forget(tenant)
    return tenant


def _home(tenant):
    request = RequestFactory().get("/")
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = tenant
    return public_views.storefront_home(request).content.decode()


def _courier(**kw):
    return ShippingMethod.objects.create(
        kind="courier", **{"fee_cents": 390, "min_order_cents": 1000, "zones": ZONES, **kw}
    )


def _card(page):
    return page[page.index("data-lf-card") :].split("</form>")[0]


def test_card_carries_the_prices_of_the_cart_and_never_the_postcode():
    ShippingMethod.objects.create(kind="pickup")
    method = _courier()
    card = _card(_home(_tenant()))
    couriers = json.loads(htmllib.unescape(re.search(r'data-couriers="([^"]*)"', card)[1]))
    assert [c["key"] for c in couriers] == [str(method.pk)]
    assert couriers[0]["prices"] == shipping.zone_prices(method)
    assert "ab 3,90\xa0€" in card and "ab 10,00\xa0€" in card
    field = re.search(r'<input id="lf-plz"[^>]*>', card)[0]
    assert "name=" not in field  # индекс не попадает ни в адрес страницы, ни в журнал сервера
    assert "zone_fee_seen" not in card


def test_flat_courier_has_one_price_without_from():
    _courier(zones=[])
    page = _home(_tenant())
    card = _card(page)
    assert "3,90\xa0€" in card and "ab 3,90" not in card
    assert 'name="weg"' not in card  # выбирать не из чего
    assert "Hierhin liefern wir" in page and "Selbst abholen" not in page


def test_only_pickup_and_paketdienst_have_no_postcode():
    ShippingMethod.objects.create(kind="pickup")
    ShippingMethod.objects.create(kind="carrier", carrier="dhl", fee_cents=499)
    page = _home(_tenant())
    assert 'id="lf-plz"' not in _card(page) and "Selbst abholen" in _card(page)
    assert "Hierhin liefern wir" not in page


def test_courier_that_goes_nowhere_is_not_promised():
    _courier(zones=[{"plz": ""}], restrict_to_zones=True)
    assert delivery_start.for_home(_tenant(layout=False)) is None


def test_without_orders_the_ordinary_banner_and_contacts_stay(monkeypatch):
    from apps.core import modules

    _courier()
    active = modules.is_module_active
    monkeypatch.setattr(
        modules, "is_module_active", lambda t, k, **kw: k != "orders" and active(t, k, **kw)
    )
    page = _home(_tenant(address="Markt 1"))
    assert "data-lf-start" in page and "data-lf-card" not in page
    assert "So finden Sie uns" in page and "Markt 1" in page


def test_other_designs_do_not_change():
    _courier()
    for bundle in ("", "speisekarte"):
        tenant = _tenant(layout=False)
        if bundle:
            sitetemplates.apply_bundle(tenant, bundle)
            tenant.refresh_from_db()
        page = _home(tenant)
        assert "lf-" not in page and "sf-lieferung" not in page


def test_dish_beside_the_photo_is_the_one_on_the_photo():
    plain = ProductFactory(base_price=Decimal("8.50"))
    shown = ProductFactory(base_price=Decimal("9.50"), images=[{"url": "/m/pizza.webp"}])
    assert menu_card.lead_dish({"image": ""}, [plain, shown])["product"] == shown
    own = {"image": "/m/raum.webp", "href": ""}
    assert menu_card.lead_dish(own, [shown]) is None  # фото владельца без ссылки — подписи нет
    linked = {**own, "href": plain.get_absolute_url() + "?x=1"}
    assert menu_card.lead_dish(linked, [shown])["product"] == plain
    for href in ("https://x.de/sortiment/", "//x.de/", "/sortiment/", "/gibt-es-nicht/", "junk"):
        assert menu_card.lead_dish({**own, "href": href}, [shown]) is None


def test_dish_that_is_not_there_today_is_not_named():
    gone = ProductFactory(images=[{"url": "/m/a.webp"}], stock_quantity=0)
    there = ProductFactory(images=[{"url": "/m/b.webp"}])
    assert menu_card.lead_dish({"image": ""}, [gone, there])["product"] == there
    own = {"image": "/m/raum.webp", "href": gone.get_absolute_url()}
    assert menu_card.lead_dish(own, []) is None


def test_free_text_of_the_hours_stays_beside_the_week():
    page = _home(
        _tenant(
            opening_hours="Feiertage geschlossen",
            opening_hours_structured={str(d): ["09:00", "18:00"] for d in range(7)},
        )
    )
    assert "Feiertage geschlossen" in page and "09:00" in page


def test_second_visitor_gets_the_home_page_from_the_cache(settings):
    settings.PUBLIC_PAGE_CACHE_TTL = 60
    cache.clear()
    _courier()
    tenant = _tenant()
    first = _home(tenant)
    with CaptureQueriesContext(connection) as queries:
        assert "data-lf-card" in _home(tenant)
    assert "data-lf-card" in first and not queries.captured_queries
    cache.clear()

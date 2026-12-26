"""FB-34.20–34.27: замки третьего ревью «Theke» — товар всегда можно купить, время честное,
пакет показывает всё, что продают, «ausverkauft» закрывает только сегодня."""

import json
import re
from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.catalog.models import Combo, ComboGroup, ComboOption
from apps.catalog.tests.factories import ProductFactory
from apps.orders import pickup_choice, pickup_slots, preorder, public_views
from apps.orders.refusal import text as refusal_text
from apps.orders.services import OutOfStock, TooEarly, create_order
from apps.promotions import public_views as shop
from apps.tenants.tests.test_fb34_theke_pages import HOURS, _bread, _choice, _get, _tenant

from .test_fb34_theke_checkout import _call, _cart, _done, _order

pytestmark = pytest.mark.django_db
ADD = 'action="/warenkorb/add/"'


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture
def slots_shop():
    """Магазин с окнами выдачи — и у правил, которые читают бизнес из соединения."""
    tenant = _tenant()
    before, schema = connection.tenant, connection.schema_name
    connection.tenant = tenant
    yield tenant
    connection.tenant, connection.schema_name = before, schema


def _page(tenant, product, session=None):
    return _get(shop.product_detail, tenant, "/x/", session, pk=product.pk)[1]


# --- купить можно всегда, когда это примет сервер --------------------------------------


@pytest.mark.parametrize("days", [3, 10])
def test_cake_with_a_lead_can_be_bought(days):
    """Без окон выдачи и при сроке дальше горизонта день торта выбрать негде — берут сразу."""
    cake = _bread(name={"de": "Torte"}, order_lead_days=days, order_ahead_days=60)
    ready = timezone.localdate() + timedelta(days=days)
    for tenant in (_tenant(slots=None), *([_tenant()] if days == 10 else [])):
        html = _page(tenant, cake)
        assert ADD in html and "wieder am" not in html
        assert "data-preorder-first-day" in html and f"{ready:%d.%m.}" in html
        assert ADD in _get(shop.product_list, tenant, "/sortiment/")[1]


def test_near_cake_still_asks_for_its_day():
    html = _page(_tenant(), _bread(name={"de": "Torte"}, order_lead_days=3))
    assert ADD not in html and "wieder am" in html


def test_closed_day_without_windows_still_sells():
    tenant = _tenant(slots=None)
    today = str(timezone.localdate().weekday())
    tenant.opening_hours_structured = {k: v for k, v in HOURS.items() if k != today}
    _bread()
    assert ADD in _get(shop.product_list, tenant, "/sortiment/")[1]


def test_guest_at_the_table_sees_today():
    tenant = _tenant()
    _slot, session = _choice(tenant)
    soup = _bread(name={"de": "Suppe"}, available_weekdays=[timezone.localdate().weekday()])
    html = _get(shop.product_list, tenant, "/sortiment/", {**session, "table": "7"})[1]
    assert ADD in html and "data-tk-pick" not in html
    assert ADD in _page(tenant, soup, {"table": "7"})


# --- время ------------------------------------------------------------------------------


def test_bag_answer_never_promises_a_lost_hour():
    tenant = _tenant()
    _slot, session = _choice(tenant, 1)
    cake = _bread(name={"de": "Torte"}, order_lead_days=5)
    for product, shown in ((_bread(), True), (cake, False)):
        cart = {**session, "cart": {str(product.pk): 1}}
        data = json.loads(_call(public_views.cart_bag, tenant, cart)[1].content)
        assert (" Uhr</p>" in data["bag"]) is shown


def test_hour_marked_in_the_form_is_remembered_quietly():
    tenant = _tenant()
    slot = pickup_slots.slots_for(tenant)[1][1][2][0].isoformat()
    for raw, done in ((slot, True), ("2001-01-01T08:00:00+00:00", False)):
        req, _r = _call(public_views.pickup_choice_set, tenant, post={"pickup_slot": raw})
        req, resp = _fetch(tenant, raw)
        assert json.loads(resp.content) == {"ok": done}
        assert (req.session.get(pickup_choice.SESSION_KEY) == raw) is done
        assert not list(req._messages)


def _fetch(tenant, raw):
    from django.test import RequestFactory

    seen = {}

    def view(req):
        req.META["HTTP_X_REQUESTED_WITH"] = "fetch"
        seen["req"] = req
        return public_views.pickup_choice_set(req)

    assert RequestFactory
    _req, resp = _call(view, tenant, post={"pickup_slot": raw})
    return seen["req"], resp


def test_past_hour_is_not_awaited():
    html = _done(_order(pickup_slot=timezone.now() - timedelta(hours=3)))
    assert "Bis " not in html.split("<h1", 1)[1].split("</h1>")[0]


# --- пакет и деньги -----------------------------------------------------------------------


def test_bag_and_button_name_sets_and_inscriptions():
    """§ 312j: у кнопки — весь состав, наборы и надпись тоже."""
    combo = Combo.objects.create(name={"de": "Frühstück"}, price=Decimal("9"), is_active=True)
    group = ComboGroup.objects.create(combo=combo, label="Brot")
    option = ComboOption.objects.create(group=group, product=_bread())
    session = {"combo_cart": {f"{combo.pk}|{option.pk}": 2}}
    tenant = _tenant()
    data = json.loads(_call(public_views.cart_bag, tenant, session)[1].content)
    assert "Frühstück" in data["bag"] and data["total"].startswith("18,00")
    html = _cart(tenant, session, product=ProductFactory(base_price="1.00"))
    before = html.split("<aside", 1)[1].split("Zahlungspflichtig bestellen")[0]
    assert "Frühstück" in before and "20,00" in before


def test_promo_price_and_lowest_price_reach_the_rows():
    from apps.promotions.tests.test_price_layer import _promo

    bread = _bread(base_price=Decimal("5.40"))
    _promo(product=bread, price="4.00")
    html = _get(shop.product_list, _tenant(), "/sortiment/")[1]
    row = html.split("data-tk-row>", 1)[1].split("</article>")[0]
    assert "4,00" in row and "5,40" in row and "Lowest price" not in row
    assert "30 Tage" in row or "30 days" in row


def test_promo_price_of_a_sized_bread_reaches_row_and_tile():
    """Размеры без своей цены: корзина возьмёт цену акции — её и показываем, не «ab» обычной."""
    from apps.catalog.models import ProductVariant
    from apps.promotions.tests.test_price_layer import _promo

    bread = _bread(base_price=Decimal("5.40"))
    ProductVariant.objects.create(product=bread, size="500 g", price=None)
    _promo(product=bread, price="4.00")
    row = _get(shop.product_list, _tenant(), "/sortiment/")[1].split("data-tk-row>", 1)[1]
    row = row.split("</article>")[0]
    assert "4,00" in row and re.search(r"<s [^>]*>5,40", row)
    other = _bread(name={"de": "Semmel"})
    type(other).objects.filter(pk=other.pk).update(category=bread.category)
    other.refresh_from_db()
    tile = _page(_tenant(), other).split('data-sf-section="product_related"', 1)[1]
    assert "4,00" in tile and re.search(r"<s [^>]*>5,40", tile)


def test_promos_add_no_query_per_row():
    from apps.promotions.tests.test_price_layer import _promo

    tenant = _tenant()

    def count():
        with CaptureQueriesContext(connection) as seen:
            _get(shop.product_list, tenant, "/sortiment/")
        return len(seen)

    for _i in range(2):
        _promo(product=_bread())
    count()
    few = count()
    for _i in range(5):
        _promo(product=_bread())
    assert count() <= few


def test_on_request_bread_has_no_plus():
    _bread(primary_action="request")
    assert ADD not in _get(shop.product_list, _tenant(), "/sortiment/")[1]


def test_paid_and_collected_order_shows_its_payment():
    paid = _done(_order(status="picked_up", payment_state="paid", reference_code="O-PAID"))
    owed = _done(_order(status="picked_up", payment_method="vorkasse", reference_code="O-OWED"))
    assert "<h2>Bezahlen</h2>" in paid and "<h2>Bezahlen</h2>" in owed


def test_own_cancel_status_is_named_in_words():
    order = _order(status="c_weg")
    tenant = _tenant(
        status_defs={"order": [{"code": "c_weg", "label": "Weggeworfen", "role": "cancelled"}]}
    )
    head = _call(public_views.order_confirmation, tenant, code=order.reference_code)[1]
    title = head.content.decode().split("<h1", 1)[1].split("</h1>")[0]
    assert "Bestellung storniert" in title


def test_look_on_trial_reaches_the_pages():
    """«Vorschau» другого дизайна: страница и шапка — одного дизайна."""
    from apps.catalog import theke_page

    tenant = _tenant(look="")
    seen = {}

    def view(req):
        from django.http import HttpResponse

        req.GET = {"preview": "1", "look": "theke"}
        seen["on"] = theke_page.is_on(tenant.site_config, req)
        req.GET = {"preview": "1", "look": "katalog"}
        seen["other"] = theke_page.is_on({"design": {"look": "theke"}}, req)
        return HttpResponse()

    _call(view, tenant)
    assert seen == {"on": True, "other": False}


# --- FB-34.27: «Heute ausverkauft» ---------------------------------------------------------


def _sold_out(**kw):
    return _bread(sold_out_until=timezone.localdate(), stock_quantity=None, **kw)


def test_sold_out_today_leaves_tomorrow_open(slots_shop):
    bread = _sold_out()
    assert bread.is_sold_out_today and bread.in_stock
    slots = pickup_slots.slots_for(slots_shop)
    today = [at for day, row in slots for at, _l in row if day == timezone.localdate()]
    later = slots[-1][1][0][0]
    for slot in [None, *today[:1]]:
        with pytest.raises((TooEarly, OutOfStock)) as caught:
            create_order(items=[(bread, 1)], name="K", pickup_slot=slot)
        assert refusal_text(caught.value)
    order = create_order(items=[(bread, 1)], name="K", pickup_slot=later)
    assert order.pickup_slot == later


def test_grid_starts_after_the_sold_out_day(slots_shop):
    wanted = preorder.need([_sold_out()])
    cfg = preorder.slot_config(pickup_slots.config(slots_shop), wanted)
    assert pickup_slots.slots_for(slots_shop, cfg=cfg)[0][0] > timezone.localdate()


def test_sold_out_does_not_mean_order_the_day_before(slots_shop):
    """«Bestellen bis» — срок товара, а не отметка: на субботу заказывают и в субботу утром."""
    slot = timezone.localtime(pickup_slots.slots_for(slots_shop)[-1][1][-1][0])
    cfg = pickup_slots.config(slots_shop)
    assert preorder.order_until(slot, [_sold_out()], cfg) == preorder.order_until(
        slot, [_bread()], cfg
    )


def test_delivery_does_not_move_dinner_to_tomorrow(slots_shop):
    """Доставка дня не выбирает: распродано — значит сегодня не привезут, и это сказано сразу."""
    with pytest.raises(OutOfStock) as caught:
        create_order(items=[(_sold_out(), 1)], name="K", fulfillment="delivery")
    assert "ausverkauft" in refusal_text(caught.value)
    assert preorder.ready_day([_sold_out()]) is None


def test_cake_with_a_lead_is_delivered_though_sold_out_today(slots_shop):
    cake = _sold_out(order_lead_days=2)
    order = create_order(items=[(cake, 1)], name="K", fulfillment="delivery")
    assert order.ready_from == timezone.localdate() + timedelta(days=2)


def _set(*dishes, included=True):
    combo = Combo.objects.create(name={"de": "Set"}, price=Decimal("9"), is_active=True)
    group = ComboGroup.objects.create(
        combo=combo, label="G", included=included, min_select=0 if included else 1
    )
    return combo, [ComboOption.objects.create(group=group, product=d) for d in dishes]


@pytest.mark.parametrize("windows", [False, True])
def test_set_with_a_sold_out_dish_is_not_sold_for_today(request, windows):
    shop_now = request.getfixturevalue("slots_shop") if windows else None
    combo, options = _set(_sold_out())
    with pytest.raises(OutOfStock):
        create_order(items=[], combos=[(combo, options, 1)], name="K")
    if windows:
        later = pickup_slots.slots_for(shop_now)[-1][1][0][0]
        assert create_order(
            items=[], combos=[(combo, options, 1)], name="K", pickup_slot=later
        ).pickup_slot


def test_promo_set_takes_the_dish_that_is_there(slots_shop):
    there = _bread(name={"de": "Zopf"})
    combo, _options = _set(_sold_out(), there, included=False)
    assert preorder.combo_products(combo) == [there]


def test_request_without_a_day_is_accepted(slots_shop):
    assert create_order(items=[(_sold_out(), 1)], name="K", source_channel="quote").pk


def test_schema_context_reads_the_real_shop(monkeypatch):
    """Портал читает товар под `schema_context`: там у соединения нет настроек магазина."""
    from django_tenants.utils import schema_context

    from apps.tenants.models import Tenant

    tenant = _tenant()
    asked = []

    class Found:
        def first(self):
            return tenant

    monkeypatch.setattr(
        Tenant.objects, "filter", lambda **kw: asked.append(kw["schema_name"]) or Found()
    )
    bread = _sold_out()
    with schema_context(connection.schema_name):
        assert bread.in_stock and bread.in_stock
    assert len(asked) == 1


def test_shop_without_windows_stays_closed_for_the_item():
    bread = _sold_out()
    assert not bread.in_stock and preorder.need([bread]) is None
    with pytest.raises(OutOfStock):
        create_order(items=[(bread, 1)], name="K")


def test_theke_offers_sold_out_bread_for_another_day(slots_shop):
    bread = _sold_out()
    _slot, session = _choice(slots_shop, 2)
    assert ADD in _page(slots_shop, bread, session)
    assert ADD not in _page(slots_shop, bread, {"table": "7"})


@pytest.mark.parametrize("look", ["", "katalog"])
def test_card_says_sold_out_today(slots_shop, look):
    _sold_out()
    slots_shop.site_config.pop("design", None)
    if look:
        slots_shop.site_config["design"] = {"look": look}
    assert "Heute ausverkauft" in _get(shop.product_list, slots_shop, "/sortiment/")[1]


def test_only_available_filter_follows_the_same_rule(slots_shop):
    from apps.catalog.facets import CatalogFacets
    from apps.catalog.models import Product

    bread = _sold_out()
    assert bread in CatalogFacets._only_available(Product.objects.all())


def test_todays_pickup_is_not_called_by_its_weekday():
    now = timezone.localtime()
    soon = min(now + timedelta(hours=1), now.replace(hour=23, minute=59, second=59))
    title = _done(_order(pickup_slot=soon)).split("<h1", 1)[1].split("</h1>")[0]
    assert "Bis später!" in title


@pytest.mark.parametrize("look", ["", "katalog"])
def test_product_page_says_sold_out_today_and_still_sells(slots_shop, look):
    slots_shop.site_config.pop("design", None)
    if look:
        slots_shop.site_config["design"] = {"look": look}
    html = _page(slots_shop, _sold_out())
    assert "data-sold-out-today" in html and ADD in html
    assert "data-sold-out-today" not in _page(slots_shop, _bread(name={"de": "Zopf"}))


def test_bag_and_menu_are_rate_limited(monkeypatch):
    monkeypatch.setattr(public_views.ratelimit, "hit", lambda *a, **kw: True)
    tenant = _tenant()
    assert _call(public_views.cart_bag, tenant)[1].status_code == 429
    assert _call(public_views.cart_menu, tenant, slug="brote")[1].status_code == 429

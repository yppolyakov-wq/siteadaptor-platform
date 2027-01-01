"""FB-34.60.10.5, .6: карта «Abend» — каждое блюдо один раз, цена ячейки — цена корзины."""

from datetime import timedelta

import pytest
from django.db import connection, connections
from django.test.utils import CaptureQueriesContext
from django.utils import timezone, translation

from apps.booking.models import Resource
from apps.catalog import menu_card
from apps.catalog.models import Category, Combo, ComboGroup, ComboOption, Product, ProductVariant
from apps.catalog.prefetch import prefetch_cards
from apps.catalog.tests.factories import ProductFactory
from apps.orders.tests.test_fb34_theke_checkout import _call
from apps.promotions import public_views
from apps.promotions.price_layer import attach_promos
from apps.tenants import sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def house(monkeypatch, settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    tenant = TenantFactory(business_type="restaurant")
    sitetemplates.apply_bundle(tenant, "abend")
    tenant.refresh_from_db()
    monkeypatch.setattr(connections["default"], "tenant", tenant)
    with translation.override("de"):
        yield tenant


def _section(name, order=0):
    return Category.objects.create(name={"de": name}, slug=name.lower(), sort_order=order)


def _steak(category, name, **prices):
    dish = ProductFactory(name={"de": name}, category=category, base_price="0")
    for n, (label, price) in enumerate(prices.items()):
        ProductVariant.objects.create(
            product=dish, label=f"{label[1:]} g", price=price, sort_order=n
        )
    return dish


def _sections():
    groups: dict = {}
    for p in attach_promos(list(prefetch_cards(Product.objects.order_by("created_at")))):
        groups.setdefault(p.category_id, {"name": str(p.category), "items": []})["items"].append(p)
    return menu_card.evening(groups.values())


@pytest.fixture
def card(house):
    grill, last = _section("Rost"), _section("Zum", 1)
    wine = _section("Wein", 2)
    _steak(grill, "Filet", g200="34.50", g300="48.50")
    _steak(grill, "Rumpsteak", g300="33.50", g200="24.50")
    _steak(grill, "Tomahawk", g1200="89.00", g1500="109.00")
    ProductFactory(name={"de": "Lachs"}, category=grill, base_price="25.50")
    ProductFactory(name={"de": "Crumble"}, category=last, base_price="9.50")
    riesling = ProductFactory(name={"de": "Riesling"}, category=wine, base_price="4.90", unit="l")
    for litres, price in (("0.1", "4.90"), ("0.2", "9.20")):
        ProductVariant.objects.create(
            product=riesling, label=f"{litres} l", price=price, content_amount=litres
        )
    return house


def test_every_dish_stands_exactly_once(card):
    grill, last = _sections()
    assert grill["grid"]["columns"] == ["200 g", "300 g"]
    names = [str(r["product"]) for r in grill["grid"]["rows"] + grill["cards"]]
    assert names == ["Filet", "Rumpsteak", "Tomahawk", "Lachs"]
    assert last["beside"]["volumes"] and len(last["beside"]["rows"]) == 1


def test_cells_follow_the_column_not_the_order(card):
    filet, rump = _sections()[0]["grid"]["rows"]
    assert [str(c["price"]) for c in filet["cells"]] == ["34.50", "48.50"]
    assert [str(c["price"]) for c in rump["cells"]] == ["24.50", "33.50"]


def test_one_steak_or_too_many_weights_is_no_table(house):
    grill = _section("Rost")
    _steak(grill, "Filet", g200="1", g300="2")
    assert _sections()[0]["grid"] is None
    wide = {f"g{n}00": str(n) for n in range(1, 6)}
    _steak(grill, "A", **wide), _steak(grill, "B", **wide)
    assert len(_sections()[0]["cards"]) == 3


def test_page_shows_the_table_and_the_drinks(card):
    page = _call(public_views.product_list, card)[1].content.decode()
    main = page.split("<main", 1)[1].split("</main>")[0]
    assert 'class="ab-cuts"' in main and "34,50 €" in main and "sk-drinks" in main
    for name in ("Filet", "Rumpsteak", "Tomahawk", "Lachs", "Crumble", "Riesling"):
        assert main.count(f">{name}</a>") == 1, name
    assert "data-ab-evening" not in main  # столов онлайн нет


def test_table_bar_only_with_online_tables(card):
    Resource.objects.create(name="1", type=Resource.TYPE_TABLE, seats=2)
    page = _call(public_views.product_list, card)[1].content.decode()
    assert "data-ab-evening" in page and 'href="/termin/tisch/"' in page


def test_which_cut_on_the_dish_page(card):
    filet = Product.objects.get(name__de="Filet")
    assert [str(r["product"]) for r in menu_card.siblings(filet)] == ["Filet", "Rumpsteak"]
    assert menu_card.siblings(Product.objects.get(name__de="Lachs")) == []


def test_menu_by_courses(house):
    combo = Combo.objects.create(name="Vier Gänge", price="62", price_per_person=True)
    for n in range(4):
        group = ComboGroup.objects.create(combo=combo, label=f"Gang {n}", sort_order=n)
        ComboOption.objects.create(group=group, product=ProductFactory(name={"de": f"G{n}"}))
    menu = menu_card.courses()
    assert [str(c["dish"]["product"]) for c in menu["courses"]] == ["G0", "G1", "G2", "G3"]
    ComboGroup.objects.filter(label__in=["Gang 1", "Gang 2"]).delete()
    assert menu_card.courses() is None


def test_wide_table_scrolls_instead_of_overlapping(card):
    """Число колонок знает сама таблица: от него — её наименьшая ширина."""
    main = _call(public_views.product_list, card)[1].content.decode()
    assert 'style="--n:2"' in main and '<th scope="row" abbr="Filet">' in main


def test_second_drinks_section_does_not_swallow_the_first(card):
    beer = _section("Bier", 3)
    pils = ProductFactory(name={"de": "Pils"}, category=beer, base_price="3.20", unit="l")
    for litres in ("0.3", "0.5"):
        ProductVariant.objects.create(
            product=pils, label=f"{litres} l", price="3.20", content_amount=litres
        )
    main = _call(public_views.product_list, card)[1].content.decode().split("<main", 1)[1]
    for name in ("Crumble", "Riesling", "Pils"):
        assert main.count(f">{name}</a>") == 1, name


def test_menu_price_is_what_the_order_takes(house):
    """Единственная обязательная опция с доплатой: цена — с ней и без «ab», выбрать не из чего."""
    combo = Combo.objects.create(name="Drei Gänge", price="62", price_per_person=True)
    for n in range(3):
        group = ComboGroup.objects.create(combo=combo, label=f"Gang {n}", sort_order=n)
        ComboOption.objects.create(
            group=group, product=ProductFactory(name={"de": f"G{n}"}), price_delta="5"
        )
    menu = menu_card.courses()
    assert str(menu["price"]) == "77.00" and not menu["varies"]


def test_sold_out_wine_is_marked(card):
    Product.objects.filter(name__de="Riesling").update(
        sold_out_until=timezone.now() + timedelta(days=1)
    )
    cells = _sections()[1]["beside"]["rows"][0]["cells"]
    assert [c["sold_out"] for c in cells] == [True, True]


def test_first_dish_does_not_cancel_the_table(house):
    grill = _section("Rost")
    _steak(grill, "Tomahawk", g1200="99", g1500="120")
    for name in ("Filet", "Rumpsteak", "Entrecôte"):
        _steak(grill, name, g200="20", g300="30")
    section = _sections()[0]
    assert section["grid"]["columns"] == ["200 g", "300 g"] and len(section["cards"]) == 1


def test_home_table_reads_all_dishes_at_once(house):
    from apps.tenants.templatetags.siteui import evening_cuts, price_list_groups

    grill = _section("Rost")

    def count():
        with CaptureQueriesContext(connection) as seen:
            evening_cuts(price_list_groups(40))
        return len(seen)

    _steak(grill, "A", g200="1", g300="2"), _steak(grill, "B", g200="1", g300="2")
    count()
    before = count()
    for n in range(6):
        _steak(grill, f"C{n}", g200="1", g300="2")
    assert count() == before

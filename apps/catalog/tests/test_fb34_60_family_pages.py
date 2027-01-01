"""FB-34.60.11: страницы «Familie» — круг кладёт свою порцию, стол рисует своих гостей."""

import re
from unittest import mock

import pytest
from django.core.cache import cache
from django.db import connection, connections
from django.utils import translation

from apps.booking.tests.test_fb34_60_evening import HOURS, WED, _table, time
from apps.booking.tests.test_fb34_60_evening_pages import _ask
from apps.catalog.models import Category, Combo, ComboGroup, ComboOption, Product, ProductVariant
from apps.catalog.tests.factories import ProductFactory
from apps.orders.tests.test_fb34_theke_checkout import _call
from apps.promotions import public_views as shop
from apps.tenants import sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def house(monkeypatch, settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    cache.clear()
    tenant = TenantFactory(business_type="restaurant", opening_hours_structured=HOURS)
    sitetemplates.apply_bundle(tenant, "familie")
    rule = {"booking": {"tables": {"instant_max": 9, "online_max": 9}}}
    type(tenant).objects.filter(pk=tenant.pk).update(site_config={**tenant.site_config, **rule})
    tenant.refresh_from_db()
    monkeypatch.setattr(connections["default"], "tenant", tenant)
    with mock.patch("django.utils.timezone.now", return_value=WED), translation.override("de"):
        yield tenant
    connection.set_schema_to_public()


@pytest.fixture
def card(house):
    section = Category.objects.create(name={"de": "Grill"}, slug="grill")
    dish = ProductFactory(name={"de": "Huhn"}, category=section, base_price="14.90")
    for n, (label, price) in enumerate((("für 2", "14.90"), ("für 4", "27.90"))):
        ProductVariant.objects.create(product=dish, label=label, price=price, sort_order=n)
    ProductFactory(name={"de": "Eis"}, category=section, base_price="1.80")
    combo = Combo.objects.create(name="Tisch", price="22", price_per_person=True, min_persons=2)
    group = ComboGroup.objects.create(combo=combo, label="Alles", included=True)
    for product in Product.objects.all():
        ComboOption.objects.create(group=group, product=product)
    return house


def _page(tenant, view):
    return _call(view, tenant)[1].content.decode()


def _main(html):
    return html.split("<main", 1)[1].split("</main>")[0]


def test_circle_puts_the_shown_size(card):
    main = _main(_page(card, shop.product_list))
    forms = re.findall(r"<form.*?</form>", main, re.S)
    circles = [f for f in forms if "fa-size" in f]
    assert len(circles) == 2
    for variant in ProductVariant.objects.all():
        form = next(f for f in circles if str(variant.pk) in f)
        assert f"{variant.price}".replace(".", ",") in form
        assert f'aria-hidden="true">{variant.label.split()[1]}</span>' in form


def test_home_asks_for_guests_and_adds_the_table(card):
    _table(4, time(17))
    main = _main(_page(card, shop.storefront_home))
    assert 'name="gaeste" value="2" min="2"' in main and 'data-cents="2200"' in main
    assert 'action="/termin/tisch/"' in main and "Nach Hause" in main
    assert "44,00" in main


def test_home_without_tables_or_orders_promises_neither(card):
    main = _main(_page(card, shop.storefront_home))
    assert "data-fa-table>" not in main and "/termin/tisch/" not in main
    type(card).objects.filter(pk=card.pk).update(disabled_modules=["orders"])
    card.refresh_from_db()
    main = _main(_page(card, shop.storefront_home))
    assert "Nach Hause" not in main


def test_home_without_sets_still_opens(house):
    ProductFactory(name={"de": "Eis"}, base_price="1.80")
    main = _main(_page(house, shop.storefront_home))
    assert "fa-start" in main and "data-fa-box" not in main.split("<script")[0]


@pytest.mark.parametrize("guests", [1, 2, 5, 9])
def test_table_draws_as_many_seats_as_guests(card, guests):
    _table(9, time(17))
    html = _ask(card, {"gaeste": str(guests)}).content.decode()
    seats = re.findall(r'class="fa-seats".*?</div>', html, re.S)
    assert sum(s.count("<i") for s in seats) == guests


def test_party_bigger_than_any_table_gets_a_way_out(card):
    _table(4, time(17))
    html = _ask(card, {"gaeste": "12"}).content.decode()
    assert 'name="slot"' not in html or "Tisch reservieren" not in _main(html)


def test_dish_page_asks_for_how_many(card):
    dish = Product.objects.get(name__de="Huhn")
    html = _call(shop.product_detail, card, pslug=dish.slug, cslug=dish.category.slug)[
        1
    ].content.decode()
    assert "Für wie viele?" in html and "Dazu in die Mitte" in html

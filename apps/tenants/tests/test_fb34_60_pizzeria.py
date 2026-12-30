"""FB-34.60.7c: демо «Nonna Pia» — витрина дизайна «Lieferung» собирается из кита целиком."""

from decimal import Decimal
from pathlib import Path

import pytest
from django.conf import settings
from django.utils import translation

from apps.catalog import menu_card
from apps.tenants import demo_i18n, demo_i18n_measure, demo_kits, sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db
KIT = demo_kits.KITS["pizza_delivery"]
#: Пишутся одинаково и по-немецки, и на этом языке — в словарях таких записей нет (замок словарей).
SAME = {
    "en": {
        *("Pizza", "Pasta", "Lasagne", "Margherita", "Salami"),
        *("Spaghetti Bolognese", "Spaghetti Carbonara", "26 cm", "32 cm", "40 cm"),
    },
    "tr": {"Pizza", "Margherita", "26 cm", "32 cm", "40 cm"},
}


@pytest.fixture
def pia():
    tenant = TenantFactory(schema_name="public", slug="nonna-pia", business_type="restaurant")
    assert demo_kits.apply_kit(tenant, "pizza_delivery") is True
    return tenant


def test_design_and_both_ways(pia):
    from apps.orders.models import ShippingMethod

    assert sitetemplates.layout_of(pia.site_config) == "lieferung"
    rows = {row["key"]: row for row in pia.site_config["sections"]}
    assert rows["products"]["limit"] == 4
    kinds = {m.kind: m for m in ShippingMethod.objects.filter(active=True)}
    assert set(kinds) == {"courier", "pickup"}
    zones = kinds["courier"].zones
    assert [(z["plz"], z["fee_cents"], z["min_cents"]) for z in zones] == [
        ("23552", 150, 1500),
        ("23558", 250, 2000),
        ("23564", 300, 2500),
    ]


def test_every_pizza_has_rings_and_toppings(pia):
    from apps.catalog.models import Product

    pizzas = Product.objects.filter(category__slug="pizza", is_active=True)
    assert pizzas.count() == 4
    for pizza in pizzas:
        assert [r["label"] for r in menu_card.rings(pizza)] == ["26 cm", "32 cm", "40 cm"]
        assert [g.options.count() for g in pizza.modifier_groups_active] == [6, 3]
    with translation.override("ru"):
        assert [r["label"] for r in menu_card.rings(pizzas[0])] == ["26 см", "32 см", "40 см"]
    cola = Product.objects.get(name__de="Cola, 0,33 l")
    assert cola.grundpreis[0] == Decimal("8.48")


def test_photos_are_from_the_library():
    folder = Path(settings.BASE_DIR) / "static/demo/photos"
    for category in KIT.categories:
        for item in category[2]:
            assert (folder / f"{item['img']}.webp").exists(), item["name"]


def test_demo_speaks_every_language():
    _rows, routed, gap, _skip = demo_i18n_measure.measure("pizza_delivery")
    assert not gap
    texts = routed["pizza_delivery"] if "pizza_delivery" in routed else routed
    for locale in ("en", "ru", "uk", "tr"):
        missing = {text for text in texts if not demo_i18n.t(text, locale)}
        assert missing <= SAME.get(locale, set()), (locale, missing)

"""FB-34.60.11.1: накрытый стол «Familie» — показанная цена набора равна цене в корзине."""

from decimal import Decimal

import pytest
from django.utils import translation

from apps.catalog import family_table
from apps.catalog.models import Combo, ComboGroup, ComboOption
from apps.catalog.tests.factories import ProductFactory
from apps.orders import public_views as orders
from apps.orders.tests.test_fb34_theke_checkout import _call
from apps.tenants import sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def house(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    tenant = TenantFactory(business_type="restaurant")
    sitetemplates.apply_bundle(tenant, "lieferung")
    tenant.refresh_from_db()
    with translation.override("de"):
        yield tenant


def _combo(name, price, dishes=3, *, included=True, **extra):
    combo = Combo.objects.create(name=name, price=price, **extra)
    for n in range(dishes):
        group = ComboGroup.objects.create(combo=combo, label=f"S{n}", included=included)
        ComboOption.objects.create(
            group=group, product=ProductFactory(name={"de": f"{name} {n}"}, base_price="5")
        )
    return combo


def test_total_is_what_the_cart_charges(house):
    lead = _combo("Familientisch", "22.00", price_per_person=True, min_persons=2)
    row = family_table.table()["lead"]
    assert (row["price"], row["min"], row["start"]) == (Decimal("22.00"), 2, 2)
    assert row["total"] == Decimal("44.00") and row["cents"] == 2200 and not row["choose"]
    request, answer = _call(orders.combo_add, house, post={"combo": str(lead.pk), "qty": "4"})
    assert answer.status_code == 302
    _combo_row, _options, qty = orders._combo_items(request)[0]
    assert orders.cart_sum(request)["total"] == row["price"] * qty == Decimal("88.00")


def test_sets_lead_and_party_are_told_apart(house):
    _combo("Feier", "24", price_per_person=True, min_persons=10, sort_order=0)
    _combo("Tisch", "22", price_per_person=True, sort_order=1)
    for n, name in enumerate(("Zu zweit", "Zu viert", "Runde", "Vierter")):
        _combo(name, "44", sort_order=2 + n)
    _combo("Baukasten", "0", free_pool=True)
    _combo("Aus", "9", is_active=False)
    found = family_table.table()
    assert found["lead"]["combo"].name == "Tisch" and found["party"]["combo"].name == "Feier"
    assert [s["combo"].name for s in found["sets"]] == ["Zu zweit", "Zu viert", "Runde"]


def test_a_set_with_a_choice_goes_to_its_page(house):
    combo = _combo("Wahl", "30", 1, included=False)
    extra = ComboOption.objects.create(
        group=combo.groups.get(), product=ProductFactory(), price_delta="3"
    )
    row = family_table.table()["sets"][0]
    assert row["choose"] and row["varies"] and row["price"] == Decimal("30")
    assert len(row["dishes"]) == 1  # замена — не ещё одна тарелка
    extra.product.is_active = False
    extra.product.save()
    assert not family_table.table()["sets"][0]["varies"]


def test_a_set_nobody_can_order_is_not_shown(house):
    gone = _combo("Leer", "30", 1, included=False)
    gone.groups.get().options.get().product.__class__.objects.filter(
        pk=gone.groups.get().options.get().product_id
    ).update(is_active=False)
    _combo("Je Kopf", "88", min_persons=4)  # твёрдая цена, а купить можно только четыре набора
    assert family_table.table() is None


def test_price_includes_the_required_choice(house):
    combo = _combo("Platte", "30", 1, included=False)
    option = combo.groups.get().options.get()
    option.price_delta = "4"
    option.save()
    row = family_table.table()["sets"][0]
    data = {"combo": str(combo.pk), "qty": "1", "opt": str(option.pk)}
    request, _answer = _call(orders.combo_add, house, post=data)
    assert orders.cart_sum(request)["total"] == row["price"] == Decimal("34")


def test_nothing_to_show(house):
    assert family_table.table() is None


def test_queries_do_not_grow(house, django_assert_max_num_queries):
    for n in range(6):
        _combo(f"S{n}", "20", 6, price_per_person=n == 0)
    with django_assert_max_num_queries(4):
        family_table.table()

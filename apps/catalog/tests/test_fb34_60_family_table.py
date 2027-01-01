"""FB-34.60.11.1: накрытый стол «Familie» — показанная цена набора равна цене в корзине."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone, translation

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


def test_only_the_obligatory_dishes_are_counted(house):
    """Десерт за доплату в цену не входит — и в «N Gerichte» тоже; «выберите два» — это два блюда."""
    combo = _combo("Tisch", "30", 2)
    sweet = ComboGroup.objects.create(combo=combo, label="Dessert", min_select=0, sort_order=9)
    ComboOption.objects.create(group=sweet, product=ProductFactory(), price_delta="4")
    sides = ComboGroup.objects.create(
        combo=combo, label="Beilagen", min_select=2, max_select=2, sort_order=5
    )
    for _n in range(3):
        ComboOption.objects.create(group=sides, product=ProductFactory())
    row = family_table.table()["sets"][0]
    assert len(row["dishes"]) == 4 and row["price"] == Decimal("30")


def test_name_and_price_alone_are_no_table(house):
    Combo.objects.create(name="Nur Name", price="44")
    assert family_table.table() is None


def test_one_sold_out_choice_does_not_stop_the_order(house):
    combo = _combo("Wahl", "30", 1, included=False)
    group = combo.groups.get()
    first = group.options.get().product
    other = ComboOption.objects.create(group=group, product=ProductFactory()).product
    gone = {"sold_out_until": timezone.now() + timedelta(days=1)}
    type(first).objects.filter(pk=first.pk).update(**gone)
    assert family_table.table()["sets"][0]["ready"]
    type(first).objects.filter(pk=other.pk).update(**gone)
    assert not family_table.table()["sets"][0]["ready"]


def test_hidden_sets_are_told(house):
    for n in range(3):
        _combo(f"S{n}", "44", sort_order=n)
    assert not family_table.table()["more"]
    _combo("Vierter", "44", sort_order=9)
    assert family_table.table()["more"]


def test_from_price_only_when_the_choice_changes_it(house):
    from apps.catalog.combos import price_varies

    combo = _combo("Wahl", "30", 1, included=False)
    only = combo.groups.get()
    only.options.update(price_delta="5")
    assert not price_varies(Combo.objects.get())  # единственная опция: цена одна
    ComboOption.objects.create(group=only, product=ProductFactory(), price_delta="0")
    assert price_varies(Combo.objects.get())

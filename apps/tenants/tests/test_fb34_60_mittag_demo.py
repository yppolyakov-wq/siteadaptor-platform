"""FB-34.60.9.6: демо «Rasoi» — неделя полная, аллергены подноса названы, все языки переведены."""

from pathlib import Path

import pytest
from django.conf import settings

from apps.tenants import demo_i18n, demo_i18n_measure, demo_kits, sitetemplates
from apps.tenants.tests.factories import TenantFactory

KEY = "lunch_kitchen"
VEGAN = "vegan_lunch"
KITS = (KEY, VEGAN)
#: Имена блюд, которые пишутся так же, как по-немецки (в словарях таких записей нет).
NAMES = {"Palak Dal", "Aloo Jeera", "Keema Matar", "Dal Makhani", "Butter Chicken", "Chana Masala"}
SAME = {"en": NAMES | {"Extra Raita"}, "tr": NAMES}


def _dishes(key=KEY):
    return [item for row in demo_kits.KITS[key].categories for item in row[2]]


def test_every_working_day_has_a_dish_with_a_photo_and_a_second_one():
    for day in range(5):
        plan = [d for d in _dishes() if d["weekdays"] == [day]]
        assert len(plan) == 2, day
        assert [bool(d["img"]) for d in plan] == [True, False]
        assert [d["badge"] for d in plan] == ["tagesgericht", ""]


def test_a_plate_names_the_milk_of_its_raita():
    for dish in _dishes():
        if "Raita" in dish["desc"] or dish["name"] in ("Extra Raita", "Beeren-Lassi, 0,3 l"):
            assert "milch" in dish["allergens"] and "vegan" not in dish["diets"], dish["name"]
        if "vegan" in dish["diets"]:
            assert not {"milch", "eier", "fisch"} & set(dish["allergens"]), dish["name"]
        for group in dish["modifiers"]:
            assert group["min"] == 0 and {price for _label, price in group["options"]} == {"0.00"}


@pytest.mark.parametrize("key", KITS)
def test_photos_exist(key):
    kit = demo_kits.KITS[key]
    folder = Path(settings.BASE_DIR) / "static/demo/photos"
    used = (
        {d["img"] for d in _dishes(key)} | {row[3] for row in kit.categories} | {kit.hero_image_kw}
    )
    used |= {Path(b["data"]["url"]).stem for b in kit.home_blocks}
    sources = (folder / "SOURCES.md").read_text(encoding="utf-8")
    for name in used - {""}:
        assert (folder / f"{name}.webp").exists() and f"{name}.webp" in sources, name


@pytest.mark.parametrize("key", KITS)
def test_demo_speaks_every_language(key):
    _rows, routed, gap, _skip = demo_i18n_measure.measure(key)
    assert not gap
    texts = routed[key] if key in routed else routed
    for locale in ("en", "ru", "uk", "tr"):
        missing = {s for s in texts if not demo_i18n.t(s, locale)}
        assert missing <= SAME.get(locale, set()), (locale, missing)


def test_the_vegan_kitchen_is_vegan_and_has_a_dish_for_every_day():
    dishes = _dishes(VEGAN)
    assert all("vegan" in d["diets"] for d in dishes)
    assert not {"milch", "eier", "fisch", "krebstiere", "weichtiere"} & {
        code for d in dishes for code in d["allergens"]
    }
    assert sorted(d["weekdays"][0] for d in dishes if d["weekdays"]) == list(range(5))


@pytest.mark.django_db
@pytest.mark.parametrize("key", KITS)
def test_kit_is_applied_with_times_and_a_stamp_card(key):
    from apps.catalog.models import Product
    from apps.loyalty.models import LoyaltyProgram
    from apps.orders import pickup_slots

    tenant = TenantFactory(schema_name="public", slug="mittag-demo", business_type="restaurant")
    assert demo_kits.apply_kit(tenant, key) is True
    assert sitetemplates.layout_of(tenant.site_config) == "mittagstisch"
    assert pickup_slots.config(tenant)["step"] == 15
    assert Product.objects.count() == len(_dishes(key))
    assert LoyaltyProgram.objects.get().stamps_required == 10

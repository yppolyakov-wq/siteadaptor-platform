"""FB-34.60.9.6: демо «Rasoi» — неделя полная, аллергены подноса названы, все языки переведены."""

from pathlib import Path

import pytest
from django.conf import settings

from apps.tenants import demo_i18n, demo_i18n_measure, demo_kits, sitetemplates
from apps.tenants.tests.factories import TenantFactory

KEY = "lunch_kitchen"
#: Имена блюд, которые пишутся так же, как по-немецки (в словарях таких записей нет).
NAMES = {"Palak Dal", "Aloo Jeera", "Keema Matar", "Dal Makhani", "Butter Chicken", "Chana Masala"}
SAME = {"en": NAMES | {"Extra Raita"}, "tr": NAMES}


def _dishes():
    return [item for row in demo_kits.KITS[KEY].categories for item in row[2]]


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


def test_photos_exist():
    kit = demo_kits.KITS[KEY]
    folder = Path(settings.BASE_DIR) / "static/demo/photos"
    used = {d["img"] for d in _dishes()} | {row[3] for row in kit.categories} | {kit.hero_image_kw}
    used |= {Path(b["data"]["url"]).stem for b in kit.home_blocks}
    sources = (folder / "SOURCES.md").read_text(encoding="utf-8")
    for name in used - {""}:
        assert (folder / f"{name}.webp").exists() and f"{name}.webp" in sources, name


def test_demo_speaks_every_language():
    _rows, routed, gap, _skip = demo_i18n_measure.measure(KEY)
    assert not gap
    texts = routed[KEY] if KEY in routed else routed
    for locale in ("en", "ru", "uk", "tr"):
        missing = {s for s in texts if not demo_i18n.t(s, locale)}
        assert missing <= SAME.get(locale, set()), (locale, missing)


@pytest.mark.django_db
def test_kit_is_applied_with_times_and_a_stamp_card():
    from apps.catalog.models import Product
    from apps.loyalty.models import LoyaltyProgram
    from apps.orders import pickup_slots

    tenant = TenantFactory(schema_name="public", slug="rasoi-demo", business_type="restaurant")
    assert demo_kits.apply_kit(tenant, KEY) is True
    assert sitetemplates.layout_of(tenant.site_config) == "mittagstisch"
    assert pickup_slots.config(tenant)["step"] == 15
    assert Product.objects.count() == len(_dishes())
    assert LoyaltyProgram.objects.get().stamps_required == 10

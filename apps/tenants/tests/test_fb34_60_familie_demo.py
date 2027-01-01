"""FB-34.60.11.7: демо «Sofra» — наборы сходятся с картой, ставка НДС еды, фото с записью, языки."""

import re
from pathlib import Path

from django.conf import settings

from apps.catalog import food
from apps.tenants import demo_i18n, demo_i18n_measure, demo_kits, sitetemplates

KEY = "family_table"
#: пишутся на этих языках так же, как по-немецки (записи «S → S» в словарях запрещены)
SAME = {"Cacık", "Falafel", "½ l", "1 l", "2 l"}


def _kit():
    return demo_kits.KITS[KEY]


def _dishes():
    return [item for row in _kit().categories for item in row[2]]


def test_sets_are_built_from_the_card():
    names = {d["name"] for d in _dishes()}
    for combo in _kit().combos:
        dishes = combo["groups"][0]["products"]
        assert set(dishes) <= names, combo["name"]
        assert len(set(dishes)) == len(dishes), combo["name"]
        assert combo["vat"] == "7.00"  # еда без напитков: одна ставка


def test_allergens_are_known_codes():
    for dish in _dishes():
        assert set(dish["allergens"]) <= food.VALID_CODES, dish["name"]
        if "vegan" in dish["diets"]:
            assert not {"milch", "eier", "fisch"} & set(dish["allergens"]), dish["name"]


def test_photos_exist():
    kit = _kit()
    folder = Path(settings.BASE_DIR) / "static/demo/photos"
    sources = (folder / "SOURCES.md").read_text()
    used = {d["img"] for d in _dishes() if d["img"]} | {kit.hero_image_kw}
    used |= {photo for combo in kit.combos for photo in combo.get("photos", [])}
    for photo in used:
        assert (folder / f"{photo}.webp").exists(), photo
        assert f"`{photo}.webp`" in sources, photo


def test_every_text_is_translated():
    _rows, routed, gap, _skipped = demo_i18n_measure.measure(KEY)
    assert not set(gap) - SAME
    texts = routed[KEY] if KEY in routed else routed
    missing = [
        (s, loc)
        for s in texts
        for loc in ("en", "ru", "uk", "tr")
        if s not in SAME and not demo_i18n.t(s, loc)
    ]
    assert missing == []


def test_kit_uses_the_family_bundle():
    kit = _kit()
    bundle = next(b for b in sitetemplates.BUNDLES if b["key"] == kit.bundle)
    assert (kit.look, kit.bundle, bundle["look"]) == ("familie", "familie", "familie")
    assert kit.promo_count == 0


def test_css_lists_name_every_order_layout():
    """Общее правило с двумя устройствами заказа обязано называть все: новое иначе без стиля."""
    css = (Path(settings.BASE_DIR) / "static/src/app.css").read_text()
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    layouts = set(sitetemplates.ORDER_LAYOUTS)
    for selector in re.findall(r"([^{}]+)\{", css):
        named = set(re.findall(r'data-sf-layout="([a-z]+)"', selector))
        if {"lieferung", "abend"} <= named:
            assert layouts <= named, selector.strip()[:200]

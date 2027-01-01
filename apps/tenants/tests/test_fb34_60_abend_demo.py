"""FB-34.60.10.7: демо «Abendrot» — куски по весу, аллергены настоящие, стол на 2,5 часа, языки."""

from pathlib import Path

from django.conf import settings

from apps.catalog import food
from apps.tenants import demo_abend, demo_i18n, demo_i18n_measure, demo_kits, sitetemplates

KEY = "steak_evening"


def _kit():
    return demo_kits.KITS[KEY]


def _dishes():
    return [item for row in _kit().categories for item in row[2]]


def test_cuts_share_weights_and_doneness():
    cuts = [d for d in _dishes() if d["modifiers"]]
    assert [d["name"] for d in cuts] == ["Filet", "Entrecôte", "Rumpsteak", "Hüftsteak"]
    for dish in cuts:
        assert len(dish["variants"]) == len(demo_abend.WEIGHTS)
        doneness, side, sauce = dish["modifiers"]
        assert (doneness["min"], side["min"], sauce["min"]) == (1, 1, 0)
        assert all(len(option) == 3 for option in doneness["options"])


def test_allergens_are_known_codes():
    """Неизвестный код сидер молча отбрасывает — буква пропала бы с карты."""
    for dish in _dishes():
        assert set(dish["allergens"]) <= food.VALID_CODES, dish["name"]
        if "vegan" in dish["diets"]:
            assert not {"milch", "eier", "fisch"} & set(dish["allergens"]), dish["name"]
    wines = [d for d in _dishes() if len(d["variants"]) == 3 and not d["modifiers"]]
    assert len(wines) == 4 and all(d["allergens"] == ["sulfit"] for d in wines)


def test_photos_exist():
    kit = _kit()
    folder = Path(settings.BASE_DIR) / "static/demo/photos"
    sources = (folder / "SOURCES.md").read_text()
    used = (
        {d["img"] for d in _dishes() if d["img"]}
        | {row[3] for row in kit.categories}
        | {photo for _name, photo in demo_abend.DONENESS}
        | {row[0] for row in demo_abend._PLACES}
        | {member[2] for member in kit.team}
        | {kit.hero_image_kw}
    )
    for photo in used:
        assert (folder / f"{photo}.webp").exists(), photo
        assert f"`{photo}.webp`" in sources, photo


def test_every_text_is_translated():
    _rows, routed, gap, _skipped = demo_i18n_measure.measure(KEY)
    assert not gap
    texts = routed[KEY] if KEY in routed else routed
    missing = [
        (s, loc) for s in texts for loc in ("en", "ru", "uk", "tr") if not demo_i18n.t(s, loc)
    ]
    assert missing == []
    assert all(len(row) == 6 and all(row) for row in demo_abend._PLACES)


def test_kit_uses_the_evening_bundle():
    kit = _kit()
    bundle = next(b for b in sitetemplates.BUNDLES if b["key"] == kit.bundle)
    assert (kit.look, kit.bundle, bundle["look"]) == ("abend", "abend", "abend")
    assert kit.promo_count == 0


def test_tables_start_every_half_hour():
    tables = _kit().resources
    assert {t["slot"] for t in tables} == {150}
    starts = set()
    for start, end in demo_abend.SEATINGS:
        minute, last = (int(x[:2]) * 60 + int(x[3:]) for x in (start, end))
        while minute + 150 <= last:
            starts.add(minute)
            minute += 150
    assert sorted(starts) == list(range(17 * 60, 21 * 60 + 1, 30))

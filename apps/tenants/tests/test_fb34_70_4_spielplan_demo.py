"""FB-34.70.4: демо «Kulturhaus Fährgasse» — языки, фото с записью, афиша не стареет."""

from pathlib import Path

from django.conf import settings

from apps.events import genres
from apps.tenants import demo_i18n, demo_i18n_measure, demo_kits, sitetemplates

KEY = "stage_house"
LANGS = ("en", "ru", "uk", "tr")


def _kit():
    return demo_kits.KITS[KEY]


def _texts():
    _rows, routed, gap, _skipped = demo_i18n_measure.measure(KEY)
    assert not gap
    yield from routed[KEY] if KEY in routed else routed
    for event in _kit().events:
        yield from event["program"]
        yield from (t["label"] for t in event["tiers"])
        yield from (role for _name, role in event["details"]["hosts"])


def test_every_text_is_translated():
    assert [(s, loc) for s in _texts() for loc in LANGS if not demo_i18n.t(s, loc)] == []
    for genre in _kit().config_patch["event_genres"]:
        assert set(genre["label_i18n"]) == set(LANGS)


def test_genres_cover_every_evening_and_one_has_its_own_row():
    rows = _kit().config_patch["event_genres"]
    assert genres.normalize(rows) == rows
    assert {e["category"] for e in _kit().events} == {g["key"] for g in rows}
    assert sum(1 for g in rows if g.get("home")) == 1


def test_evenings_follow_the_weekday():
    assert all("weekday" in e and "in_days" not in e for e in _kit().events)
    assert all(e["weekday"] == 5 for e in _kit().events[2:3])


def test_photos_have_a_source():
    folder = Path(settings.BASE_DIR) / "static/demo/photos"
    sources = (folder / "SOURCES.md").read_text()
    used = {p for e in _kit().events for p in e.get("photos", [])} | set(_kit().gallery_kw)
    for photo in used:
        assert (folder / f"{photo}.webp").exists() and f"`{photo}.webp`" in sources, photo


def test_kit_uses_the_schedule_bundle():
    bundle = next(b for b in sitetemplates.BUNDLES if b["key"] == _kit().bundle)
    assert (_kit().look, bundle["look"], bundle["layout"]) == ("spielplan",) * 3

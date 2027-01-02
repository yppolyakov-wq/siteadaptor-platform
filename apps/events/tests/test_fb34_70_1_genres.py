"""FB-34.70.1: жанры — имя, цвет, перевод; один писатель; цвета читаются на своих фонах."""

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.db import connections
from django.test import RequestFactory

from apps.core.colors import contrast
from apps.events import genres, views
from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory

ROWS = [
    {"key": "Musik", "label": "Konzerte", "color": "blau", "label_i18n": {"en": "Music"}},
    {"key": "Wort", "label": "Wort", "color": "gelb", "home": True},
]


def test_normalize_drops_junk_duplicates_and_foreign_colors():
    raw = [
        *ROWS,
        {"key": "x", "label": " konzerte ", "color": "rot"},
        {"label": ""},
        "Musik",
        {"label": "Film", "color": "url(x)", "label_i18n": {"xx": "a", "de": "b"}, "home": True},
    ]
    clean = genres.normalize(raw)
    assert [g["label"] for g in clean] == ["Konzerte", "Wort", "Film"]
    assert clean[0]["also"] == ["x"]  # вечера двойника остаются у первого жанра
    assert clean[2] == {"key": "Film", "label": "Film", "color": "blau"}
    assert genres.normalize(clean) == clean
    assert genres.normalize("Musik") == genres.normalize(None) == []
    many = [{"label": f"G{n}"} for n in range(40)]
    assert len(genres.normalize(many)) == genres.MAX_GENRES


def test_event_finds_its_genre_by_key_and_by_name():
    known = genres.genres_of({"event_genres": ROWS}, "en")
    assert known[0]["name"] == "Music"
    assert genres.find(known, "musik") is genres.find(known, "KONZERTE") is known[0]
    other = genres.genre_for(known, "Zirkus")
    assert (other["name"], other["color"]) == ("Zirkus", genres.NEUTRAL)
    assert genres.genre_for(known, "")["name"] == ""


def test_site_without_genres_keeps_its_config():
    assert "event_genres" not in siteconfig.normalize({})
    assert "event_genres" not in siteconfig.normalize({"event_genres": []})
    clean = siteconfig.normalize({"event_genres": ROWS})["event_genres"]
    assert clean == genres.normalize(ROWS)


@pytest.mark.django_db
def test_cabinet_form_saves_and_removes(monkeypatch, settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    tenant = TenantFactory(business_type="events", enabled_locales=["de", "en"])
    monkeypatch.setattr(connections["default"], "tenant", tenant)
    user = get_user_model().objects.create_user(username="o", email="o@example.com")

    def post(data):
        request = RequestFactory().post("/dashboard/events/genres/", data)
        request.user, request.tenant, request.session = user, tenant, {}
        request._messages = FallbackStorage(request)
        return views.genres_save(request)

    data = {"g0-key": "Musik", "g0-label": "Konzerte", "g0-color": "rot", "g0-label_en": "Music"}
    assert post({**data, "home": "0"}).status_code == 302
    tenant.refresh_from_db()
    assert tenant.site_config["event_genres"] == [
        {
            "key": "Musik",
            "label": "Konzerte",
            "color": "rot",
            "label_i18n": {"en": "Music"},
            "home": True,
        }
    ]
    post({**data, "g0-label": ""})
    tenant.refresh_from_db()
    assert "event_genres" not in tenant.site_config


@pytest.fixture
def cabinet(monkeypatch, settings, db):
    settings.ROOT_URLCONF = "config.urls_tenant"
    tenant = TenantFactory(business_type="events", enabled_locales=["de", "en"])
    monkeypatch.setattr(connections["default"], "tenant", tenant)
    user = get_user_model().objects.create_user(username="o", email="o@example.com")

    def post(*rows, **data):
        for n, (key, label, color) in enumerate(rows):
            data |= {f"g{n}-key": key, f"g{n}-label": label, f"g{n}-color": color}
        request = RequestFactory().post("/dashboard/events/genres/", data)
        request.user, request.tenant, request.session = user, tenant, {}
        request._messages = FallbackStorage(request)
        views.genres_save(request)
        tenant.refresh_from_db()
        return [str(m) for m in request._messages], tenant.site_config.get("event_genres", [])

    post.tenant = tenant
    return post


def test_merged_genres_keep_the_evenings_of_both(cabinet):
    cabinet(("Musik", "Musik", "blau"), ("Konzert", "Konzert", "rot"))
    words, saved = cabinet(("Musik", "Musik", "blau"), ("Konzert", "Musik", "rot"))
    assert "zusammengefasst" in words[0] and len(saved) == 1
    known = genres.genres_of({"event_genres": saved})
    assert genres.find(known, "konzert") is known[0]
    _words, saved = cabinet(("Musik", "Klang", "blau"))  # переименование не теряет объединённое
    assert saved[0]["also"] == ["Konzert"]
    _words, saved = cabinet(("Musik", "Klang", "blau"), ("", "Konzert", "gelb"))  # снова отдельно
    assert [g["label"] for g in saved] == ["Klang", "Konzert"] and "also" not in saved[0]


def test_word_without_a_chosen_colour_is_not_saved(cabinet):
    _words, saved = cabinet(("Musik", "Musik", "rot"), ("Wort", "Wort", ""))
    assert [g["label"] for g in saved] == ["Musik"]


def test_translation_of_a_switched_off_language_survives(cabinet):
    cabinet(("Musik", "Musik", "rot"), **{"g0-label_en": "Music"})
    type(cabinet.tenant).objects.filter(pk=cabinet.tenant.pk).update(enabled_locales=["de"])
    cabinet.tenant.refresh_from_db()
    _words, saved = cabinet(("Musik", "Klang", "rot"))
    assert saved[0]["label_i18n"] == {"en": "Music"}


def test_an_old_tab_does_not_overwrite(cabinet):
    old = genres.stamp(cabinet.tenant.site_config)
    cabinet(("Musik", "Musik", "rot"), stamp=old)
    words, saved = cabinet(("Wort", "Wort", "gelb"), stamp=old)
    assert "inzwischen geändert" in words[0] and [g["label"] for g in saved] == ["Musik"]


def test_platform_topic_is_offered_in_the_base_language(cabinet):
    """Кабинет на русском: имя жанра предлагаем по-немецки, иначе немецкий гость прочтёт русское."""
    from django.utils import translation

    with translation.override("ru"):
        known = views._known_words("klang", ["en"])
    assert known["label"] == "Klang & Musik" and known["label_i18n"]["en"] != ""
    assert views._known_words("Zirkus", ["en"]) == {"label": "Zirkus"}


def test_every_color_is_readable_light_and_dark():
    """Число — на белом и на своём бледном, белое — на заливке, чернила — на бледном."""
    css = (Path(settings.BASE_DIR) / "static/src/app.css").read_text()
    css = css[css.index("FB-34.70.1–.3: устройство «Spielplan»") :]

    def hexes(body):
        return dict(re.findall(r"--(g[fp]?): (#[0-9a-f]{6})", body))

    for color in (*genres.COLOR_KEYS, genres.NEUTRAL):
        dark = hexes(re.search(rf"\.dark \.g-{color} \{{([^}}]*)\}}", css).group(1))
        blocks = re.findall(rf"(?<!\.dark )(?:\.g-{color}) \{{([^}}]*)\}}", css)
        light = hexes(blocks[0] if blocks else re.search(r":is\(\.g-blau[^{]*\{([^}]*)\}", css)[1])
        assert contrast(light["g"], "#ffffff") >= 4.5, color
        assert contrast(light["g"], light["gp"]) >= 4.5, color
        assert contrast("#ffffff", light["gf"]) >= 4.5, color
        assert contrast("#17133a", light["gp"]) >= 4.5, color
        assert contrast(dark["g"], "#17152a") >= 4.5, color
        assert contrast(dark["g"], dark["gp"]) >= 4.5, color
        assert contrast("#f3f4f6", dark["gp"]) >= 4.5, color

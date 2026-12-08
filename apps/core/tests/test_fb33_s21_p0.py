"""FB-33 стопка 21, P0 — реестры и ключи, общие для срезов волн 2–5.

План — `docs/fb33-stack21-plan-2026-12-07.md` §5 (P0) и §5a (контракт P0). Замки:
* виды Team/Galerie — оба списка (`SECTION_STYLES` и `listing_parts`) синхронны (Л22), новые ключи
  `karussell`/`mosaik` со своими подписями (Л23), пустой ключ галереи свободен (Л24);
* вид раздела «Weitere Termine» хранится в `event_detail` только при выборе владельца;
* «Abstand» и «Fotos zeigen» ссылочных блоков Team/Galerie — данные блока и поля окна (Л26);
* все msgid стопки — во всех пяти `.po` (ревью плана №17).
"""

from __future__ import annotations

import re
from pathlib import Path

import polib
import pytest

from apps.core import listing_parts, site_schema
from apps.tenants import siteconfig

ROOT = Path(__file__).resolve().parents[3]
ANCHOR = "fb33-stack-anchor-s21-p0"
LANGS = ("de", "en", "tr", "ru", "uk")

#: msgid срезов стопки 21 (без контекста), которых до стопки не было в `.po`; исполнитель берёт их
#: дословно, строка вне списка — коммит координатора. Список — §5a плана.
S21_MSGIDS = (
    # P0 / 21e (макет M0-9)
    "Fotos zeigen",
    "Abstand",
    "klein",
    "mittel",
    "groß",
    # 21a (макет S21Termine)
    "Vergangene Termine (%(n)s)",
    "Alle Termine (%(n)s)",
    "ausgebucht",
    "Vorheriger Monat",
    # 21b
    "Visitenkarte",
    "Adresse oder Telefon fehlt — tragen Sie sie in den Einstellungen ein, dann erscheint hier die Visitenkarte.",
    # 21c
    "Rückruf",
    "Rückruf-Formular direkt auf dieser Seite (Modul Aufträge)",
    "Bitte geben Sie Ihre Telefonnummer an.",
    "Ihre Nummer nutzen wir nur für diesen Rückruf.",
    "Zu viele Anfragen. Bitte versuchen Sie es später noch einmal.",
    # 21d1
    "Auf der Aktionsseite empfehlen",
    "Die Aktion erscheint im Block „Empfohlen“ der Aktionsseite.",
    # 21d2
    "Empfohlen",
    "Empfohlene Aktionen — von Ihnen markiert",
    "Aktionen, die in den nächsten Tagen enden",
    "Aktionen, die bald beginnen",
    # 21g
    "Zeile mit Foto",
    "Rabatt-Zeilen",
    # 21h
    "Art der Antwort ändern?",
    "Bisherige Antworten auf diese Frage passen dann nicht mehr zur neuen Art der Antwort.",
    "Trotzdem ändern",
    # 21e (ревью a11y HIGH, коммит координатора)
    "Foto %(n)s vergrößern",
    # 21i
    "Veranstaltung ist vorbei",
    "Diese Veranstaltung hat bereits stattgefunden. Eine Buchung ist nicht mehr möglich.",
    # 21c3 (сессия 21-3, ответ владельца 28; коммит координатора)
    "Auf dieser Seite lässt sich dieser Block nur ausblenden.",
    # 21h (ревью M2; коммит координатора)
    "Die neue Antwortart wurde nicht bestätigt und nicht gespeichert.",
)
#: плюральные msgid (msgid, msgid_plural) — 21a «noch N Plätze»
S21_PLURALS = (
    ("noch %(n)s Platz", "noch %(n)s Plätze"),
    ("%(n)s Uhrzeit", "%(n)s Uhrzeiten"),
)


def test_team_and_gallery_views_are_one_list_in_both_registries():
    """Л22: новый вид — в обоих списках, иначе ★-страница /team/ его молча не примет."""
    assert listing_parts.TEAM.axes[0].values == siteconfig.SECTION_STYLES["team"]
    assert listing_parts.GALLERY.axes[0].values == siteconfig.SECTION_STYLES["gallery"]
    assert "karussell" in siteconfig.SECTION_STYLES["team"]
    assert "mosaik" in siteconfig.SECTION_STYLES["gallery"]
    # ответ 11: старые виды остаются в выборе
    assert set(siteconfig.SECTION_STYLES["team"]) >= {"circles", "list", "compact", "duo"}
    assert set(siteconfig.SECTION_STYLES["gallery"]) >= {"strip", "large", "polaroid", "soft"}
    assert (
        "" not in siteconfig.SECTION_STYLES["gallery"]
    )  # Л24: пустой ключ — сетка с переключателем


def test_new_views_have_their_own_labels():
    """Л23: свои msgid, не подпись чужого ключа."""
    labels = siteconfig.SECTION_STYLE_LABELS
    assert str(labels["karussell"]) == "Karussell"
    assert str(labels["mosaik"]) == "Mosaik"
    options = dict(site_schema._style_options("team"))
    assert options["karussell"] == "Karussell"
    assert dict(site_schema._style_options("gallery"))["mosaik"] == "Mosaik"


@pytest.mark.parametrize("key", ["team", "gallery"])
def test_new_view_is_kept_by_section_and_ref_block_normalizers(key):
    view = {"team": "karussell", "gallery": "mosaik"}[key]
    item = siteconfig._clean_cblock_own(f"{key}_ref", {"style": view})
    assert item["style"] == view


def test_event_dates_view_is_stored_only_when_chosen():
    norm = siteconfig.normalize_event_detail
    assert siteconfig.EVENT_DATES_VIEW_KEY not in norm({})
    assert siteconfig.EVENT_DATES_VIEW_KEY not in norm({"dates_view": ""})
    assert siteconfig.EVENT_DATES_VIEW_KEY not in norm({"dates_view": "junk"})
    assert norm({"dates_view": "kalender"})["dates_view"] == "kalender"
    assert norm({"dates_view": "kacheln"})["dates_view"] == "kacheln"
    # только у события — у товара ключа нет
    assert "dates_view" not in siteconfig.normalize_product_detail({"dates_view": "kacheln"})
    assert set(siteconfig.EVENT_DATES_VIEW_LABELS) == {"", *siteconfig.EVENT_DATES_VIEWS}


def test_gallery_ref_keeps_photos_and_gap():
    """Л26, макет M0-9: «Fotos zeigen» — число фото, «Abstand» — ось `layout.gap` (klein/mittel/groß)."""
    clean = siteconfig._clean_cblock_own
    assert clean("gallery_ref", {}) == {}
    assert clean("gallery_ref", {"gap": "lg", "photos": "6"}) == {"gap": "lg", "photos": 6}
    assert clean("gallery_ref", {"gap": "md"}) == {
        "gap": "md"
    }  # у блока без ключа — как на главной
    assert clean("gallery_ref", {"gap": "huge", "photos": "7"}) == {}
    assert clean("gallery_ref", {"photos": "x"}) == {}
    assert clean("team_ref", {"gap": "lg", "photos": "6"}) == {}  # у Team этих полей нет (M0-9)
    assert set(siteconfig.LAYOUT_GAP_LABELS) == set(siteconfig.LAYOUT_GAPS)


def test_home_gallery_section_keeps_photos():
    cfg = siteconfig.normalize({"sections": [{"key": "gallery", "enabled": True, "photos": 4}]})
    gallery = next(s for s in cfg["sections"] if s["key"] == "gallery")
    assert gallery["photos"] == 4
    cfg = siteconfig.normalize({"sections": [{"key": "gallery", "enabled": True}]})
    assert "photos" not in next(s for s in cfg["sections"] if s["key"] == "gallery")


@pytest.mark.parametrize("key", ["team_ref", "gallery_ref"])
def test_window_fields_of_ref_blocks(key):
    names = [name for name, _label, _kind in site_schema.PANEL_FIELDS[key]]
    assert names == (["style", "photos", "gap"] if key == "gallery_ref" else ["style"])


def test_gallery_view_fields_live_on_the_wie_tab():
    """Макет M0-9: селекты под видами «Wie anordnen», а не отдельная вкладка «Texte»."""
    from apps.core import block_window

    assert {block_window.FIELD_TAB[n] for n, _label, _kind in site_schema.GALLERY_VIEW_FIELDS} == {
        "wie"
    }


def test_window_options_and_home_gallery_write():
    opts = site_schema.gallery_view_options()
    assert [v for v, _ in opts["photos"]] == ["", "3", "4", "6", "8", "9", "12"]
    assert [v for v, _ in opts["gap"]] == ["", "sm", "md", "lg"]
    item = {"key": "gallery", "layout": {"gap": "sm"}}
    site_schema._update_gallery_view(item, {"photos": "6", "gap": "lg"})
    assert item["photos"] == 6 and item["layout"]["gap"] == "lg"
    site_schema._update_gallery_view(item, {"photos": "", "gap": ""})
    assert "photos" not in item and "gap" not in item["layout"]
    with pytest.raises(site_schema.SchemaError):
        site_schema._update_gallery_view(item, {"photos": "7"})


def test_every_stack_msgid_is_in_all_five_catalogs():
    """Ревью плана №17: строки срезов — в P0, дословно; дублей пар (msgctxt, msgid) нет."""
    for lang in LANGS:
        path = ROOT / f"locale/{lang}/LC_MESSAGES/django.po"
        entries = [e for e in polib.pofile(str(path)) if not e.obsolete]
        pairs = [(e.msgctxt, e.msgid) for e in entries]
        assert len(pairs) == len(set(pairs)), lang
        have = {e.msgid: e for e in entries if e.msgctxt is None}
        for msgid in S21_MSGIDS:
            assert msgid in have, (lang, msgid)
            if lang not in ("de",):
                assert have[msgid].msgstr and have[msgid].msgstr != msgid, (lang, msgid)
        for one, many in S21_PLURALS:
            entry = have.get(one)
            assert entry is not None and entry.msgid_plural == many, (lang, one)
            assert all(entry.msgstr_plural.values()), (lang, one)
        text = path.read_text(encoding="utf-8")
        start = text.index(f'msgid "{ANCHOR}"')
        # блок стопки — до якоря следующей стопки (она дописывается ниже), иначе до конца
        nxt = text.find('msgid "fb33-stack-anchor-', start + 1)
        block = text[start : nxt if nxt != -1 else len(text)]
        own = set(re.findall(r'^msgid "(.+)"$', block, re.M))
        assert own == {*S21_MSGIDS, *(one for one, _ in S21_PLURALS), ANCHOR}, lang

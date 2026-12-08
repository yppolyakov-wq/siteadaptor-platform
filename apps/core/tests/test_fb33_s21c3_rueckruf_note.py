"""FB-33 стопка 21, срез 21c3 — пояснение в окне строки «Rückruf» страницы «Anfrage».

План — `docs/fb33-stack21-plan-2026-12-07.md` §5 «21c», §11 ответ 28. Единственную строку
«Rückruf» на «Anfrage» можно только скрыть (удалённая вернулась бы умолчанием): в окне строки,
под заголовком, стоит пояснение (без JS — обычный текст). Замки: есть у единственной строки и у
умолчания старого конфига; нет при второй строке, на «Kontakt», у других блоков; у пункта «Entfernen»
в меню окна — `aria-describedby` на пояснение; перевод на ru.
"""

import re

import pytest
from django.utils import translation

from apps.core import site_schema
from apps.core.tests.test_fb27_r2_draft import Browser
from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

NOTE = "Auf dieser Seite lässt sich dieser Block nur ausblenden."
MARK = "data-schema-rueckruf-note"


def _row(bid):
    return {"key": "rueckruf", "id": bid, "enabled": True}


def _window(host_code, rows=None, ref=None, lang=None):
    config = {"page_blocks": {host_code: rows}} if rows is not None else {}
    b = Browser(TenantFactory(site_config=config, disabled_modules=[]))
    ref = ref or siteconfig.RUECKRUF_DEFAULT_ID
    query = f"?seite={host_code}&block={ref}"
    if lang:
        with translation.override(lang):
            return b.get(query)
    return b.get(query)


def test_single_row_on_anfrage_has_the_note():
    html = _window("anfrage", [_row("r1")], "r1")
    assert MARK in html and NOTE in html


def test_default_row_of_an_old_config_has_the_note():
    html = _window("anfrage")
    assert MARK in html and NOTE in html


def test_second_row_removes_the_note():
    html = _window("anfrage", [_row("r1"), _row("r2")], "r1")
    assert 'id="schema-panel-title"' in html and 'data-schema-block="r1"' in html
    assert MARK not in html and NOTE not in html


def test_other_pages_have_no_note():
    html = _window("contact", [_row("r1")], "r1")
    assert MARK not in html and NOTE not in html


def test_other_blocks_have_no_note():
    rows = [_row("r1"), {"key": "text", "id": "t1", "enabled": True}]
    html = _window("anfrage", rows, "t1")
    assert MARK not in html and NOTE not in html


def test_flag_is_one_point_in_the_row_data():
    cfg = siteconfig.normalize({"page_blocks": {"anfrage": [_row("r1")]}})
    rows = {b["ref"]: b for b in site_schema.blocks_for(cfg, "anfrage", tenant=None)}
    assert rows["r1"]["only_hide"] is True
    cfg = siteconfig.normalize({"page_blocks": {"anfrage": [_row("r1"), _row("r2")]}})
    assert not any(b["only_hide"] for b in site_schema.blocks_for(cfg, "anfrage", tenant=None))


def test_hide_item_of_the_window_menu_points_at_the_note():
    html = _window("anfrage", [_row("r1")], "r1")
    assert 'id="schema-rueckruf-note"' in html
    assert re.search(
        r'<button name="op" value="toggle"[^>]*aria-describedby="schema-rueckruf-note"', html
    )


def test_only_hide_row_has_no_remove_item_in_menus():
    html = _window("anfrage", [_row("r1")], "r1")
    assert "data-schema-remove" not in html and "Entfernen …" not in html


def test_remove_item_stays_for_a_second_row():
    html = _window("anfrage", [_row("r1"), _row("r2")], "r1")
    assert "data-schema-remove" in html


def test_confirm_for_only_hide_row_shows_no_delete_text():
    html = _window("anfrage", [_row("r1")], "r1&entfernen=1")
    assert "data-schema-confirm" not in html and "Endgültig entfernen" not in html
    assert "gelöscht" not in html and "data-schema-rueckruf-note" in html


def test_note_hidden_in_read_only_mode(monkeypatch):
    from apps.core import aufbau_draft

    monkeypatch.setattr(aufbau_draft, "may_edit", lambda request, code: False)
    html = _window("anfrage", [_row("r1")], "r1")
    assert "data-schema-readonly-window" in html
    assert MARK not in html and "schema-rueckruf-note" not in html


def test_describedby_once_and_only_with_target():
    html = _window("anfrage", [_row("r1")], "r1")
    assert html.count('aria-describedby="schema-rueckruf-note"') == 1
    assert html.count('id="schema-rueckruf-note"') == 1
    other = _window("anfrage", [_row("r1"), _row("r2")], "r1")
    assert "schema-rueckruf-note" not in other


def test_note_is_translated_to_russian():
    html = _window("anfrage", [_row("r1")], "r1", lang="ru")
    assert "На этой странице блок можно только скрыть." in html and NOTE not in html

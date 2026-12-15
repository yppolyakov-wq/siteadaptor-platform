"""FB-33 стопка 28, срез 28f: редактор «Menü» без JS (a11y 9).

План `docs/fb33-stack28-plan-2026-12-14.md` §1.2, §6: без JS сетка редактора и «Save» скрыты (контейнер
`data-menu-editor hidden`, снимает скрипт), вместо них — `<noscript>` с подсказкой; пустой `menus_json` меню не
стирает (прежнее поведение вьюхи).
"""

import json
import re

import pytest

from apps.core.tests.test_fb33_m5c3m_menu_tab import (
    _get,
    _post,
    _src,
    _tenant_urlconf,  # noqa: F401 — фикстура
)
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

MENU = {"top": {"items": [{"label": "Start", "target": "page:home"}]}}


def _editor(body):
    start = body.index("<div data-menu-editor")
    return body[start : body.index("</form>", start)]


def test_noscript_hint_and_hidden_editor():
    body = _get(TenantFactory.build(site_config={}))
    assert re.search(
        r"<noscript><p[^>]*data-menu-nojs[^>]*>Zum Bearbeiten des Menüs wird JavaScript benötigt\.</p></noscript>",
        body,
    )
    assert "<div data-menu-editor hidden>" in body
    editor = _editor(body)
    for marker in ('data-tree="top"', 'data-add="top"', 'id="add-column"', 'type="submit"'):
        assert marker in editor


def test_script_unhides_editor_before_render():
    """Сбой `render()` не прячет редактор молча (ревью a11y L5): `hidden` снимается до отрисовки."""
    src = _src()
    unhide = src.index('document.querySelector("[data-menu-editor]").hidden = false;')
    assert unhide < src.index("restoreFolded();\n  render();")


def test_empty_menus_json_does_not_wipe_menu():
    tenant = TenantFactory.build(site_config={"menus": MENU})
    before = json.dumps(tenant.site_config.get("menus"), sort_keys=True)
    _post(tenant, {"menus_json": "", "tab": "top"})
    assert json.dumps(tenant.site_config.get("menus"), sort_keys=True) == before

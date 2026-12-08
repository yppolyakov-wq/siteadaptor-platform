"""Вкладки экрана «Menü» без JS — ссылки `?tab=` (сервер выбирает панель).

FB-33 стопка 20d, A1-11.6 давала `<noscript>`-дубль ссылок под кнопками; ст.22 22g
(`docs/fb33-stack22-plan-2026-12-08.md` §5a, §7) заменила его одной серверной `<nav>`: без JS —
ссылки (`aria-current` у текущей), со скриптом — tablist по APG. Подписи — прежние msgid.
"""

import re

import pytest

from apps.core.tests.test_fb33_m5c3m_menu_tab import TABS, _get, _nav_open, _tabs_region
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

LABELS = {"top": "Kopfzeile", "bottom": "Untere Leiste (Handy)", "footer": "Fußzeile"}


def _nav(body):
    navs = re.findall(r"<nav [^>]*data-menu-tabs[^>]*>(.*?)</nav>", body, re.S)
    assert len(navs) == 1, "одна <nav> вкладок меню"
    return navs[0]


def test_tabs_are_links_per_tab_without_noscript():
    tenant = TenantFactory(schema_name="public", slug="a116ns", name="M")
    body = _get(tenant)
    region = _tabs_region(body)
    assert "<noscript>" not in region
    assert "role=" not in _nav_open(body)
    nav = _nav(body)
    for key in TABS:
        assert re.search(
            rf'<a [^>]*href="\?tab={key}"[^>]*>\s*{re.escape(LABELS[key])}\s*</a>', nav
        )
    assert "<button" not in nav


@pytest.mark.parametrize("key", TABS)
def test_current_tab_link_has_aria_current(key):
    tenant = TenantFactory(schema_name="public", slug=f"a116{key}", name="M")
    body = _get(tenant, f"?tab={key}")
    assert re.search(r'<nav class="ui-tabs[^"]*"', body)
    links = re.findall(r"<a ([^>]*)>", _nav(body))
    assert len(links) == len(TABS)
    assert all(re.search(r'class="[^"]*\bui-tab\b', a) for a in links)
    current = [a for a in links if 'aria-current="page"' in a]
    assert len(current) == 1
    assert f'href="?tab={key}"' in current[0]
    # без JS у ссылок нет ролей вкладок — их ставит скрипт
    assert not any('role="tab"' in a or "aria-selected" in a for a in links)

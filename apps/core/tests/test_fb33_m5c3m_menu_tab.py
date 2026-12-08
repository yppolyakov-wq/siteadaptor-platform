"""FB-33 M5c-4m (C3m): экран «Menü» открывается на вкладке из адреса `?tab=`.

План `docs/fb33-stack11-plan-2026-11-23.md` §2 C3m, §4 C3m, §8.1 L4. Вкладку выбирает
сервер (белый список `top`/`bottom`/`footer`, иначе `top`): `aria-current` ссылки вкладки и
`hidden` панелей — в разметке, без display-класса на панели (иначе `hidden` перебит).
Ст.22 22g: вкладки — ссылки `?tab=` в `<nav>`; tablist (`aria-selected`) строит скрипт.
Форма несёт `tab`, POST возвращает на ту же вкладку. Без параметра разметка вкладок —
как до правки (байт в байт).
"""

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory

from apps.core import views
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

TABS = ("top", "bottom", "footer")

# Разметка вкладок и открывающие теги панелей без параметра (de). Ст.22 22g: ссылки `?tab=`
# в `<nav>` (`aria-current` у текущей); связка вкладка ↔ панель — `id` ссылки и
# `aria-labelledby` панели, `role=tab`/`aria-controls`/`aria-selected` ставит скрипт.
BEFORE_TABS = (
    '<a class="ui-tab" href="?tab=top" id="menu-tab-top" data-tab="top" '
    'aria-current="page">Kopfzeile</a>\n'
    '    <a class="ui-tab" href="?tab=bottom" id="menu-tab-bottom" '
    'data-tab="bottom">Untere Leiste (Handy)</a>\n'
    '    <a class="ui-tab" href="?tab=footer" id="menu-tab-footer" data-tab="footer">Fußzeile</a>'
)
# Ст.22 22g (ревью): без JS панели — обычные блоки (`id` для `aria-controls`); `role=tabpanel`
# и `aria-labelledby` ставит скрипт вместе с tablist.
BEFORE_PANES = [
    '<div data-pane="top" id="menu-pane-top">',
    '<div data-pane="bottom" id="menu-pane-bottom" hidden>',
    '<div data-pane="footer" id="menu-pane-footer" hidden>',
]
MENU_TPL = "templates/tenant/site_menu.html"


def _src(rel=MENU_TPL):
    return (Path(settings.BASE_DIR) / rel).read_text(encoding="utf-8")


def _tabs_region(body):
    """Участок «Menü» от полосы вкладок до формы: голый `<script>` каркаса кабинета стоит
    раньше (`_base_dashboard.html`), разрез по первому `<script>` до «Menü» не доходит."""
    start = body.index("data-menu-tabs")
    return body[body.rindex("<", 0, start) : body.index('<form method="post" id="menu-form">')]


def _nav_open(body):
    m = re.search(r"<nav [^>]*data-menu-tabs[^>]*>", body)
    assert m, "нет <nav data-menu-tabs>"
    return m.group(0)


@pytest.fixture(autouse=True)
def _tenant_urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    settings.LANGUAGE_CODE = "de"


def _request(method, path, data=None, tenant=None):
    req = getattr(RequestFactory(), method)(path, data or {})
    SessionMiddleware(lambda r: None).process_request(req)
    MessageMiddleware(lambda r: None).process_request(req)
    req.user = SimpleNamespace(is_authenticated=True)
    req.tenant = tenant
    return req


def _get(tenant, query=""):
    from django.utils import translation

    with translation.override("de"):
        resp = views.menu_builder_view(
            _request("get", "/dashboard/site/menu/" + query, tenant=tenant)
        )
    assert resp.status_code == 200
    return resp.content.decode()


def _post(tenant, data):
    menus = {"top": {"items": []}, "bottom": {"items": []}}
    return views.menu_builder_view(
        _request("post", "/dashboard/site/menu/", {"menus_json": json.dumps(menus), **data}, tenant)
    )


def _tab_button(body, key):
    m = re.search(rf'<a [^>]*data-tab="{key}"[^>]*>', body)
    assert m, key
    return m.group(0)


def _pane(body, key):
    m = re.search(rf'<div[^>]*data-pane="{key}"[^>]*>', body)
    assert m, key
    return m.group(0)


def _selected(body):
    return [k for k in TABS if 'aria-current="page"' in _tab_button(body, k)]


def _open_panes(body):
    return [k for k in TABS if not re.search(r"\shidden(\s|>|=)", _pane(body, k))]


@pytest.mark.parametrize("key", TABS)
def test_menu_tab_from_address(key):
    tenant = TenantFactory(schema_name="public", slug=f"m5c3m{key}", name="M")
    body = _get(tenant, f"?tab={key}")
    assert _selected(body) == [key]
    assert _open_panes(body) == [key]
    # форма несёт выбранную вкладку
    assert f'<input type="hidden" name="tab" value="{key}"' in body


@pytest.mark.parametrize("junk", ["", "zzz", "Footer", "footer ", "<x>", "panel-body"])
def test_menu_tab_whitelist(junk):
    tenant = TenantFactory(schema_name="public", slug="m5c3mjunk", name="M")
    body = _get(tenant, "?" + "tab=" + junk)
    assert _selected(body) == ["top"]
    assert _open_panes(body) == ["top"]
    assert "<x>" not in body
    assert '<input type="hidden" name="tab" value="top"' in body
    resp = _post(tenant, {"tab": junk})
    assert resp.status_code == 302
    assert resp["Location"] == "/dashboard/site/menu/"


def test_menu_footer_tab_nojs():
    tenant = TenantFactory(schema_name="public", slug="m5c3mfoot", name="M")
    body = _get(tenant, "?tab=footer")
    assert 'aria-current="page"' in _tab_button(body, "footer")
    for k in ("top", "bottom"):
        assert "aria-current" not in _tab_button(body, k)
        assert f'href="?tab={k}"' in _tab_button(body, k)
        assert re.search(r"\shidden(\s|>)", _pane(body, k))
    footer = _pane(body, "footer")
    assert "hidden" not in footer
    # №25: на панели нет display-класса Tailwind, который перебил бы `hidden`
    for k in TABS:
        assert "class=" not in _pane(body, k)
    # без JS видна вводная подвала
    assert "Spalten mit Links unter der Website." in body


def test_default_tab_unchanged():
    tenant = TenantFactory(schema_name="public", slug="m5c3mdef", name="M")
    body = _get(tenant)
    assert BEFORE_TABS in body
    for tag in BEFORE_PANES:
        assert tag in body
    assert _get(tenant, "?tab=top").count(BEFORE_TABS) == 1


@pytest.mark.parametrize("key", ["bottom", "footer"])
def test_menu_post_redirect_keeps_tab(key):
    tenant = TenantFactory(schema_name="public", slug=f"m5c3mpost{key}", name="M")
    resp = _post(tenant, {"tab": key})
    assert resp.status_code == 302
    assert resp["Location"] == f"/dashboard/site/menu/?tab={key}"
    # битый payload тоже возвращает на вкладку
    bad = views.menu_builder_view(
        _request("post", "/dashboard/site/menu/", {"menus_json": "{x", "tab": key}, tenant)
    )
    assert bad["Location"] == f"/dashboard/site/menu/?tab={key}"


def test_menu_post_top_redirect_as_before():
    tenant = TenantFactory(schema_name="public", slug="m5c3mposttop", name="M")
    assert _post(tenant, {"tab": "top"})["Location"] == "/dashboard/site/menu/"
    assert _post(tenant, {})["Location"] == "/dashboard/site/menu/"


def test_js_takes_initial_tab_from_dom_and_syncs_hidden_field():
    """Замок НАЛИЧИЯ строк в скрипте (не поведения): поведение — стенд
    `scripts/fb33_m5c3m_menu_tab_stand.py` (клик, «Save», адрес `?tab=`)."""
    src = _src()
    assert 'var tab = "top"' not in src
    assert '[data-tab][aria-selected="true"]' in src
    assert 'getElementById("menu-tab")' in src


# --- Ревью C3m (django-reviewer + a11y-architect, 2026-11-23) ---


@pytest.mark.parametrize("key", TABS)
def test_tabs_aria_linked_to_panes(key):
    """Ст.22 22g: на сервере — `<nav>` ссылок (`id`) и панели (`id`) без ролей вкладок; скрипт
    переносит ссылки в `div role=tablist` (у `nav` роль снимала бы ориентир навигации), ставит
    `aria-controls`, панели — `role=tabpanel`, `aria-labelledby` на `id` ссылки."""
    tenant = TenantFactory(schema_name="public", slug=f"m5c3maria{key}", name="M")
    body = _get(tenant, f"?tab={key}")
    btn, pane = _tab_button(body, key), _pane(body, key)
    assert f'id="menu-tab-{key}"' in btn
    assert f'id="menu-pane-{key}"' in pane
    assert "role=" not in pane and "aria-labelledby" not in pane
    assert "role=" not in _nav_open(body)
    region = _tabs_region(body)
    for bad in ('role="tablist"', 'role="tab"', "aria-selected", "<noscript>", "<button"):
        assert bad not in region, bad
    src = _src()
    assert 'document.createElement("div")' in src and 'setAttribute("role", "tablist")' in src
    assert '"menu-pane-" + a.dataset.tab' in src
    assert 'setAttribute("role", "tabpanel")' in src
    assert 'setAttribute("aria-labelledby", a.id)' in src


def test_upgrade_runs_before_initial_tab_is_read():
    """Порядок инициализации: tablist строится раньше, чем скрипт читает выбранную вкладку."""
    src = _src()
    assert src.index('setAttribute("role", "tablist")') < src.index(
        '[data-tab][aria-selected="true"]'
    )


def test_tab_space_address_and_panel_focus():
    """Ревью 22g (L): Space выбирает вкладку; выбор пишет `?tab=` в адрес (`replaceState`,
    прочие параметры остаются); панель без фокусируемого начала — в порядке Tab."""
    src = _src()
    assert 'e.key === " "' in src
    assert "history.replaceState" in src and 'searchParams.set("tab", tab)' in src
    assert 'p.setAttribute("tabindex", "0")' in src


def test_no_dead_menu_tabs_context():
    src = _src("apps/core/views.py")
    assert '"menu_tabs"' not in src


def test_hidden_flex_nodes_have_hidden_rule():
    """`data-fold-tools` и `#bottom-preview` несут `hidden` вместе с классом `flex` — утилита
    перебивает `[hidden]` Tailwind; правило `[hidden]` для них задаёт `static/src/app.css`."""
    css = _src("static/src/app.css")
    assert "[data-fold-tools][hidden]" in css
    assert "[data-bottom-preview][hidden]" in css

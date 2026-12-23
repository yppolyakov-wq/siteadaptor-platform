"""FB-34.3: вид шапки «Menü-Knopf» — видимая строка разделов, кнопка и выезжающая панель.

Инструкция владельца 2026-12-23 (`docs/fb34-designs-structures-2026-12-23.md` §6.3): строка и панель —
из одних данных `resolve_menu`, без JS всё — обычные ссылки, прежние виды шапки не меняются.
"""

import re

import pytest
from django.template.loader import render_to_string

from apps.catalog.models import Category, Product
from apps.tenants import menu, siteconfig
from apps.tenants.tests.factories import TenantFactory

STYLE = "panel"


def _items(*rows):
    return [
        {
            "label": label,
            "url": url,
            "icon": "",
            "image": "",
            "desc": "",
            "layout": "list",
            "has_images": False,
            "children": [
                {
                    "label": c,
                    "url": f"{url or '/'}{c.lower()}/",
                    "icon": "",
                    "image": "",
                    "children": [],
                }
                for c in children
            ],
        }
        for label, url, children in rows
    ]


def test_style_is_known_and_survives_normalize():
    assert STYLE in siteconfig.NAV_STYLES
    assert siteconfig.NAV_STYLES[0] == "classic"  # действующие сайты сами не меняются
    cfg = siteconfig.normalize({"menus": {"top": {"style": STYLE, "items": []}}})
    assert cfg["menus"]["top"]["style"] == STYLE


def test_current_section_is_the_closest_match():
    items = _items(
        ("Start", "/", []),
        ("Sortiment", "/sortiment/", ["Licht"]),
        ("Licht", "/sortiment/licht/", []),
    )
    state = lambda path: [i["current"] for i in menu.mark_current(items, path)]  # noqa: E731
    assert state("/") == ["page", "", ""]
    assert state("/sortiment/") == ["", "page", ""]
    assert state("/sortiment/licht/") == ["", "", "page"]
    assert state("/sortiment/licht/lampe/") == ["", "", "true"]
    assert state("/warenkorb/") == ["", "", ""]


def test_row_is_short_and_always_carries_the_current_section():
    items = _items(*[(f"S{i}", f"/s{i}/", []) for i in range(9)])
    row = menu.panel_row(menu.mark_current(items, "/s8/"))
    assert len(row) == menu.PANEL_ROW_MAX
    assert row[-1]["label"] == "S8"


@pytest.mark.django_db
def test_sections_carry_numbers_of_their_branch_in_constant_queries(django_assert_max_num_queries):
    tenant = TenantFactory(business_type="retail")
    root = Category.objects.create(name={"de": "Licht"}, slug="licht", is_active=True)
    kid = Category.objects.create(name={"de": "Lampen"}, slug="lampen", parent=root, is_active=True)
    off = Category.objects.create(name={"de": "Alt"}, slug="alt", parent=root, is_active=False)
    for cat, active in ((root, True), (kid, True), (kid, True), (kid, False), (off, True)):
        Product.objects.create(name={"de": "P"}, category=cat, is_active=active, base_price=1)
    cfg = siteconfig.normalize(
        {
            "menus": {
                "top": {
                    "style": STYLE,
                    "items": [
                        {"type": "archetype", "target": "catalog", "label": "Sortiment"},
                        {"type": "category", "target": "licht", "label": "Licht", "auto": True},
                    ],
                }
            }
        }
    )
    with django_assert_max_num_queries(8):
        shop, light = menu.resolve_menu(tenant, "top", cfg, panel=True)
    # раздел «Sortiment» без своих подпунктов показывает живые категории
    assert [c["label"] for c in shop["children"]] == ["Licht"]
    assert shop["children"][0]["count"] == 3  # выключенные товар и ветка не считаются
    assert light["count"] == 3 and light["children"][0]["count"] == 2


@pytest.mark.django_db
def test_other_styles_get_the_same_tree_as_before():
    tenant = TenantFactory(business_type="retail")
    Category.objects.create(name={"de": "Licht"}, slug="licht", is_active=True)
    cfg = siteconfig.normalize(
        {"menus": {"top": {"items": [{"type": "archetype", "target": "catalog", "label": "S"}]}}}
    )
    (shop,) = menu.resolve_menu(tenant, "top", cfg)
    assert shop["children"] == [] and "count" not in shop


def _drawer(items, path="/"):
    items = menu.mark_current(items, path)
    ctx = {"storefront_menu": items, "storefront_menu_row": menu.panel_row(items)}
    return (
        render_to_string("storefront/menu/_row.html", ctx),
        render_to_string("storefront/menu/_drawer.html", ctx),
    )


def test_row_and_panel_are_links_without_js():
    row, drawer = _drawer(
        _items(("Tisch", "/tisch/", ["Becher"]), ("Sale", "/sale/", []), ("Mehr", None, ["Blog"])),
        "/tisch/",
    )
    assert re.search(r'href="/tisch/"[^>]*aria-current="page"', row)
    assert 'href="/sale/"' in row and "min-h-[44px]" in row
    assert drawer.count("<dialog") == 1 and "target:block" in drawer  # без JS открывает :target
    assert 'aria-labelledby="sf-menu-h"' in drawer and 'id="sf-menu-h"' in drawer
    assert (
        "Alles in" not in drawer and 'href="/tisch/becher/"' in drawer
    )  # «Alles in» — у категорий
    # подпункты стоят сразу за своим разделом: Tab идёт раздел → его содержимое
    assert drawer.index("Becher") < drawer.index("Sale")


def test_header_shows_button_and_row_only_in_this_style():
    base = open("templates/storefront/_base.html", encoding="utf-8").read()
    branch = base.split("{% elif style == 'panel' %}", 1)[1].split("{% else %}", 1)[0]
    assert 'href="#sf-menu"' in branch and "menu/_row.html" in branch
    icons = render_to_string("storefront/_header_icons.html", {"style": STYLE})
    assert "sf-nav-toggle" not in icons
    assert "sf-nav-toggle" in render_to_string(
        "storefront/_header_icons.html", {"style": "classic"}
    )


def test_every_place_that_offers_styles_offers_this_one():
    for path, mark in (
        ("templates/tenant/site_menu.html", '<option value="panel">'),
        ("templates/tenant/site_home.html", 'data-nav-style="panel"'),
        ("templates/tenant/setup/_step_menu.html", "st == 'panel'"),
    ):
        assert mark in open(path, encoding="utf-8").read(), path


def test_entry_without_address_is_text_and_never_points_at_the_panel():
    """Ревью a11y H1: ссылка `#sf-menu` внутри панели держала её открытой через `:target`."""
    items = _items(("Mehr", "/mehr/", ["Gruppe"]))
    group = items[0]["children"][0]
    group["url"], group["children"] = None, [{"label": "Tief", "url": None, "children": []}]
    _, drawer = _drawer(items)
    assert 'href="#sf-menu"' not in drawer
    assert re.search(r"<span[^>]*>\s*Tief</span>", drawer)


def test_bottom_bar_button_opens_the_panel_without_js():
    bar = [{"action": "menu", "icon": "☰", "label": "Menü"}]
    ctx = {"storefront_bottom_nav": bar, "storefront_nav_style": STYLE}
    html = render_to_string("storefront/_action_bar.html", ctx)
    assert 'href="#sf-menu" data-sf-menu-open' in html and "<button" not in html
    ctx["storefront_nav_style"] = "classic"
    html = render_to_string("storefront/_action_bar.html", ctx)
    assert '<button type="button" data-open-site-menu aria-controls="sf-nav-mobile" aria-' in html


def test_anchor_query_and_segment_borders_of_the_current_section():
    """Ревью M1: `/#faq` — не главная, `/team` — не `/teamevent/`, группы акций различаются."""
    items = _items(
        ("FAQ", "/#faq", []), ("Team", "/team", []), ("A", "/x/?g=a", []), ("B", "/x/?g=b", [])
    )
    state = lambda path: [i["label"] for i in menu.mark_current(items, path) if i["current"]]  # noqa: E731
    assert state("/") == [] and state("/teamevent/") == [] and state("/x/") == []
    assert state("/team/anna/") == ["Team"] and state("/x/?g=b") == ["B"]


@pytest.mark.django_db
def test_hidden_catalog_stays_hidden_and_numbers_are_read_once(
    monkeypatch, django_assert_num_queries
):
    tenant = TenantFactory(business_type="retail")
    Category.objects.create(name={"de": "Licht"}, slug="licht", is_active=True)
    node = {"type": "archetype", "target": "catalog", "label": "S"}
    cfg = siteconfig.normalize({"menus": {"top": {"style": STYLE, "items": [node]}}})
    menu.resolve_menu(tenant, "top", cfg, panel=True)
    with django_assert_num_queries(0):
        assert menu.resolve_menu(tenant, "top", cfg, panel=True)
    monkeypatch.setattr("apps.core.storefront_profile.is_aktionen", lambda _t: True)
    assert menu.resolve_menu(tenant, "top", cfg, panel=True) == []


def test_all_entries_of_the_third_level_are_in_the_panel():
    items = _items(("Mehr", "/mehr/", ["Gruppe"]))
    items[0]["children"][0]["children"] = [
        {"label": f"T{i}", "url": f"/t{i}/", "children": []} for i in range(9)
    ]
    assert all(f'href="/t{i}/"' in _drawer(items)[1] for i in range(9))

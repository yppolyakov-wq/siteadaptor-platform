"""FB-34 срез D1: шапка дизайна «Katalog» — вид `shop` (строка о доставке, кнопка, большой поиск, разделы).

Макет — `docs/design/fb34-online-shop/A-katalog/`, план — `docs/fb34-designs-width-plan-2026-12-23.md` §14.
"""

from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

from apps.orders import shipping
from apps.orders.models import ShippingMethod
from apps.tenants import menu, siteconfig, sitetemplates

STYLE = "shop"


def _tenant(*methods, address="Ackerstraße 12, Düsseldorf"):
    # `_shipping_rows` — память способов на объекте бизнеса (`shipping._rows`)
    return SimpleNamespace(address=address, _shipping_rows=list(methods), schema_name="x")


def _carrier(**kw):
    return ShippingMethod(kind=ShippingMethod.KIND_CARRIER, active=True, **kw)


def _pickup(**kw):
    return ShippingMethod(kind=ShippingMethod.KIND_PICKUP, active=True, **kw)


@pytest.fixture
def rows(monkeypatch):
    monkeypatch.setattr(shipping, "_has_bulky", lambda: False)
    monkeypatch.setattr(shipping, "_rows", lambda tenant: tenant._shipping_rows)


def test_style_is_known_and_uses_the_panel():
    assert STYLE in siteconfig.NAV_STYLES and STYLE in siteconfig.PANEL_NAV_STYLES
    assert "panel" in siteconfig.PANEL_NAV_STYLES and "classic" not in siteconfig.PANEL_NAV_STYLES
    cfg = siteconfig.normalize({"menus": {"top": {"style": STYLE, "items": []}}})
    assert cfg["menus"]["top"]["style"] == STYLE


def test_line_names_price_and_free_threshold_of_the_only_method(rows):
    got = shipping.headline(_tenant(_carrier(fee_cents=390, free_from_cents=6000), _pickup()))
    assert got["shipping"] == {"fee": "3,90", "from": False, "free": "60"}
    assert got["pickup"] == "Ackerstraße 12, Düsseldorf"


def test_line_never_promises_what_does_not_hold_for_every_order(rows):
    """Порог одного из двух способов — не обещание магазина; цена по весу или зонам не называется."""
    two = _tenant(_carrier(fee_cents=390, free_from_cents=6000), _carrier(fee_cents=590))
    assert shipping.headline(two)["shipping"] == {"fee": "3,90", "from": True, "free": ""}
    assert shipping.headline(_tenant(_carrier(pricing="weight", fee_cents=390)))["shipping"] is None
    zones = ShippingMethod(
        kind=ShippingMethod.KIND_COURIER,
        active=True,
        fee_cents=390,
        zones=[{"plz": "42651", "fee_cents": 900}],
    )
    assert shipping.headline(_tenant(zones))["shipping"] is None
    assert shipping.headline(_tenant(_pickup()))["shipping"] is None


def test_conditions_turn_the_price_into_from_and_drop_free(rows, monkeypatch):
    """Ревью H1: «Versand kostenlos» при минимальной сумме, пределе веса или длины — ложное обещание."""
    for limit in ({"min_order_cents": 3000}, {"max_weight_g": 20000}, {"max_length_cm": 120}):
        assert shipping.headline(_tenant(_carrier(fee_cents=0, **limit)))["shipping"] is None
        got = shipping.headline(_tenant(_carrier(fee_cents=390, free_from_cents=6000, **limit)))
        assert got["shipping"] == {"fee": "3,90", "from": True, "free": ""}, limit
    monkeypatch.setattr(shipping, "_has_bulky", lambda: True)
    plain = _tenant(_carrier(fee_cents=390, free_from_cents=6000))
    assert shipping.headline(plain)["shipping"]["from"] is True
    bulky = _tenant(_carrier(fee_cents=390, free_from_cents=6000, bulky_ok=True))
    assert shipping.headline(bulky)["shipping"]["free"] == "60"


def test_city_courier_is_not_called_shipping(rows):
    courier = ShippingMethod(kind=ShippingMethod.KIND_COURIER, active=True, fee_cents=250)
    assert shipping.headline(_tenant(courier))["shipping"] is None


def test_address_lines_are_joined_with_commas(rows):
    tenant = _tenant(_pickup(), address="Hauptstr. 1\r\n42651  Solingen\n")
    assert shipping.headline(tenant)["pickup"] == "Hauptstr. 1, 42651 Solingen"


def test_offers_only_site_has_no_shipping_line(monkeypatch):
    from apps.core import context, modules, storefront_profile

    monkeypatch.setattr(modules, "is_module_active", lambda t, m: True)
    monkeypatch.setattr(storefront_profile, "is_aktionen", lambda t: True)
    assert context._header_facts(_tenant(_carrier(fee_cents=390))) == {}


def test_pickup_with_several_places_names_no_address(rows):
    many = _pickup(locations=[{"name": "A", "address": "Weg 1"}, {"name": "B", "address": "Weg 2"}])
    assert shipping.headline(_tenant(many))["pickup"] == ""
    one = _pickup(locations=[{"name": "A", "address": "Weg 1"}])
    assert shipping.headline(_tenant(one))["pickup"] == "Weg 1"
    assert shipping.headline(_tenant(_carrier(fee_cents=100)))["pickup"] == ""


def test_info_line_renders_only_known_facts():
    line = lambda **f: render_to_string("storefront/_header_info.html", {"facts": f})  # noqa: E731
    assert "data-sf-info" not in line(shipping=None, pickup="")
    html = line(shipping={"fee": "3,90", "from": False, "free": "60"}, pickup="Weg 1")
    assert "3,90" in html and "60" in html and "Weg 1" in html
    assert "60" not in line(shipping={"fee": "3,90", "from": True, "free": ""}, pickup="")


def test_header_has_a_search_field_and_no_second_search_icon():
    base = open("templates/storefront/_base.html", encoding="utf-8").read()
    branch = base.split("{% elif style == 'shop' %}", 1)[1].split("\n    {% else %}", 1)[0]
    assert "_header_search.html" in branch and "menu/_row.html" in branch
    ctx = {"style": STYLE, "storefront_search_url": "/sortiment/"}
    icons = render_to_string("storefront/_header_icons.html", ctx)
    assert "sf-hsearch" not in icons and "sf-nav-toggle" not in icons
    field = render_to_string("storefront/_header_search.html", ctx)
    assert 'role="search"' in field and 'name="q"' in field and "<label" in field
    assert "<form" not in render_to_string("storefront/_header_search.html", {})


def test_button_is_called_categories_only_when_the_menu_is_categories():
    cats = [{"kind": "category"}, {"kind": "category"}, {"kind": "category"}, {"kind": "action"}]
    assert menu.is_category_menu(cats) is True
    assert menu.is_category_menu(cats[:1] + [{"kind": "home"}, {"kind": "url"}]) is False
    assert menu.is_category_menu([]) is False


def test_every_place_that_offers_styles_offers_this_one():
    for path, mark in (
        ("templates/tenant/site_menu.html", '<option value="shop">'),
        ("templates/tenant/site_home.html", 'data-nav-style="shop"'),
        ("templates/tenant/setup/_step_menu.html", "st == 'shop'"),
    ):
        assert mark in open(path, encoding="utf-8").read(), path


def test_bottom_bar_button_opens_the_panel():
    bar = [{"action": "menu", "icon": "☰", "label": "Menü"}]
    ctx = {"storefront_bottom_nav": bar, "storefront_nav_style": STYLE}
    html = render_to_string("storefront/_action_bar.html", ctx)
    assert 'href="#sf-menu" data-sf-menu-open' in html and "<button" not in html


def test_look_katalog_brings_this_header():
    fam = sitetemplates.get_look_family("katalog")
    assert fam["nav_style"] == STYLE and fam["font"] == "manrope"
    assert fam["site_defaults"]["card_radius"] >= 20 and not fam["site_defaults"]["card_shadow"]
    assert sitetemplates.look_accent("online_shop", "katalog") == "#0d4f49"

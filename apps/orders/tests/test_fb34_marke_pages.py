"""FB-34, дизайн «Marke»: паспорт вещи, мастерская, имя марки в подвале — только у него."""

import re
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

from apps.catalog.tests.factories import ProductFactory
from apps.orders.tests.test_fb34_katalog_pages import _detail, _t
from apps.orders.tests.test_fb34_lookbook_pages import _coat
from apps.promotions import public_views as storefront
from apps.promotions.tests.test_promo_cart import _req
from apps.tenants import sitetemplates
from apps.tenants.templatetags.siteui import wordmark_width

pytestmark = pytest.mark.django_db
MARKE = {"design": {"look": "marke"}}
OTHER = {"design": {"look": "katalog"}}


@pytest.fixture(autouse=True)
def _urls(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _bag(**kw):
    data = {
        "name": {"de": "Kontor"},
        "base_price": D("289.00"),
        "material": "Rind, pflanzlich gegerbt",
        "facts": "Garn | Leinen, gewachst",
    }
    return ProductFactory(**{**data, **kw})


def test_look_bundle_and_composition_are_registered():
    assert sitetemplates.is_shop_page(MARKE)
    bundle = next(b for b in sitetemplates.BUNDLES if b["key"] == "marke")
    assert bundle["look"] == bundle["composition"] == "marke"
    for kind in sitetemplates.ARCHETYPE_LOOK_ACCENTS:
        assert sitetemplates.look_accent(kind, "marke").startswith("#")


def test_passport_joins_facts_and_material_once():
    bag = _bag()
    body = _detail(bag, MARKE)
    assert body.count("data-mk-passport") == 1 and "data-product-facts" not in body
    assert body.count("Rind, pflanzlich gegerbt") == 1 and body.count("Leinen, gewachst") == 1
    other = _detail(bag, OTHER)
    assert "data-mk-passport" not in other and "data-product-facts" in other


def test_no_empty_passport():
    assert "data-mk-passport" not in _detail(_bag(material="", facts=""), MARKE)


def test_catalog_shows_sections_as_text_links_only_here():
    _coat(slug="taschen")
    for look, there in ((MARKE, True), (OTHER, False)):
        req = _req(path="/sortiment/", tenant=_t(config=look))
        body = storefront.product_list(req).content.decode()
        assert ("data-lb-chips" in body) is there


def _steps(look, **site):
    ctx = {
        "site": {"process": [{"title": "Nähen", "text": "Mit zwei Nadeln"}], **site},
        "section_row": {"style": ""},
        "storefront_look": look,
    }
    return render_to_string("storefront/sections/_process.html", ctx)


def test_workshop_block_takes_the_first_gallery_photo():
    body = _steps("marke", gallery=[{"url": "/media/w.jpg", "alt": {"de": "Werkbank"}}])
    assert "data-mk-steps" in body and '"/media/w.jpg"' in body and "<ol" in body
    assert 'alt="Werkbank"' in body  # подпись — словарь по языкам, не строка
    empty = _steps("marke", gallery=[{"url": "/media/w.jpg", "alt": {"de": "", "en": ""}}])
    assert 'alt=""' in empty
    assert "<img" not in _steps("marke") and "Nähen" in _steps("marke")
    assert "data-mk-steps" not in _steps("katalog")


def test_small_text_on_sky_and_dark_focus_are_readable():
    """Ревью a11y: мелкий текст на небесном ≥ 4,5:1; кольцо фокуса чата в тёмной теме не перебито."""
    css = (Path(__file__).resolve().parents[3] / "static/src/app.css").read_text(encoding="utf-8")
    start = css.index("дизайн «Marke»")
    block = css[start : css.index("/* FB-34.21: дизайн пекарни", start)]

    def lum(code):
        rgb = [int(code[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    sky = lum(re.search(r"--mk-sky: (#\w{6})", block)[1])
    small = re.findall(r'summary"\].*?\{ color: (#\w{6}); \}', block)
    assert len(small) == 4
    assert all((sky + 0.05) / (lum(c) + 0.05) >= 4.5 for c in small), small
    ring = [ln for ln in block.splitlines() if "box-shadow: inset 0 0 0 1.5px" in ln]
    assert ring and not re.search(r":is\([^)]*#sf-menu-open", ring[0])


@pytest.mark.parametrize("name,there", [("Nahtwerk", True), ("", False), ("x" * 25, False)])
def test_wordmark_is_decoration_and_skips_long_names(name, there):
    ctx = {"request": SimpleNamespace(tenant=SimpleNamespace(name=name))}
    body = render_to_string("storefront/marke/_wordmark.html", ctx)
    assert ("data-mk-word" in body) is there
    assert not there or 'aria-hidden="true"' in body


def _marke_css() -> str:
    css = (Path(__file__).resolve().parents[3] / "static/src/app.css").read_text(encoding="utf-8")
    start = css.index("дизайн «Marke»")
    return css[start : css.index("/* FB-34", start)]  # до следующего дизайна


def test_staggered_home_grid_only_in_the_bundle_layout():
    """Лента, список, другие колонки, «полные ряды» и узкая секция — без сдвигов."""
    rules = [ln for ln in _marke_css().splitlines() if '[data-grid="products"]' in ln and "{" in ln]
    assert rules
    for rule in rules:
        assert '[data-sf-cols="1/2/2"][data-sf-tail="trim"]' in rule
        assert ':not([class*="md:w-"] *)' in rule


def test_wordmark_width_is_fixed_for_any_letters():
    ctx = {"request": SimpleNamespace(tenant=SimpleNamespace(name="MODEHAUS WIMMER GMBH"))}
    body = render_to_string("storefront/marke/_wordmark.html", ctx)
    width = re.search(r'viewBox="0 0 (\d+) 74"', body).group(1)
    assert f'textLength="{width}"' in body and int(width) > wordmark_width("modehaus wimmer gmbh")


def test_owner_choice_of_process_view_wins():
    ctx = {
        "site": {"process": [{"title": "Nähen", "text": "x"}]},
        "section_row": {"style": "timeline"},
        "storefront_look": "marke",
    }
    assert "data-mk-steps" not in render_to_string("storefront/sections/_process.html", ctx)


@pytest.mark.parametrize("layout", ["", "tabs", "breit"])
def test_facts_and_material_once_in_every_layout(layout):
    bag = _bag(condition="ausstellung", condition_note="Kratzer am Boden")
    config = {**MARKE, "product_detail": {"layout": layout}} if layout else MARKE
    body = _detail(bag, config)
    for text in ("Rind, pflanzlich gegerbt", "Leinen, gewachst", "Kratzer am Boden"):
        assert body.count(text) == 1, text

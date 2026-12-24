"""FB-34 срез D3: главная дизайна «Katalog» — мозаика с фото, обещания плитками, рубрики с подписью на фото."""

from decimal import Decimal

import pytest
from django.template.loader import render_to_string

from apps.catalog.models import Category, Combo
from apps.catalog.tests.factories import ProductFactory
from apps.tenants import siteconfig
from apps.tenants.templatetags import siteui
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

IMG = [{"url": "/media/x.jpg"}]


def _tiles(tenant=None, **site):
    tenant = tenant or TenantFactory(schema_name="public", disabled_modules=[])
    out = siteui.hero_mosaik({"tenant": tenant, "site": site, "lead": {"title": "Zuhause"}})
    return {t["kind"]: t for t in out["tiles"]}, out


def test_new_views_are_registered():
    assert "mosaik" in siteconfig.HERO_STYLES
    assert "kacheln" in siteconfig.SECTION_STYLES["usp_bar"]
    assert "schild" in siteconfig.SECTION_STYLES["categories"]
    for key in ("mosaik", "kacheln", "schild"):
        assert key in siteconfig.SECTION_STYLE_LABELS or key in dict(siteconfig.HERO_STYLE_LABELS)


def test_empty_shop_shows_only_the_brand_tile():
    tiles, out = _tiles()
    assert tiles == {}
    html = render_to_string("storefront/sections/_hero_mosaik.html", out)
    assert "<h1" in html and "Zuhause" in html


def test_tiles_come_from_goods_with_a_photo():
    cat = Category.objects.create(slug="duft", name={"de": "Duft"}, images=IMG)
    ProductFactory(images=[], category=cat)
    p = ProductFactory(images=IMG, base_price=Decimal("18.00"), category=cat)
    Combo.objects.create(name="Set Tisch", price=Decimal("62.00"), images=IMG)
    tiles, out = _tiles()
    assert tiles["product"]["obj"].pk == p.pk and tiles["product"]["price"] == Decimal("18.00")
    assert tiles["category"]["count"] == 2
    assert tiles["combo"]["obj"].name == "Set Tisch"
    html = render_to_string("storefront/sections/_hero_mosaik.html", out)
    assert html.count("data-mosaik=") == 4
    assert "18,00" in html or "18.00" in html


def test_free_choice_set_without_price_is_not_shown_for_zero_euro():
    Combo.objects.create(name="Frei", price=Decimal("0"), free_pool=True, images=IMG)
    tiles, _ = _tiles()
    assert "combo" not in tiles


def test_broken_tile_does_not_break_the_page(monkeypatch, caplog):
    monkeypatch.setattr(siteui, "_mosaik_product", lambda: 1 / 0)
    ProductFactory(images=IMG)
    tiles, _ = _tiles()
    assert "product" not in tiles
    assert "mosaik" in caplog.text  # плитка выпала не молча


def test_promises_as_tiles_carry_icon_and_text():
    site = {"usp_bar": [{"icon": "shipping", "label": "Versand", "text": "ab 60 € frei"}]}
    ctx = {"site": site, "section_row": {"style": "kacheln"}}
    html = render_to_string("storefront/sections/_usp_bar.html", ctx)
    assert "data-usp-tiles" in html and "<svg" in html and "ab 60 € frei" in html


def test_category_label_on_photo_and_plain_tile_without_photo():
    c = Category.objects.create(slug="bad", name={"de": "Bad"}, images=IMG)
    tpl = "storefront/_category_tile.html"
    assert "data-cat-schild" in render_to_string(tpl, {"c": c, "cat_schild": True})
    assert "data-cat-schild" not in render_to_string(tpl, {"c": c})
    c.images = []
    assert "data-cat-schild" not in render_to_string(tpl, {"c": c, "cat_schild": True})


def test_collections_with_goods_become_chips_above_the_products():
    from apps.collections.models import Collection

    full = Collection.objects.create(name="Zum Verschenken", slug="geschenke")
    Collection.objects.create(name="Leer", slug="leer")
    full.products.add(ProductFactory())
    assert siteui.home_collection_chips() == [
        {"slug": "geschenke", "label": "Zum Verschenken", "lookbook": False}
    ]

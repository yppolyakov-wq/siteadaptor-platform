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


def _promo(**kw):
    from apps.promotions.tests.factories import PromotionFactory

    return PromotionFactory(status="active", **kw)


def _render(out):
    return render_to_string("storefront/sections/_hero_mosaik.html", out)


def test_hidden_discount_stays_hidden_on_the_first_screen():
    p = ProductFactory(images=IMG, base_price=Decimal("20.00"))
    _promo(product=p, price_override=Decimal("10.00"), discount_style="mystery")
    tiles, out = _tiles()
    assert tiles["deal"]["percent"] == "" and tiles["deal"]["lowest"] is None
    assert "50 %" not in _render(out)


def test_percent_comes_with_the_lowest_price_of_30_days(monkeypatch):
    """§ 11 PAngV: объявили снижение — рядом цена сравнения."""
    p = ProductFactory(images=IMG, base_price=Decimal("20.00"))
    from apps.promotions.models import Promotion

    monkeypatch.setattr(Promotion, "prior_lowest_price", Decimal("16.00"))
    _promo(product=p, price_override=Decimal("10.00"))
    tiles, out = _tiles()
    assert tiles["deal"]["percent"]
    assert tiles["deal"]["lowest"] == Decimal("16.00")
    assert "16" in _render(out).split('data-mosaik="deal"')[1].split("</a>")[0]


def test_promo_price_keeps_its_own_base_price():
    """§ 4 PAngV: базовая цена считается от показанной (акционной) цены."""
    p = ProductFactory(
        images=IMG, base_price=Decimal("8.00"), unit="g", content_amount=Decimal("250")
    )
    _promo(product=p, price_override=Decimal("6.00"))
    tiles, _ = _tiles()
    assert tiles["product"]["price"] == Decimal("6.00")
    assert tiles["product"]["base"][0] == Decimal("24.00")


def test_set_name_is_translated():
    from django.utils import translation

    Combo.objects.create(name="Set Tisch", name_i18n={"en": "Table set"}, price=62, images=IMG)
    with translation.override("en"):
        assert "Table set" in _render(_tiles()[1])


def test_banner_link_needs_its_own_label():
    tenant = TenantFactory(schema_name="public", disabled_modules=[])
    ctx = {"tenant": tenant, "site": {}, "lead": {"title": "A", "href": "/p/x/"}}
    out = siteui.hero_mosaik(ctx)
    assert out["cta_url"] == "" and "data-hero-cta" not in _render(out)
    ctx["lead"]["button_label"] = "Zur Aktion"
    assert siteui.hero_mosaik(ctx)["cta_url"] == "/p/x/"

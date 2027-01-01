"""FB-34 F: страницы магазина дизайна «Klassik» — свои блоки только у него, остальным разметка прежняя."""

import re
from decimal import Decimal as D

import pytest
from django.template.loader import render_to_string

from apps.catalog.models import Category, ModifierGroup
from apps.catalog.tests.factories import ProductFactory
from apps.core.tests.test_fb33_m6a2_support import text_block
from apps.orders import public_views
from apps.orders.tests.test_fb34_katalog_pages import _detail, _t
from apps.promotions import public_views as storefront
from apps.promotions.tests.test_promo_cart import _req
from apps.tenants import siteconfig, sitetemplates

pytestmark = pytest.mark.django_db
KLASSIK = {"design": {"look": "klassik"}}
OTHER = {"design": {"look": "nobel"}}


@pytest.fixture(autouse=True)
def _urls(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _shirt(**kw):
    cat = Category.objects.create(slug="hemden", name={"de": "Hemden"})
    data = {
        "category": cat,
        "name": {"de": "Leinenhemd"},
        "description": {"de": "Leichtes Leinen."},
        "material": "100 % Leinen",
        "base_price": D("79.00"),
    }
    return ProductFactory(**{**data, **kw})


def _alteration(product, *, n=1, minimum=0):
    group = ModifierGroup.objects.create(
        product=product, name="Schneiderei", min_select=minimum, max_select=1
    )
    for i in range(n):
        group.options.create(label=f"Ärmel {i}", price_delta=D("12.00"))
    return group


def test_shop_pages_belong_to_the_shop_looks_only():
    assert sitetemplates.is_shop_page(KLASSIK)
    assert sitetemplates.is_shop_page({"design": {"look": "katalog"}})
    assert sitetemplates.SHOP_PAGE_LOOKS == (
        "katalog",
        "klassik",
        "lookbook",
        "marke",
        "outlet",
        "hofladen",
        "berater",
    )
    assert not sitetemplates.is_shop_page(OTHER)
    assert not sitetemplates.is_shop_page({})


def test_product_columns_keep_every_section_once():
    shirt = _shirt()
    html = _detail(shirt, KLASSIK)
    columns = html.index("data-kl-columns")
    assert "Leichtes Leinen." in html[columns:]
    assert "100 % Leinen" in html[columns:]
    for key in ("product_description", "product_info", "product_reviews"):
        assert html.count(f'data-sf-section="{key}"') == 1, key
    assert "data-kl-columns" not in _detail(shirt, OTHER)


def test_price_keeps_the_legal_line():
    assert re.search(r"inkl\.? MwSt|incl\. VAT|VAT", _detail(_shirt(), KLASSIK))


def test_single_free_extra_is_a_checkbox_with_the_same_field_name():
    p = _shirt()
    _alteration(p)
    html = _detail(p, KLASSIK)
    assert re.search(r'<input type="checkbox" name="mod"', html)
    assert 'select name="mod"' not in html
    assert 'select name="mod"' in _detail(p, OTHER)


def test_required_or_real_choice_stays_a_select():
    p = _shirt()
    group = _alteration(p, n=2)
    assert 'select name="mod"' in _detail(p, KLASSIK)
    group.options.last().delete()
    group.min_select = 1
    group.save()
    assert 'select name="mod"' in _detail(p, KLASSIK)


def test_checkbox_extra_reaches_the_cart_price():
    p = _shirt()
    option = _alteration(p).options.get()
    req = _req(path="/warenkorb/preis/", tenant=_t(config=KLASSIK))
    req.GET = req.GET.copy()
    req.GET.update({"product": str(p.pk), "qty": "1", "mod": str(option.pk)})
    assert b"91,00" in public_views.cart_price(req).content.replace(b".", b",")


def test_card_names_the_material_only_here():
    p = _shirt()
    tpl = "storefront/cards/_product_katalog.html"
    assert "100 % Leinen" in render_to_string(tpl, {"p": p, "storefront_look": "klassik"})
    assert "100 % Leinen" not in render_to_string(tpl, {"p": p, "storefront_look": "katalog"})


def test_department_tile_says_name_text_and_where_it_leads():
    c = Category.objects.create(
        slug="herren",
        name={"de": "Herren"},
        description={"de": "<p>Anzüge und Hemden</p>"},
        images=[{"url": "/media/h.jpg"}],
    )
    tpl = "storefront/_category_tile.html"
    html = render_to_string(tpl, {"c": c, "storefront_look": "klassik"})
    assert "data-kl-cat" in html and "Herren" in html and "Anzüge und Hemden" in html
    assert "&lt;p&gt;" not in html
    assert "data-kl-cat" not in render_to_string(tpl, {"c": c, "storefront_look": "nobel"})


def test_category_page_has_a_plain_heading_and_the_list_in_the_column():
    top = Category.objects.create(slug="herren", name={"de": "Herren"})
    Category.objects.create(slug="hemden", name={"de": "Hemden"}, parent=top)
    ProductFactory(category=top)
    for look, plain in (("klassik", True), ("nobel", False)):
        cfg = siteconfig.set_page_template(
            {"design": {"look": look}}, "category_page_style", "navigator"
        )
        req = _req(path="/sortiment/herren/", tenant=_t(config=cfg))
        html = storefront.product_list(req, slug="herren").content.decode()
        assert (re.search(r"<h1[^>]*>Herren</h1>", html) is not None) is plain
        aside = re.search(r"<aside data-cat-side>.*?</aside>", html, re.S).group(0)
        assert "Hemden" in aside


def test_department_link_is_found_by_the_word_on_screen():
    """Ревью a11y: голосовая команда «Ansehen» обязана найти ссылку раздела."""
    c = Category.objects.create(
        slug="damen", name={"de": "Damen"}, images=[{"url": "/media/d.jpg"}]
    )
    html = render_to_string("storefront/klassik/_category.html", {"c": c})
    assert "data-kl-link" in html
    assert 'aria-hidden="true"' not in html


def test_own_block_above_the_reviews_stays_above_them():
    """Ревью M1: блок владельца «перед отзывами» уезжал под колонку отзывов."""
    rows = [text_block("pflege1", "Pflegehinweise"), {"key": "reviews", "enabled": True}]
    cfg = {**KLASSIK, "page_blocks": {"product_detail": rows}}
    html = _detail(_shirt(), siteconfig.normalize(cfg))
    assert html.count('data-sf-section="product_reviews"') == 1
    assert html.index("Pflegehinweise") < html.index('data-sf-section="product_reviews"')


def test_department_photo_keeps_the_owners_height():
    """Ревью M4: высота фото из Студии молча не действовала."""
    c = Category.objects.create(
        slug="schuhe", name={"de": "Schuhe"}, images=[{"url": "/media/s.jpg"}]
    )
    ctx = {"c": c, "storefront_look": "klassik"}
    html = render_to_string("storefront/_category_tile.html", {**ctx, "cat_img_h": 220})
    assert "data-kl-cat" in html and "height: 220px" in html and "aspect-" not in html
    assert "aspect-" in render_to_string("storefront/_category_tile.html", ctx)


def test_legal_product_data_stays_on_page_and_card():
    p = _shirt(
        material="", unit="g", content_amount=D("500"), base_price=D("5.00"), allergens=["eier"]
    )
    label = str(p.allergen_labels[0])
    unit_price = str(p.grundpreis["price"] if isinstance(p.grundpreis, dict) else p.grundpreis)
    assert unit_price and unit_price != "None"
    html = _detail(p, KLASSIK)
    assert label in html and "10,00" in html.replace("10.00", "10,00")
    card = render_to_string(
        "storefront/cards/_product_katalog.html", {"p": p, "storefront_look": "klassik"}
    )
    assert label in card and "10,00" in card.replace("10.00", "10,00")

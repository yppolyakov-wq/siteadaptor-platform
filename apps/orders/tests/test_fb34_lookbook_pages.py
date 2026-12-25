"""FB-34, дизайн «Lookbook»: свои блоки — только у него, остальным дизайнам разметка прежняя."""

import re
from decimal import Decimal as D

import pytest
from django.db import connection
from django.template.loader import render_to_string
from django.test.utils import CaptureQueriesContext

from apps.catalog.models import Category, ProductVariant
from apps.catalog.tests.factories import ProductFactory
from apps.catalog.wegweiser import menu_goods
from apps.collections import scene
from apps.collections.models import Collection
from apps.orders.tests.test_fb34_katalog_pages import _detail, _t
from apps.promotions import public_views as storefront
from apps.promotions.tests.test_promo_cart import _req
from apps.tenants import menu, sitetemplates

pytestmark = pytest.mark.django_db
LOOKBOOK = {"design": {"look": "lookbook"}}
OTHER = {"design": {"look": "nobel"}}
CARD = "storefront/cards/_product_katalog.html"


@pytest.fixture(autouse=True)
def _urls(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _coat(slug="maentel", **kw):
    cat, _new = Category.objects.get_or_create(slug=slug, defaults={"name": {"de": slug.title()}})
    data = {
        "category": cat,
        "name": {"de": "Wollmantel"},
        "material": "90 % Wolle",
        "base_price": D("189.00"),
        "images": [{"url": "/media/m.jpg"}, {"url": "/media/m2.jpg"}],
    }
    return ProductFactory(**{**data, **kw})


def _sizes(product, sizes, *, price=D("189.00"), color="Rosa"):
    for i, s in enumerate(sizes):
        ProductVariant.objects.create(
            product=product, label=f"{color} {s}", size=s, color=color, price=price, sort_order=i
        )
    return type(product).objects.get(pk=product.pk)


def _look(*products, slug="rosa", **kw):
    col = Collection.objects.create(
        name={"de": "Rosa"}, slug=slug, images=[{"url": "/media/look.jpg"}], **kw
    )
    col.products.set(products)
    return col


def test_card_names_the_size_range_only_here():
    p = _sizes(_coat(), ("XS", "S", "M"))
    assert p.card_sizes == "XS–M"
    assert "XS–M" in render_to_string(CARD, {"p": p, "storefront_look": "lookbook"})
    assert "XS–M" not in render_to_string(CARD, {"p": p, "storefront_look": "katalog"})
    assert _sizes(_coat(), ("180 cm",)).card_sizes == "180 cm"
    assert _coat().card_sizes == ""


def test_product_page_keeps_every_section_once_and_the_material_in_the_buy_column():
    p = _coat()
    html = _detail(p, LOOKBOOK)
    assert html.count('data-sf-section="product_info"') == 1
    assert html.index("90 % Wolle") < html.index('data-sf-section="product_reviews"')
    assert "data-lb-info" in html and "data-kt-story" not in html
    assert "data-lb-info" not in _detail(p, OTHER)
    assert "MwSt" in html


def test_look_of_the_product_comes_from_its_collection():
    coat, jeans = _coat(), _coat(slug="hosen", name={"de": "Jeans"})
    assert scene.of_product(coat) is None
    _look(coat, jeans)
    look = scene.of_product(coat)
    assert look["rows"][0]["p"] == coat and look["slug"] == "rosa"
    html = _detail(coat, LOOKBOOK)
    assert "data-lb-look" in html and "/media/look.jpg" in html
    assert "data-lb-look" not in _detail(coat, OTHER)


def test_switched_off_or_single_look_is_not_shown():
    coat = _coat()
    _look(coat)
    _look(coat, _coat(slug="hosen"), slug="alt", is_active=False)
    assert scene.of_product(coat) is None


def test_sum_of_the_look_is_named_only_when_it_is_certain():
    """«Ganzer Look · 268 €» обещает цену: разная цена размеров — суммы нет, ссылка остаётся."""
    coat = _sizes(_coat(), ("S", "M"))
    jeans = _coat(slug="hosen", base_price=D("79.00"))
    _look(coat, jeans)
    assert scene.of_product(coat)["look_total"] == D("268.00")
    ProductVariant.objects.filter(product=coat, size="M").update(price=D("199.00"))
    look = scene.of_product(type(coat).objects.get(pk=coat.pk))
    assert look["look_total"] is None
    html = render_to_string(
        "storefront/_scene.html", {"scene": look, "storefront_look": "lookbook"}
    )
    assert "data-lb-whole" in html and "/lookbook/rosa/" in html
    assert "data-lb-whole" not in render_to_string("storefront/_scene.html", {"scene": look})


def test_menu_shows_two_goods_without_a_query_per_section():
    for slug in ("kleider", "hosen", "maentel"):
        for i in range(3):
            _coat(slug=slug, name={"de": f"{slug} {i}"})
    with CaptureQueriesContext(
        connection,
    ) as one:
        menu_goods(["kleider"])
    with CaptureQueriesContext(connection) as three:
        goods = menu_goods(["kleider", "hosen", "maentel"])
    assert len(three) == len(one)
    assert {k: len(v) for k, v in goods.items()} == {"kleider": 2, "hosen": 2, "maentel": 2}
    assert all(p.menu_price == D("189.00") for p in goods["hosen"])


def test_menu_price_is_silent_where_the_law_wants_more_words():
    """Базовая цена и акция требуют приписок (PAngV) — в меню места нет, цену не пишем."""
    _coat(slug="tee", unit="g", content_amount=D("500"))
    assert menu_goods(["tee"])["tee"][0].menu_price is None


def test_section_with_children_keeps_its_children():
    _coat(slug="hosen")
    items = [
        {"label": "Hosen", "slug": "hosen", "children": []},
        {"label": "Alles", "slug": "alles", "children": [{"label": "x", "slug": "hosen"}]},
        {"label": "FAQ", "slug": "", "children": []},
    ]
    out = menu.with_goods(_t(config=LOOKBOOK), items)
    assert [bool(i.get("goods")) for i in out] == [True, False, False]


def test_catalog_sections_are_chips_with_the_current_one_marked():
    for slug in ("hosen", "maentel"):
        _coat(slug=slug)
    for look, here in (("lookbook", True), ("nobel", False)):
        tenant = _t(config={"design": {"look": look}})
        html = storefront.product_list(_req(path="/sortiment/hosen/", tenant=tenant), slug="hosen")
        html = html.content.decode()
        assert ("data-lb-chips" in html) is here
        if here:
            nav = re.search(r"<nav[^>]*data-lb-chips.*?</nav>", html, re.S).group(0)
            assert re.search(r'aria-current="page">Hosen<', nav) and nav.count("aria-current") == 1
            assert "Maentel" in nav and re.search(r"<h1[^>]*>Hosen</h1>", html)


def test_shop_pages_know_the_look():
    assert sitetemplates.is_shop_page(LOOKBOOK)
    bundle = next(b for b in sitetemplates.BUNDLES if b["key"] == "lookbook")
    assert bundle["look"] == "lookbook"


def test_home_has_arches_and_colours_only_here():
    p = _sizes(_coat(), ("S",))
    ProductVariant.objects.create(product=p, label="Beige S", size="S", color="Beige", price=D("1"))
    ProductVariant.objects.create(product=p, label="Xyz S", size="S", color="Xyz", price=D("1"))
    ctx = {"products_preview": [p], "site": {}, "section_row": {}, "request": _req(tenant=_t())}
    html = render_to_string(
        "storefront/sections/_products.html", {**ctx, "storefront_look": "lookbook"}
    )
    assert "data-lb-colors" in html and "?farbe=Rosa" in html and "farbe=Xyz" not in html
    assert "data-lb-colors" not in render_to_string(
        "storefront/sections/_products.html", {**ctx, "storefront_look": "nobel"}
    )


def test_goes_with_it_is_filled_from_the_whole_shop_only_here():
    """Бутик без подразделов: у единственного пальто раздел пуст — «Passt dazu» пропадал."""
    coat = _coat()
    _coat(slug="hosen", name={"de": "Jeans"})
    assert 'data-sf-section="product_related"' in _detail(coat, LOOKBOOK)
    assert 'data-sf-section="product_related"' not in _detail(coat, {"design": {"look": "klassik"}})


def test_look_stands_above_the_reviews():
    coat = _coat()
    _look(coat, _coat(slug="hosen"))
    html = _detail(coat, LOOKBOOK)
    assert html.index("data-lb-look") < html.index('data-sf-section="product_reviews"')

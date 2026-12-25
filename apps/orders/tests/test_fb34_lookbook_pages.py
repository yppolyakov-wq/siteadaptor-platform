"""FB-34, дизайн «Lookbook»: свои блоки — только у него, остальным дизайнам разметка прежняя."""

import re
from decimal import Decimal as D
from pathlib import Path

import pytest
from django.db import connection
from django.template.loader import render_to_string
from django.test.utils import CaptureQueriesContext
from django.utils import translation

from apps.catalog.models import Category, Product, ProductVariant
from apps.catalog.tests.factories import ProductFactory
from apps.catalog.wegweiser import menu_goods
from apps.collections import scene
from apps.collections.models import Collection
from apps.orders.tests.test_fb34_katalog_pages import _detail, _t
from apps.promotions import public_views as storefront
from apps.promotions.tests.test_promo_cart import _req
from apps.tenants import menu, sitetemplates
from apps.tenants.templatetags.siteui import home_colors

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


def _look(*products, slug="rosa", points=True, **kw):
    photo = {"url": "/media/look.jpg"}
    if points:
        photo["points"] = {str(products[0].pk): [40, 50]}
    col = Collection.objects.create(name="Rosa", slug=slug, images=[photo], **kw)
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


CSS = Path(__file__).resolve().parents[3] / "static/src/app.css"


def test_banner_without_a_photo_keeps_its_words_on_the_screen():
    """Ревью a11y H1: сдвиг на половину без фото уводил текст за край полосы."""
    rules = [r for r in CSS.read_text().splitlines() if '"lookbook"] [data-banner-block]' in r]
    shifted = [r for r in rules if "margin" in r or "padding: 0" in r]
    assert shifted and all('bg-cover[style*="background-image"]' in r for r in shifted)
    assert any('bg-cover:not([style*="background-image"])' in r for r in rules)


def test_new_links_have_a_visible_focus_in_the_dark():
    rule = next(
        r for r in CSS.read_text().splitlines() if r.startswith(".dark :is([data-sf-search]")
    )
    for part in ("[data-lb-hero] a", "[data-lb-colors] a", "[data-lb-whole]"):
        assert part in rule


def test_look_link_says_it_opens_a_page():
    """Ревью a11y M1: «Ganzer Look · 268 €» выглядел кнопкой покупки."""
    coat = _coat()
    _look(coat, _coat(slug="hosen", base_price=D("79.00")))
    ctx = {"scene": scene.of_product(coat), "storefront_look": "lookbook"}
    html = render_to_string("storefront/_scene.html", ctx)
    assert re.search(r"Ganzen Look ansehen · 268[.,]00 €", html)


def test_colour_names_follow_the_language():
    p = _sizes(_coat(), ("S",))
    ProductVariant.objects.create(product=p, label="Gelb S", size="S", color="Gelb", price=D("1"))
    ProductVariant.objects.filter(color="Rosa").update(color_i18n={"en": "Pink"})
    with translation.override("en"):
        assert {c["label"] for c in home_colors()} == {"Pink", "Gelb"}
        assert {c["value"] for c in home_colors()} == {"Rosa", "Gelb"}


def test_menu_does_not_read_the_whole_catalogue():
    """Ревью H1: срез стоял после предзагрузки — каждая страница поднимала весь каталог."""
    for i in range(9):
        _coat(slug="neu", name={"de": f"Neu {i}"})
    _coat(slug="alt", name={"de": "Alt"})
    Product.objects.filter(category__slug="alt").update(created_at="2020-01-01T00:00:00Z")
    with CaptureQueriesContext(connection) as ctx:
        goods = menu_goods(["neu", "alt"])
    assert len(goods["neu"]) == 2 and len(goods["alt"]) == 1  # старый раздел не вытеснен новым
    rows = [q["sql"] for q in ctx if 'FROM "catalog_product"' in q["sql"]]
    assert rows and all("ROW_NUMBER" in sql for sql in rows)


def test_menu_price_is_silent_for_variants_sold_by_weight():
    p = _sizes(_coat(slug="tee", unit="g", content_amount=D("500")), ("S",))
    assert p.active_variants[0].grundpreis
    assert menu_goods(["tee"])["tee"][0].menu_price is None


def test_sum_is_silent_when_the_look_is_longer_than_the_list():
    """Ревью H2: сумма восьми вещей из двадцати выдавалась за цену всего образа."""
    goods = [_coat(slug="hosen", name={"de": f"Hose {i}"}, base_price=D("10")) for i in range(9)]
    coat = _coat(base_price=D("10"))
    _look(goods[0], *goods[1:], coat)
    look = scene.of_product(coat)
    assert look["look_total"] is None
    assert look["rows"][0]["p"] == coat and len(look["rows"]) == scene.MAX_POINTS


def test_a_collection_without_points_is_not_a_look():
    """«Sale» с обложкой — не «So tragen wir es»."""
    coat = _coat()
    _look(coat, _coat(slug="hosen"), points=False)
    assert scene.of_product(coat) is None


def test_look_hides_together_with_the_other_goods():
    coat = _coat()
    _look(coat, _coat(slug="hosen"))
    hidden = {**LOOKBOOK, "product_detail": {"hidden": ["related"]}}
    assert "data-lb-look" in _detail(coat, LOOKBOOK)
    assert "data-lb-look" not in _detail(coat, hidden)


def test_chips_of_a_leaf_section_are_its_neighbours():
    root = Category.objects.create(slug="damen", name={"de": "Damen"})
    for slug in ("roecke", "blusen"):
        Category.objects.create(slug=slug, name={"de": slug.title()}, parent=root)
    _coat(slug="roecke")
    req = _req(path="/sortiment/roecke/", tenant=_t(config=LOOKBOOK))
    html = storefront.product_list(req, slug="roecke").content.decode()
    nav = re.search(r"<nav[^>]*data-lb-chips.*?</nav>", html, re.S).group(0)
    assert "Blusen" in nav and re.search(r'aria-current="page">Roecke<', nav)

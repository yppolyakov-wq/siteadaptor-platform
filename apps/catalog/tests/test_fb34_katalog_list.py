"""FB-34 срез D3: каталог дизайна «Katalog» — фишки с фото, фишки выбранного, плитка помощи."""

import re
from types import SimpleNamespace

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.test import RequestFactory
from django.utils import translation

from apps.catalog.models import Category
from apps.catalog.tests.factories import ProductFactory
from apps.core import grid_filler
from apps.promotions import public_views
from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


def _page(look="katalog", style="navigator", query=None, n=7, sub=True):
    top = Category.objects.create(slug="tisch", name={"de": "Tisch"})
    if sub:
        Category.objects.create(
            slug="becher", name={"de": "Becher"}, parent=top, images=[{"url": "/media/b.jpg"}]
        )
    for i in range(n):
        ProductFactory(category=top, brand="Alt" if i else "Neu")
    tenant = TenantFactory(
        schema_name="public",
        disabled_modules=["jobs"],
        site_config=siteconfig.set_page_template(
            {"design": {"look": look}}, "category_page_style", style
        ),
    )
    req = RequestFactory().get("/k/tisch/", query or {})
    req.tenant, req.session = tenant, SessionStore()
    with translation.override("de"):
        return public_views.product_list(req, slug="tisch").content.decode()


def test_subcategories_are_photo_chips_and_the_column_keeps_only_filters():
    html = _page()
    chips = re.search(r"<nav[^>]*data-photo-chips.*?</nav>", html, re.S).group(0)
    assert "Becher" in chips and "/media/b.jpg" in chips
    aside = re.search(r"<aside data-cat-side>.*?</aside>", html, re.S).group(0)
    assert "Becher" not in aside


def test_other_looks_keep_the_list_in_the_column():
    html = _page(look="")
    assert "data-photo-chips" not in html and "data-help-tile" not in html
    assert "Becher" in re.search(r"<aside data-cat-side>.*?</aside>", html, re.S).group(0)


def test_help_tile_stands_after_the_third_card_and_not_in_a_filtered_list():
    html = _page()
    assert html.count("data-help-tile") == 1
    before = html[: html.index("data-help-tile")]
    grid = before[before.rindex('data-grid="catalog"') :]
    assert len(set(re.findall(r'href="(/sortiment/tisch/[^"#?/]+)', grid))) == 3


def test_help_tile_needs_enough_goods_and_a_plain_list():
    tenant = SimpleNamespace(is_module_active=lambda m: False)
    assert grid_filler.help_tile("katalog", tenant, plain=False) is None
    assert grid_filler.help_tile("fokus", tenant) is None
    assert "data-help-tile" not in _page(n=5)


def test_help_tile_takes_the_place_of_a_product_so_rows_stay_full():
    """24 места на странице: 23 товара и плитка — а не 25 ячеек с обрывком ряда."""
    html = _page(n=30)
    grid = html[html.index('data-grid="catalog"') :]
    assert len(set(re.findall(r'href="(/sortiment/tisch/[^"#?/]+)', grid))) == 23


def test_chosen_collection_is_named_not_shown_by_its_code():
    pills = public_views._facet_pills(
        {"kollektion": "geschenke"},
        {"collection_chips": [{"slug": "geschenke", "label": "Zum Verschenken"}]},
        [],
    )
    assert [p["label"] for p in pills] == ["Zum Verschenken"]


def test_leaf_category_keeps_the_same_heading_and_path_back():
    html = _page(sub=False)
    assert "data-photo-chips" not in html
    assert re.search(r"<h1[^>]*>Tisch</h1>", html)


def test_brand_and_price_can_be_removed_one_by_one_and_all_at_once():
    html = _page(query={"marke": "Alt", "preis_bis": "500"})
    row = re.search(r"data-active-filters>.*?</div>", html, re.S).group(0)
    assert "Alt" in row and "bis 500" in row and "data-clear-filters" in row
    assert "∞" not in row
    assert "data-help-tile" not in html

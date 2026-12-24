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


def _page(look="katalog", style="navigator", query=None, n=7):
    top = Category.objects.create(slug="tisch", name={"de": "Tisch"})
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
    assert grid.count('data-card-form="katalog"') + grid.count("<h3") in (3, 6)


def test_help_tile_needs_enough_goods_and_a_plain_list():
    tenant = SimpleNamespace(is_module_active=lambda m: False)
    assert grid_filler.help_tile("katalog", tenant, 5) is None
    assert grid_filler.help_tile("katalog", tenant, 9, plain=False) is None
    assert grid_filler.help_tile("fokus", tenant, 9) is None


def test_brand_and_price_can_be_removed_one_by_one_and_all_at_once():
    html = _page(query={"marke": "Alt", "preis_bis": "500"})
    row = re.search(r"data-active-filters>.*?</div>", html, re.S).group(0)
    assert "Alt" in row and "bis 500" in row and "data-clear-filters" in row
    assert "∞" not in row
    assert "data-help-tile" not in html

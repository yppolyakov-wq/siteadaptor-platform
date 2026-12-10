"""FB-33 стопка 23, срез 23s (roadmap S14-E1-L6): ⚙ Студии на ключ самой страницы (обёртка
списка/детали) ведёт на настройки типа — `site_schema.settings_url` — и несёт `von` страницы,
с которой пришли, если это не образец типа; экран принимает этот `von` (`_page_path`)."""

from urllib.parse import parse_qs, urlsplit

import pytest

from apps.core import site_schema, window_links
from apps.core.site_schema_views import _page_path
from apps.core.tests.test_fb33_m4_window_links import _path, _req, _shop

pytestmark = pytest.mark.django_db


def _second_product_path(tenant) -> str:
    """Путь детали товара, который не образец типа «product», — существующая страница.
    Образец считается при двух товарах (ревью 23s: выбор образца не по порядку создания)."""
    from apps.catalog.models import Product
    from apps.catalog.tests.factories import ProductFactory

    ProductFactory()
    sample = _path(tenant, "product")
    urls = [p.get_absolute_url() for p in Product.objects.all()]
    assert sample in urls, (sample, urls)
    return next(u for u in urls if u != sample)


def test_settings_url_carries_von():
    url = site_schema.settings_url("product", von="/p/x/")
    assert parse_qs(urlsplit(url).query)["von"] == ["/p/x/"]
    assert "von=" not in site_schema.settings_url("product")


def test_page_key_gear_from_non_sample_page_keeps_von():
    tenant = _shop()
    path = _second_product_path(tenant)
    assert _page_path(tenant, path, "product") == path, "страница существует и видна"
    got = window_links.studio_settings_url(_req(tenant), path, "product_detail")
    assert got == site_schema.settings_url("product", von=path)
    assert parse_qs(urlsplit(got).query)["von"] == [path]


def test_page_key_gear_from_sample_page_has_no_von():
    tenant = _shop()
    got = window_links.studio_settings_url(_req(tenant), _path(tenant, "product"), "product_detail")
    assert got == site_schema.settings_url("product")
    assert "von=" not in got

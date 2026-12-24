"""FB-33 S3 (1.12): реестр медиа учитывает фото блоков.

Фото блока хранится строкой `data["url"]` (блоки «Bild», «Foto + Text», помнящее фото «Text»)
в `site_config["page_blocks"]` (все хосты) и в своей структуре объекта (`structure["rows"]`).
Без учёта медиатека считала такое фото свободным и давала удалить — блок оставался с битой
картинкой. Демо-картинки (`/medien/demo.svg`) и чужие адреса реестр не трогает.
"""

from types import SimpleNamespace

import pytest

from apps.catalog import images
from apps.core import media_registry
from apps.core.models import MediaAsset
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


def _tenant(page_blocks, **extra):
    return SimpleNamespace(site_config={"page_blocks": page_blocks, **extra})


def test_page_blocks_photo_is_used():
    tenant = _tenant(
        {
            "home": [
                {"id": "b1", "key": "image", "data": {"url": "/media/blocks/a.jpg"}},
                {"id": "b2", "key": "image_text", "data": {"url": "/media/blocks/b.jpg"}},
            ],
            "product:" + "0" * 32: [
                # «Foto + Text» → «Nur Text»: фото помнится и вернётся — тоже занято
                {"id": "b3", "key": "text", "data": {"title": "T", "url": "/media/blocks/c.jpg"}},
                {"id": "b4", "key": "image", "data": {"url": "/medien/demo.svg?kw=laden"}},
            ],
        }
    )
    used = media_registry.used_paths(tenant)
    assert {"blocks/a.jpg", "blocks/b.jpg", "blocks/c.jpg"} <= used
    assert not any("demo.svg" in p for p in used)


def test_delete_unused_refuses_block_photo(tmp_path, settings):
    settings.MEDIA_ROOT = str(tmp_path)
    asset = MediaAsset.objects.create(path="blocks/a.jpg", url="/media/blocks/a.jpg")
    blocks = {"home": [{"id": "b1", "key": "image", "data": {"url": asset.url}}]}
    TenantFactory(site_config={"page_blocks": blocks})  # 33f: занятость — по строке базы
    assert media_registry.delete_unused(asset) is False
    assert MediaAsset.objects.filter(pk=asset.pk).exists()


def test_own_structure_photo_is_used_without_tenant():
    from apps.catalog.models import Product

    Product.objects.create(
        name={"de": "Brot"},
        base_price="3.00",
        structure={
            "v": 1,
            "rows": [{"id": "b1", "key": "image", "data": {"url": "/media/blocks/own.jpg"}}],
        },
    )
    assert "blocks/own.jpg" in media_registry.used_paths()


def test_absolute_storage_url_matches_asset():
    """S3: адрес файла абсолютный — сверка по адресу записи реестра (без строки запроса)."""
    url = "https://objects.example/bucket/blocks/s3.jpg"
    MediaAsset.objects.create(path="blocks/s3.jpg", url=url)
    tenant = _tenant(
        {"home": [{"id": "b1", "key": "image", "data": {"url": url + "?X-Amz-Signature=1"}}]}
    )
    assert "blocks/s3.jpg" in media_registry.used_paths(tenant)


# --- ревью S3, п. 1: ссылки из текста только защищают, в реестр не идут -----------------


def test_backfill_ignores_block_strings():
    """«Link» кнопки — свободный текст: строка с адресом медиа защищает файл от удаления,
    но записью реестра не становится (иначе «Löschen» удалил бы чужой файл общего хранилища)."""
    tenant = _tenant(
        {"home": [{"id": "b1", "key": "button", "data": {"label": "X", "link": "/media/x/y.jpg"}}]}
    )
    assert "x/y.jpg" in media_registry.used_paths(tenant)
    assert media_registry.backfill(tenant) == 0
    assert not MediaAsset.objects.filter(path="x/y.jpg").exists()


def test_backfill_ignores_content_page_img():
    from apps.core.models import ContentPage

    ContentPage.objects.create(slug="v", title="V", body='<p><img src="/media/pages/a.webp"></p>')
    assert "pages/a.webp" in media_registry.used_paths()
    assert media_registry.backfill() == 0


def test_delete_unused_refuses_traversal_path(monkeypatch):
    calls = []
    monkeypatch.setattr(images.default_storage, "delete", lambda p: calls.append(p))
    for bad in ("../x", "/etc/passwd", "a\\..\\b", "https://evil.example/x.jpg"):
        asset = MediaAsset.objects.create(path=bad, url="")
        assert media_registry.delete_unused(asset) is False
        assert MediaAsset.objects.filter(pk=asset.pk).exists()
    assert calls == []


def test_traversal_strings_are_not_paths():
    tenant = _tenant(
        {
            "home": [
                {"id": "b1", "key": "button", "data": {"link": "/media/../../etc/passwd"}},
                {"id": "b2", "key": "button", "data": {"link": "/media//abs.jpg"}},
                {"id": "b3", "key": "button", "data": {"link": "/media/a\\b.jpg"}},
            ]
        }
    )
    used = media_registry.used_paths(tenant)
    assert not any(p.startswith("/") or ".." in p or "\\" in p for p in used)


# --- п. 2: весь site_config (главная, черновик Студии, снимки) и вся структура ------------


def test_home_sections_photo_is_used():
    tenant = SimpleNamespace(
        site_config={"sections": [{"key": "image", "data": {"url": "/media/cblock/h.jpg"}}]}
    )
    assert "cblock/h.jpg" in media_registry.used_paths(tenant)


def test_studio_draft_photo_is_used():
    tenant = SimpleNamespace(
        site_config={
            "_draft": {
                "sections": [{"key": "image", "data": {"url": "/media/cblock/d1.jpg"}}],
                "page_blocks": {
                    "home": [{"key": "image", "data": {"url": "/media/cblock/d2.jpg"}}]
                },
            }
        }
    )
    assert {"cblock/d1.jpg", "cblock/d2.jpg"} <= media_registry.used_paths(tenant)


def test_history_snapshot_photo_is_used():
    tenant = SimpleNamespace(
        site_config={
            "hero_image": "/media/hero/top.jpg",
            "history": [
                {
                    "at": "2026-12-01",
                    "config": {"sections": [{"data": {"url": "/media/cblock/o.jpg"}}]},
                }
            ],
        }
    )
    assert {"cblock/o.jpg", "hero/top.jpg"} <= media_registry.used_paths(tenant)


def test_structure_other_keys_are_read():
    from apps.catalog.models import Product

    Product.objects.create(
        name={"de": "Brot"},
        base_price="3.00",
        structure={"v": 1, "sections": {"x": {"url": "/media/blocks/sec.jpg"}}},
    )
    assert "blocks/sec.jpg" in media_registry.used_paths()


# --- п. 3: форма запроса к `structure` -----------------------------------------------------


def test_block_refs_query_shape():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from apps.catalog.models import Product

    def make(start, stop):
        for i in range(start, stop):
            Product.objects.create(
                name={"de": f"P{i}"},
                base_price="1.00",
                structure={
                    "v": 1,
                    "rows": [{"key": "image", "data": {"url": f"/media/b/{i}.jpg"}}],
                },
            )

    make(0, 1)
    with CaptureQueriesContext(connection) as one:
        list(media_registry._block_image_refs())
    make(1, 6)
    with CaptureQueriesContext(connection) as many:
        refs = list(media_registry._block_image_refs())
    assert len(many) == len(one)
    assert len({r["path"] for r in refs}) == 6
    product_sql = [
        q["sql"] for q in many if '"structure"' in q["sql"] and "catalog_product" in q["sql"]
    ]
    assert product_sql and all("?|" in sql for sql in product_sql)


# --- п. 4: сопоставление адреса -------------------------------------------------------------


def test_absolute_local_url_matches():
    tenant = _tenant(
        {"home": [{"key": "image", "data": {"url": "https://shop.example/media/blocks/abs.jpg"}}]}
    )
    assert "blocks/abs.jpg" in media_registry.used_paths(tenant)


def test_url_fragment_stripped():
    for url in ("/media/blocks/f.jpg#top", "/media/blocks/f.jpg?v=2#top"):
        tenant = _tenant({"home": [{"key": "image", "data": {"url": url}}]})
        refs = [
            {"path": r["path"], "url": r["url"]} for r in media_registry._block_image_refs(tenant)
        ]
        assert refs == [{"path": "blocks/f.jpg", "url": "/media/blocks/f.jpg"}]


def test_changed_cdn_domain_matches_by_path_suffix():
    MediaAsset.objects.create(path="blocks/cdn.jpg", url="https://old.cdn/bucket/blocks/cdn.jpg")
    tenant = _tenant(
        {"home": [{"key": "image", "data": {"url": "https://new.cdn/bucket/blocks/cdn.jpg"}}]}
    )
    assert "blocks/cdn.jpg" in media_registry.used_paths(tenant)


# --- п. 5: корзина и переводы --------------------------------------------------------------


def test_trashed_object_structure_photo_is_used():
    from apps.catalog.models import Product

    p = Product.objects.create(
        name={"de": "Brot"},
        base_price="3.00",
        structure={"v": 1, "rows": [{"key": "image", "data": {"url": "/media/blocks/trash.jpg"}}]},
    )
    p.delete()  # мягко — в корзину
    assert not Product.objects.filter(pk=p.pk).exists()
    assert "blocks/trash.jpg" in media_registry.used_paths()


def test_i18n_layers_photo_is_used():
    from apps.catalog.models import Product

    Product.objects.create(
        name={"de": "Brot"},
        base_price="3.00",
        structure={
            "v": 1,
            "rows": [{"id": "b1", "key": "image", "data": {}}],
            "i18n": {"en": {"b1": {"data": {"url": "/media/blocks/en.jpg"}}}},
        },
    )
    tenant = SimpleNamespace(
        site_config={
            "i18n": {"tr": {"page_blocks": {"home": [{"data": {"url": "/media/blocks/tr.jpg"}}]}}}
        }
    )
    assert {"blocks/en.jpg", "blocks/tr.jpg"} <= media_registry.used_paths(tenant)

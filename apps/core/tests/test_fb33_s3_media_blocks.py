"""FB-33 S3 (1.12): реестр медиа учитывает фото блоков.

Фото блока хранится строкой `data["url"]` (блоки «Bild», «Foto + Text», помнящее фото «Text»)
в `site_config["page_blocks"]` (все хосты) и в своей структуре объекта (`structure["rows"]`).
Без учёта медиатека считала такое фото свободным и давала удалить — блок оставался с битой
картинкой. Демо-картинки (`/medien/demo.svg`) и чужие адреса реестр не трогает.
"""

from types import SimpleNamespace

import pytest

from apps.core import media_registry
from apps.core.models import MediaAsset

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.xfail(strict=True, reason="FB-33 S3: блоки реестром не сканируются"),
]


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
    tenant = _tenant({"home": [{"id": "b1", "key": "image", "data": {"url": asset.url}}]})
    assert media_registry.delete_unused(asset, tenant) is False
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


def test_backfill_registers_block_photo():
    tenant = _tenant({"home": [{"id": "b1", "key": "image", "data": {"url": "/media/b/n.jpg"}}]})
    assert media_registry.backfill(tenant) == 1
    assert MediaAsset.objects.filter(path="b/n.jpg", url="/media/b/n.jpg").exists()

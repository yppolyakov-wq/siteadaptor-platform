"""FB-33 30-CR (ревью волны C стопки 30): уборка сирот `media/cblock/` не удаляет файл, на
который ссылается только АДРЕС фото записи без `path`.

* HIGH: баннер библиотеки с `image={"url": "/media/cblock/<имя>"}` (свой адрес из «Medien» —
  `keep_photo_url` его пропускает; перенос C-блока «Banner» тоже пишет одно `url`) — файл живой;
* то же для галерей и одиночных фото реестра (`media_registry._iter_gallery_fields`,
  `_iter_single_fields`) и записей в корзине (восстановление вернёт фото);
* MEDIUM: сбой чтения текстов (`_text_names`) — ноль удалений.
"""

import pytest

from apps.core.models import Banner
from apps.tenants.tests.factories import TenantFactory
from apps.tenants.tests.test_fb33_s29d_cblock_orphans import CMD, _cleanup, _file
from apps.tenants.tests.test_fb33_s30f_orphans_texts import media  # noqa: F401 — фикстура

pytestmark = pytest.mark.django_db


def _tenant(n: str):
    return TenantFactory(schema_name=f"cbocr_{n}", slug=f"cbocr-{n}")


def test_banner_url_only_photo_keeps_file(media):  # noqa: F811
    _tenant("b1")
    kept = _file(media, "e1" * 16 + ".jpg")
    orphan = _file(media, "f1" * 16 + ".jpg")
    Banner.objects.create(title="Sommer", image={"url": f"/media/cblock/{kept.name}"})
    result = _cleanup(apply=True)
    assert kept.exists()
    assert not orphan.exists() and result["deleted"] == 1


def test_gallery_url_only_photo_keeps_file(media):  # noqa: F811
    from apps.catalog.models import Product

    _tenant("b2")
    kept = _file(media, "e2" * 16 + ".jpg")
    Product.objects.create(
        name="Brot", base_price=1, images=[{"url": f"https://cdn.example/media/cblock/{kept.name}"}]
    )
    _cleanup(apply=True)
    assert kept.exists()


def test_trashed_product_reference_keeps_file(media):  # noqa: F811
    """Корзина: восстановленный товар возвращается с фото и описанием."""
    from apps.catalog.models import Product

    _tenant("b3")
    in_text = _file(media, "e3" * 16 + ".jpg")
    in_gallery = _file(media, "e4" * 16 + ".jpg")
    product = Product.objects.create(
        name="Kuchen",
        base_price=1,
        description={"de": f"Bild: cblock/{in_text.name}"},
        images=[{"path": f"cblock/{in_gallery.name}", "url": ""}],
    )
    product.delete()
    assert not Product.objects.filter(pk=product.pk).exists()
    _cleanup(apply=True)
    assert in_text.exists() and in_gallery.exists()


def test_text_names_failure_deletes_nothing(media, monkeypatch):  # noqa: F811
    _tenant("b4")
    orphan = _file(media, "e5" * 16 + ".jpg")

    def broken(into):
        raise RuntimeError("texts unreadable")

    monkeypatch.setattr(f"{CMD}._text_names", broken)
    monkeypatch.setattr(f"{CMD}.schema_exists", lambda schema: True)
    result = _cleanup(apply=True)
    assert orphan.exists()
    assert result["failed"] is True and result["deleted"] == 0

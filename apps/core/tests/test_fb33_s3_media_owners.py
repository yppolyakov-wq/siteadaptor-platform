"""FB-33 S3, ревью круг 2: поля-владельцы загрузок занимают файл.

Файлы этих полей заносятся в реестр при загрузке (`save_product_image` → `_register_asset`),
но раньше `used_paths` их не видел — «Löschen» на «Medien» удалял живой файл (лого, фото
варианта, категории, набора, подборки, опции, записи группы, учителя). Плюс: путь с
управляющими символами — не путь; выборка галерей не тянет `structure` и описания.
"""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from apps.catalog import images
from apps.core import media_registry
from apps.core.models import MediaAsset
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


def _ref(path):
    return {"id": "x", "url": f"/media/{path}", "path": path, "mime_type": "image/webp"}


def _assert_protected(path, tenant=None, monkeypatch=None):
    assert path in media_registry.used_paths(tenant)
    asset = MediaAsset.objects.create(path=path, url=f"/media/{path}")
    if monkeypatch is not None:
        monkeypatch.setattr(images.default_storage, "delete", lambda p: None)
    assert media_registry.delete_unused(asset, tenant) is False
    assert MediaAsset.objects.filter(pk=asset.pk).exists()


def _product():
    from apps.catalog.models import Product

    return Product.objects.create(name={"de": "Brot"}, base_price="3.00")


def test_logo_is_used(monkeypatch):
    tenant = TenantFactory(logo_url="/media/logo/abc.webp")  # 33f: занятость — по строке базы
    _assert_protected("logo/abc.webp", tenant, monkeypatch)


def test_variant_image_is_used(monkeypatch):
    from apps.catalog.models import ProductVariant

    ProductVariant.objects.create(product=_product(), label="M", images=[_ref("variants/v.webp")])
    _assert_protected("variants/v.webp", monkeypatch=monkeypatch)


def _category(path):
    from apps.catalog.models import Category

    Category.objects.create(name={"de": "K"}, slug="k", images=[_ref(path)])


def _combo(path):
    from apps.catalog.models import Combo

    Combo.objects.create(name="Menü", price=Decimal("9.00"), images=[_ref(path)])


def _collection(path):
    from apps.collections.models import Collection

    Collection.objects.create(name={"de": "G"}, slug="g", images=[_ref(path)])


def _option(path):
    from apps.catalog.models import ModifierGroup, ModifierOption

    group = ModifierGroup.objects.create(product=_product(), name="Extras")
    ModifierOption.objects.create(group=group, label="Käse", image=_ref(path))


def _feed_post(path):
    from apps.community.models import FeedPost, FeedSpace

    space = FeedSpace.objects.create(ref_id="1")
    FeedPost.objects.create(space=space, body="Hallo", images=[_ref(path)])


def _teacher(path):
    from apps.events.models import Teacher

    Teacher.objects.create(name="Anna", photo_url=f"/media/{path}")


@pytest.mark.parametrize(
    "make, path",
    [
        (_category, "categories/c.webp"),
        (_combo, "combos/m.webp"),
        (_collection, "collections/l.webp"),
        (_option, "variants/o.webp"),
        (_feed_post, "community/f.webp"),
        (_teacher, "teachers/t.webp"),
    ],
    ids=["category", "combo", "collection", "modifier_option", "feed_post", "teacher"],
)
def test_owner_field_is_used(make, path, monkeypatch):
    make(path)
    _assert_protected(path, monkeypatch=monkeypatch)


def test_backfill_takes_upload_refs_not_url_strings():
    """FileRef от загрузки (галерея/фото опции) — в засев; адрес-строка (лого, фото учителя)
    только защищает."""
    from apps.catalog.models import ProductVariant

    ProductVariant.objects.create(product=_product(), label="M", images=[_ref("variants/b.webp")])
    _teacher("teachers/b.webp")
    tenant = SimpleNamespace(site_config={}, logo_url="/media/logo/b.webp")
    media_registry.backfill(tenant)
    assert MediaAsset.objects.filter(path="variants/b.webp").exists()
    assert not MediaAsset.objects.filter(path__in=["teachers/b.webp", "logo/b.webp"]).exists()


# --- п. 2: управляющие символы -----------------------------------------------------------


def test_delete_unused_refuses_nul_path(monkeypatch):
    """`\x00` в пути — `ValueError` локального хранилища (500 на «Löschen»); NUL в Postgres
    не сохранить, поэтому запись — заглушка."""
    calls = []
    monkeypatch.setattr(images.default_storage, "exists", lambda p: calls.append(p))
    for bad in ("a\x00b.jpg", "a\nb.jpg", "a\x7fb.jpg", "a\tb.jpg"):
        asset = SimpleNamespace(path=bad, delete=lambda: calls.append("delete"))
        assert media_registry.delete_unused(asset) is False
    assert calls == []
    assert not media_registry.is_safe_path("logo/\x1fx.webp")


# --- п. 3: выборка галерей без лишних колонок ---------------------------------------------


def test_gallery_query_skips_heavy_columns():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from apps.catalog.models import Product

    Product.objects.create(name={"de": "Brot"}, base_price="3.00", images=[_ref("products/p.webp")])
    with CaptureQueriesContext(connection) as ctx:
        assert "products/p.webp" in media_registry.used_paths()
    gallery_sql = [
        q["sql"]
        for q in ctx.captured_queries
        if 'FROM "catalog_product"' in q["sql"] and '"images"' in q["sql"]
    ]
    assert gallery_sql
    for sql in gallery_sql:
        assert '"structure"' not in sql and '"description"' not in sql

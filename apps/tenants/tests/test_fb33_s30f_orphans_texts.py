"""FB-33 30f (`29-C-review-medium` (1)–(3), `29-C-review-low` (1), (2), (5), (6), (8)): уборка
сирот `media/cblock/` — ссылки из текстов, повторный сбор и fail-closed на каждом чтении.

* (1) ссылкой на `cblock/<имя>` считается любое вхождение и в текстах схемы бизнеса: свои
  страницы (`ContentPage.body`/`body_i18n`), правовые тексты (`LegalDoc.text`), описания объектов
  со своей структурой и сама структура — не только адрес, похожий на ссылку медиа;
* (2) файл удаляется, только если он сирота в ОБОИХ сборах ссылок (до листинга и после);
  сбой второго сбора — ничего не удалять;
* (5) сбой `schema_exists` не прячет исходную ошибку чтения схемы — в журнале обе;
* (6) нечитаемый адрес в тексте — счёт в журнал, а не молча;
* (8) у S3 возраст файла — `LastModified` из листинга, без запроса на файл.
"""

import logging
from datetime import UTC, datetime, timedelta

import pytest
from django.core.files.storage import default_storage
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.core.models import ContentPage, LegalDoc, MediaAsset
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory
from apps.tenants.tests.test_fb33_s29d_cblock_orphans import CMD, _cleanup, _file

pytestmark = pytest.mark.django_db


@pytest.fixture
def media(tmp_path, settings):
    """Своё файловое хранилище на тест (как в `test_fb33_s29d_cblock_orphans`)."""
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
            "OPTIONS": {"location": str(tmp_path)},
        },
    }
    settings.MEDIA_ROOT = str(tmp_path)
    (tmp_path / "cblock").mkdir()
    return tmp_path


def _tenant(n: str):
    return TenantFactory(schema_name=f"cbo30_{n}", slug=f"cbo30-{n}")


# --- (1) ссылки из текстов ----------------------------------------------------------------


def test_content_page_body_plain_reference_keeps_file(media):
    _tenant("p1")
    kept = _file(media, "a1" * 16 + ".jpg")
    ContentPage.objects.create(slug="versand", title="Versand", body=f"![x](cblock/{kept.name})")
    result = _cleanup(apply=True)
    assert kept.exists() and result["deleted"] == 0


def test_content_page_translation_reference_keeps_file(media):
    _tenant("p2")
    kept = _file(media, "a2" * 16 + ".jpg")
    ContentPage.objects.create(
        slug="faq", title="FAQ", body="", body_i18n={"ru": f"см. cblock/{kept.name}"}
    )
    _cleanup(apply=True)
    assert kept.exists()


def test_legal_doc_reference_keeps_file(media):
    _tenant("p3")
    kept = _file(media, "a3" * 16 + ".jpg")
    LegalDoc.objects.create(kind="impressum", locale="de", text=f"Logo: cblock/{kept.name}")
    _cleanup(apply=True)
    assert kept.exists()


def test_product_description_reference_keeps_file(media):
    from apps.catalog.models import Product

    _tenant("p4")
    kept = _file(media, "a4" * 16 + ".jpg")
    Product.objects.create(
        name="Brot", base_price=1, description={"de": f"Bild: cblock/{kept.name}"}
    )
    _cleanup(apply=True)
    assert kept.exists()


def test_service_description_i18n_reference_keeps_file(media):
    from apps.booking.models import Service

    _tenant("p5")
    kept = _file(media, "a5" * 16 + ".jpg")
    Service.objects.create(
        name="Schnitt",
        duration_minutes=30,
        price_cents=1000,
        description_i18n={"en": f"see cblock/{kept.name}"},
    )
    _cleanup(apply=True)
    assert kept.exists()


def test_own_structure_plain_reference_keeps_file(media):
    from apps.catalog.models import Product

    _tenant("p6")
    kept = _file(media, "a6" * 16 + ".jpg")
    product = Product.objects.create(name="Kuchen", base_price=1)
    Product.objects.filter(pk=product.pk).update(
        structure={"v": 1, "rows": [{"note": f"cblock/{kept.name}"}]}
    )
    _cleanup(apply=True)
    assert kept.exists()


def test_orphan_next_to_text_reference_still_deleted(media):
    """Ссылка из текста защищает только своё имя."""
    _tenant("p7")
    kept = _file(media, "a7" * 16 + ".jpg")
    orphan = _file(media, "b7" * 16 + ".jpg")
    ContentPage.objects.create(slug="x", title="X", body=f"cblock/{kept.name}")
    result = _cleanup(apply=True)
    assert kept.exists() and not orphan.exists() and result["deleted"] == 1


def test_content_page_read_failure_deletes_nothing(media, monkeypatch, caplog):
    """Падает ещё в `used_paths`; сбой в самой `_text_names` — `test_fb33_s31e_orphans_sql`."""
    _tenant("p8")
    orphan = _file(media, "a8" * 16 + ".jpg")

    class Broken:
        def __getattr__(self, name):
            raise RuntimeError("content pages unreadable")

    monkeypatch.setattr(ContentPage, "objects", Broken())
    monkeypatch.setattr(f"{CMD}.schema_exists", lambda schema: True)
    with caplog.at_level("ERROR"):
        result = _cleanup(apply=True)
    assert orphan.exists()
    assert result["failed"] is True and result["deleted"] == 0


# --- (2) повторный сбор -------------------------------------------------------------------


def test_reference_added_between_collection_and_delete_keeps_file(media, monkeypatch):
    from apps.tenants.management.commands import cleanup_cblock_orphans as mod

    tenant = _tenant("r1")
    fresh = _file(media, "c1" * 16 + ".jpg")
    real = mod._orphans

    def listing_then_publish(used):
        found = real(used)
        Tenant.objects.filter(pk=tenant.pk).update(
            site_config={"sections": [{"data": {"url": f"/media/cblock/{fresh.name}"}}]}
        )
        return found

    monkeypatch.setattr(mod, "_orphans", listing_then_publish)
    result = _cleanup(apply=True)
    assert fresh.exists()
    assert result["deleted"] == 0 and result["orphans"] == 0


def test_second_collection_failure_deletes_nothing(media, monkeypatch):
    from apps.tenants.management.commands import cleanup_cblock_orphans as mod

    _tenant("r2")
    orphan = _file(media, "c2" * 16 + ".jpg")
    real = mod.collect_refs
    calls = []

    def second_fails():
        calls.append(1)
        if len(calls) > 1:
            raise mod.RefsUnavailable("cbo30_r2")
        return real()

    monkeypatch.setattr(mod, "collect_refs", second_fails)
    result = _cleanup(apply=True)
    assert len(calls) == 2
    assert orphan.exists() and result["failed"] is True and result["deleted"] == 0


# --- (3) строка библиотеки — не ссылка ----------------------------------------------------


def test_media_asset_row_alone_is_not_a_reference(media):
    """Неиспользуемое фото C-блока уходит из «Medien» вместе с файлом."""
    _tenant("m1")
    orphan = _file(media, "d1" * 16 + ".jpg")
    MediaAsset.objects.create(path="cblock/" + orphan.name, url="", folder="cblock")
    result = _cleanup(apply=True)
    assert not orphan.exists() and result["deleted"] == 1
    assert not MediaAsset.objects.filter(path="cblock/" + orphan.name).exists()


def test_media_asset_rows_selected_by_folder_or_path(media):
    """Строки реестра `cblock/` — по `folder` или пути (31e: чужой `folder` не прячет строку)."""
    from apps.tenants.management.commands import cleanup_cblock_orphans as mod

    tenant = _tenant("m2")
    MediaAsset.objects.create(path="cblock/" + "d2" * 16 + ".jpg", folder="cblock")
    MediaAsset.objects.create(path="cblock/" + "d4" * 16 + ".jpg", folder="")
    MediaAsset.objects.create(path="products/" + "d3" * 16 + ".jpg", folder="products")
    _used, assets = mod._tenant_schema_refs(tenant)
    assert assets == {"cblock/" + "d2" * 16 + ".jpg", "cblock/" + "d4" * 16 + ".jpg"}


# --- (5) сбой schema_exists и снимков -----------------------------------------------------


def test_schema_exists_failure_keeps_original_error_in_log(media, monkeypatch, caplog):
    from apps.core import media_registry

    _tenant("s1")
    orphan = _file(media, "e1" * 16 + ".jpg")

    def gone(tenant=None):
        raise RuntimeError("db gone original")

    def pg_down(schema):
        raise OSError("pg down on schema_exists")

    monkeypatch.setattr(media_registry, "used_paths", gone)
    monkeypatch.setattr(f"{CMD}.schema_exists", pg_down)
    with caplog.at_level(logging.INFO):
        result = _cleanup(apply=True)
    assert orphan.exists() and result["failed"] is True and result["deleted"] == 0
    text = "\n".join(
        r.getMessage() + (repr(r.exc_info[1]) if r.exc_info else "") for r in caplog.records
    )
    assert "db gone original" in text
    assert "pg down on schema_exists" in text


def test_snapshot_read_failure_deletes_nothing(media, monkeypatch):
    from apps.tenants.management.commands import cleanup_cblock_orphans as mod
    from apps.tenants.models import SiteConfigSnapshot

    _tenant("s2")
    orphan = _file(media, "e2" * 16 + ".jpg")

    real = mod._rows_with_refs

    def broken(model):
        if model is SiteConfigSnapshot:
            raise RuntimeError("snapshots unreadable")
        return real(model)

    monkeypatch.setattr(mod, "_rows_with_refs", broken)
    result = _cleanup(apply=True)
    assert orphan.exists() and result["failed"] is True and result["deleted"] == 0


# --- (6) нечитаемый адрес — в журнал ------------------------------------------------------


def test_unparsable_url_in_text_is_counted_in_log(caplog):
    from apps.core import media_registry

    with caplog.at_level(logging.DEBUG, logger="apps.core.media_registry"):
        refs = list(media_registry._text_refs(["http://[::1/x.jpg", "https://[bad/y.png"]))
    assert refs == []
    assert any("2" in r.getMessage() and "unparsable" in r.getMessage() for r in caplog.records)


def test_content_page_and_legal_doc_read_only_text_columns():
    """LOW (2), 31e: из страниц и правовых текстов читаются только тексты, без сортировки."""
    from apps.core import media_registry

    ContentPage.objects.create(
        slug="s", title="S", body='<img src="/media/a/1.jpg">', body_i18n={"ru": "/media/a/2.jpg"}
    )
    LegalDoc.objects.create(kind="impressum", locale="de", text="/media/a/3.jpg")
    with CaptureQueriesContext(connection) as ctx:
        paths = {ref["path"] for ref in media_registry._html_image_refs()}
    assert paths == {"a/1.jpg", "a/2.jpg", "a/3.jpg"}
    pages, docs = [q["sql"] for q in ctx if "SELECT" in q["sql"]]
    assert '"title"' not in pages and '"slug"' not in pages and "ORDER BY" not in pages
    assert '"kind"' not in docs and '"locale"' not in docs and "ORDER BY" not in docs


# --- (8) LastModified из листинга S3 ------------------------------------------------------


class _FakeS3:
    """Минимум `S3Storage`: `bucket`, листинг постранично, `get_modified_time` запрещён."""

    location = "media"
    bucket_name = "b"

    def __init__(self, entries):
        self.bucket = object()
        self.entries = entries
        self.deleted = []
        self.prefixes = []
        pages = [{"Contents": entries}]
        storage = self

        class Paginator:
            def paginate(self, **kw):
                storage.prefixes.append(kw["Prefix"])
                return pages

        class Client:
            def get_paginator(self, name):
                assert name == "list_objects"
                return Paginator()

        class Meta:
            client = Client()

        class Conn:
            meta = Meta()

        self.connection = Conn()

    def _normalize_name(self, name):
        return f"{self.location}/{name}"

    def get_modified_time(self, name):
        raise AssertionError("HEAD per file — LastModified must come from listing")

    def delete(self, name):
        self.deleted.append(name)


def test_s3_age_from_listing_last_modified(monkeypatch):
    from apps.tenants.management.commands import cleanup_cblock_orphans as mod

    _tenant("l1")
    old = timezone.now() - mod.CBLOCK_ORPHAN_MIN_AGE - timedelta(days=1)
    young = datetime.now(UTC)
    s3 = _FakeS3(
        [
            {"Key": "media/cblock/" + "f1" * 16 + ".jpg", "LastModified": old},
            {"Key": "media/cblock/" + "f2" * 16 + ".jpg", "LastModified": young},
            {"Key": "media/cblock/sub/" + "f3" * 16 + ".jpg", "LastModified": old},
        ]
    )
    monkeypatch.setattr(mod, "default_storage", s3)
    result = mod.cleanup(apply=True, allow_mass_delete=True)
    assert s3.prefixes and all(p == "media/cblock/" for p in s3.prefixes)
    assert s3.deleted == ["cblock/" + "f1" * 16 + ".jpg"]
    assert result["files"] == 3 and result["deleted"] == 1


def test_filesystem_storage_still_uses_modified_time(media, monkeypatch):
    from apps.tenants.management.commands import cleanup_cblock_orphans as mod

    _tenant("l2")
    orphan = _file(media, "f4" * 16 + ".jpg")
    assert not hasattr(default_storage, "bucket")
    calls = []
    real = default_storage.get_modified_time

    def spy(name):
        calls.append(name)
        return real(name)

    monkeypatch.setattr(default_storage, "get_modified_time", spy)
    mod.cleanup(apply=True, allow_mass_delete=True)
    assert calls == ["cblock/" + orphan.name] and not orphan.exists()

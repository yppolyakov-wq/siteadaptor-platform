"""FB-33 29d (`28h-cblock-orphans`): уборка сирот `media/cblock/` — фото C-блоков Студии.

Хранилище общее на все бизнесы (путь `cblock/<uuid>` без схемы), поэтому ссылки собираются по
ВСЕМ бизнесам (и неактивным) из опубликованного `site_config` и `_draft` (все языки),
снимков отката `SiteConfigSnapshot.before` и мест использования библиотеки медиа
(`media_registry.used_paths` — фото сущностей, своя структура, тексты; строка `MediaAsset` —
не ссылка). Файл старше суток без ссылки
удаляется вместе со строкой `MediaAsset`; сбой чтения любого бизнеса — ничего не удалять
(fail-closed); по умолчанию — `--dry-run`; удаление — только внутри `cblock/`.
"""

import os
import time
from pathlib import Path

import pytest
from django.conf import settings as dj_settings
from django.core.management import call_command

from apps.core.models import MediaAsset
from apps.tenants.models import SiteConfigSnapshot
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

CMD = "apps.tenants.management.commands.cleanup_cblock_orphans"
OLD = dj_settings.SESSION_COOKIE_AGE + 3 * 86400  # старше порога (29-CR: жизнь сессии) с запасом


@pytest.fixture
def media(tmp_path, settings):
    """Своё файловое хранилище на тест: общий `media/` репозитория не трогаем."""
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


def _file(media: Path, name: str, *, age: int = OLD, folder: str = "cblock") -> Path:
    path = media / folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xd8jpeg")
    ts = time.time() - age
    os.utime(path, (ts, ts))
    return path


def _url(name: str) -> str:
    return f"/media/cblock/{name}"


def _cleanup(apply: bool):
    """Замки ссылок — без предохранителя по объёму (31-CR2): иначе он спас бы файл, чью ссылку
    уборка не увидела, и замок прошёл бы впустую. Сам он — `test_fb33_s31cr2_orphans_guard`."""
    from apps.tenants.management.commands.cleanup_cblock_orphans import cleanup

    return cleanup(apply=apply, allow_mass_delete=True)


def _live(media: Path) -> Path:
    """Живой файл папки: без единого занятого предохранитель (31-CR2) останавливает уборку."""
    kept = _file(media, "11fe" * 8 + ".jpg")
    TenantFactory(
        schema_name="cbo_live",
        slug="cbo-live",
        site_config={"sections": [{"data": {"url": _url(kept.name)}}]},
    )
    return kept


def test_orphan_older_than_a_day_deleted_with_media_asset_row(media):
    TenantFactory(schema_name="cbo_t1", slug="cbo-t1")
    orphan = _file(media, "a" * 32 + ".jpg")
    MediaAsset.objects.create(path="cblock/" + orphan.name, url=_url(orphan.name), folder="cblock")

    result = _cleanup(apply=True)

    assert not orphan.exists()
    assert not MediaAsset.objects.filter(path="cblock/" + orphan.name).exists()
    assert result["deleted"] == 1 and result["failed"] is False


def test_published_and_draft_of_other_language_keep_file(media):
    published = _file(media, "b" * 32 + ".jpg")
    draft_ru = _file(media, "c" * 32 + ".png")
    TenantFactory(
        schema_name="cbo_t2",
        slug="cbo-t2",
        site_config={
            "page_blocks": {
                "home": [{"id": "b1", "key": "image", "data": {"url": _url(published.name)}}]
            },
            "_draft": {
                "block_i18n": {
                    "ru": {"b2": {"url": "https://cdn.example.com/x/cblock/" + draft_ru.name}}
                }
            },
        },
    )
    result = _cleanup(apply=True)
    assert published.exists() and draft_ru.exists()
    assert result["deleted"] == 0


def test_snapshot_before_keeps_file(media):
    tenant = TenantFactory(schema_name="cbo_t3", slug="cbo-t3")
    kept = _file(media, "d" * 32 + ".jpg")
    SiteConfigSnapshot.objects.create(
        tenant=tenant,
        reason="test",
        before={"sections": [{"data": {"url": _url(kept.name)}}]},
        after_hash="x",
    )
    _cleanup(apply=True)
    assert kept.exists()


def test_entity_photo_reference_keeps_file(media):
    """Файл, выбранный из библиотеки в фото товара, занят ссылкой товара; строка `MediaAsset`
    сама по себе ссылкой не считается (30f, 29-C-review-medium (3))."""
    from apps.catalog.models import Product

    TenantFactory(schema_name="cbo_t4", slug="cbo-t4")
    kept = _file(media, "e" * 32 + ".jpg")
    path = "cblock/" + kept.name
    MediaAsset.objects.create(path=path, url=_url(kept.name), folder="cblock")
    Product.objects.create(
        name="Brot", base_price=1, images=[{"id": "1", "url": _url(kept.name), "path": path}]
    )

    _cleanup(apply=True)
    assert kept.exists()
    assert MediaAsset.objects.filter(path=path).exists()


def test_inactive_tenant_reference_keeps_file(media):
    kept = _file(media, "f" * 32 + ".jpg")
    TenantFactory(
        schema_name="cbo_t5",
        slug="cbo-t5",
        is_active=False,
        site_config={"sections": [{"data": {"url": _url(kept.name)}}]},
    )
    _cleanup(apply=True)
    assert kept.exists()


def test_young_file_kept(media):
    TenantFactory(schema_name="cbo_t6", slug="cbo-t6")
    young = _file(media, "1" * 32 + ".jpg", age=3600)
    result = _cleanup(apply=True)
    assert young.exists()
    assert result["deleted"] == 0


def test_dry_run_deletes_nothing_and_is_default(media, capsys):
    _live(media)
    TenantFactory(schema_name="cbo_t7", slug="cbo-t7")
    orphan = _file(media, "2" * 32 + ".jpg")
    MediaAsset.objects.create(path="cblock/" + orphan.name, url=_url(orphan.name), folder="cblock")

    call_command("cleanup_cblock_orphans")
    out = capsys.readouterr().out
    assert "dry-run" in out and "сирот 1," in out
    call_command("cleanup_cblock_orphans", "--dry-run")
    assert orphan.exists()
    assert MediaAsset.objects.filter(path="cblock/" + orphan.name).exists()

    call_command("cleanup_cblock_orphans", "--apply")
    assert not orphan.exists()


def test_one_tenant_read_failure_deletes_nothing(media, monkeypatch, caplog):
    from apps.core import media_registry

    TenantFactory(schema_name="cbo_t8a", slug="cbo-t8a")
    broken = TenantFactory(schema_name="cbo_t8b", slug="cbo-t8b")
    orphan = _file(media, "3" * 32 + ".jpg")
    real = media_registry.used_paths

    def flaky(tenant=None):
        if tenant is not None and tenant.schema_name == broken.schema_name:
            raise RuntimeError("db gone")
        return real(tenant)

    monkeypatch.setattr(media_registry, "used_paths", flaky)
    monkeypatch.setattr(f"{CMD}.schema_exists", lambda schema: True)
    with caplog.at_level("ERROR"):
        result = _cleanup(apply=True)
    assert orphan.exists()
    assert result["failed"] is True and result["deleted"] == 0
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_missing_schema_is_not_a_failure(media, monkeypatch):
    """Строка бизнеса без PG-схемы (сбой провижининга) — читаем только его `site_config`."""
    from apps.core import media_registry

    kept = _file(media, "4" * 32 + ".jpg")
    TenantFactory(
        schema_name="cbo_t9",
        slug="cbo-t9",
        provisioning_status="failed",  # 31-CR: у готового бизнеса это авария — ноль удалений
        site_config={"sections": [{"data": {"url": _url(kept.name)}}]},
    )
    orphan = _file(media, "5" * 32 + ".jpg")

    def gone(tenant=None):
        raise RuntimeError("relation does not exist")

    monkeypatch.setattr(media_registry, "used_paths", gone)
    monkeypatch.setattr(f"{CMD}.schema_exists", lambda schema: False)
    result = _cleanup(apply=True)
    assert kept.exists() and not orphan.exists()
    assert result["failed"] is False


def test_only_cblock_folder_is_touched(media):
    TenantFactory(schema_name="cbo_t10", slug="cbo-t10")
    other = _file(media, "6" * 32 + ".jpg", folder="products")
    nested = _file(media, "sub/" + "7" * 32 + ".jpg")  # подпапки не обходим
    _cleanup(apply=True)
    assert other.exists() and nested.exists()


@pytest.mark.parametrize("name", ["..", ".hidden.jpg", "a\\b.jpg"])
def test_unsafe_name_never_deleted(name):
    from apps.tenants.management.commands import cleanup_cblock_orphans as mod

    assert mod.safe_cblock_path(name) == ""


def test_listing_failure_deletes_nothing(media, monkeypatch):
    from django.core.files.storage import default_storage

    TenantFactory(schema_name="cbo_t11", slug="cbo-t11")
    orphan = _file(media, "8" * 32 + ".jpg")

    def boom(path):
        raise OSError("s3 down")

    monkeypatch.setattr(default_storage, "listdir", boom)
    result = _cleanup(apply=True)
    assert orphan.exists() and result["failed"] is True


def test_cblock_folder_constant_is_the_one_source():
    from apps.catalog import images
    from apps.core import media_views

    assert images.CBLOCK_FOLDER == "cblock"
    assert images.CBLOCK_FOLDER in media_views.PUBLIC_PREFIXES
    views_src = (Path(dj_settings.BASE_DIR) / "apps/core/views.py").read_text()
    assert 'folder="cblock"' not in views_src
    assert "folder=CBLOCK_FOLDER" in views_src
    media_src = (Path(dj_settings.BASE_DIR) / "apps/core/media_views.py").read_text()
    assert '"cblock",' not in media_src and "CBLOCK_FOLDER" in media_src


def test_beat_runs_weekly_with_apply():
    entry = dj_settings.CELERY_BEAT_SCHEDULE["cleanup-cblock-orphans"]
    assert entry["task"] == "apps.tenants.tasks.cleanup_cblock_orphans_task"
    assert entry["schedule"] == 7 * 86400.0


def test_task_applies(media):
    _live(media)
    from apps.tenants.tasks import cleanup_cblock_orphans_task

    TenantFactory(schema_name="cbo_t12", slug="cbo-t12")
    orphan = _file(media, "9" * 32 + ".jpg")
    result = cleanup_cblock_orphans_task()
    assert not orphan.exists() and result["deleted"] == 1

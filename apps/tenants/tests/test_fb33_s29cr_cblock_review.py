"""FB-33 29-CR: замки ревью волны C — уборка сирот `media/cblock/` (29d).

* HIGH: на S3 у «папки» нет объекта — `exists("cblock")` ложно, а листинг файлы отдаёт;
  уборка не должна молча видеть «0 файлов».
* HIGH: фото C-блока, добавленного только в сессионный черновик (`site_preview_draft`, сессия
  в кэше живёт `SESSION_COOKIE_AGE`), не удаляется, пока сессия может жить.
* MEDIUM: сначала строки `MediaAsset`, потом файл (сбой строки не оставляет мёртвую запись);
  задача при сбое чтения — FAILURE, а не тихий SUCCESS; неудачные удаления — в счёт;
  бизнес со сбоем провижининга (схема без таблиц) — не сбой уборки.
* LOW: точка/дефис после имени в тексте не отрывают ссылку от файла.
"""

from datetime import timedelta

import pytest
from django.conf import settings as dj_settings
from django.db.utils import ProgrammingError

from apps.core.models import MediaAsset
from apps.tenants.models import Tenant
from apps.tenants.tests import test_fb33_s29d_cblock_orphans as s29d
from apps.tenants.tests.factories import TenantFactory
from apps.tenants.tests.test_fb33_s29d_cblock_orphans import CMD, _file, _url

pytestmark = pytest.mark.django_db

media = s29d.media  # фикстура своего хранилища — общая с замками 29d


def _mod():
    from apps.tenants.management.commands import cleanup_cblock_orphans as mod

    return mod


def test_s3_like_storage_without_folder_object_still_lists(media, monkeypatch):
    from django.core.files.storage import default_storage

    TenantFactory(schema_name="cbr_t1", slug="cbr-t1")
    orphan = _file(media, "a" * 32 + ".jpg")
    monkeypatch.setattr(default_storage, "exists", lambda name: False)  # как S3 на «папку»
    result = _mod().cleanup(apply=True)
    assert result["files"] == 1 and result["deleted"] == 1
    assert not orphan.exists()


def test_missing_local_folder_is_empty_not_failure(media):
    TenantFactory(schema_name="cbr_t2", slug="cbr-t2")
    (media / "cblock").rmdir()
    result = _mod().cleanup(apply=True)
    assert result["failed"] is False and result["files"] == 0


def test_min_age_outlives_session_draft():
    """Ссылка из сессионного черновика не видна уборке — порог не короче жизни сессии."""
    age = _mod().CBLOCK_ORPHAN_MIN_AGE
    assert age > timedelta(seconds=dj_settings.SESSION_COOKIE_AGE)
    assert age >= timedelta(days=1)


def test_file_as_old_as_session_is_kept(media):
    TenantFactory(schema_name="cbr_t3", slug="cbr-t3")
    kept = _file(media, "b" * 32 + ".jpg", age=dj_settings.SESSION_COOKIE_AGE - 3600)
    result = _mod().cleanup(apply=True)
    assert kept.exists() and result["deleted"] == 0


def test_asset_rows_go_before_file(media, monkeypatch):
    """Сбой удаления строки — файл цел (следующий прогон повторит), мёртвой строки нет."""
    TenantFactory(schema_name="cbr_t4", slug="cbr-t4")
    orphan = _file(media, "c" * 32 + ".jpg")
    MediaAsset.objects.create(path="cblock/" + orphan.name, url=_url(orphan.name), folder="cblock")

    def boom(self, *a, **kw):
        raise RuntimeError("db write failed")

    monkeypatch.setattr("django.db.models.query.QuerySet.delete", boom)
    result = _mod().cleanup(apply=True)
    assert orphan.exists()
    assert result["deleted"] == 0 and result["delete_failed"] == 1


def test_task_fails_loudly_on_read_failure(media, monkeypatch):
    from apps.tenants.tasks import cleanup_cblock_orphans_task

    def boom():
        raise RuntimeError("refs gone")

    monkeypatch.setattr(f"{CMD}.collect_refs", boom)
    with pytest.raises(Exception, match="cblock"):
        cleanup_cblock_orphans_task()


def test_failed_provisioning_schema_without_tables_is_not_a_failure(media, monkeypatch):
    kept = _file(media, "d" * 32 + ".jpg")
    TenantFactory(
        schema_name="cbr_t5",
        slug="cbr-t5",
        provisioning_status=Tenant.PROVISIONING_FAILED,
        site_config={"sections": [{"data": {"url": _url(kept.name)}}]},
    )
    orphan = _file(media, "e" * 32 + ".jpg")

    def no_tables(tenant):
        if tenant.schema_name == "cbr_t5":
            raise ProgrammingError('relation "core_mediaasset" does not exist')
        return set(), set()

    monkeypatch.setattr(f"{CMD}._tenant_schema_refs", no_tables)
    monkeypatch.setattr(f"{CMD}.schema_exists", lambda schema: True)
    result = _mod().cleanup(apply=True)
    assert result["failed"] is False
    assert kept.exists() and not orphan.exists()


def test_ready_tenant_programming_error_still_fails_closed(media, monkeypatch):
    TenantFactory(schema_name="cbr_t6", slug="cbr-t6")
    orphan = _file(media, "f" * 32 + ".jpg")

    def no_tables(tenant):
        raise ProgrammingError("boom")

    monkeypatch.setattr(f"{CMD}._tenant_schema_refs", no_tables)
    monkeypatch.setattr(f"{CMD}.schema_exists", lambda schema: True)
    result = _mod().cleanup(apply=True)
    assert result["failed"] is True and orphan.exists()


@pytest.mark.parametrize("tail", [".", "-", "_", "..", ")."])
def test_trailing_punctuation_keeps_reference(tail):
    used: set = set()
    _mod()._names_in({"text": f"Bild: /media/cblock/{'1' * 32}.jpg{tail} weiter"}, used)
    assert f"cblock/{'1' * 32}.jpg" in used

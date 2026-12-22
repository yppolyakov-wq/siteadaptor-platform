"""FB-33 31f (C-L3, `30-C-review-low` (3)): листинг `cblock/` в S3 для уборки сирот.

Настоящий `S3Storage` и настоящий разбор страниц botocore, ответы сервера — `Stubber` (без сети):
несколько страниц, запись без `LastModified`, обрыв листинга. Команда зовёт приватные имена
django-storages — замок версии напоминает сверить их при обновлении пакета."""

import logging
from datetime import timedelta
from importlib.metadata import version

import pytest
from botocore.stub import Stubber
from django.utils import timezone
from storages.backends.s3 import S3Storage

from apps.tenants.management.commands import cleanup_cblock_orphans as mod

_A, _B, _C = ("a1" * 16 + ".jpg", "b2" * 16 + ".jpg", "c3" * 16 + ".jpg")
_OLD = timezone.now() - mod.CBLOCK_ORPHAN_MIN_AGE - timedelta(days=1)


def _entry(name, modified=_OLD):
    entry = {"Key": f"media/cblock/{name}"}
    return {**entry, "LastModified": modified} if modified is not None else entry


@pytest.fixture
def s3(monkeypatch):
    """Подставить хранилище S3; вызвать со страницами ответа `list_objects` по порядку."""
    storage = S3Storage(
        bucket_name="b",
        location="media",
        access_key="x",
        secret_key="x",
        region_name="eu-central-1",
    )
    monkeypatch.setattr(mod, "default_storage", storage)
    with Stubber(storage.connection.meta.client) as stub:

        def pages(*responses):
            marker = {}
            for resp in responses:
                expected = {"Bucket": "b", "Delimiter": "/", "Prefix": "media/cblock/", **marker}
                stub.add_response("list_objects", resp, expected)
                marker = {"Marker": resp.get("NextMarker", "")}
            return storage

        yield pages
        stub.assert_no_pending_responses()


def _cut_warnings(caplog):
    return [r for r in caplog.records if "listing cut" in r.getMessage()]


def test_all_pages_are_listed(s3, caplog):
    s3(
        {"IsTruncated": True, "NextMarker": f"media/cblock/{_A}", "Contents": [_entry(_A)]},
        {"IsTruncated": False, "Contents": [_entry(_B), _entry(_C)]},
    )
    with caplog.at_level(logging.WARNING, logger=mod.__name__):
        files, modified = mod._listing()
    assert files == [_A, _B, _C]
    assert modified == {_A: _OLD, _B: _OLD, _C: _OLD}
    assert not _cut_warnings(caplog), "полный листинг — без предупреждения"


def test_orphans_come_from_every_page_and_used_files_stay(s3):
    s3(
        {"IsTruncated": True, "NextMarker": f"media/cblock/{_B}", "Contents": [_entry(_A)]},
        {"IsTruncated": False, "Contents": [_entry(_B), _entry(_C)]},
    )
    orphans, live, count, skipped = mod._orphans({f"cblock/{_B}"})
    assert live == {f"cblock/{_B}"}
    assert orphans == [f"cblock/{_A}", f"cblock/{_C}"]
    assert (count, skipped) == (3, 0)


def test_entry_without_last_modified_asks_the_storage(s3, monkeypatch):
    storage = s3(
        {
            "IsTruncated": False,
            "Contents": [_entry(_A), _entry(_B, None), _entry(_C, None)],
        }
    )
    asked = []

    def modified_time(path):
        asked.append(path)
        return _OLD if path.endswith(_B) else timezone.now()

    monkeypatch.setattr(storage, "get_modified_time", modified_time)
    orphans, _live, _count, skipped = mod._orphans(set())
    assert asked == [f"cblock/{_B}", f"cblock/{_C}"], "запрос — только по записям без даты"
    assert orphans == [f"cblock/{_A}", f"cblock/{_B}"], "молодой файл остаётся"
    assert skipped == 0


def test_entry_of_unknown_age_is_kept(s3, monkeypatch):
    storage = s3({"IsTruncated": False, "Contents": [_entry(_A, None)]})

    def broken(path):
        raise OSError("no head")

    monkeypatch.setattr(storage, "get_modified_time", broken)
    assert mod._orphans(set()) == ([], set(), 1, 1)


def test_listing_cut_without_a_marker_is_warned(s3, caplog):
    """botocore без маркера следующей страницы молча заканчивает обход: удаляется меньше, не
    больше — но об этом должно быть видно в журнале."""
    s3(
        {"IsTruncated": True, "NextMarker": f"media/cblock/{_A}", "Contents": [_entry(_A)]},
        {"IsTruncated": True},
    )
    with caplog.at_level(logging.WARNING, logger=mod.__name__):
        files, _modified = mod._listing()
    assert files == [_A]
    assert len(_cut_warnings(caplog)) == 1


def test_private_names_of_django_storages_exist():
    """Обновился пакет — сверить `_listing` с `S3Storage.listdir` и поднять версию здесь."""
    assert version("django-storages").split(".")[:2] == ["1", "14"]
    for name in ("_normalize_name", "bucket", "connection", "listdir", "get_modified_time"):
        assert hasattr(S3Storage, name), name
    assert S3Storage(bucket_name="b").bucket_name == "b"

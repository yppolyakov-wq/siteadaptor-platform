"""FB-33 32e (остатки 31-CD-low): реестр файлов, запись баннера, админка бизнеса, образец адреса фото.

Общий принцип: сбой виден в журнале, а файл, на который ещё может быть ссылка, не удаляется."""

import logging

import pytest
from django.core.files.storage import default_storage
from django.db import connection, transaction

from apps.catalog import images
from apps.core.models import MediaAsset
from apps.core.tests.test_fb33_s30e_banner_slide_url import (
    _files,
    _png,
    _saved_photo,
    media,
)

__all__ = ["media"]  # фикстура: своё хранилище на тест

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _errors(caplog, logger):
    return [r for r in caplog.records if r.name == logger and r.levelno == logging.ERROR]


# --- 1. реестр файлов: `catalog/images.py` ---------------------------------------------------


def _broken_sql(*args, **kwargs):
    """Настоящая ошибка базы: без точки сохранения она ломает внешнюю транзакцию."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM es_gibt_diese_tabelle_nicht")


def test_failed_registry_row_on_upload_is_logged_and_keeps_the_outer_transaction(
    media, monkeypatch, caplog
):
    monkeypatch.setattr(MediaAsset.objects, "get_or_create", _broken_sql)
    with caplog.at_level(logging.INFO, logger="apps.catalog.images"), transaction.atomic():
        ref = images.save_product_image(_png(), folder="hero")
        assert MediaAsset.objects.count() == 0, "внешняя транзакция жива"
    assert _files(media) == [ref["path"]], "загрузка не сорвалась"
    [record] = _errors(caplog, "apps.catalog.images")
    assert ref["path"] in record.getMessage() and record.exc_info


def test_failed_registry_row_on_delete_keeps_the_file_and_is_logged(media, monkeypatch, caplog):
    _saved_photo(media)
    monkeypatch.setattr(MediaAsset.objects, "filter", _broken_sql)
    with caplog.at_level(logging.INFO, logger="apps.catalog.images"), transaction.atomic():
        images.delete_stored_image({"path": "hero/alt.png"})
        assert MediaAsset.objects.count() == 1, "внешняя транзакция жива"
    assert _files(media) == ["hero/alt.png"], "строка не удалилась — файл цел"
    [record] = _errors(caplog, "apps.catalog.images")
    assert "hero/alt.png" in record.getMessage() and record.exc_info


def test_registry_row_goes_before_the_file(media, monkeypatch):
    _saved_photo(media)
    seen = []
    monkeypatch.setattr(
        default_storage, "delete", lambda path: seen.append((path, MediaAsset.objects.count()))
    )
    images.delete_stored_image({"path": "hero/alt.png"})
    assert seen == [("hero/alt.png", 0)]


def test_delete_removes_row_and_file_and_a_row_without_a_file(media):
    _saved_photo(media)
    images.delete_stored_image({"path": "hero/alt.png"})
    MediaAsset.objects.create(path="hero/weg.png", url="/media/hero/weg.png", folder="hero")
    images.delete_stored_image({"path": "hero/weg.png"})
    images.delete_stored_image({"url": "/media/hero/ohne-pfad.png"})
    assert _files(media) == [] and not MediaAsset.objects.exists()

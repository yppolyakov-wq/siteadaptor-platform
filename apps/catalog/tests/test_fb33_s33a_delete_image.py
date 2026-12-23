"""FB-33 33a: уборка файла не бросает из-за базы — журнал, возврат, файл цел.

`delete_stored_image` зовут и из обработчиков ошибок: транзакция вызывающего там уже оборвана, и своя
ошибка уборки подменяла бы исходную. Сбой хранилища по-прежнему идёт наружу (32-ER)."""

import logging

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import (
    DatabaseError,
    InterfaceError,
    OperationalError,
    connection,
    connections,
    transaction,
)

from apps.catalog import images
from apps.core.models import MediaAsset
from apps.core.tests.test_fb33_s30e_banner_slide_url import media

__all__ = ["media"]  # фикстура: своё хранилище на тест

pytestmark = pytest.mark.django_db

LOGGER = "apps.catalog.images"


@pytest.fixture
def photo(media):
    path = default_storage.save("promotions/s33a.jpg", ContentFile(b"x"))
    MediaAsset.objects.create(path=path, url="/x", folder="promotions")
    return path


def _only_error(caplog):
    [record] = [r for r in caplog.records if r.name == LOGGER]
    assert record.levelno == logging.ERROR and record.exc_info
    return record.getMessage()


def _broken_sql():
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM es_gibt_diese_tabelle_nicht")


def test_aborted_outer_transaction_keeps_the_file_and_the_first_error(photo, caplog):
    """Обработчик ошибки внутри оборванной транзакции: наружу идёт исходная ошибка, не уборка."""
    with pytest.raises(DatabaseError, match="es_gibt_diese_tabelle_nicht"), transaction.atomic():
        try:
            _broken_sql()
        except DatabaseError:
            images.delete_stored_image({"path": photo})
            raise
    assert default_storage.exists(photo)
    assert MediaAsset.objects.filter(path=photo).exists()
    message = _only_error(caplog)
    assert photo in message and images._schema_name() in message and "kept" in message


def test_transaction_marked_for_rollback_keeps_the_file(photo, caplog):
    """Django сам запретил запросы (`needs_rollback`) — та же ветка, другое исключение."""
    with transaction.atomic():
        transaction.set_rollback(True)
        images.delete_stored_image({"path": photo})
    assert default_storage.exists(photo)
    assert photo in _only_error(caplog)


@pytest.mark.parametrize("error", [OperationalError, InterfaceError])
def test_lost_connection_keeps_the_file(photo, caplog, monkeypatch, error):
    def lost():
        raise error("connection is closed")

    with monkeypatch.context() as m:
        m.setattr(connections["default"], "savepoint", lost)
        images.delete_stored_image({"path": photo})
    assert default_storage.exists(photo)
    assert "kept" in _only_error(caplog)


def test_failure_after_the_file_is_gone_is_not_reported_as_kept(photo, caplog, monkeypatch):
    """Сбой на ВЫХОДЕ из транзакции: файла уже нет, журнал не должен говорить обратное."""
    real = connection.savepoint_commit

    def commit(sid):
        if not default_storage.exists(photo):
            raise OperationalError("server closed the connection")
        real(sid)

    with monkeypatch.context() as m:
        m.setattr(connections["default"], "savepoint_commit", commit)
        images.delete_stored_image({"path": photo})
    assert not default_storage.exists(photo)
    message = _only_error(caplog)
    assert photo in message and "kept" not in message and "already deleted" in message


def test_storage_failure_still_reaches_the_caller_and_keeps_the_row(photo, monkeypatch):
    def broken(_path):
        raise OSError("storage")

    monkeypatch.setattr(default_storage, "delete", broken)
    with pytest.raises(OSError, match="storage"):
        images.delete_stored_image({"path": photo})
    assert MediaAsset.objects.filter(path=photo).exists()

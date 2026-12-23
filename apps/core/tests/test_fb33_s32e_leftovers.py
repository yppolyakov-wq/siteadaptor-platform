"""FB-33 32e (остатки 31-CD-low): реестр файлов, запись баннера, админка бизнеса, образец адреса фото.

Общий принцип: сбой виден в журнале, а файл, на который ещё может быть ссылка, не удаляется."""

import logging

import pytest
from django.core.files.storage import default_storage
from django.db import DatabaseError, connection, transaction

from apps.catalog import images
from apps.core import banner_views, banners
from apps.core.models import Banner, MediaAsset
from apps.core.tests.test_fb30_banner_form import _tenant
from apps.core.tests.test_fb33_s30e_banner_slide_url import (
    _back_request,
    _files,
    _form,
    _png,
    _post,
    _saved_photo,
    media,
)
from apps.tenants import siteconfig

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


# --- 2. запись баннера: `core/banner_views.py` ------------------------------------------------


def _edit(banner, **extra):
    return _post(banner_views.banner_edit, _tenant(), _form(**extra), pk=banner.pk)


def _refused_records(caplog):
    return [r for r in caplog.records if "photo url refused" in r.getMessage()]


def test_refused_own_upload_is_an_error_and_a_foreign_address_is_info(media, monkeypatch, caplog):
    """Адрес своего хранилища не прошёл проверку — расходятся настройки, а не ввод владельца."""
    with caplog.at_level(logging.INFO, logger="apps.core.banner_views"):
        _post(banner_views.banner_new, _tenant(), _form(b_image_url="https://evil.test/a.png"))
        [foreign] = _refused_records(caplog)
        assert foreign.levelno == logging.INFO
        caplog.clear()
        monkeypatch.setattr(siteconfig, "keep_photo_url", lambda new, saved="": ("", True))
        _post(banner_views.banner_new, _tenant(), _form(b_image=_png()))
    [own] = _refused_records(caplog)
    assert own.levelno == logging.ERROR
    assert not Banner.objects.exists()


@pytest.mark.parametrize("new", [True, False])
def test_failed_banner_write_removes_the_new_upload_only(media, monkeypatch, new):
    saved = _saved_photo(media)
    b = banners.create({"title": "H", "image": {"url": saved, "path": "hero/alt.png"}})
    monkeypatch.setattr(Banner, "save", _broken_sql)
    with pytest.raises(DatabaseError):
        if new:
            _post(banner_views.banner_new, _tenant(), _form(b_image=_png()))
        else:
            _edit(b, b_image=_png())
    assert _files(media) == ["hero/alt.png"], "новый файл убран, старый цел"
    assert list(MediaAsset.objects.values_list("path", flat=True)) == ["hero/alt.png"]
    assert Banner.objects.get().image["path"] == "hero/alt.png"


def _broken_home_check(*args):
    raise RuntimeError("home")


def test_failed_home_check_before_the_write_removes_the_upload(media, monkeypatch):
    monkeypatch.setattr(banners, "home_full", _broken_home_check)
    with pytest.raises(RuntimeError):
        _post(
            banner_views.banner_new,
            _tenant(),
            _form(b_image=_png(), b_home_present="1", b_home="1"),
        )
    assert _files(media) == [] and not MediaAsset.objects.exists()


def test_unknown_link_state_keeps_the_upload(media, monkeypatch, caplog):
    """База не ответила, показывает ли баннер этот файл, — файл остаётся, причина в журнале,
    наружу идёт исходная ошибка."""
    monkeypatch.setattr(Banner, "save", _broken_sql)
    monkeypatch.setattr(Banner.objects, "filter", _broken_sql)
    with caplog.at_level(logging.ERROR, logger="apps.core.banner_views"):
        with pytest.raises(DatabaseError), transaction.atomic():
            _post(banner_views.banner_new, _tenant(), _form(b_image=_png()))
    assert len(_files(media)) == 1
    assert [r for r in caplog.records if "refused upload" in r.getMessage() and r.exc_info]


def test_failed_banner_write_without_an_upload_removes_nothing(media, monkeypatch):
    saved = _saved_photo(media)
    monkeypatch.setattr(Banner, "save", _broken_sql)
    with pytest.raises(DatabaseError):
        _post(banner_views.banner_new, _tenant(), _form(b_image_url=saved))
    assert _files(media) == ["hero/alt.png"]


@pytest.mark.parametrize("step", ["set_show_on", "set_home"])
def test_failure_after_the_banner_is_written_keeps_its_photo(media, monkeypatch, step):
    """Баннер уже записан и показывает новый файл — убрать его значило бы битое фото."""

    def broken(*args, **kwargs):
        raise RuntimeError("place")

    monkeypatch.setattr(banners, step, broken)
    with pytest.raises(RuntimeError):
        _post(
            banner_views.banner_new,
            _tenant(),
            _form(b_image=_png(), b_show_present="1", b_home_present="1"),
        )
    assert _files(media) == [Banner.objects.get().image["path"]]


def test_error_raised_after_the_row_is_saved_never_leaves_a_link_without_a_file(media, monkeypatch):
    """Исключение ПОСЛЕ записи строки (сигнал): строка откатывается вместе с файлом."""
    real = banners.create

    def create_then_fail(raw, **kwargs):
        real(raw, **kwargs)
        raise RuntimeError("signal")

    monkeypatch.setattr(banners, "create", create_then_fail)
    with pytest.raises(RuntimeError):
        _post(banner_views.banner_new, _tenant(), _form(b_image=_png()))
    linked = [b.image.get("path") for b in Banner.objects.all()]
    assert _files(media) == linked


def test_upload_that_a_banner_already_shows_is_never_removed(media):
    """Рубеж в самой уборке: ссылка из базы важнее решения вызывающего."""
    saved = _saved_photo(media)
    banners.create({"title": "H", "image": {"url": saved, "path": "hero/alt.png"}})
    req = _back_request(_tenant(), b_image=_png())
    banner_views._drop_refused_upload(req, {"image": {"url": saved, "path": "hero/alt.png"}})
    assert _files(media) == ["hero/alt.png"]

"""FB-33 30c: правило адреса фото при записи — `siteconfig.photo_url_ok` (одна точка).

Свой путь — только префиксы медиа (`MEDIA_URL`, `STATIC_URL` путём и `/medien/`); сегменты `..`/`.`
(в том числе `%2e` любого регистра), `%2f`, `%5c` и `\\` — отказ до сверки префикса, в обеих ветках
(свой хост и бакет S3; §7.1 п. 2 плана стопки 30). Сохранённое раньше не трогаем — `keep_photo_url`.
"""

import logging

import pytest
from django.core.files.base import ContentFile
from django.test import override_settings

from apps.tenants import siteconfig

pytestmark = pytest.mark.django_db(databases=[])

_CDN = "https://cdn.example/media/"
_S3_STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
        "OPTIONS": {"base_url": _CDN},
    },
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


@pytest.fixture(autouse=True)
def _fresh_storage_origin():
    """31c2: адрес хранилища кэшируется на процесс, а тесты подменяют `default_storage.url`."""
    siteconfig.reset_storage_origin()
    yield
    siteconfig.reset_storage_origin()


@pytest.mark.parametrize(
    "url",
    [
        "",
        "/media/x.jpg",
        "/media/cblock/a.jpg?v=1",
        "/static/x.svg",
        "/static/demo/photos/brot.webp",
        "/medien/demo.svg",
        "/medien/demo.svg?kw=laden&w=1200&h=600",
    ],
)
def test_own_media_paths_are_accepted(url):
    assert siteconfig.photo_url_ok(url) is True


@pytest.mark.parametrize(
    "url",
    [
        "/u/tok/",
        "/accounts/logout/",
        "/old.jpg",
        "/i.jpg",
        "/media",
        "/media/",
        "/mediax/a.jpg",
        "/media/../accounts/logout/",
        "/media/./../x",
        "/media/a/..",
        "/media/./x.jpg",
        "/static/%2E%2E/u/t/",
        "/media/%2e%2e/u/tok/",
        "/media/.%2E/u/tok/",
        "/media/..%2f..%2fx",
        "/media/a%2Fb.jpg",
        "/media/%5cx",
        "/media/a%5Cb.jpg",
        "/media/a\\b.jpg",
        "/medien/../u/tok/",
    ],
)
def test_other_own_paths_and_traversal_are_refused(url):
    assert siteconfig.photo_url_ok(url) is False


def test_demo_kit_and_preset_photo_urls_pass():
    from apps.core import page_presets
    from apps.tenants import demo_images

    assert siteconfig.photo_url_ok(demo_images.demo_image_url("brot")) is True
    assert siteconfig.photo_url_ok(demo_images.demo_image_url("zzz-unknown-kw", cap="X")) is True
    src = repr(page_presets.__dict__)
    assert "/medien/demo.svg" in src


@pytest.mark.django_db
def test_own_upload_url_passes(tmp_path, settings):
    """Адрес своей загрузки (`save_product_image` → `default_storage.url`) проходит правило."""
    from django.core.files.storage import default_storage

    settings.MEDIA_ROOT = str(tmp_path)
    name = default_storage.save("cblock/own.jpg", ContentFile(b"x"))
    assert siteconfig.photo_url_ok(default_storage.url(name)) is True


def test_s3_media_url_bucket_branch_and_own_host_paths():
    """`MEDIA_URL` полным https (S3): `/media/…` своего хоста — не префикс медиа; бакет — веткой S3."""
    with override_settings(STORAGES=_S3_STORAGES, MEDIA_URL=_CDN):
        assert siteconfig.photo_url_ok(_CDN + "cblock/a.jpg") is True
        assert siteconfig.photo_url_ok("/media/cblock/a.jpg") is False
        assert siteconfig.photo_url_ok("/static/x.svg") is True
        assert siteconfig.photo_url_ok("/medien/demo.svg") is True
        for bad in (
            _CDN + "cblock%2F..%2Fx",
            _CDN + "cblock%2f..%2fx",
            _CDN + "%5cx.jpg",
            _CDN + "../x.jpg",
            _CDN + "%2E%2E/x.jpg",
            "https://cdn.example/other/x.jpg",
            "http://cdn.example/media/x.jpg",
            "https://evil.example/media/x.jpg",
        ):
            assert siteconfig.photo_url_ok(bad) is False, bad


def test_storage_origin_warning_once_per_window(monkeypatch, caplog):
    from django.core.files.storage import default_storage

    def boom(name):
        raise RuntimeError("no url")

    monkeypatch.setattr(default_storage, "url", boom)
    monkeypatch.setattr(siteconfig, "_storage_warned_at", 0.0, raising=False)
    caplog.set_level(logging.WARNING, logger=siteconfig.log.name)
    for _ in range(5):
        assert siteconfig.photo_url_ok("https://cdn.example/media/x.jpg") is False
    warns = [r for r in caplog.records if "storage url unavailable" in r.getMessage()]
    assert len(warns) == 1

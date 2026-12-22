"""FB-33 32-ABR: хвосты ревью 32b2 — сбой удаления файла после записи и слайд, удалённый соседней вкладкой."""

import logging
from unittest import mock

import pytest
from django.utils.translation import gettext

from apps.catalog import images
from apps.core.tests import test_fb33_s32b2_studio_write as s32b2
from apps.tenants import siteconfig

pytestmark = pytest.mark.django_db

DOWN = mock.Mock(side_effect=OSError("storage"))


@pytest.fixture(autouse=True)
def _env(settings, tmp_path):
    settings.ROOT_URLCONF = "config.urls_tenant"
    settings.MEDIA_ROOT = str(tmp_path)


@pytest.mark.parametrize("name", s32b2.GALLERIES)
def test_s32abr_failed_cleanup_of_an_extra_file_is_not_a_failed_upload(name, caplog):
    rows, upload, _delete, cap = s32b2.GALLERIES[name]
    tenant = s32b2._parallel(lambda c: rows(c).extend(s32b2._ref(i) for i in range(2, cap)))
    with mock.patch.object(images, "delete_stored_image", DOWN):
        with caplog.at_level(logging.ERROR, logger="apps.core.views"):
            req = upload(tenant, [s32b2._png("a.png"), s32b2._png("b.png")])
    assert len(rows(s32b2._raw(tenant))) == cap
    assert s32b2._notes(req) == [s32b2.LIMIT, "Bilder hochgeladen."]
    assert "public" in caplog.text


def test_s32abr_failed_cleanup_keeps_the_slide_limit_message():
    full = {"heroes": [{"title": str(i)} for i in range(siteconfig._MAX_HEROES)]}
    tenant = s32b2._parallel(lambda c: c.update(full))
    data = {"action": "save_hero_slide", "hero_s_title": "X", "hero_s_image": s32b2._png()}
    with mock.patch.object(images, "delete_stored_image", DOWN):
        req = s32b2._builder(tenant, data)
    assert s32b2._notes(req) == [gettext("Slide limit reached (max 6).")]


def test_s32abr_failed_delete_after_commit_names_the_file(
    caplog, django_capture_on_commit_callbacks
):
    _rows, _upload, delete, _cap = s32b2.GALLERIES["gallery"]
    tenant = s32b2._site()
    with mock.patch.object(images, "delete_stored_image", DOWN):
        with caplog.at_level(logging.ERROR, logger="apps.core.views"):
            with django_capture_on_commit_callbacks(execute=True):
                delete(tenant)
    assert "public" in caplog.text and "gallery/1.jpg" in caplog.text


def test_s32abr_slide_removed_by_another_tab_does_not_come_back():
    tenant = s32b2._parallel(lambda c: c["heroes"].pop(0))
    data = {
        "action": "save_hero_slide",
        "slide_index": "0",
        "hero_s_title": "Neu",
        "hero_s_image": s32b2._png(),
    }
    with mock.patch.object(images, "delete_stored_image") as drop:
        req = s32b2._builder(tenant, data)
    assert s32b2._titles(s32b2._raw(tenant)) == ["Zwei"]
    assert drop.call_count == 1, "загруженный файл не остаётся сиротой"
    notes = s32b2._notes(req)
    assert len(notes) == 1 and "wurden nicht gespeichert" in notes[0]

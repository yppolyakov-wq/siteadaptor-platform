"""FB-33 стопка 20d S15-draft-fp: восстановленный черновик Студии несёт отпечатки текстов
секций главной (`_draft_htx`) — Save восстановленной формы не возвращает тексты, записанные
окном блока после черновика. Замки шли первым коммитом (strict xfail), сняты реализацией."""

from __future__ import annotations

import re
from io import BytesIO

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.core import home_texts, views
from apps.core.tests.test_s15_m5e1a_home_texts import (
    _body,
    _form,
    _htx_base,
    _req,
    _save,
    _tenant,
)
from apps.core.views import site_cblock_photo_edit
from apps.tenants import siteconfig

pytestmark = pytest.mark.django_db

RED = pytest.mark.xfail(strict=True, reason="S15-draft-fp: реализация следующим коммитом")


def _autosave(t, body):
    req = _req("post", "/dashboard/site/preview-draft/", tenant=t, body=body)
    assert views.site_preview_draft(req).status_code == 204
    t.refresh_from_db()
    return t.site_config


def _fps(t):
    return home_texts.fingerprints(siteconfig.normalize(t.site_config))


def _window_writes_about(t, title="Wer wir sind"):
    cfg = siteconfig.normalize(t.site_config)
    cfg["about_title"] = title
    t.site_config = {**t.site_config, **cfg}
    t.save(update_fields=["site_config"])
    t.refresh_from_db()


@RED
def test_autosave_with_htx_base_writes_draft_htx():
    t = _tenant("s15fp1")
    fps = _fps(t)
    cfg = _autosave(t, {"hero_title": "Neu", "htx_base": fps})
    assert cfg["_draft_htx"] == fps


@RED
def test_autosave_body_without_htx_base_keeps_key_untouched():
    t = _tenant("s15fp2")
    cfg = _autosave(t, {"hero_title": "Neu"})
    assert "_draft_htx" not in cfg, "Л4: ключа не было — не появляется"
    fps = _fps(t)
    _autosave(t, {"hero_title": "Neu", "htx_base": fps})
    cfg = _autosave(t, {"hero_title": "Neuer"})
    assert cfg["_draft_htx"] == fps, "тело без базы ключ не стирает"


def test_autosave_ignores_garbage_htx_base():
    t = _tenant("s15fp3")
    junk = {"hero": 5, "zzz": "ab", "about": "x" * 99}
    cfg = _autosave(t, {"hero_title": "Neu", "htx_base": junk})
    assert not cfg.get("_draft_htx")


@RED
def test_restored_form_carries_draft_fingerprints():
    t = _tenant("s15fp4")
    old = _fps(t)
    _autosave(t, {"about_title": "Entwurf", "htx_base": old})
    _window_writes_about(t)
    assert _fps(t)["about"] != old
    body = _body(t)
    assert _htx_base(body, "about") == old, "форма на _draft — отпечаток черновика"
    assert _htx_base(body, "cta") == _fps(t)["cta"], "ключ вне _draft_htx — опубликованный"


@RED
def test_save_of_restored_form_after_window_write_is_stale():
    t = _tenant("s15fp5")
    old = _fps(t)
    _autosave(t, {"about_title": "Entwurf", "htx_base": old})
    _window_writes_about(t)
    body = _body(t)
    cfg, _msgs = _save(t, _form(t, about_title="Entwurf", htx_base_about=_htx_base(body, "about")))
    assert cfg["about_title"] == "Wer wir sind", "текст окна цел"


def test_draft_without_key_behaves_as_before():
    t = _tenant("s15fp6")
    raw = {**t.site_config, "_draft": siteconfig.normalize(t.site_config), "_draft_ts": "t"}
    t.site_config = raw
    t.save(update_fields=["site_config"])
    assert _htx_base(_body(t), "about") == _fps(t)["about"]


@RED
def test_draft_htx_not_in_snapshot_and_history():
    assert "_draft_htx" in siteconfig._SNAPSHOT_EXCLUDE
    snap = siteconfig.push_history({"hero_title": "P", "_draft_htx": {"a": "b"}}, [], "ts")
    assert "_draft_htx" not in snap[0]["config"]


@RED
def test_save_drops_draft_htx():
    t = _tenant("s15fp7")
    _autosave(t, {"hero_title": "Neu", "htx_base": _fps(t)})
    assert "_draft_htx" in t.site_config
    _save(t, _form(t))
    assert not [k for k in t.site_config if k.startswith("_draft")]


@RED
def test_photo_patch_keeps_draft_htx(tmp_path, settings):
    settings.MEDIA_ROOT = str(tmp_path)
    t = _tenant("s15fp8", sections=[{"key": "image", "id": "ph1", "data": {"url": "/a.jpg"}}])
    fps = _fps(t)
    _autosave(t, {"hero_title": "Neu", "htx_base": fps})
    req = _req("post", "/dashboard/site/cblock-photo/", {"pk": "ph1"}, t)
    buf = BytesIO()
    Image.new("RGB", (40, 40), "#abc").save(buf, format="PNG")
    req.FILES["image"] = SimpleUploadedFile("b.png", buf.getvalue(), content_type="image/png")
    assert site_cblock_photo_edit(req).status_code == 200
    t.refresh_from_db()
    assert t.site_config.get("_draft_htx") == fps


@RED
def test_collect_sends_htx_base():
    src = open("templates/tenant/site_home.html", encoding="utf-8").read()
    assert re.search(r"htx_base", src[src.index("function collect()") :][:20000])

"""FB-33 стопка 20d S15-draft-fp: восстановленный черновик Студии несёт отпечатки текстов
секций главной (`_draft_htx`) — Save восстановленной формы не возвращает тексты, записанные
окном блока после черновика. Замки шли первым коммитом (strict xfail), сняты реализацией."""

from __future__ import annotations

import pathlib
import re
from io import BytesIO

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.core import home_texts, views
from apps.core.tests.test_fb27_r2_draft import Browser
from apps.core.tests.test_s15_m5e1a_home_texts import (
    _body,
    _form,
    _htx_base,
    _req,
    _save,
    _tenant,
)
from apps.core.tests.test_s15_m5e1b_home_window import _post as _window_post
from apps.core.tests.test_s15_m5e1b_home_window import _save as _window_save
from apps.core.tests.test_s15_m5e1b_home_window import _shop
from apps.core.views import site_cblock_photo_edit
from apps.tenants import siteconfig

pytestmark = pytest.mark.django_db


def _autosave(t, body, lang_cookie=None):
    req = _req(
        "post", "/dashboard/site/preview-draft/", tenant=t, body=body, lang_cookie=lang_cookie
    )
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


def test_autosave_with_htx_base_writes_draft_htx():
    t = _tenant("s15fp1")
    fps = _fps(t)
    cfg = _autosave(t, {"hero_title": "Neu", "htx_base": fps})
    assert cfg["_draft_htx"] == fps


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


def test_restored_form_carries_draft_fingerprints():
    t = _tenant("s15fp4")
    old = _fps(t)
    _autosave(t, {"about_title": "Entwurf", "htx_base": old})
    _window_writes_about(t)
    assert _fps(t)["about"] != old["about"]
    body = _body(t)
    assert _htx_base(body, "about") == old["about"], "форма на _draft — отпечаток черновика"
    assert _htx_base(body, "cta") == _fps(t)["cta"], "ключ вне _draft_htx — опубликованный"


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


def test_draft_htx_not_in_snapshot_and_history():
    assert "_draft_htx" in siteconfig._SNAPSHOT_EXCLUDE
    snap = siteconfig.push_history({"hero_title": "P", "_draft_htx": {"a": "b"}}, [], "ts")
    assert "_draft_htx" not in snap[0]["config"]


def test_save_drops_draft_htx():
    t = _tenant("s15fp7")
    _autosave(t, {"hero_title": "Neu", "htx_base": _fps(t)})
    assert "_draft_htx" in t.site_config
    _save(t, _form(t))
    assert not [k for k in t.site_config if k.startswith("_draft")]


def _photo_patch(t):
    req = _req("post", "/dashboard/site/cblock-photo/", {"pk": "ph1"}, t)
    buf = BytesIO()
    Image.new("RGB", (40, 40), "#abc").save(buf, format="PNG")
    req.FILES["image"] = SimpleUploadedFile("b.png", buf.getvalue(), content_type="image/png")
    assert site_cblock_photo_edit(req).status_code == 200
    t.refresh_from_db()


def _photo_tenant(slug):
    return _tenant(slug, sections=[{"key": "image", "id": "ph1", "data": {"url": "/a.jpg"}}])


def test_photo_patch_keeps_draft_htx(tmp_path, settings):
    settings.MEDIA_ROOT = str(tmp_path)
    t = _photo_tenant("s15fp8")
    fps = _fps(t)
    _autosave(t, {"hero_title": "Neu", "htx_base": fps})
    _photo_patch(t)
    assert t.site_config.get("_draft_htx") == fps


def test_photo_patch_keeps_draft_lang(tmp_path, settings):
    settings.MEDIA_ROOT = str(tmp_path)
    t = _photo_tenant("s15fp9")
    _autosave(t, {"about_title": "О нас черновик"}, lang_cookie="ru")
    assert t.site_config["_draft_lang"] == "ru"
    _photo_patch(t)
    assert t.site_config.get("_draft_lang") == "ru"


def test_ru_draft_after_photo_patch_not_restored_in_de_form(tmp_path, settings):
    settings.MEDIA_ROOT = str(tmp_path)
    t = _photo_tenant("s15fp10")
    _autosave(t, {"about_title": "О нас черновик"}, lang_cookie="ru")
    _photo_patch(t)
    body = _body(t, lang_cookie="de")
    assert "О нас черновик" not in body, "ru-черновик не подставлен в немецкую форму"
    assert "О нас черновик" in _body(t, lang_cookie="ru"), "на своём языке — восстановлен"


def _collect_body() -> str:
    """Тело `collect()` шаблона Студии без комментариев шаблона (по балансу скобок)."""
    src = pathlib.Path("templates/tenant/site_home.html").read_text(encoding="utf-8")
    src = re.sub(r"\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}", "", src, flags=re.S)
    src = re.sub(r"\{#.*?#\}", "", src, flags=re.S)
    start = src.index("{", src.index("function collect()"))
    depth = 0
    for i in range(start, len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[start : i + 1]
    raise AssertionError("тело collect() не закрыто")


def test_collect_sends_htx_base():
    body = _collect_body()
    loop = re.search(
        r"querySelectorAll\(\s*\"input\[name\^='htx_base_'\]\"\s*\)\.forEach\(\s*function\s*"
        r"\((\w+)\)\s*\{(?P<inner>.*?)\}\s*\);",
        body,
        flags=re.S,
    )
    assert loop, "отпечатки собираются из input[name^=htx_base_]"
    inner = loop.group("inner")
    assert re.search(r"\.name\.slice\(9\)", inner), "ключ — имя без префикса htx_base_"
    assert re.search(r"!==\s*\"present\"", inner), "сентинел htx_base_present исключён"
    assert re.search(r"(\w+)\[k\]\s*=\s*\w+\.value", inner)
    assert re.search(r"payload\.htx_base\s*=\s*htxBase", body[loop.end() :]), "ключ htx_base"
    assert re.search(r"return payload;\s*\}$", body), "отправляемый объект — payload"


def test_partial_htx_base_section_outside_body_is_stale():
    t = _tenant("s15fp11")
    old = _fps(t)
    _autosave(t, {"about_title": "Entwurf", "htx_base": {"hero": old["hero"]}})
    _window_writes_about(t)
    body = _body(t)
    cfg, _msgs = _save(t, _form(t, about_title="Entwurf", htx_base_about=_htx_base(body, "about")))
    assert cfg["about_title"] == "Wer wir sind", "текст окна цел"


def test_old_fingerprint_outside_body_does_not_survive_new_autosave():
    t = _tenant("s15fp12")
    old = _fps(t)
    _autosave(t, {"hero_title": "Neu", "htx_base": old})
    _window_writes_about(t)
    new = _fps(t)
    assert new["about"] != old["about"]
    cfg = _autosave(t, {"hero_title": "Neuer", "htx_base": {"hero": old["hero"]}})
    assert cfg["_draft_htx"] == {**new, "hero": old["hero"]}, "полная карта, без старого about"


def test_draft_lang_not_in_snapshot_and_history():
    assert "_draft_lang" in siteconfig._SNAPSHOT_EXCLUDE
    snap = siteconfig.push_history({"hero_title": "P", "_draft_lang": "ru"}, [], "ts")
    assert "_draft_lang" not in snap[0]["config"]


def test_real_window_write_then_stale_autosave_of_same_tab_is_stale():
    """Ревью №5: настоящее окно (`aufbau_draft.commit`) стирает `_draft*`; та же вкладка
    Студии шлёт новое автосохранение со СТАРЫМ `htx_base` — Save восстановленной формы STALE."""
    t = _shop()
    old = _fps(t)
    _autosave(t, {"about_title": "Entwurf", "htx_base": old})
    b = Browser(t)
    _window_post(b, "about", f_about_title="Wer wir sind")
    _window_save(b)
    t.refresh_from_db()
    assert not [k for k in t.site_config if k.startswith("_draft")], "окно стёрло черновик"
    assert siteconfig.normalize(t.site_config)["about_title"] == "Wer wir sind"
    cfg = _autosave(t, {"about_title": "Entwurf", "htx_base": old})
    assert cfg["_draft_htx"]["about"] == old["about"]
    body = _body(t)
    assert _htx_base(body, "about") == old["about"]
    cfg, _msgs = _save(t, _form(t, about_title="Entwurf", htx_base_about=_htx_base(body, "about")))
    assert cfg["about_title"] == "Wer wir sind", "текст окна цел"

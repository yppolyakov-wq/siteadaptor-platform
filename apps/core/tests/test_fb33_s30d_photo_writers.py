"""FB-33 30d (29h): прочие писатели адреса фото в Студии — то же правило записи, что у Save.

Одно правило — `siteconfig.keep_photo_url` / `check_photo_url`; на уровне конфига —
`siteconfig.guard_photo_urls(new, old)`. Писатели: черновик Студии (`site_preview_draft`: `hero_image`
и C-блоки `sections`/`page_blocks` — отказ молча, прежнее значение, решение §3 п. 3), обложки
разделов (`sections_view`), вставка шаблона блока и страницы, откат версии (внешний адрес не
переносится — текущее/пусто и «Ungültige URL.», решение §3 п. 1). Поля адреса — `maxlength` =
`PHOTO_URL_MAX`. Сканер: запись ключей адреса фото во вьюхах — только в известных писателях.
"""

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from django.conf import settings as dj_settings
from django.contrib.messages import get_messages
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory

from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory

EVIL = "https://evil.example/p.gif"
OWN = "/media/cblock/own.jpg"
TEMPLATES = Path(dj_settings.BASE_DIR) / "templates" / "tenant"


@pytest.fixture(autouse=True)
def _tenant_urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _req(path, data=None, tenant=None):
    req = RequestFactory().post(path, data or {})
    SessionMiddleware(lambda r: None).process_request(req)
    MessageMiddleware(lambda r: None).process_request(req)
    req.user = SimpleNamespace(is_authenticated=True)
    req.tenant = tenant
    return req


def _notes(req):
    return [str(m) for m in get_messages(req)]


def _cfg(tenant):
    tenant.refresh_from_db()
    return siteconfig.normalize(tenant.site_config)


def _img(bid, url):
    return {"key": "image", "id": bid, "enabled": True, "data": {"url": url, "caption": ""}}


def _block(cfg, bid):
    for b in cfg.get("sections") or []:
        if b.get("id") == bid:
            return b
    for blocks in (cfg.get("page_blocks") or {}).values():
        for b in blocks:
            if b.get("id") == bid:
                return b
    return None


# --- правило на уровне конфига ---------------------------------------------------------


def test_guard_photo_urls_covers_every_photo_key():
    old = {
        "hero_image": "/media/h.jpg",
        "archetypes": {"catalog": {"hero_image": "/media/a.jpg"}},
        "heroes": [{"image": "/media/s.jpg"}],
        "sections": [_img("b1", "/media/b1.jpg")],
        "page_blocks": {"catalog": [_img("p1", "/media/p1.jpg")]},
    }
    new = {
        "hero_image": EVIL,
        "archetypes": {"catalog": {"hero_image": EVIL}, "events": {"hero_image": EVIL}},
        "heroes": [{"image": EVIL}, {"image": EVIL}],
        "sections": [_img("b1", EVIL), _img("b2", EVIL), _img("b3", OWN)],
        "page_blocks": {"catalog": [_img("p1", EVIL)]},
    }
    refused = siteconfig.guard_photo_urls(new, old)
    assert refused
    assert new["hero_image"] == "/media/h.jpg"
    assert new["archetypes"]["catalog"]["hero_image"] == "/media/a.jpg"
    assert new["archetypes"]["events"]["hero_image"] == ""
    assert [h["image"] for h in new["heroes"]] == ["", ""]  # 31c1 (AB-L6): не фото соседа
    assert [b["data"]["url"] for b in new["sections"]] == ["/media/b1.jpg", "", OWN]
    assert new["page_blocks"]["catalog"][0]["data"]["url"] == "/media/p1.jpg"


def test_guard_photo_urls_keeps_unchanged_stored_external():
    old = {"hero_image": "https://cdn.example/x.jpg", "sections": [_img("b1", EVIL)]}
    new = {"hero_image": "https://cdn.example/x.jpg", "sections": [_img("b1", EVIL)]}
    assert siteconfig.guard_photo_urls(new, old) == []
    assert new["hero_image"] == "https://cdn.example/x.jpg"
    assert new["sections"][0]["data"]["url"] == EVIL


# --- 1. черновик Студии ----------------------------------------------------------------


def _draft(tenant, payload):
    from apps.core import views

    req = _req("/dashboard/site/preview-draft/", tenant=tenant)
    req._body = json.dumps(payload).encode()
    req.META["CONTENT_TYPE"] = "application/json"
    resp = views.site_preview_draft(req)
    assert resp.status_code in (200, 204)
    return req.session.get("site_preview_draft") or {}


@pytest.mark.django_db
def test_draft_refuses_foreign_hero_image_and_keeps_published():
    tenant = TenantFactory(
        schema_name="public", slug="s30dd", name="D", site_config={"hero_image": "/media/h.jpg"}
    )
    assert _draft(tenant, {"hero_image": EVIL})["hero_image"] == "/media/h.jpg"
    assert _draft(tenant, {"hero_image": " " + OWN})["hero_image"] == OWN


@pytest.mark.django_db
def test_draft_keeps_unchanged_stored_external_hero_image():
    tenant = TenantFactory(
        schema_name="public",
        slug="s30dd2",
        name="D2",
        site_config={"hero_image": "https://cdn.example/old.jpg"},
    )
    assert _draft(tenant, {"hero_image": "https://cdn.example/old.jpg"})["hero_image"] == (
        "https://cdn.example/old.jpg"
    )


@pytest.mark.django_db
def test_draft_refuses_foreign_cblock_photo_in_sections_and_page_blocks():
    tenant = TenantFactory(
        schema_name="public",
        slug="s30dd3",
        name="D3",
        site_config={
            "sections": [_img("b1", "/media/b1.jpg"), _img("b2", ""), _img("b3", "")],
            "page_blocks": {"catalog": [_img("p1", "/media/p1.jpg")]},
        },
    )
    draft = _draft(
        tenant,
        {
            "sections": [_img("b1", EVIL), _img("b2", EVIL), _img("b3", OWN)],
            "page_blocks": {"catalog": [_img("p1", EVIL)]},
        },
    )
    assert _block(draft, "b1")["data"]["url"] == "/media/b1.jpg"
    assert _block(draft, "b2")["data"]["url"] == ""
    assert _block(draft, "p1")["data"]["url"] == "/media/p1.jpg"
    assert _block(draft, "b3")["data"]["url"] == OWN


# --- 2. обложки разделов ---------------------------------------------------------------


@pytest.mark.django_db
def test_sections_cover_refuses_foreign_url_with_a_note():
    from apps.core import views

    tenant = TenantFactory(
        schema_name="public",
        slug="s30dc",
        name="C",
        site_config={"archetypes": {"catalog": {"hero_image": "/media/c.jpg"}}},
    )
    req = _req("/dashboard/site/sections/", {"hero_catalog": EVIL}, tenant)
    assert views.sections_view(req).status_code == 302
    assert _cfg(tenant)["archetypes"]["catalog"]["hero_image"] == "/media/c.jpg"
    assert siteconfig.photo_url_note() in _notes(req)
    req = _req("/dashboard/site/sections/", {"hero_catalog": OWN}, tenant)
    views.sections_view(req)
    assert _cfg(tenant)["archetypes"]["catalog"]["hero_image"] == OWN


@pytest.mark.django_db
def test_sections_cover_keeps_unchanged_stored_external():
    from apps.core import views

    tenant = TenantFactory(
        schema_name="public",
        slug="s30dc2",
        name="C2",
        site_config={"archetypes": {"catalog": {"hero_image": "https://cdn.example/c.jpg"}}},
    )
    req = _req("/dashboard/site/sections/", {"hero_catalog": "https://cdn.example/c.jpg"}, tenant)
    views.sections_view(req)
    assert _cfg(tenant)["archetypes"]["catalog"]["hero_image"] == "https://cdn.example/c.jpg"
    assert siteconfig.photo_url_note() not in _notes(req)


# --- 3. шаблоны блока и страницы -------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("url, expect", [(EVIL, ""), (OWN, OWN)])
def test_use_block_template_does_not_carry_a_foreign_photo(url, expect):
    from apps.core import views

    tenant = TenantFactory(
        schema_name="public",
        slug=f"s30dt{len(url)}",
        name="T",
        site_config={
            "block_templates": {"tplA": {"key": "image", "label": "P", "data": {"url": url}}}
        },
    )
    req = _req("/dashboard/site/home/", {"action": "use_block_template:tplA"}, tenant)
    views.home_builder_view(req)
    imgs = [s for s in _cfg(tenant)["sections"] if s["key"] == "image"]
    assert imgs and imgs[-1]["data"]["url"] == expect
    assert (siteconfig.photo_url_note() in _notes(req)) is (url == EVIL)


@pytest.mark.django_db
def test_use_page_template_does_not_carry_a_foreign_photo():
    from apps.core import views

    tenant = TenantFactory(
        schema_name="public",
        slug="s30dp",
        name="P",
        site_config={
            "sections": [_img("b1", "/media/b1.jpg")],
            "page_templates": {
                "ptA": {
                    "label": "K",
                    "sections": [_img("b1", EVIL), _img("b9", EVIL), _img("b8", OWN)],
                }
            },
        },
    )
    req = _req("/dashboard/site/home/", {"action": "use_page_template:ptA"}, tenant)
    views.home_builder_view(req)
    cfg = _cfg(tenant)
    assert _block(cfg, "b1")["data"]["url"] == "/media/b1.jpg"
    assert _block(cfg, "b9")["data"]["url"] == ""
    assert _block(cfg, "b8")["data"]["url"] == OWN
    assert siteconfig.photo_url_note() in _notes(req)


# --- 4. откат версии -------------------------------------------------------------------


@pytest.mark.django_db
def test_restore_version_does_not_carry_foreign_photos():
    from apps.core import views

    snap = {
        "hero_image": EVIL,
        "archetypes": {"catalog": {"hero_image": EVIL}},
        "heroes": [{"image": EVIL, "title": "S"}],
        "sections": [_img("b1", EVIL), _img("b2", OWN)],
        "page_blocks": {"catalog": [_img("p1", EVIL)]},
    }
    tenant = TenantFactory(
        schema_name="public",
        slug="s30dr",
        name="R",
        site_config={
            "hero_image": "/media/h.jpg",
            "sections": [_img("b1", "/media/b1.jpg")],
            "history": [{"ts": "2026-12-01T10:00:00+00:00", "config": snap}],
        },
    )
    req = _req("/dashboard/site/home/", {"action": "restore_version:0"}, tenant)
    views.home_builder_view(req)
    cfg = _cfg(tenant)
    assert cfg["hero_image"] == "/media/h.jpg"
    assert cfg["archetypes"]["catalog"]["hero_image"] == ""
    assert all(h.get("image") != EVIL for h in cfg.get("heroes") or [])
    assert _block(cfg, "b1")["data"]["url"] == "/media/b1.jpg"
    assert _block(cfg, "b2")["data"]["url"] == OWN
    assert _block(cfg, "p1")["data"]["url"] == ""
    assert _notes(req).count(siteconfig.photo_url_note()) == 1


@pytest.mark.django_db
def test_restore_version_keeps_own_photos():
    from apps.core import views

    snap = {"hero_image": "/media/old.jpg", "sections": [_img("b1", "/media/old1.jpg")]}
    tenant = TenantFactory(
        schema_name="public",
        slug="s30dr2",
        name="R2",
        site_config={
            "hero_image": "/media/h.jpg",
            "history": [{"ts": "2026-12-01T10:00:00+00:00", "config": snap}],
        },
    )
    req = _req("/dashboard/site/home/", {"action": "restore_version:0"}, tenant)
    views.home_builder_view(req)
    cfg = _cfg(tenant)
    assert cfg["hero_image"] == "/media/old.jpg"
    assert _block(cfg, "b1")["data"]["url"] == "/media/old1.jpg"
    assert siteconfig.photo_url_note() not in _notes(req)


# --- патч фото: сбой хранилища при отказе адреса -----------------------------------------


@pytest.mark.django_db
def test_photo_patch_refused_url_survives_storage_delete_failure(caplog):
    """29-B-review-low (5): сбой хранилища при удалении отклонённого файла — лог, ответ прежний."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.catalog import images
    from apps.core import views

    tenant = TenantFactory(
        schema_name="public", slug="s30dx", name="X", site_config={"sections": [_img("b1", "")]}
    )
    req = _req(
        "/dashboard/site/cblock-photo/",
        {"pk": "b1", "image": SimpleUploadedFile("a.jpg", b"x", content_type="image/jpeg")},
        tenant,
    )
    ref = {"url": EVIL, "path": "cblock/a.jpg", "name": "a.jpg"}
    with (
        mock.patch.object(images, "save_product_image", return_value=ref),
        mock.patch.object(images, "delete_stored_image", side_effect=OSError("s3 down")),
    ):
        resp = views.site_cblock_photo_edit(req)
    assert resp.status_code == 400
    assert json.loads(resp.content)["error"] == siteconfig.photo_url_note()
    own = [r for r in caplog.records if "refused cblock photo not deleted" in r.getMessage()]
    assert len(own) == 1 and "s3 down" in str(own[0].exc_info[1])


# --- поля адреса: потолок ----------------------------------------------------------------


def test_photo_url_inputs_carry_the_cap():
    cap = f'maxlength="{siteconfig.PHOTO_URL_MAX}"'
    home = (TEMPLATES / "site_home.html").read_text()
    tag = next(t for t in home.split("<input") if 'name="hero_image"' in t)
    assert cap in tag and "https://…" not in tag
    row = (TEMPLATES / "_cb_row.html").read_text()
    url_tags = [t for t in row.split("<input") if '_url" value="{{ b.data.url }}"' in t]
    assert len(url_tags) == 3 and all(cap in t for t in url_tags)
    sec = (TEMPLATES / "site_sections.html").read_text()
    tag = next(t for t in sec.split("<input") if 'name="hero_{{ a.key }}"' in t)
    assert cap in tag


# --- сканер: запись ключей адреса фото — только известные писатели -----------------------

_PHOTO_KEYS = {"hero_image", "image", "url"}
#: функция `apps/core/views.py` → причина, почему её запись адреса фото проходит правило
_WRITERS = {
    "_read_cblock_data": "Save Студии: check_photo_url (29c)",
    "home_builder_view": "Save баннера keep_photo_url (29g); шаблоны/откат — guard_photo_urls (30d)",
    "_upload_cover_hero": "адрес своей загрузки save_product_image",
    "put_hero": "тело `_upload_cover_hero` под блокировкой строки: адрес своей загрузки save_product_image",
    "sections_view": "обложки разделов keep_photo_url (30d)",
    "site_preview_draft": "черновик guard_photo_urls (30d)",
    "_hero_slide_from_post": "слайды heroes[]: адрес только своей загрузки, POST-адрес не читается (30e)",
    "_save_hero_slide": "слайды heroes[]: своя загрузка или фото того же слайда из свежей строки (32b2)",
    "put_covers": "тело `sections_view` под блокировкой строки, keep_photo_url (32b2)",
    "put_slide": "тело `_save_hero_slide` под блокировкой строки (32b2)",
    "save_hero_slide": "слайды heroes[]: адрес только своей загрузки (30e)",
    "_keep_fresh_cblock_photo": "переносит опубликованный адрес (28g), не ввод",
    "site_cblock_photo_edit": "патч фото: адрес своей загрузки, photo_url_ok (29c)",
    "_patch": "вложенная функция патча фото (site_cblock_photo_edit)",
    # 30-ABR (вопрос 4): словари-литералы тоже запись — эти несут ссылки, не фото
    "_read_cblock_fields": "сырые поля формы; правило — в _read_cblock_data (29c)",
    "share_preview_issue": "ответ JSON со ссылкой предпросмотра, не фото",
}


def _subscript_key(node):
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        return node.slice.value
    return None


def _writes_photo_key(node) -> bool:
    """30-ABR (вопрос 4): запись ключа фото любым видом — `x["url"] = …` (и кортежем, `+=`,
    с аннотацией), словарь-литерал `{"url": …}`, `.update(url=…)`, `.setdefault("url", …)`."""
    if isinstance(node, ast.Assign):
        for t in node.targets:
            for tt in t.elts if isinstance(t, ast.Tuple) else [t]:
                if _subscript_key(tt) in _PHOTO_KEYS:
                    return True
    if isinstance(node, (ast.AugAssign, ast.AnnAssign)):
        return _subscript_key(node.target) in _PHOTO_KEYS
    if isinstance(node, ast.Dict):
        return any(isinstance(k, ast.Constant) and k.value in _PHOTO_KEYS for k in node.keys)
    if isinstance(node, ast.Call):  # config_write.put(cfg, u, …, "hero_image"): ключи — с третьего
        name = getattr(node.func, "attr", "") or getattr(node.func, "id", "")
        if name == "put" and any(
            isinstance(a, ast.Constant) and a.value in _PHOTO_KEYS for a in node.args[2:]
        ):
            return True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr in ("update", "setdefault") and any(
            kw.arg in _PHOTO_KEYS for kw in node.keywords
        ):
            return True
        if node.func.attr == "setdefault" and node.args:
            first = node.args[0]
            return isinstance(first, ast.Constant) and first.value in _PHOTO_KEYS
    return False


def test_scanner_sees_every_write_form():
    for src in (
        'x["url"] = u',
        'a, x["image"] = 1, u',
        'x["url"] += u',
        'x["url"]: str = u',
        '{"hero_image": u}',
        "x.update(url=u)",
        'x.setdefault("image", u)',
        'config_write.put(cfg, u, "archetypes", key, "hero_image")',
        'put(cfg, u, "hero_image")',
    ):
        assert any(_writes_photo_key(n) for n in ast.walk(ast.parse(src))), src
    assert not any(_writes_photo_key(n) for n in ast.walk(ast.parse('x["title"] = u')))
    assert not any(_writes_photo_key(n) for n in ast.walk(ast.parse('put(cfg, "url", "seo")')))


def test_photo_url_writes_in_studio_views_are_known():
    src = (Path(dj_settings.BASE_DIR) / "apps" / "core" / "views.py").read_text()
    tree = ast.parse(src)
    found = {}
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef):
            continue
        for node in ast.walk(fn):
            if _writes_photo_key(node):
                found.setdefault(fn.name, node.lineno)
    unknown = {name: line for name, line in found.items() if name not in _WRITERS}
    # вложенные функции попадают и под внешнюю — внешняя обязана быть в списке
    assert not unknown, f"запись адреса фото вне известных писателей: {unknown}"

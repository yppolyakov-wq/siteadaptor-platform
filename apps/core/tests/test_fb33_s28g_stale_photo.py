"""FB-33 стопка 28, срез 28g (`26d-stale-tab-photo`): Save Студии и автосохранение черновика
из УСТАРЕВШЕЙ вкладки не откатывают фото C-блока, заменённое на канве другой вкладкой.

Форма несёт исходный адрес фото — скрытое `cb_<id>_url0`. Присланный `url` == `url0`, а у свежей
строки (под блокировкой записи) другой → берётся свежий адрес, INFO в лог. Ручная правка адреса
в этой вкладке (`url` ≠ `url0`) побеждает. Только C-блоки `image`/`image_text`."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from apps.core import views
from apps.core.tests.test_fb33_s24b_studio import _draft_req
from apps.core.tests.test_stu12_groups import _post_builder
from apps.tenants import siteconfig
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _tenant(btype="image", url="/old.jpg", bid="ph1"):
    cfg = siteconfig.normalize(
        {"sections": [{"key": btype, "id": bid, "enabled": True, "data": {"url": url}}]}
    )
    return TenantFactory(site_config=cfg)


def _set_published_url(tenant, url, bid="ph1"):
    """То, что делает `site_cblock_photo_edit` другой вкладки: свежий адрес в строке БД."""
    row = Tenant.objects.get(pk=tenant.pk)
    cfg = dict(row.site_config)
    cfg["sections"] = [
        {**s, "data": {**(s.get("data") or {}), "url": url}} if s.get("id") == bid else s
        for s in cfg["sections"]
    ]
    Tenant.objects.filter(pk=tenant.pk).update(site_config=cfg)


def _url(cfg, bid="ph1"):
    return next(s for s in siteconfig.normalize(cfg)["sections"] if s.get("id") == bid)["data"][
        "url"
    ]


def _save_post(bid, btype, url, url0):
    post = {
        "cb_id": [bid],
        f"cb_type_{bid}": btype,
        f"enabled_cb_{bid}": "on",
        f"order_cb_{bid}": "1",
        f"cb_{bid}_url": url,
    }
    if url0 is not None:
        post[f"cb_{bid}_url0"] = url0
    return post


# ---- Save Студии -----------------------------------------------------------------------------


@pytest.mark.parametrize("btype", ["image", "image_text"])
def test_save_from_stale_tab_keeps_photo_patched_elsewhere(btype, caplog):
    tenant = _tenant(btype)
    _set_published_url(tenant, "/new.jpg")  # другая вкладка заменила фото на канве
    with caplog.at_level(logging.INFO, logger="apps.core.views"):
        cfg = _post_builder(tenant, _save_post("ph1", btype, "/old.jpg", "/old.jpg"))
    assert _url(cfg) == "/new.jpg"
    assert any("stale photo" in r.getMessage() for r in caplog.records)


def test_save_manual_url_edit_in_this_tab_wins():
    tenant = _tenant()
    cfg = _post_builder(tenant, _save_post("ph1", "image", "/media/manual.jpg", "/old.jpg"))
    assert _url(cfg) == "/media/manual.jpg"
    # и при чужом фото: явная правка владельца в этой вкладке — его решение
    tenant = _tenant(bid="ph2")
    _set_published_url(tenant, "/new.jpg", bid="ph2")
    cfg = _post_builder(tenant, _save_post("ph2", "image", "/media/manual.jpg", "/old.jpg"))
    assert _url(cfg, "ph2") == "/media/manual.jpg"


def test_save_without_url0_keeps_old_behaviour():
    """Старая вкладка до деплоя (поля нет) — как раньше: присланное.

    31c1: адрес сверяется со СВЕЖЕЙ строкой, поэтому «присланное» — фото своего медиа."""
    tenant = _tenant(url="/media/old.jpg")
    _set_published_url(tenant, "/new.jpg")
    cfg = _post_builder(tenant, _save_post("ph1", "image", "/media/old.jpg", None))
    assert _url(cfg) == "/media/old.jpg"


def test_save_photo_patched_between_assembly_and_lock(monkeypatch):
    """H4: сборка C-блоков идёт по `request.tenant` без блокировки — правило обязано смотреть на
    строку ПОД блокировкой (`fresh_row`), а не на загруженную в начале запроса.

    32-G3: точка вставки — сверка структуры (первый шаг записи), а не `protect_owned`: тот теперь
    зовётся уже под блокировкой, после чтения свежей строки.

    32-CR: форма меняет и подпись, а старое фото — своё медиа: иначе свежий адрес возвращали
    слияние 32b2 и правило адреса 31c1, и мутация `_photo_fresh_cfgs(request.tenant)` была зелёной."""
    tenant = _tenant(url="/media/old.jpg")
    real = views._structure_is_stale
    called = []

    def _patch_then_check(request, posted_hash):
        called.append(1)
        _set_published_url(tenant, "/late.jpg")  # фото заменено после сборки, до блокировки
        return real(request, posted_hash)

    monkeypatch.setattr(views, "_structure_is_stale", _patch_then_check)
    post = _save_post("ph1", "image", "/media/old.jpg", "/media/old.jpg") | {
        "cb_ph1_caption": "Neu"
    }
    cfg = _post_builder(tenant, post)
    assert called and _url(cfg) == "/late.jpg"
    assert "Neu" in json.dumps(cfg["sections"])


def test_save_block_deleted_elsewhere_is_no_error():
    tenant = _tenant()
    Tenant.objects.filter(pk=tenant.pk).update(site_config=siteconfig.normalize({"sections": []}))
    _post_builder(tenant, _save_post("ph1", "image", "/old.jpg", "/old.jpg"))  # 302, не 500


def test_helper_ignores_non_photo_blocks():
    saved = {"sections": [{"key": "text", "id": "t1", "data": {"url": "/a"}}]}
    fresh = {"sections": [{"key": "text", "id": "t1", "data": {"url": "/b"}}]}
    views._keep_fresh_cblock_photo(saved, fresh, {"cb_t1_url": "/a", "cb_t1_url0": "/a"})
    assert saved["sections"][0]["data"]["url"] == "/a"


# ---- автосохранение черновика ----------------------------------------------------------------


def _draft_body(url, url0, btype="image", bid="ph1"):
    item = {"key": btype, "id": bid, "enabled": True, "data": {"url": url}}
    if url0 is not None:
        item["url0"] = url0
    return json.dumps({"sections": [item]}).encode()


def test_autosave_from_stale_tab_keeps_photo_patched_elsewhere():
    tenant = _tenant()
    _set_published_url(tenant, "/new.jpg")
    req = _draft_req(tenant, _draft_body("/old.jpg", "/old.jpg"))
    assert views.site_preview_draft(req).status_code == 204
    assert _url(req.session["site_preview_draft"]) == "/new.jpg"
    tenant.refresh_from_db()
    assert _url(tenant.site_config["_draft"]) == "/new.jpg"


def test_autosave_ignores_manual_db_draft_photo_of_published_block():
    """28-C ревью (MEDIUM): блок опубликован (/old.jpg), в БД-`_draft` чужой ручной адрес — его не
    подтягиваем в свой черновик (патч фото пишет и опубликованное)."""
    tenant = _tenant()
    draft = siteconfig.normalize(
        {"sections": [{"key": "image", "id": "ph1", "enabled": True, "data": {"url": "/n.jpg"}}]}
    )
    Tenant.objects.filter(pk=tenant.pk).update(site_config={**tenant.site_config, "_draft": draft})
    req = _draft_req(tenant, _draft_body("/old.jpg", "/old.jpg"))
    assert views.site_preview_draft(req).status_code == 204
    assert _url(req.session["site_preview_draft"]) == "/old.jpg"


def test_autosave_manual_edit_wins():
    tenant = _tenant()
    _set_published_url(tenant, "/new.jpg")
    req = _draft_req(tenant, _draft_body("/media/manual.jpg", "/old.jpg"))
    views.site_preview_draft(req)
    assert _url(req.session["site_preview_draft"]) == "/media/manual.jpg"


# ---- форма и клиент --------------------------------------------------------------------------


def test_form_carries_hidden_url0_for_photo_blocks_only():
    row = (ROOT / "templates/tenant/_cb_row.html").read_text()
    assert row.count('name="cb_{{ b.id }}_url0"') == 1
    i = row.index('name="cb_{{ b.id }}_url0"')
    assert 'type="hidden"' in row[row.rindex("<input", 0, i) : i]
    # рядом с адресом фото image/image_text, не у баннера и не у CTA
    head = row[:i]
    assert head.rindex('b.type == "image" or b.type == "image_text"') > head.rindex("{% endif %}")


def test_client_syncs_url0_after_photo_and_sends_it_in_autosave():
    page = (ROOT / "templates/tenant/site_home.html").read_text()
    i = page.index("function postPhoto(")
    body = page[i : page.index('if (op === "remove")', i)]
    assert "_url0']" in body, "своя вкладка: url0 = адрес из ответа postPhoto"
    assert "cb.url0" in page, "автосохранение черновика шлёт исходный адрес"


# ---- 28-C ревью (MEDIUM): черновик чужого языка не решает ------------------------------------


def test_save_ignores_photo_of_foreign_language_draft():
    """Брошенный ru-черновик с другим фото не публикуется Save из de-вкладки, где фото не трогали
    (форма чужой черновик не подставляет — и правило фото на него не опирается)."""
    tenant = _tenant()
    draft = siteconfig.normalize(
        {"sections": [{"key": "image", "id": "ph1", "enabled": True, "data": {"url": "/ru.jpg"}}]}
    )
    Tenant.objects.filter(pk=tenant.pk).update(
        site_config={**tenant.site_config, "_draft": draft, "_draft_lang": "ru"}
    )
    tenant.refresh_from_db()
    cfg = _post_builder(tenant, _save_post("ph1", "image", "/old.jpg", "/old.jpg"))
    assert _url(cfg) == "/old.jpg"


def test_save_does_not_publish_unpublished_manual_draft_photo():
    """28-C ревью (HIGH): ручной адрес X лежит только в БД-`_draft` (автосохранение другой вкладки),
    опубликовано P; Save из вкладки, где фото не трогали (url == url0 == P), публикует P, а не X —
    патч фото пишет и опубликованное, так что расхождение черновика — не замена фото."""
    tenant = _tenant(url="/p.jpg")
    draft = siteconfig.normalize(
        {"sections": [{"key": "image", "id": "ph1", "enabled": True, "data": {"url": "/x.jpg"}}]}
    )
    Tenant.objects.filter(pk=tenant.pk).update(
        site_config={**tenant.site_config, "_draft": draft, "_draft_lang": "de"}
    )
    tenant.refresh_from_db()
    cfg = _post_builder(tenant, _save_post("ph1", "image", "/p.jpg", "/p.jpg"))
    assert _url(cfg) == "/p.jpg"

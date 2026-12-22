"""FB-33 31c2: старые черновики под правилом адреса фото (AB-L8), кэш адреса хранилища (AB-L9).

Черновик, записанный до 30d, мог сохранить внешний адрес фото: ссылка «Teilen» раздала бы его
посетителям, восстановление `_draft` — вернуло бы в форму. Оба места зовут правило записи.
`_storage_origin` кэширует удачный ответ на процесс, сбой — нет.
"""

import copy
import json
import logging
import re

import pytest
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.test import override_settings

from apps.core import views
from apps.core.tests.test_fb33_s30d_photo_writers import (
    EVIL,
    OWN,
    _block,
    _img,
    _notes,
    _req,
    _tenant_urlconf,  # noqa: F401
)
from apps.tenants import siteconfig
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

LEGACY = "https://cdn.example/legacy.jpg"
OLD_DRAFT = {
    "hero_title": "Entwurf",
    "hero_image": EVIL,
    "testimonials": [{"name": "A", "text": "t", "photo": EVIL}],
    "sections": [_img("b1", EVIL), _img("b2", EVIL), _img("b3", OWN), _img("b4", LEGACY)],
}
PUBLISHED = {
    "hero_image": "/media/h.jpg",
    "sections": [_img("b1", "/media/b1.jpg"), _img("b4", LEGACY)],
}


@pytest.fixture(autouse=True)
def _fresh_storage_origin():
    siteconfig.reset_storage_origin()
    yield
    siteconfig.reset_storage_origin()


def _tenant(slug, **extra):
    config = copy.deepcopy({**PUBLISHED, **extra})
    return TenantFactory(schema_name="public", slug=slug, name="S", site_config=config)


def _share(tenant, session=None):
    req = _req("/dashboard/site/share-preview/", tenant=tenant)
    req.session.update(session or {})
    url = json.loads(views.share_preview_issue(req).content)["url"]
    token = re.search(r"/vorschau/([^/]+)/", url).group(1)
    return cache.get(f"share_preview:{token}"), req


def _assert_guarded(cfg):
    assert EVIL not in json.dumps(cfg)
    assert cfg["hero_title"] == "Entwurf"
    assert cfg["hero_image"] == "/media/h.jpg"
    assert _block(cfg, "b1")["data"]["url"] == "/media/b1.jpg"
    assert _block(cfg, "b2")["data"]["url"] == ""
    assert _block(cfg, "b3")["data"]["url"] == OWN
    assert _block(cfg, "b4")["data"]["url"] == LEGACY  # опубликованный внешний не трогаем


# --- «Teilen» ----------------------------------------------------------------------------


@pytest.mark.django_db
def test_share_of_an_old_session_draft_has_no_foreign_photos():
    draft = {**copy.deepcopy(OLD_DRAFT), "_accent": "#112233"}
    shared, req = _share(_tenant("s31c2a"), {"site_preview_draft": draft})
    _assert_guarded(shared)
    assert shared["_accent"] == "#112233"  # normalize акцент черновика снимает — вернуть
    assert req.session["site_preview_draft"]["hero_image"] == EVIL  # черновик владельца не правим


@pytest.mark.django_db
def test_share_of_an_old_db_draft_has_no_foreign_photos():
    tenant = _tenant("s31c2b", _draft=copy.deepcopy(OLD_DRAFT))
    shared, _r = _share(tenant)
    _assert_guarded(shared)
    assert Tenant.objects.get(pk=tenant.pk).site_config["_draft"] == OLD_DRAFT


@pytest.mark.django_db
def test_share_keeps_own_structure_hosts_after_a_refusal():
    host = "product:" + "a" * 32
    blocks = {host: [_img("o1", "/media/o1.jpg")]}
    tenant = _tenant("s31c2c", page_blocks=blocks)
    stored = siteconfig.normalize(tenant.site_config)["page_blocks"][host]
    shared, _r = _share(
        tenant, {"site_preview_draft": {**copy.deepcopy(OLD_DRAFT), "page_blocks": blocks}}
    )
    _assert_guarded(shared)
    assert siteconfig.normalize(shared)["page_blocks"][host] == stored


# --- восстановление `_draft` ---------------------------------------------------------------


def _open_studio(tenant):
    req = _req("/dashboard/site/home/", tenant=tenant)
    req.method = "GET"
    return req, views.home_builder_view(req)


@pytest.mark.django_db
def test_restoring_an_old_draft_drops_foreign_photos_with_a_note():
    tenant = _tenant("s31c2d", _draft=copy.deepcopy(OLD_DRAFT))
    req, resp = _open_studio(tenant)
    assert resp.status_code == 200
    assert EVIL not in resp.content.decode()
    _assert_guarded(req.session["site_preview_draft"])
    assert Tenant.objects.get(pk=tenant.pk).site_config["_draft"] == OLD_DRAFT  # GET не пишет
    assert siteconfig.photo_url_note() in resp.content.decode() or (
        siteconfig.photo_url_note() in _notes(req)
    )


@pytest.mark.django_db
def test_restoring_a_clean_draft_is_silent():
    tenant = _tenant("s31c2e", _draft={**copy.deepcopy(PUBLISHED), "hero_image": OWN})
    req, resp = _open_studio(tenant)
    assert req.session["site_preview_draft"]["hero_image"] == OWN
    assert siteconfig.photo_url_note() not in resp.content.decode()
    assert siteconfig.photo_url_note() not in _notes(req)


# --- кэш адреса хранилища ------------------------------------------------------------------

_S3 = "https://bucket.example/"


def _storage(monkeypatch, *, down=False, base=_S3):
    """Подмена адресов хранилища; возвращает список обращений и переключатель сбоя."""
    calls, state = [], {"down": down, "base": base}

    def url(name):
        calls.append(name)
        if state["down"]:
            raise RuntimeError("no url")
        return state["base"] + name

    monkeypatch.setattr(default_storage, "url", url)
    return calls, state


@pytest.mark.parametrize("base, ok", [(_S3, True), ("/media/", False)])
def test_storage_origin_success_is_asked_once(monkeypatch, base, ok):
    calls, _state = _storage(monkeypatch, base=base)
    assert [siteconfig.photo_url_ok(_S3 + "cblock/a.jpg") for _ in range(4)] == [ok] * 4
    assert len(calls) == 1


def test_storage_origin_failure_is_not_cached(monkeypatch):
    calls, state = _storage(monkeypatch, down=True)
    assert siteconfig.photo_url_ok(_S3 + "cblock/a.jpg") is False
    assert siteconfig.photo_url_ok(_S3 + "cblock/a.jpg") is False
    assert len(calls) == 2
    state["down"] = False
    assert siteconfig.photo_url_ok(_S3 + "cblock/a.jpg") is True


def test_storage_origin_cache_drops_on_settings_change(monkeypatch):
    _calls, state = _storage(monkeypatch)
    assert siteconfig.photo_url_ok(_S3 + "cblock/a.jpg") is True
    state["base"] = "https://other.example/"
    with override_settings(PREPEND_WWW=False):  # любая смена настроек: сигнал `setting_changed`
        assert siteconfig.photo_url_ok(_S3 + "cblock/a.jpg") is False
        assert siteconfig.photo_url_ok("https://other.example/cblock/a.jpg") is True


def test_storage_warning_names_the_suppressed_count(monkeypatch, caplog):
    _storage(monkeypatch, down=True)
    clock = {"now": 1000.0}
    monkeypatch.setattr(siteconfig, "_storage_warned_at", 0.0)
    monkeypatch.setattr(siteconfig, "_storage_suppressed", 0)
    monkeypatch.setattr(siteconfig.time, "monotonic", lambda: clock["now"])
    caplog.set_level(logging.WARNING, logger=siteconfig.log.name)
    for _ in range(4):
        siteconfig.photo_url_ok(_S3 + "cblock/a.jpg")
    clock["now"] += siteconfig._LOG_EVERY
    siteconfig.photo_url_ok(_S3 + "cblock/a.jpg")
    warns = [r.getMessage() for r in caplog.records if "storage url unavailable" in r.getMessage()]
    assert len(warns) == 2
    assert "suppressed: 0" in warns[0] and "suppressed: 3" in warns[1]

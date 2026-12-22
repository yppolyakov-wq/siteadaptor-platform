"""FB-33 31-ABR: находки ревью волны B — блок без id, переводы выпавших строк, свои структуры, «Teilen»."""

import copy
import json

import pytest

from apps.core import views
from apps.core.tests.test_fb33_s30d_photo_writers import (
    EVIL,
    OWN,
    _img,
    _notes,
    _req,
    _tenant_urlconf,  # noqa: F401
)
from apps.core.tests.test_fb33_s31c2_drafts import _share
from apps.core.tests.test_stu12_groups import _post_builder
from apps.tenants import siteconfig
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

LEGACY = "https://old.example/legacy.jpg"
HOST = "product:" + "a" * 32


def _tenant(slug, cfg):
    return TenantFactory(schema_name="public", slug=slug, name="S", site_config=cfg)


def _write(tenant, config):
    req = _req("/dashboard/site/", tenant=tenant)
    refused = views._studio_write(req, config)
    tenant.refresh_from_db()
    return refused, req, tenant.site_config


def _urls(cfg, host=None):
    blocks = cfg["page_blocks"][host] if host else cfg["sections"]
    return [b["data"]["url"] for b in blocks if b.get("key") == "image"]


@pytest.mark.django_db
def test_stored_photo_of_a_block_without_id_survives_any_studio_write():
    """`normalize` даёт блоку без id новый id при каждом вызове — адрес не становится «чужим»."""
    block = {k: v for k, v in _img("x", LEGACY).items() if k != "id"}
    tenant = _tenant("s31abr-noid", {"sections": [block]})
    refused, _req_, cfg = _write(tenant, siteconfig.normalize(tenant.site_config))
    assert refused == [] and _urls(cfg) == [LEGACY]


def test_blocks_with_one_id_keep_their_own_photos():
    cfg = {"sections": [_img("d", LEGACY)], "page_blocks": {"catalog": [_img("d", LEGACY + "?2")]}}
    new = copy.deepcopy(cfg)
    assert siteconfig.guard_photo_urls(new, cfg) == []
    assert new == cfg


def test_photo_of_a_block_that_stays_is_not_a_pass_for_a_new_one():
    old = {"sections": [_img("a", LEGACY)]}
    new = {"sections": [_img("a", OWN), _img("b", LEGACY)]}
    assert siteconfig.guard_photo_urls(new, old) == ["sections.b"]


@pytest.mark.django_db
def test_translations_follow_their_rows_when_a_refused_one_drops_out():
    cfg = siteconfig.normalize(
        {
            "heroes": [{"image": EVIL}, {"title": "Zwei"}, {"title": "Drei"}],
            "before_after": [
                {"before": EVIL, "after": OWN, "text": "A"},
                {"before": OWN, "after": OWN, "text": "B"},
            ],
            "i18n": {
                "en": {
                    "heroes": [{}, {"title": "Two"}, {"title": "Three"}],
                    "before_after": [{"text": "A-en"}, {"text": "B-en"}],
                },
                "ru": {"heroes": [{}, {"title": "Два"}]},
            },
        }
    )
    refused, _req_, saved = _write(_tenant("s31abr-tr", {}), cfg)
    assert set(refused) == {"heroes.0.image", "before_after.0.before"}
    assert [h["title"] for h in saved["heroes"]] == ["Zwei", "Drei"]
    en = saved["i18n"]["en"]
    assert [h.get("title") for h in en["heroes"]] == ["Two", "Three"]
    assert [b.get("text") for b in en["before_after"]] == ["B-en"]
    assert saved["i18n"]["ru"]["heroes"] == [{"title": "Два"}]


@pytest.mark.django_db
def test_hosts_of_own_structures_come_from_the_row_before_the_check():
    tenant = _tenant("s31abr-host", {"page_blocks": {HOST: [_img("p", OWN)]}})
    snap = {"page_blocks": {HOST: [_img("p", EVIL)]}}
    refused, req, cfg = _write(tenant, snap)
    assert refused == [] and "Ungültige URL." not in _notes(req)
    assert _urls(cfg, HOST) == [OWN]


@pytest.mark.django_db
def test_save_keeps_the_photo_replaced_meanwhile_against_an_old_foreign_one():
    """Вкладка без `url0` шлёт прежний внешний адрес, в свежей строке уже своё фото."""
    tenant = _tenant("s31abr-save", siteconfig.normalize({"sections": [_img("ph1", LEGACY)]}))
    fresh = siteconfig.normalize({"sections": [_img("ph1", OWN)]})
    Tenant.objects.filter(pk=tenant.pk).update(site_config=fresh)
    post = {
        "cb_id": ["ph1"],
        "cb_type_ph1": "image",
        "enabled_cb_ph1": "on",
        "order_cb_ph1": "1",
        "cb_ph1_url": LEGACY,
    }
    assert _urls(_post_builder(tenant, post)) == [OWN]


@pytest.mark.django_db
def test_share_of_a_clean_db_draft_has_own_structures():
    raw = {"page_blocks": {HOST: [_img("p", OWN)]}, "_draft": {"hero_title": "E"}}
    draft, _req_ = _share(_tenant("s31abr-share", raw))
    assert draft["hero_title"] == "E" and OWN in json.dumps(draft["page_blocks"][HOST])

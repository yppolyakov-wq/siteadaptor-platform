"""FB-33 30-ABR: находки ревью волны B стопки 30 (адрес фото при записи).

(1) C-блок «Banner» показывает `data.url` фото на витрине — то же правило записи, что у
«Bild»/«Foto + Text» (`PHOTO_URL_BLOCKS`): Save Студии, черновик, шаблоны, откат.
(2) Слайды `heroes[]` без id: перестановка в черновике/откате не делает сохранённый адрес
«чужим» — неизменённым считается любой сохранённый адрес слайда, а не только того же места.
(5) Подсказка поля обложки раздела не предлагает чужой адрес (`https://…/banner.jpg`).
"""

from pathlib import Path

import pytest
from django.conf import settings as dj_settings
from django.http import QueryDict

from apps.core.tests.test_fb33_s30d_photo_writers import (
    OWN,
    _block,
    _cfg,
    _img,
    _notes,
    _req,
    _tenant_urlconf,  # noqa: F401
)
from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory

EVIL = "https://evil.example/p.gif"
LEGACY = "https://old.example/legacy.jpg"  # сохранён до 29c — не переносим, не трогаем


def _banner(bid, url):
    return {"key": "banner", "id": bid, "enabled": True, "data": {"url": url, "title": "T"}}


def test_banner_block_is_a_photo_block():
    assert "banner" in siteconfig.PHOTO_URL_BLOCKS
    data, refused = siteconfig.check_photo_url("banner", {"url": EVIL, "title": "T"}, None)
    assert refused and data["url"] == ""
    data, refused = siteconfig.check_photo_url("banner", {"url": LEGACY}, {"url": LEGACY})
    assert not refused and data["url"] == LEGACY


def test_guard_photo_urls_covers_banner_blocks():
    new = {
        "sections": [_banner("b1", EVIL)],
        "page_blocks": {"catalog": [_banner("p1", EVIL)]},
    }
    old = {"sections": [_banner("b1", "/media/cblock/b1.jpg")]}
    refused = siteconfig.guard_photo_urls(new, old)
    assert len(refused) == 2
    assert new["sections"][0]["data"]["url"] == "/media/cblock/b1.jpg"
    assert new["page_blocks"]["catalog"][0]["data"]["url"] == ""


def test_studio_save_refuses_foreign_banner_url():
    from apps.core.views import _read_cblock_data

    post = QueryDict(mutable=True)
    post.update({"cb_b1_url": EVIL, "cb_b1_title": "T"})
    notes: list = []
    data = _read_cblock_data(post, "b1", "banner", notes, {"url": "/media/cblock/b1.jpg"})
    assert data["url"] == "/media/cblock/b1.jpg"
    assert notes == [siteconfig.photo_url_note()]


def test_guard_photo_urls_heroes_reordered_keep_stored_addresses():
    old = {"heroes": [{"image": LEGACY}, {"image": "/media/cblock/s2.jpg"}]}
    new = {"heroes": [{"image": "/media/cblock/s2.jpg"}, {"image": LEGACY}]}
    assert siteconfig.guard_photo_urls(new, old) == []
    assert [h["image"] for h in new["heroes"]] == ["/media/cblock/s2.jpg", LEGACY]


def test_guard_photo_urls_heroes_foreign_still_refused():
    old = {"heroes": [{"image": LEGACY}]}
    new = {"heroes": [{"image": EVIL}, {"image": LEGACY}]}
    assert siteconfig.guard_photo_urls(new, old) == ["heroes.0.image"]
    assert new["heroes"][0]["image"] != EVIL
    assert new["heroes"][1]["image"] == LEGACY


def test_sections_cover_placeholder_does_not_suggest_a_foreign_url():
    src = (Path(dj_settings.BASE_DIR) / "templates" / "tenant" / "site_sections.html").read_text()
    assert "https://…/banner.jpg" not in src


# --- HIGH (silent-failure-hunter H1): шаблон страницы меняет только `sections` -------------


@pytest.mark.django_db
def test_use_page_template_keeps_photos_it_does_not_touch():
    from apps.core import views

    tenant = TenantFactory(
        schema_name="public",
        slug="s30abrp",
        name="P",
        site_config={
            "hero_image": LEGACY,
            "heroes": [{"image": LEGACY, "title": "S"}],
            "sections": [_img("b1", "/media/cblock/b1.jpg")],
            "page_blocks": {"impressum": [_img("p1", LEGACY)]},
            "page_templates": {"ptA": {"label": "K", "sections": [_img("b8", OWN)]}},
        },
    )
    req = _req("/dashboard/site/home/", {"action": "use_page_template:ptA"}, tenant)
    views.home_builder_view(req)
    cfg = _cfg(tenant)
    assert cfg["hero_image"] == LEGACY
    assert cfg["heroes"][0]["image"] == LEGACY
    assert _block(cfg, "p1")["data"]["url"] == LEGACY
    assert _block(cfg, "b8")["data"]["url"] == OWN
    assert siteconfig.photo_url_note() not in _notes(req)


# --- MEDIUM (security M-1, django): смена вида блока — не «неизменённое фото» -------------


def test_guard_photo_urls_block_that_became_a_photo_is_not_unchanged():
    old = {"sections": [{"key": "button", "id": "Z", "data": {"url": EVIL}}]}
    new = {"sections": [_img("Z", EVIL)]}
    assert siteconfig.guard_photo_urls(new, old) == ["sections.Z"]
    assert new["sections"][0]["data"]["url"] == ""


# --- MEDIUM (security M-2): свежий адрес из `_draft` — только под правилом -----------------


def test_keep_fresh_photo_from_draft_obeys_the_rule():
    from apps.core.views import _keep_fresh_cblock_photo

    post = {"cb_Z_url0": ""}
    saved = {"sections": [_img("Z", "")]}
    published: dict = {"sections": []}
    draft = {"sections": [_img("Z", EVIL)]}
    _keep_fresh_cblock_photo(saved, (published, draft), post)
    assert saved["sections"][0]["data"]["url"] == ""
    draft = {"sections": [_img("Z", OWN)]}
    _keep_fresh_cblock_photo(saved, (published, draft), post)
    assert saved["sections"][0]["data"]["url"] == OWN


def test_keep_fresh_photo_from_published_keeps_stored_external():
    from apps.core.views import _keep_fresh_cblock_photo

    saved = {"sections": [_img("Z", "")]}
    _keep_fresh_cblock_photo(saved, ({"sections": [_img("Z", LEGACY)]},), {"cb_Z_url0": ""})
    assert saved["sections"][0]["data"]["url"] == LEGACY

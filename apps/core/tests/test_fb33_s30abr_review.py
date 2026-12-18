"""FB-33 30-ABR: находки ревью волны B стопки 30 (адрес фото при записи).

(1) C-блок «Banner» показывает `data.url` фото на витрине — то же правило записи, что у
«Bild»/«Foto + Text» (`PHOTO_URL_BLOCKS`): Save Студии, черновик, шаблоны, откат.
(2) Слайды `heroes[]` без id: перестановка в черновике/откате не делает сохранённый адрес
«чужим» — неизменённым считается любой сохранённый адрес слайда, а не только того же места.
(5) Подсказка поля обложки раздела не предлагает чужой адрес (`https://…/banner.jpg`).
"""

from pathlib import Path

from django.conf import settings as dj_settings
from django.http import QueryDict

from apps.tenants import siteconfig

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

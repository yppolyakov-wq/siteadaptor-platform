"""FB-33 31c1: `guard_photo_urls` — отзывы, команда, «Vorher/Nachher», картинки меню; под блокировкой.

У элементов списков нет id: «неизменённое» — адрес есть среди сохранённых того же вида; отказ —
пусто (AB-M6, AB-L6). Проверка — внутри `_studio_write`, Save и черновика, со СВЕЖЕЙ строкой (AB-L7).
"""

import copy
import json

import pytest

from apps.core.tests.test_fb33_s30d_photo_writers import (
    EVIL,
    OWN,
    _cfg,
    _draft,
    _img,
    _notes,
    _req,
    _tenant_urlconf,  # noqa: F401
)
from apps.tenants import siteconfig
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

LEGACY = "https://old.example/legacy.jpg"


def _node(url, children=()):
    return {
        "label": "N",
        "type": "url",
        "target": "/x/",
        "enabled": True,
        "image": url,
        "children": list(children),
    }


def _full(url):
    """Конфиг, где `url` стоит на каждом новом месте фото."""
    return {
        "testimonials": [{"name": "A", "text": "t", "photo": url}],
        "team": [{"name": "B", "role": "r", "photo": url}],
        "before_after": [{"before": url, "after": OWN}, {"before": OWN, "after": url}],
        "menus": {
            "top": {"items": [_node(OWN, [_node(url, [_node(url)])])]},
            "bottom": {"enabled": True, "items": [_node(url)]},
            "footer": {"columns": [{"label": "C", "items": [_node(url)]}]},
        },
    }


PLACES = {
    "testimonials.0.photo",
    "team.0.photo",
    "before_after.0.before",
    "before_after.1.after",
    "menus.top.0.0.image",
    "menus.top.0.0.0.image",
    "menus.bottom.0.image",
    "menus.footer.0.0.image",
}


def test_new_foreign_address_is_emptied_everywhere():
    new = _full(EVIL)
    assert set(siteconfig.guard_photo_urls(new, _full(OWN))) == PLACES
    assert EVIL not in json.dumps(new)
    assert EVIL not in json.dumps(siteconfig.normalize(new))


def test_stored_foreign_address_stays_and_own_is_written():
    new = _full(LEGACY)
    assert siteconfig.guard_photo_urls(new, _full(LEGACY)) == []
    assert new == _full(LEGACY)
    new = _full(OWN)
    assert siteconfig.guard_photo_urls(new, _full(LEGACY)) == []
    assert new == _full(OWN)


def test_reordered_stored_addresses_stay():
    old = {
        "testimonials": [{"name": "A", "photo": LEGACY}, {"name": "B", "photo": OWN}],
        "before_after": [{"before": LEGACY, "after": OWN}],
        "menus": {"top": {"items": [_node(LEGACY)]}},
    }
    new = {
        "testimonials": [{"name": "B", "photo": OWN}, {"name": "A", "photo": LEGACY}],
        "before_after": [{"before": OWN, "after": LEGACY}],
        "menus": {"footer": {"columns": [{"label": "C", "items": [_node(LEGACY)]}]}},
    }
    want = copy.deepcopy(new)
    assert siteconfig.guard_photo_urls(new, old) == []
    assert new == want


def test_address_of_another_kind_is_not_unchanged():
    new = {"team": [{"name": "B", "photo": LEGACY}]}
    old = {"testimonials": [{"name": "A", "photo": LEGACY}]}
    assert siteconfig.guard_photo_urls(new, old) == ["team.0.photo"]


@pytest.mark.parametrize("junk", [None, 5, "x", ["x", None], {"top": 1, "footer": {"columns": 3}}])
def test_malformed_values_do_not_break_the_guard(junk):
    cfg = {k: junk for k in ("testimonials", "team", "before_after", "menus", "heroes")}
    assert siteconfig.guard_photo_urls(copy.deepcopy(cfg), cfg) == []


def test_normalize_keeps_stored_foreign_addresses():
    cfg = siteconfig.normalize(_full(LEGACY))
    assert json.dumps(cfg).count(LEGACY) == len(PLACES)


def test_refused_slide_photo_is_empty_not_the_neighbour():
    new = {"heroes": [{"image": EVIL, "title": "S"}]}
    assert siteconfig.guard_photo_urls(new, {"heroes": [{"image": OWN}]}) == ["heroes.0.image"]
    assert new["heroes"][0]["image"] == ""


# --- писатели ---------------------------------------------------------------------------


def _tenant(slug, cfg):
    return TenantFactory(schema_name="public", slug=slug, name="T", site_config=cfg)


def _home(tenant, action):
    from apps.core import views

    req = _req("/dashboard/site/home/", {"action": action}, tenant)
    views.home_builder_view(req)
    return req


@pytest.mark.django_db
def test_restore_empties_foreign_photos_and_says_it_once():
    tenant = _tenant(
        "s31c1r",
        {"history": [{"ts": "2026-12-01T10:00:00+00:00", "config": _full(EVIL)}]},
    )
    req = _home(tenant, "restore_version:0")
    cfg = _cfg(tenant)
    live = {k: v for k, v in cfg.items() if k != "history"}
    assert EVIL not in json.dumps(live)
    assert cfg["team"][0]["photo"] == ""
    assert EVIL in json.dumps(cfg["history"])  # снимок истории цел
    assert _notes(req).count(siteconfig.photo_url_note()) == 1


@pytest.mark.django_db
def test_studio_write_compares_with_the_locked_row():
    """Строка изменилась между загрузкой запроса и блокировкой: сверка — со свежей."""
    from apps.core import views

    tenant = _tenant("s31c1l", {"hero_image": LEGACY})
    cfg = siteconfig.normalize(tenant.site_config)
    # 32b2: нетронутый запросом ключ и так берётся из свежей строки — запрос его меняет
    cfg["hero_image"] = LEGACY + "?neu"
    Tenant.objects.filter(pk=tenant.pk).update(site_config={"hero_image": OWN})
    req = _req("/dashboard/site/home/", tenant=tenant)
    assert views._studio_write(req, cfg) == ["hero_image"]
    assert _cfg(tenant)["hero_image"] == OWN
    assert siteconfig.photo_url_note() in _notes(req)


@pytest.mark.django_db
def test_page_template_keeps_photo_saved_meanwhile():
    tenant = _tenant(
        "s31c1p",
        {
            "sections": [_img("b1", "")],
            "page_templates": {"ptA": {"label": "K", "sections": [_img("b1", EVIL)]}},
        },
    )
    fresh = {**tenant.site_config, "sections": [_img("b1", OWN)]}
    Tenant.objects.filter(pk=tenant.pk).update(site_config=fresh)
    req = _home(tenant, "use_page_template:ptA")
    blocks = [b for b in _cfg(tenant)["sections"] if b.get("id") == "b1"]
    assert blocks[0]["data"]["url"] == OWN
    assert _notes(req).count(siteconfig.photo_url_note()) == 1


@pytest.mark.django_db
def test_draft_is_silent_and_uses_the_fresh_row():
    tenant = _tenant("s31c1d", {"hero_image": LEGACY})
    Tenant.objects.filter(pk=tenant.pk).update(site_config={"hero_image": OWN})
    draft = _draft(
        tenant,
        {
            "hero_image": LEGACY,
            "menus": _full(EVIL)["menus"],
            "accent": "#112233",
            "testimonials_text": f"A | t | 5 | {EVIL}",
        },
    )
    assert draft["hero_image"] == OWN
    assert EVIL not in json.dumps(draft)
    assert draft["_accent"] == "#112233"  # повторный normalize служебный ключ не теряет
    tenant.refresh_from_db()
    assert tenant.site_config["_draft"] == draft


@pytest.mark.django_db
@pytest.mark.parametrize("stored, sent, want", [("", EVIL, 0), (LEGACY, LEGACY, 4), ("", OWN, 5)])
def test_menu_screen(stored, sent, want):
    from apps.core import views

    tenant = _tenant("s31c1m", {"menus": _full(stored)["menus"]})
    body = {"menus_json": json.dumps(_full(sent)["menus"])}
    req = _req("/dashboard/site/menu/", body, tenant)
    assert views.menu_builder_view(req).status_code == 302
    text = json.dumps(_cfg(tenant)["menus"])
    assert text.count(sent) == want
    assert (siteconfig.photo_url_note() in _notes(req)) is (sent == EVIL)


@pytest.mark.parametrize(
    "sent, photo, refused", [(EVIL, None, 1), (LEGACY, LEGACY, 0), (OWN, OWN, 0)]
)
def test_testimonial_writer(sent, photo, refused):
    from apps.core import home_texts

    cfg = {"testimonials": [{"name": "Z", "text": "z", "photo": LEGACY}]}
    notes: list = []
    form = {"testimonials_text": f"A | neu | 5 | {sent}"}
    assert home_texts.put(cfg, "testimonials", form.get, notes=notes) == home_texts.WRITTEN
    assert cfg["testimonials"][0].get("photo") == photo
    assert notes == [siteconfig.photo_url_note()] * refused


@pytest.mark.django_db
def test_studio_save_refuses_a_new_testimonial_photo_with_a_note():
    tenant = _tenant("s31c1s", {"testimonials": [{"name": "Z", "text": "z", "photo": LEGACY}]})
    from apps.core import views

    body = {
        "content_sections_present": "1",
        "testimonials_text": f"Z | z | | {LEGACY}\nA | neu | 5 | {EVIL}",
    }
    req = _req("/dashboard/site/home/", body, tenant)
    views.home_builder_view(req)
    items = _cfg(tenant)["testimonials"]
    assert [i.get("photo") for i in items] == [LEGACY, None]
    assert _notes(req).count(siteconfig.photo_url_note()) == 1

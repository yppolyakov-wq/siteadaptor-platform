"""FB-33 32b2: запись Студии не отменяет то, что другая вкладка сохранила во время запроса.

`_studio_write` и главный Save — трёхстороннее слияние верхних ключей (начало запроса · запрос · свежая
строка); единица — ключ вместе со своими переводами `i18n.<язык>.<ключ>`: переводы списков лежат по
позиции, и порознь они сели бы на чужие строки. Слайды и галереи — списки внутри одного ключа, их
правит `_studio_update` прямо на свежей строке. Файл удаляется только после записи.
"""

import ast
import inspect
import json
from unittest import mock

import pytest
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext

from apps.catalog import images
from apps.core import views
from apps.core.tests.test_fb33_s30d_photo_writers import _notes, _req
from apps.tenants import siteconfig
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory
from apps.tenants.tests.test_gallery import _png

pytestmark = pytest.mark.django_db

LIMIT = "Galerie-Limit erreicht."


@pytest.fixture(autouse=True)
def _env(settings, tmp_path):
    settings.ROOT_URLCONF = "config.urls_tenant"
    settings.MEDIA_ROOT = str(tmp_path)


def _text(bid, body="B"):
    return {"key": "text", "id": bid, "enabled": True, "data": {"body": body}}


def _ref(i):
    return {"id": f"g{i}", "url": f"/media/gallery/{i}.jpg", "path": f"gallery/{i}.jpg"}


#: конфиг начала запроса
BASE = {
    "hero_title": "Alt",
    "sections": [_text("b1")],
    "heroes": [{"image": "/media/hero/1.jpg", "title": "Eins"}, {"title": "Zwei"}],
    "gallery": [_ref(1)],
    "archetypes": {"catalog": {"intro": "I", "gallery": [_ref(1)]}},
    "block_templates": {"tpl1": {"key": "text", "label": "V", "data": {"body": "T"}}},
    "page_templates": {"pt1": {"label": "P", "sections": [_text("b9")]}},
    "history": [{"ts": "2026-11-01T10:00:00+00:00", "config": {"hero_title": "Version"}}],
    "i18n": {"ru": {"hero_title": "Старый"}},
}
#: чужие ключи, записанные другой вкладкой, пока шёл запрос
FOREIGN = {"about_text": "Neu", "notify": {"order_new": {"email": True}}}


def _site(base=None, fresh=None) -> Tenant:
    """`request.tenant` держит `base`, в базе уже `fresh`."""
    base = siteconfig.normalize(BASE if base is None else base)
    if fresh is None:
        fresh = json.loads(json.dumps(base)) | FOREIGN
        fresh["i18n"]["ru"]["about_text"] = "Новый"
    tenant = TenantFactory(
        schema_name="public",
        slug="s32b2",
        name="C",
        site_config=base,
        enabled_locales=["de", "ru"],
        default_locale="de",
    )
    Tenant.objects.filter(pk=tenant.pk).update(site_config=fresh)
    return tenant


def _raw(tenant) -> dict:
    return Tenant.objects.get(pk=tenant.pk).site_config


def _builder(tenant, data):
    req = _req("/dashboard/site/home/", data, tenant)
    assert views.home_builder_view(req).status_code == 302
    return req


def _sections(tenant, data):
    req = _req("/dashboard/site/sections/", data, tenant)
    assert views.sections_view(req).status_code == 302
    return req


def _inline(tenant, **data):
    req = _req("/x", {}, tenant)
    body = RequestFactory().post("/x", json.dumps(data), content_type="application/json")
    body.session, body.user, body.tenant = req.session, req.user, tenant
    body._messages = req._messages
    assert views.site_inline_edit(body).status_code == 204
    return body


# --- чужой ключ цел у каждого вызова --------------------------------------------------------


def _titles(cfg):
    return [h["title"] for h in cfg["heroes"]]


CALLS = {
    "gallery_video": (
        lambda t: _builder(t, {"action": "save_gallery_video", "gallery_video": "https://y.be/v"}),
        lambda c: c["gallery_video"] == "https://y.be/v",
    ),
    "add_block": (
        lambda t: _builder(t, {"action": "add_block", "block_type": "text"}),
        lambda c: len([s for s in c["sections"] if s.get("id")]) == 2,
    ),
    "add_page_block": (
        lambda t: _builder(
            t, {"action": "add_block", "block_type": "text", "page_key": "stay_rooms"}
        ),
        lambda c: len(c["page_blocks"]["stay_rooms"]) == 1,
    ),
    "copy_builtin": (
        lambda t: _builder(t, {"action": "copy_builtin:products"}),
        lambda c: any(s["key"] == "list" for s in c["sections"]),
    ),
    "save_block_template": (
        lambda t: _builder(t, {"action": "save_block_template:b1", "cb_type_b1": "text"}),
        lambda c: len(c["block_templates"]) == 2,
    ),
    "use_block_template": (
        lambda t: _builder(t, {"action": "use_block_template:tpl1"}),
        lambda c: len([s for s in c["sections"] if s.get("id")]) == 2,
    ),
    "delete_block_template": (
        lambda t: _builder(t, {"action": "delete_block_template:tpl1"}),
        lambda c: not c.get("block_templates"),
    ),
    "use_page_template": (
        lambda t: _builder(t, {"action": "use_page_template:pt1"}),
        lambda c: [s["id"] for s in c["sections"] if s.get("id")] == ["b9"],
    ),
    "delete_page_template": (
        lambda t: _builder(t, {"action": "delete_page_template:pt1"}),
        lambda c: not c.get("page_templates"),
    ),
    "save_version": (
        lambda t: _builder(t, {"action": "save_version", "version_label": "X"}),
        lambda c: c["history"][0]["label"] == "X",
    ),
    "label_version": (
        lambda t: _builder(t, {"action": "label_version:0", "version_label": "X"}),
        lambda c: c["history"][0]["label"] == "X",
    ),
    "restore_version": (
        lambda t: _builder(t, {"action": "restore_version:0"}),
        lambda c: c["hero_title"] == "Version" and len(c["history"]) == 2,
    ),
    "save_slide": (
        lambda t: _builder(t, {"action": "save_hero_slide", "hero_s_title": "Drei"}),
        lambda c: _titles(c) == ["Eins", "Zwei", "Drei"],
    ),
    "delete_slide": (
        lambda t: _builder(t, {"action": "delete_hero_slide", "slide_index": "0"}),
        lambda c: _titles(c) == ["Zwei"],
    ),
    "move_slide": (
        lambda t: _builder(t, {"action": "move_hero_slide", "slide_index": "1", "dir": "up"}),
        lambda c: _titles(c) == ["Zwei", "Eins"],
    ),
    "upload_gallery": (
        lambda t: _builder(t, {"action": "upload_gallery", "images": _png()}),
        lambda c: len(c["gallery"]) == 2,
    ),
    "delete_gallery": (
        lambda t: _builder(t, {"action": "delete_gallery_image", "image_id": "g1"}),
        lambda c: c["gallery"] == [],
    ),
    "builder_cover_hero": (
        lambda t: _builder(
            t, {"action": "upload_cover_hero", "archetype": "catalog", "image": _png()}
        ),
        lambda c: c["archetypes"]["catalog"]["hero_image"],
    ),
    "upload_cover_gallery": (
        lambda t: _sections(
            t, {"action": "upload_cover_gallery", "archetype": "catalog", "images": _png()}
        ),
        lambda c: len(c["archetypes"]["catalog"]["gallery"]) == 2,
    ),
    "delete_cover": (
        lambda t: _sections(
            t, {"action": "delete_cover_image", "archetype": "catalog", "image_id": "g1"}
        ),
        lambda c: not c["archetypes"]["catalog"].get("gallery"),
    ),
    "inline_base": (
        lambda t: _inline(t, field="section_titles.products", value="Brote"),
        lambda c: c["section_titles"]["products"] == "Brote",
    ),
    # перевод: `normalize` отдаёт слой языка ПО ССЫЛКЕ — правка на месте выглядела бы «не менялось»
    "inline_translation": (
        lambda t: _inline(t, field="section_titles.products", value="Хлеб", locale="ru"),
        lambda c: c["i18n"]["ru"]["section_titles"]["products"] == "Хлеб",
    ),
    "main_save": (
        lambda t: _builder(t, {"hero_title": "Neuer Titel"}),
        lambda c: c["hero_title"] == "Neuer Titel",
    ),
}


@pytest.mark.parametrize("name", CALLS)
def test_s32b2_studio_write_keeps_a_parallel_write(name):
    run, done = CALLS[name]
    tenant = _site()
    with CaptureQueriesContext(connection) as ctx:
        run(tenant)
    cfg = _raw(tenant)
    assert done(cfg), "своя правка записана"
    assert {k: cfg.get(k) for k in FOREIGN} == FOREIGN
    assert cfg["i18n"]["ru"]["about_text"] == "Новый"
    sqls = [q["sql"] for q in ctx.captured_queries]
    write = next(i for i, s in enumerate(sqls) if s.startswith('UPDATE "tenants_tenant"'))
    # главный Save берёт строку сам — полной блокировкой
    kind = "FOR UPDATE" if name == "main_save" else "FOR NO KEY UPDATE"
    locks = [i for i, s in enumerate(sqls) if '"tenants_tenant"' in s and kind in s]
    assert locks and locks[0] < write, "запись — от строки, прочитанной под блокировкой"
    assert tenant.site_config == cfg, "объект запроса — то, что записано"


def test_s32b2_every_studio_write_call_is_in_the_table():
    """Новый вызов `_studio_write` — новая строка в CALLS; конфиг для записи берётся копией."""
    tree = ast.parse(inspect.getsource(views))
    found = {}
    for fn in tree.body:
        if isinstance(fn, ast.FunctionDef):
            names = [
                getattr(n.func, "id", "")
                for n in ast.walk(fn)
                if isinstance(n, ast.Call) and getattr(n.func, "id", "").startswith("_studio_")
            ]
            if "_studio_write" in names:
                found[fn.name] = names.count("_studio_write")
                src = ast.unparse(fn)
                assert "_studio_config(request)" in src, fn.name
                assert "cfg = siteconfig.normalize(request.tenant.site_config)" not in src, fn.name
    assert found == {"_copy_builtin_list": 1, "home_builder_view": 7, "site_inline_edit": 1}


# --- слияние --------------------------------------------------------------------------------


def test_s32b2_removed_key_is_a_change_and_translations_follow_their_block():
    base = siteconfig.normalize({**BASE, "catalog_intro": "Weg"})
    base["i18n"]["ru"]["sections"] = [{"data": {"body": "Б1"}}]
    fresh = json.loads(json.dumps(base))
    # другая вкладка вставила блок ПЕРЕД b1 и выровняла переводы
    fresh["sections"].insert(0, _text("b0"))
    fresh["i18n"]["ru"]["sections"].insert(0, {})
    tenant = _site(base, fresh)
    req = _req("/x", {}, tenant)
    cfg = views._studio_config(req)
    cfg.pop("catalog_intro")
    siteconfig.set_overlay_value(cfg, "ru", ("hero_title",), "Новый")
    views._studio_write(req, cfg)
    got = _raw(tenant)
    assert not got.get("catalog_intro")
    assert got["i18n"]["ru"]["hero_title"] == "Новый"
    assert [s["id"] for s in got["sections"] if s.get("id")] == ["b0", "b1"]
    assert got["i18n"]["ru"]["sections"] == fresh["i18n"]["ru"]["sections"]


def test_s32b2_failed_write_leaves_the_request_tenant_untouched():
    tenant = _site()
    before = json.loads(json.dumps(tenant.site_config))
    with mock.patch.object(Tenant, "save", side_effect=RuntimeError):
        with pytest.raises(RuntimeError):
            _inline(tenant, field="section_titles.products", value="Хлеб", locale="ru")
    assert tenant.site_config == before


def test_s32b2_main_save_history_holds_the_fresh_version():
    tenant = _site()
    entry = {"ts": "2026-12-01T10:00:00+00:00", "config": {"hero_title": "P"}, "label": "Parallel"}
    fresh = _raw(tenant)
    fresh["history"].insert(0, entry)
    Tenant.objects.filter(pk=tenant.pk).update(site_config=fresh)
    _builder(tenant, {"hero_title": "Neuer Titel"})
    history = _raw(tenant)["history"]
    assert len(history) == 3
    assert history[0]["config"]["about_text"] == "Neu"
    assert history[1]["label"] == "Parallel"


def test_s32b2_sections_form_can_return_to_the_request_start_value():
    """Форма обложек собирается от свежей строки: значение, равное началу запроса, — всё равно правка."""
    tenant = _site()
    fresh = _raw(tenant)
    fresh["archetypes"]["catalog"]["intro"] = "Parallel"
    Tenant.objects.filter(pk=tenant.pk).update(site_config=fresh)
    _sections(tenant, {"intro_catalog": "I"})
    assert _raw(tenant)["archetypes"]["catalog"]["intro"] == "I"


# --- списки внутри одного ключа -------------------------------------------------------------


def _parallel(change) -> Tenant:
    fresh = siteconfig.normalize(json.loads(json.dumps(BASE)))
    change(fresh)
    return _site(None, fresh)


def test_s32b2_two_slides_in_parallel_survive():
    tenant = _parallel(lambda c: c["heroes"].append({"title": "Parallel"}))
    _builder(tenant, {"action": "save_hero_slide", "hero_s_title": "Drei"})
    assert _titles(_raw(tenant)) == ["Eins", "Zwei", "Parallel", "Drei"]


@pytest.mark.parametrize(
    "data,titles",
    [
        ({"action": "save_hero_slide", "slide_index": "1", "hero_s_title": "Neu"}, ["Neu"]),
        ({"action": "delete_hero_slide", "slide_index": "1"}, []),
        ({"action": "delete_hero_slide", "slide_index": "0"}, ["Zwei"]),
        ({"action": "move_hero_slide", "slide_index": "1", "dir": "up"}, ["Zwei"]),
    ],
)
def test_s32b2_slide_number_follows_the_slide(data, titles):
    """Первый слайд удалили в другой вкладке: номер из запроса — про слайд, а не про место."""
    tenant = _parallel(lambda c: c["heroes"].pop(0))
    _builder(tenant, data)
    assert _titles(_raw(tenant)) == titles


def test_s32b2_slide_keeps_the_fresh_photo_and_over_limit_file_is_removed():
    tenant = _parallel(lambda c: c["heroes"][0].update(image="/media/hero/neu.jpg"))
    _builder(tenant, {"action": "save_hero_slide", "slide_index": "0", "hero_s_title": "E"})
    assert _raw(tenant)["heroes"][0]["image"] == "/media/hero/neu.jpg"
    full = _raw(tenant)
    full["heroes"] = [{"title": str(i)} for i in range(siteconfig._MAX_HEROES)]
    Tenant.objects.filter(pk=tenant.pk).update(site_config=full)
    with mock.patch.object(images, "delete_stored_image") as drop:
        _builder(tenant, {"action": "save_hero_slide", "hero_s_title": "X", "hero_s_image": _png()})
    assert len(_raw(tenant)["heroes"]) == siteconfig._MAX_HEROES
    assert drop.call_count == 1


GALLERIES = {
    "gallery": (
        lambda c: c["gallery"],
        lambda t, f: _builder(t, {"action": "upload_gallery", "images": f}),
        lambda t: _builder(t, {"action": "delete_gallery_image", "image_id": "g1"}),
        siteconfig._MAX_GALLERY,
    ),
    "cover": (
        lambda c: c["archetypes"]["catalog"]["gallery"],
        lambda t, f: _sections(
            t, {"action": "upload_cover_gallery", "archetype": "catalog", "images": f}
        ),
        lambda t: _sections(
            t, {"action": "delete_cover_image", "archetype": "catalog", "image_id": "g1"}
        ),
        siteconfig._MAX_COVER_GALLERY,
    ),
}


@pytest.mark.parametrize("name", GALLERIES)
def test_s32b2_two_photos_in_parallel_survive(name):
    rows, upload, delete, _cap = GALLERIES[name]
    tenant = _parallel(lambda c: rows(c).append(_ref(2)))
    upload(tenant, _png())
    got = rows(_raw(tenant))
    assert [r["id"] for r in got[:2]] == ["g1", "g2"] and len(got) == 3
    assert got[2]["sort_order"] == 2


@pytest.mark.parametrize("name", GALLERIES)
def test_s32b2_delete_keeps_a_parallel_photo(name):
    rows, _upload, delete, _cap = GALLERIES[name]
    tenant = _parallel(lambda c: rows(c).append(_ref(2)))
    delete(tenant)
    assert [r["id"] for r in rows(_raw(tenant))] == ["g2"]


@pytest.mark.parametrize("name", GALLERIES)
def test_s32b2_gallery_limit_is_checked_on_the_fresh_row(name):
    rows, upload, _delete, cap = GALLERIES[name]
    tenant = _parallel(lambda c: rows(c).extend(_ref(i) for i in range(2, cap)))
    assert len(rows(_raw(tenant))) == cap - 1
    with mock.patch.object(images, "delete_stored_image") as drop:
        req = upload(tenant, [_png("a.png"), _png("b.png")])
    got = rows(_raw(tenant))
    assert len(got) == cap
    assert drop.call_count == 1, "не поместившийся файл удалён"
    assert drop.call_args.args[0]["id"] not in {r["id"] for r in got}
    assert _notes(req).count(LIMIT) == 1


@pytest.mark.parametrize("name", GALLERIES)
def test_s32b2_file_is_deleted_only_after_the_write(name, django_capture_on_commit_callbacks):
    _rows, _upload, delete, _cap = GALLERIES[name]
    tenant = _site()
    with mock.patch.object(images, "delete_stored_image") as drop:
        with mock.patch.object(Tenant, "save", side_effect=RuntimeError):
            with django_capture_on_commit_callbacks(execute=False):
                with pytest.raises(RuntimeError):
                    delete(tenant)
        assert drop.call_count == 0, "запись не прошла — файл цел"
        with django_capture_on_commit_callbacks(execute=False) as later:
            delete(tenant)
        assert drop.call_count == 0, "до фиксации записи файл цел"
        for callback in later:
            callback()
    assert [c.args[0]["id"] for c in drop.call_args_list] == ["g1"]


# ── 32-G3: данные кабинета защищает СВЕЖАЯ строка под блокировкой ─────────────────────────

#: кабинетный ключ целиком, кабинетное поле внутри общего ключа и его некабинетный сосед
_OWNED_OLD = {
    "catalog_page_style": "kompakt",
    "hero_style": "",
    "site_defaults": {"card_style": "", "card_radius": 4, "card_shadow": "sm"},
}
_OWNED_NEW = {
    "catalog_page_style": "magazin",
    "hero_style": "split",
    "site_defaults": {"card_style": "deal", "card_radius": 12, "card_shadow": "lg"},
}


def _owned(cfg):
    sd = cfg["site_defaults"]
    pick = ("card_style", "card_radius", "card_shadow")
    return cfg["catalog_page_style"], cfg["hero_style"], tuple(sd.get(k) for k in pick)


def _before_lock(monkeypatch, tenant, change):
    """Соседняя вкладка пишет после сборки конфига, но до блокировки строки главным Save."""
    real = views._structure_is_stale

    def other_tab_first(request, posted_hash):
        Tenant.objects.filter(pk=tenant.pk).update(site_config=change(_raw(tenant)))
        return real(request, posted_hash)

    monkeypatch.setattr(views, "_structure_is_stale", other_tab_first)


@pytest.mark.parametrize("late", [False, True])
def test_s32g3_main_save_keeps_cabinet_settings_saved_by_another_tab(monkeypatch, late):
    """`late=False` — кабинет записал после загрузки формы, `True` — между сборкой и блокировкой."""
    old, new = siteconfig.normalize(_OWNED_OLD), siteconfig.normalize(_OWNED_NEW)
    assert _owned(old) != _owned(new)
    tenant = _site(base=old, fresh=old if late else new)
    if late:
        _before_lock(monkeypatch, tenant, lambda _cfg: new)
    _builder(tenant, {"hero_title": "Neuer Titel"})
    saved = _raw(tenant)
    assert saved["hero_title"] == "Neuer Titel"
    assert _owned(saved) == _owned(new)


def test_s32g3_main_save_without_a_parallel_write_is_unchanged():
    tenant = _site(base=_OWNED_NEW, fresh=siteconfig.normalize(_OWNED_NEW))
    _builder(tenant, {"hero_title": "Neuer Titel"})
    assert _owned(_raw(tenant)) == _owned(siteconfig.normalize(_OWNED_NEW))


def test_s32g3_a_changed_owned_key_still_loses_to_the_stored_row(monkeypatch):
    """Слияние считает ключ изменённым запросом — кабинетное поле всё равно берётся из строки."""
    old, new = siteconfig.normalize(_OWNED_OLD), siteconfig.normalize(_OWNED_NEW)
    tenant = _site(base=old, fresh=new)
    real = siteconfig.normalize_site_defaults
    stale = {**old["site_defaults"], "card_style": "x", "card_radius": 7}
    merge = views._studio_merge

    def forged(config, base, fresh):
        return merge({**config, "site_defaults": stale, "hero_style": "x"}, base, fresh)

    monkeypatch.setattr(views, "_studio_merge", forged)
    _builder(tenant, {"hero_title": "Neuer Titel"})
    saved = _raw(tenant)
    assert saved["site_defaults"]["card_style"] == real(new["site_defaults"])["card_style"]
    assert saved["site_defaults"]["card_radius"] == 7  # некабинетное поле — как прислал запрос
    assert saved["hero_style"] == "split"


@pytest.mark.parametrize("late", [False, True])
def test_s32g3_draft_shows_cabinet_settings_of_the_locked_row(monkeypatch, late):
    old, new = siteconfig.normalize(_OWNED_OLD), siteconfig.normalize(_OWNED_NEW)
    tenant = _site(base=old, fresh=old if late else new)
    if late:
        real = siteconfig.normalize

        def other_tab_first(cfg, *a, **kw):
            # сборка черновика закончена: пишет соседняя вкладка, блокировки ещё нет
            if isinstance(cfg, dict) and cfg.get("hero_title") == "Entwurf":
                Tenant.objects.filter(pk=tenant.pk).update(site_config=new)
            return real(cfg, *a, **kw)

        monkeypatch.setattr(siteconfig, "normalize", other_tab_first)
    req = _req("/dashboard/site/preview/draft/", {}, tenant)
    req._body = json.dumps({"hero_title": "Entwurf"}).encode()
    req.META["CONTENT_TYPE"] = "application/json"
    assert views.site_preview_draft(req).status_code == 204
    draft = _raw(tenant)["_draft"]
    assert draft["hero_title"] == "Entwurf"
    assert (draft["catalog_page_style"], draft["hero_style"]) == ("magazin", "split")
    assert draft["site_defaults"]["card_style"] == "deal"
    assert req.session["site_preview_draft"]["site_defaults"]["card_style"] == "deal"

"""FB-33 M6c1, правки ревью (django-reviewer DR, security-reviewer SR) и стык с M6b2.

DR-M1 — одна точка записи конфига Студии; DR-M2/SR-L1 — блокировка строки до записи;
DR-M3 — автосейв не кладёт хосты своих структур в `_draft`; DR-L4 — пресет на хосте
структуры; DR-L5/SR-L2 — ⚙ по адресу объекта сверяется с путём; DR-L7 — снимок версии без
хостов структур; стык M6b2 — Save Студии обходит копии `type_scope`, превью и автосейв — нет.
"""

from __future__ import annotations

import ast
import copy
import inspect
import uuid

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import legacy, product, set_config, site_ctx
from apps.core.tests.test_fb33_m6c1_studio import (
    _block,
    _builder,
    _db_config,
    _draft_post,
    _host_of,
    _req,
    _seed,
    _subtree,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def site():
    yield from site_ctx()


# ───────── DR-M1: одна точка записи конфига Студии ─────────

#: функции Студии (вьюха, её помощники и эндпоинты канвы), которые пишут `site_config`
STUDIO_WRITERS = (
    "home_builder_view",
    "_copy_builtin_list",
    "_save_hero_slide",
    "_delete_hero_slide",
    "_move_hero_slide",
    "_upload_gallery_images",
    "_delete_gallery_image",
    "_upload_cover_gallery",
    "_upload_cover_hero",
    "_delete_cover_image",
    "site_cblock_photo_edit",
    "site_inline_edit",
)


def _studio_functions():
    from apps.core import views

    tree = ast.parse(inspect.getsource(views))
    return {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}


@pytest.mark.xfail(strict=True, reason="FB-33 M6c1 ревью: ещё не сделано")
def test_m6_studio_config_writes_only_through_store():
    """Каждая запись `site_config` в функциях Студии — через `_studio_store` (он зовёт
    `_studio_keeps_structures`); зеркало `x.site_config = y.site_config` допустимо."""
    funcs = _studio_functions()
    bad = []
    for name in STUDIO_WRITERS:
        node = funcs[name]
        for sub in ast.walk(node):
            if isinstance(sub, ast.Assign):
                for target in sub.targets:
                    if not (isinstance(target, ast.Attribute) and target.attr == "site_config"):
                        continue
                    value = sub.value
                    if isinstance(value, ast.Attribute) and value.attr == "site_config":
                        continue
                    bad.append(f"{name}:{sub.lineno}")
            if isinstance(sub, ast.Call) and any(k.arg == "site_config" for k in sub.keywords):
                bad.append(f"{name}:{sub.lineno} update(site_config=)")
    assert bad == [], bad
    store = ast.unparse(funcs["_studio_store"])
    assert "_studio_keeps_structures" in store


def _many_object_hosts(n=121):
    return {f"product:{uuid.uuid4().hex}": [_block(f"pbx{i}", "X")] for i in range(n)}


@pytest.mark.xfail(strict=True, reason="FB-33 M6c1 ревью: ещё не сделано")
@pytest.mark.parametrize(
    "post",
    [
        {"action": "save_gallery_video", "gallery_video": "https://example.org/v"},
        {"action": "label_version:0", "version_label": "Ostern"},
    ],
    ids=["save_gallery_video", "label_version"],
)
def test_m6_studio_over_cap_object_hosts_bytewise(site, post):
    """Хостов объектов больше потолка `normalize` (`_MAX_OBJECT_HOSTS`): путь Студии их не
    обрезает — поддерево хостов структур байт-в-байт."""
    from apps.tenants import siteconfig

    pages = _many_object_hosts(siteconfig._MAX_OBJECT_HOSTS + 1)
    set_config(
        site,
        page_blocks=pages,
        history=[{"ts": "2026-11-01T10:00:00+00:00", "config": {}}],
    )
    before = copy.deepcopy(_subtree(_db_config(site)))
    _builder(site, post)
    assert _subtree(_db_config(site)) == before


# ───────── DR-M2 / SR-L1: блокировка строки до записи ─────────


def _locked_before_update(queries) -> bool:
    sqls = [q["sql"] for q in queries]
    upd = [i for i, s in enumerate(sqls) if s.startswith('UPDATE "tenants_tenant"')]
    lock = [i for i, s in enumerate(sqls) if "tenants_tenant" in s and "FOR UPDATE" in s]
    return bool(upd) and bool(lock) and min(lock) < min(upd)


@pytest.mark.xfail(strict=True, reason="FB-33 M6c1 ревью: ещё не сделано")
@pytest.mark.parametrize(
    "post",
    [
        {"action": "add_block", "block_type": "text", "page_key": "promos"},
        {"action": "use_block_template:tplm6c1", "page_key": "promos"},
        {"action": "use_page_preset:catalog:standard"},
        {"action": "restore_version:0"},
    ],
    ids=["add_block", "use_block_template", "use_page_preset", "restore_version"],
)
def test_m6_studio_write_locks_row_before_update(site, post):
    obj = legacy(product())
    tpl = {"key": "text", "label": "V", "data": {"title": "T"}}
    _seed(
        site,
        _host_of(obj),
        templates={"tplm6c1": tpl},
        history=[{"ts": "2026-11-01T10:00:00+00:00", "config": {}}],
    )
    with CaptureQueriesContext(connection) as ctx:
        _builder(site, post)
    assert _locked_before_update(ctx.captured_queries)


# ───────── DR-M3: автосейв без хостов своих структур ─────────


@pytest.mark.xfail(strict=True, reason="FB-33 M6c1 ревью: ещё не сделано")
def test_m6_autosave_draft_has_no_structure_hosts(site):
    obj = legacy(product())
    host = _host_of(obj)
    _seed(site, host)
    _draft_post(site, host)
    assert _subtree(_db_config(site)["_draft"]) == {"pb": {}, "i18n": {}}


@pytest.mark.xfail(strict=True, reason="FB-33 M6c1 ревью: ещё не сделано")
def test_m6_restored_draft_shows_current_structure_hosts(site):
    """Хост структуры переписан мимо Студии после автосейва — восстановленный черновик
    Студии показывает новый подсписок, а не старый."""
    from apps.core import views
    from apps.tenants.models import Tenant

    obj = legacy(product())
    host = _host_of(obj)
    _seed(site, host)
    _draft_post(site, host)
    cfg = _db_config(site)
    cfg["page_blocks"][host] = [_block("pbneu", "Neu aus dem Seitenaufbau")]
    Tenant.objects.filter(pk=site.pk).update(site_config=cfg)
    site.refresh_from_db()
    request = _req("get", "/dashboard/site/home/", site)
    views.home_builder_view(request)
    draft = request.session["site_preview_draft"]
    assert [b["id"] for b in draft["page_blocks"][host]] == ["pbneu"]


# ───────── DR-L4: пресет на хосте структуры ─────────


def test_m6_page_preset_refuses_structure_host(site):
    from apps.core import page_presets

    obj = legacy(product())
    host = _host_of(obj)
    cfg = {"page_blocks": {host: [_block("a", "A")]}}
    assert page_presets.apply_page_preset(cfg, host, "standard") is False
    seeded = copy.deepcopy(_subtree(_seed(site, host)))
    _builder(site, {"action": f"use_page_preset:{host}:standard"})
    assert _subtree(_db_config(site)) == seeded


# ───────── DR-L5 / SR-L2: ⚙ по адресу объекта ─────────


@pytest.mark.xfail(strict=True, reason="FB-33 M6c1 ревью: ещё не сделано")
def test_m6_own_code_by_slug_checks_path_even_for_single_candidate(site):
    from apps.core import window_links
    from apps.events.models import Event

    obj = product(slug="m6c1-zwilling")
    model = type(obj)
    # единственный кандидат по адресу — но путь не его: объекта нет
    assert window_links._object_by_key(model, "m6c1-zwilling", "/fremd/m6c1-zwilling/") is None
    assert window_links._object_by_key(model, "m6c1-zwilling", obj.get_absolute_url()) == obj
    assert window_links._object_by_key(Event, "m6c1-zwilling", obj.get_absolute_url()) is None


def test_m6_own_code_path_normalized(site):
    from apps.core import window_links

    obj = product(slug="m6c1-pfad")
    url = obj.get_absolute_url()
    model = type(obj)
    for variant in (url.rstrip("/"), url + "?preview=1", url.rstrip("/") + "?x=1#y"):
        assert window_links._object_by_key(model, "m6c1-pfad", variant) == obj, variant


# ───────── DR-L7: снимок версии без хостов своих структур ─────────


@pytest.mark.xfail(strict=True, reason="FB-33 M6c1 ревью: ещё не сделано")
def test_m6_save_version_snapshot_without_structure_hosts(site):
    obj = legacy(product())
    host = _host_of(obj)
    _seed(site, host)
    _builder(site, {"action": "save_version", "version_label": "Vorher"})
    snap = _db_config(site)["history"][0]["config"]
    assert _subtree(snap) == {"pb": {}, "i18n": {}}


# ───────── стык M6b2 + M6c1: Save Студии обходит копии `type_scope` ─────────


def _own_with_scope(kind="product"):
    """Своя копия товара с блоком «Liste», где остался служебный `scope` (мимо писателя —
    подготовка теста)."""
    obj = product()
    block = {
        "key": "list",
        "id": "lsm6c1",
        "enabled": True,
        "data": {"source": "promotions", "type": "rabatt", "scope": "type", "cols": 3},
    }
    from apps.tenants import siteconfig

    config = siteconfig.normalize(connection.tenant.site_config or {})
    value = {"v": os_.VERSION, **os_.candidate(config, os_.ref(kind, obj), obj)}
    value["rows"] = list(value.get("rows") or []) + [block]
    type(obj)._base_manager.filter(pk=obj.pk).update(structure=value)
    obj.structure = value
    return obj


def _structure_writes(queries) -> int:
    return sum(
        1
        for q in queries
        if q["sql"].startswith("UPDATE") and '"structure"' in q["sql"] and "catalog_" in q["sql"]
    )


@pytest.mark.xfail(strict=True, reason="FB-33 M6c1 ревью: ещё не сделано")
def test_m6_studio_save_walks_type_scope_copies(site, monkeypatch):
    from apps.core import list_blocks

    seen = []
    real = list_blocks.apply_type_scope_copies

    def spy(cfg):
        result = real(cfg)
        seen.append(result)
        return result

    monkeypatch.setattr(list_blocks, "apply_type_scope_copies", spy)
    _own_with_scope()
    _builder(site, {"hero_title": "Neu"})
    assert seen, "Save Студии не обошёл копии"


def test_m6_studio_preview_and_autosave_do_not_walk_copies(site, monkeypatch):
    from apps.core import list_blocks, views

    calls = []
    monkeypatch.setattr(
        list_blocks, "apply_type_scope_copies", lambda cfg: calls.append(cfg) or None
    )
    _own_with_scope()
    with CaptureQueriesContext(connection) as ctx:
        views.site_preview_draft(
            _req("json", "/dashboard/site/preview-draft/", site, {"hero_title": "X"})
        )
    assert calls == []
    assert _structure_writes(ctx.captured_queries) == 0


@pytest.mark.xfail(strict=True, reason="FB-33 M6c1 ревью: ещё не сделано")
def test_m6_studio_save_reports_refused_copies(site, monkeypatch):
    from django.contrib.messages import get_messages

    from apps.core import list_blocks

    monkeypatch.setattr(
        list_blocks,
        "apply_type_scope_copies",
        lambda cfg: list_blocks.ScopeCopies(0, 0, ["r"], "widen"),
    )
    request = _req("post", "/dashboard/site/home/", site, {"hero_title": "Neu"})
    from apps.core import views

    views.home_builder_view(request)
    texts = [str(m) for m in get_messages(request)]
    assert "Diese Einstellung kann hier nicht gespeichert werden." in texts

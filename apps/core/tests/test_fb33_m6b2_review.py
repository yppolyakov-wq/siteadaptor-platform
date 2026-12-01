"""FB-33 M6b2: замки правок ревью среза (django-reviewer DR, silent-failure-hunter SF).

План `docs/fb33-m6-plan-2026-11-27.md` §5.2a, §5.5, §7.6, §8.1 №9; блок M6b2 §15.
"""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest
from django.core.management import CommandError, call_command
from django.db import connection
from django.utils import timezone

from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    category,
    event,
    legacy,
    promo,
    set_config,
    site_ctx,
    stored,
    text_block,
)
from apps.tenants import siteconfig

pytestmark = pytest.mark.django_db


@pytest.fixture
def site():
    ctx = site_ctx()
    yield next(ctx)
    connection.set_schema_to_public()
    next(ctx, None)


def _own(site, kind, obj, rows, **extra):
    r = os_.ref(kind, obj)
    value = os_.candidate(site.site_config, r, obj)
    value["rows"] = list(value["rows"]) + rows
    full = {"v": 1, **value, **extra}
    type(obj)._base_manager.filter(pk=obj.pk).update(structure=full)
    obj.structure = full
    return full


def _mark(obj, value=None):
    """Объект «тронут» новым хранилищем (пометка сидера, `touched_q`)."""
    value = {"v": 1, "src": "seed"} if value is None else value
    type(obj)._base_manager.filter(pk=obj.pk).update(structure=value)
    obj.structure = value
    return obj


def _ended(**kw):
    now = timezone.now()
    ends = now - timedelta(hours=1)
    return promo(
        status="ended", recurrence="daily", starts_at=ends - timedelta(hours=1), ends_at=ends, **kw
    )


def _roll():
    from apps.promotions.tasks import roll_due_recurring

    return roll_due_recurring(timezone.now())


# DR-M4 / SF-M3 — наследник акции одной транзакцией ────────────────────────────────────────


def test_m6r_heir_spawn_atomic_and_loop_goes_on(site, monkeypatch, caplog):
    """Сбой копии структуры наследнику (неожиданное исключение) откатывает наследника и
    не гасит повтор родителя; остальные акции обрабатываются; следующий тик — ровно один
    наследник (дубля нет)."""
    from apps.promotions.models import Promotion

    bad = _ended()
    _own(site, "promo", bad, [text_block("b1", "Eigen")])
    good = _ended()
    real = os_.clone

    def boom(config, kind, source, heir):
        if source.pk == bad.pk:
            raise ValueError("boom")
        return real(config, kind, source, heir)

    monkeypatch.setattr(os_, "clone", boom)
    with caplog.at_level(logging.ERROR, logger="apps.promotions.tasks"):
        assert _roll() == 1
    assert any(r.levelno == logging.ERROR and r.exc_info for r in caplog.records)
    assert Promotion.objects.count() == 3  # bad, good, наследник good
    bad.refresh_from_db()
    assert bad.recurrence == "daily"
    good.refresh_from_db()
    assert good.recurrence == Promotion.NO_RECUR

    monkeypatch.setattr(os_, "clone", real)
    assert _roll() == 1
    assert Promotion.objects.count() == 4


# SF-M4 — отказ копии наследнику — error ──────────────────────────────────────────────────


def test_m6r_heir_copy_refusal_logged_as_error(site, monkeypatch, caplog):
    parent = _ended()
    _own(site, "promo", parent, [text_block("p1", "Eigen")])

    def refuse(*_a, **_kw):
        raise os_._error("rows")

    monkeypatch.setattr(os_, "clone", refuse)
    with caplog.at_level(logging.WARNING, logger="apps.promotions.tasks"):
        assert _roll() == 1
    recs = [r for r in caplog.records if "not cloned" in r.getMessage()]
    assert recs and all(r.levelno == logging.ERROR for r in recs)
    assert str(parent.pk) in recs[0].getMessage()


# DR-M5 — наследующий родитель: тот же путь клона, что у серии ───────────────────────────────


def test_m6r_inherit_parent_heir_goes_through_clone(site, monkeypatch):
    from apps.promotions.models import Promotion

    parent = _ended()  # рождён «наследует»
    assert os_.state_of(parent) == os_.STATE_INHERIT
    calls = []
    real = os_.clone

    def spy(config, kind, source, heir):
        calls.append(heir.pk)
        return real(config, kind, source, heir)

    monkeypatch.setattr(os_, "clone", spy)
    assert _roll() == 1
    heir = Promotion.objects.exclude(pk=parent.pk).get()
    assert calls == [heir.pk]
    assert os_.state_of(heir) == os_.STATE_INHERIT
    assert stored(heir) == {"v": 1}


# DR-M6 / SF-L10 — серия: значение клона один раз, конфиг свежим чтением ─────────────────────


def test_m6r_series_candidate_once_and_fresh_config(site, monkeypatch):
    from apps.events.services import create_series
    from apps.tenants.models import Tenant

    old = legacy(event())
    host = f"event:{old.pk.hex}"
    set_config(site, page_blocks={host: [text_block("ev-alt", "Alter Block")]})
    connection.tenant.site_config = {}  # устаревший экземпляр соединения
    calls = []
    real = os_.candidate

    def spy(*a, **kw):
        calls.append(1)
        return real(*a, **kw)

    monkeypatch.setattr(os_, "candidate", spy)
    clones = create_series(old, interval="weekly", count=3)
    assert len(calls) == 1
    values = [stored(c) for c in clones]
    assert all("rows" in v for v in values)
    assert values[0] == values[1] == values[2]
    titles = [(r.get("data") or {}).get("title") for r in values[0]["rows"]]
    assert "Alter Block" in titles
    assert Tenant.objects.filter(pk=site.pk).exists()


# DR-M3 — корзина: объекты с `v` остатком не считаются ───────────────────────────────────────


def test_m6r_residue_trash_skips_marked(site):
    from apps.catalog.models import Category
    from apps.core import page_axes_residue
    from apps.promotions.models import Promotion
    from apps.tenants.models import Tenant

    cat = _mark(category(slug="weg", page_style="tabs"))
    pr = _mark(promo(page_style="plakat"))
    now = timezone.now()
    Category.all_objects.filter(pk=cat.pk).update(deleted_at=now)
    Promotion.all_objects.filter(pk=pr.pk).update(deleted_at=now)
    Tenant.objects.filter(pk=site.pk).update(schema_name="public")
    site.refresh_from_db()
    reasons = page_axes_residue.tenant_residue(site)
    assert not [r for r in reasons if r.startswith(("trashed_categories", "trashed_promos"))]


# DR-M7 / SF-L9 — хост, источник `--undo` переноса, не снимается ────────────────────────────


def test_m6r_slug_change_keeps_host_of_migrated(site, caplog):
    from apps.catalog.forms import move_category_blocks
    from apps.catalog.models import Category

    cat = _mark(category(slug="alt"), {"v": 1, "src": "migrate"})
    host = siteconfig.category_host("alt")
    set_config(site, page_blocks={host: [text_block("c-alt", "Alt")]})
    Category.objects.filter(pk=cat.pk).update(slug="neu")
    move_category_blocks("alt", "neu")
    site.refresh_from_db()
    blocks = site.site_config.get("page_blocks") or {}
    assert host in blocks
    assert siteconfig.category_host("neu") not in blocks

    other = _mark(category(slug="zwei"))
    set_config(site, page_blocks={siteconfig.category_host("zwei"): [text_block("z", "Z")]})
    Category.objects.filter(pk=other.pk).update(slug="drei")
    with caplog.at_level(logging.INFO, logger="apps.catalog.forms"):
        move_category_blocks("zwei", "drei")
    assert any("1" in r.getMessage() and r.levelno == logging.INFO for r in caplog.records)


# SF-M6 / DR-L9 — отказ `apply_type_scope_copies` различим ──────────────────────────────────


def test_m6r_type_scope_copies_refusal_distinct(site, monkeypatch):
    from apps.core import list_blocks

    cat = category(slug="a")
    own = _own(site, "category", cat, [text_block("c-a", "Eigen")])
    raw = {**own, "rows": [*own["rows"], {"key": "list", "id": "l1", "data": {"scope": "type"}}]}
    type(cat)._base_manager.filter(pk=cat.pk).update(structure=raw)

    def refuse(*_a, **_kw):
        raise os_._error("widen")

    monkeypatch.setattr(os_, "patch_system", refuse)
    cfg = {"promo_groups": {"x": {}}}
    got = list_blocks.apply_type_scope_copies(cfg)
    assert got is not None and got.refused
    assert cfg == {"promo_groups": {"x": {}}}
    assert list_blocks.apply_type_scope_copies.__doc__ and "превью" in (
        list_blocks.apply_type_scope_copies.__doc__
    )


# SF-HIGH — команды: битые копии → код ≠ 0 ──────────────────────────────────────────────────


def _patched(done, skipped):
    return os_.Patched(done, skipped, [])


def test_m6r_drop_stray_broken_copies_fail(site, monkeypatch):
    from apps.core.management.commands import drop_stray_site_search as cmd

    monkeypatch.setattr(cmd, "patch_copies", lambda t, dry_run=False: (2, _patched(1, 1)))
    with pytest.raises(CommandError, match="битых копий: 1 — чинить вручную"):
        call_command("drop_stray_site_search", schema=site.schema_name)


def test_m6r_detach_broken_copies_fail(site, monkeypatch):
    from apps.core import quick_links_migration as qlm
    from apps.core.management.commands import detach_quick_links as cmd

    monkeypatch.setattr(cmd, "patch_copies", lambda t, dry_run=False: (2, _patched(1, 1)))
    monkeypatch.setattr(qlm, "apply_tenant", lambda t, dry_run=False: qlm_result(qlm))
    with pytest.raises(CommandError, match="битых копий: 1 — чинить вручную"):
        call_command("detach_quick_links", schema=site.schema_name)


def test_m6r_detach_residue_sees_copies(site):
    cat = category(slug="c")
    own = _own(site, "category", cat, [text_block("c-c", "Eigen")])
    row = {"key": "text", "id": "h1", "data": {"title": "x", "hero_widget": "stays"}}
    type(cat)._base_manager.filter(pk=cat.pk).update(structure={**own, "rows": [*own["rows"], row]})
    with pytest.raises(CommandError):
        call_command("detach_quick_links", schema=site.schema_name, residue=True)


# SF-MEDIUM — сбой копий не отменяет перенос плиток ─────────────────────────────────────────


def qlm_result(qlm):
    """Итог `apply_tenant` «менять нечего» — без похода в базу."""
    from types import SimpleNamespace

    return SimpleNamespace(action="none", changed=False)


def test_m6r_detach_copies_failure_keeps_main_move(site, monkeypatch, capsys):
    from apps.core import quick_links_migration as qlm
    from apps.core.management.commands import detach_quick_links as cmd

    called = []

    def boom(t, dry_run=False):
        raise RuntimeError("copies")

    def apply(t, dry_run=False):
        called.append(t.schema_name)
        return qlm_result(qlm)

    monkeypatch.setattr(cmd, "patch_copies", boom)
    monkeypatch.setattr(qlm, "apply_tenant", apply)
    with pytest.raises(CommandError, match="копии"):
        call_command("detach_quick_links", schema=site.schema_name)
    assert called == [site.schema_name]


# SF-L8 — `--undo` чистки «Suche» копии не откатывает ──────────────────────────────────────


def test_m6r_drop_stray_undo_warns_about_copies(site, capsys):
    from apps.core.management.commands import drop_stray_site_search as cmd

    parser = cmd.Command().create_parser("manage.py", "drop_stray_site_search")
    assert "копи" in parser.format_help()
    call_command("drop_stray_site_search", schema=site.schema_name, undo=True)
    assert "своих структур" in capsys.readouterr().err


# M6b4 (Р3-S4) — фильтр «не тронут» снова «только `{}`»: кит пишет структуры сам ──────────


_M6B4 = pytest.mark.xfail(strict=True, reason="M6b4: фильтр сужается следующим коммитом")


@_M6B4
def test_m6r_born_objects_out_of_index(site):
    """M6b4: рождённый `{"v": 1}` наследует общую структуру и старого хранилища не читает —
    из `build_index` (шаг деплоя, остаток, смена слага) он выпадает вместе с «тронутыми»;
    в индексе только `{}`. Сидер китов строит свой индекс (`seed=True`): свои только что
    рождённые объекты кит переводит в структуры сам (`demo_kits`, §7.6)."""
    from apps.core import page_axes_objects as pao

    born = category(slug="kit")
    assert stored(born) == {"v": 1}
    _mark(category(slug="seeded"))
    own = category(slug="own")
    _own(site, "category", own, [text_block("o1", "Eigen")])
    legacy(category(slug="alt"))
    assert sorted(c.slug for c in pao.build_index().categories) == ["alt"]
    seed = sorted(c.slug for c in pao.build_index(seed=True).categories)
    assert seed == ["alt", "kit"]


@_M6B4
def test_m6r_kit_category_view_survives_seeding(site):
    """Тот же путь, что у кита: рождённая категория со своим кодом из спеки получает строки
    своего хоста (`migrate_objects` по индексу сидера)."""
    from apps.catalog import catalog_parts
    from apps.core import page_axes_migration, page_axes_objects

    category(slug="kit")
    idx = page_axes_objects.build_index(seed=True)
    idx.categories = [
        page_axes_objects.CategoryRef(r.slug, "schaufenster", r.parent_slug) for r in idx.categories
    ]
    cfg, _report = page_axes_migration.migrate_objects({}, idx)
    from apps.catalog.models import Category

    view = catalog_parts.category_parts(siteconfig.normalize(cfg), Category.objects.get(slug="kit"))
    assert catalog_parts.legacy_code(view) == "schaufenster"


@_M6B4
def test_m6r_born_category_slug_change_drops_dead_host(site):
    """Рождённая категория старый хост не читает: при смене слага он — мёртвые данные и
    снимается, за слагом не едет (§4.4 №1)."""
    from apps.catalog.forms import move_category_blocks
    from apps.catalog.models import Category

    cat = category(slug="alt")
    set_config(site, page_blocks={siteconfig.category_host("alt"): [text_block("a", "A")]})
    Category.objects.filter(pk=cat.pk).update(slug="neu")
    move_category_blocks("alt", "neu")
    site.refresh_from_db()
    blocks = site.site_config.get("page_blocks") or {}
    assert siteconfig.category_host("neu") not in blocks
    assert siteconfig.category_host("alt") not in blocks


def test_m6r_legacy_category_slug_change_moves_host(site):
    """Категория `{}` (не тронута): смена слага по-прежнему переносит хост."""
    from apps.catalog.forms import move_category_blocks
    from apps.catalog.models import Category

    cat = legacy(category(slug="alt"))
    set_config(site, page_blocks={siteconfig.category_host("alt"): [text_block("a", "A")]})
    Category.objects.filter(pk=cat.pk).update(slug="neu")
    move_category_blocks("alt", "neu")
    site.refresh_from_db()
    assert siteconfig.category_host("neu") in (site.site_config.get("page_blocks") or {})


# DR-(б) — закрытые имена `content_pages`, на которые опирается смена слага ───────────────────


def test_m6r_content_pages_private_names_exist():
    """`catalog.forms._drop_dead_category_host` зовёт `content_pages._move_seo` и
    `_i18n_nodes` (публичной обёртки нет): переименование там — красный замок здесь."""
    from apps.core import content_pages

    assert callable(content_pages._move_seo)
    assert callable(content_pages._i18n_nodes)

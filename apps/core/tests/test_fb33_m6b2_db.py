"""FB-33 M6b2: замки правок ревью БД среза (database-reviewer).

План `docs/fb33-m6-plan-2026-11-27.md` §5.2a, §5.5, §7.6; блок M6b2 §15.
1. наследник акции — строка родителя под `FOR UPDATE SKIP LOCKED`, повтор рассчитан по ней;
2. `_clone_structure` — свежий `site_config`, отказ копии → наследник «наследует»;
3. `apply_type_scope_copies` — дешёвая предпроверка в SQL до `walk()`.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    category,
    legacy,
    promo,
    site_ctx,
    stored,
    text_block,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def site():
    ctx = site_ctx()
    yield next(ctx)
    connection.set_schema_to_public()
    next(ctx, None)


def _ended(**kw):
    ends = timezone.now() - timedelta(hours=1)
    return promo(
        status="ended", recurrence="daily", starts_at=ends - timedelta(hours=1), ends_at=ends, **kw
    )


def _own(site, kind, obj, rows):
    value = os_.candidate(site.site_config, os_.ref(kind, obj), obj)
    full = {"v": 1, **value, "rows": list(value["rows"]) + rows}
    type(obj)._base_manager.filter(pk=obj.pk).update(structure=full)
    obj.structure = full
    return full


def _titles(value) -> list:
    return [(r.get("data") or {}).get("title") for r in value.get("rows", []) if r.get("id")]


# 1 — два прохода beat не дают двух наследников ─────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6b2 ревью БД п.1: правка следующим коммитом")
def test_m6db_stale_candidate_spawns_no_second_heir(site):
    """Второй проход прочёл кандидата до того, как первый погасил повтор: под блокировкой
    строка уже без `recurrence` — второго наследника нет."""
    from apps.promotions.models import Promotion
    from apps.promotions.tasks import _spawn_recurrence

    parent = _ended()
    stale = Promotion.objects.get(pk=parent.pk)  # кандидат второго прохода
    now = timezone.now()
    assert _spawn_recurrence(parent, now) is not None
    assert _spawn_recurrence(stale, now) is None
    assert Promotion.objects.exclude(pk=parent.pk).count() == 1


@pytest.mark.xfail(strict=True, reason="M6b2 ревью БД п.1: правка следующим коммитом")
def test_m6db_parent_row_locked_skip_locked(site):
    """Строка родителя берётся `FOR UPDATE SKIP LOCKED` (занятая другим проходом —
    пропускается), а Tenant — раньше строки акции (порядок писателя Tenant → объект)."""
    from apps.promotions.tasks import roll_due_recurring

    _ended()
    with CaptureQueriesContext(connection) as ctx:
        assert roll_due_recurring(timezone.now()) == 1
    sqls = [q["sql"] for q in ctx.captured_queries]
    promo_lock = next(
        i
        for i, s in enumerate(sqls)
        if "promotions_promotion" in s and "FOR UPDATE SKIP LOCKED" in s
    )
    tenant_lock = next(i for i, s in enumerate(sqls) if "tenants_tenant" in s and "FOR UPDATE" in s)
    assert tenant_lock < promo_lock


# 2 — копия наследнику: свежий конфиг, отказ → «наследует» ─────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6b2 ревью БД п.2: правка следующим коммитом")
def test_m6db_clone_reads_fresh_site_config(site):
    """Старый хост родителя записан после того, как проход взял арендатора: наследник
    всё равно получает кандидата из свежего `site_config`."""
    from apps.promotions.models import Promotion
    from apps.promotions.tasks import roll_due_recurring
    from apps.tenants.models import Tenant

    parent = legacy(_ended())
    host = f"promo:{parent.pk.hex}"
    Tenant.objects.filter(pk=site.pk).update(
        site_config={"page_blocks": {host: [text_block("pr-alt", "Frisch")]}}
    )
    assert not (connection.tenant.site_config or {}).get("page_blocks")  # объект — старый
    assert roll_due_recurring(timezone.now()) == 1
    heir = Promotion.objects.exclude(pk=parent.pk).get()
    assert "Frisch" in _titles(stored(heir))


def test_m6db_refused_clone_leaves_heir_inheriting(site, monkeypatch):
    """Отказ проверки копии — наследник не остаётся `{}` (иначе видит старое хранилище):
    тот же писатель ставит ему «наследует» (`{"v": 1}`)."""
    from apps.core.site_schema import SchemaError
    from apps.promotions.models import Promotion
    from apps.promotions.tasks import roll_due_recurring

    parent = _ended()
    _own(site, "promo", parent, [text_block("pr-own", "Eigen")])

    def refuse(*a, **kw):
        raise SchemaError("check")

    monkeypatch.setattr(os_, "clone", refuse)
    assert roll_due_recurring(timezone.now()) == 1
    heir = Promotion.objects.exclude(pk=parent.pk).get()
    assert stored(heir) == {"v": 1}


# 3 — предпроверка копий с `scope` ──────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6b2 ревью БД п.3: правка следующим коммитом")
def test_m6db_type_scope_precheck_skips_walk(site, monkeypatch):
    """Копий со служебным `scope` нет (есть чистые копии): ни `walk()`, ни чтения JSON
    копий — не больше одного запроса `EXISTS` на вид."""
    from apps.core import list_blocks

    _own(site, "category", category(slug="sauber"), [text_block("c-ok", "Ok")])
    walked: list = []
    real = os_.walk
    monkeypatch.setattr(os_, "walk", lambda *a, **kw: walked.append(a) or real(*a, **kw))
    with CaptureQueriesContext(connection) as ctx:
        assert list_blocks.apply_type_scope_copies(dict(site.site_config or {})) is None
    assert not walked
    sqls = [q["sql"] for q in ctx.captured_queries]
    assert len(sqls) <= len(os_.KINDS)
    assert all(s.startswith("SELECT 1 AS") for s in sqls), sqls


def test_m6db_type_scope_precheck_finds_copy(site, monkeypatch):
    """Копия с `scope` есть — предпроверка её находит, обход идёт по её виду."""
    from apps.core import list_blocks

    cat = category(slug="a")
    _own(
        site,
        "category",
        cat,
        [
            text_block("c-a", "Eigen"),
            {
                "key": "list",
                "id": "l1",
                "enabled": True,
                "data": {"source": "promotions", "type": "T", "cols": 3, "scope": "type"},
            },
        ],
    )
    walked: list = []
    real = os_.walk
    monkeypatch.setattr(os_, "walk", lambda *a, **kw: walked.append(a) or real(*a, **kw))
    got = list_blocks.apply_type_scope_copies(dict(site.site_config or {}))
    assert got is not None and walked
    assert got.done + got.skipped == 1  # запись копии — замок M6c2 (DR-HIGH M6b2)

"""FB-33 M6c2a: ядро писателя своей структуры — `patch_system` и превью старой формы.

План `docs/fb33-m6-plan-2026-11-27.md` §5.2a (узкий вход обходчиков), §8.1 (пачки
`MIGRATE_BATCH`, `skip_locked`), §15 «M6c2» (семь отложенных пунктов передачи 18a, пачки
команд деплоя, замок двух потоков писателя), §19.11 M6b1a-7 (превью старой формы через `page()`).
"""

from __future__ import annotations

import ast
import threading
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command
from django.db import connection
from django.utils import timezone

from apps.core import object_structure as os_
from apps.core.aufbau_draft import DraftConflict
from apps.core.tests.test_fb33_m6a2_support import (
    body,
    category,
    full_rights,
    legacy,
    make_tenant,
    product,
    set_config,
    site_ctx,
    stored,
    text_block,
)

ROOT = Path(__file__).resolve().parents[3]

SEARCH_ROW = {"key": "site_search", "id": "s1", "data": {}}
HERO_ROW = {"key": "text", "id": "h1", "data": {"title": "x", "hero_widget": "stays"}}


@pytest.fixture
def site():
    ctx = site_ctx()
    yield next(ctx)
    connection.set_schema_to_public()  # обходчики команд входят в `tenant_context`
    next(ctx, None)


@pytest.fixture
def tx_site():
    """Сайт для `transaction=True`: арендатор в соединении, после теста — прежний."""
    before = getattr(connection, "tenant", None)
    yield make_tenant()
    connection.tenant = before


def _own(site, kind, obj, rows, *extra_rows):
    """Своя копия мимо писателя (как её оставил бы перенос) + сырые строки `extra_rows`
    (старые данные, которые обходчик снимает)."""
    r = os_.ref(kind, obj)
    value = os_.candidate(site.site_config, r, obj)
    value["rows"] = [*value["rows"], *rows, *extra_rows]
    full = {"v": 1, **value}
    type(obj)._base_manager.filter(pk=obj.pk).update(structure=full)
    obj.structure = full
    return r


def _drop_search(copy):
    rows = [x for x in copy["rows"] if x.get("key") != "site_search"]
    return None if len(rows) == len(copy["rows"]) else {**copy, "rows": rows}


# п.1 — сырое чтение копии для чисток ──────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6c2a: сырое чтение копии")
@pytest.mark.django_db
def test_m6_patch_reads_raw_copy_for_cleaning(site):
    """Обходчик получает сырую копию (строка, которую нормализация срезала бы, — на месте),
    результат проверяется писателем как обычно: чистка проходит, копия не «битая»."""
    cat = category(slug="roh")
    r = _own(site, "category", cat, [text_block("c-a", "Eigen")], SEARCH_ROW)
    seen = []

    def transform(copy):
        seen.append([x.get("key") for x in copy["rows"] if x.get("id")])
        return _drop_search(copy)

    got = os_.patch_system(r, transform, caller="site_search")
    assert seen and "site_search" in seen[0], "transform видит сырую строку"
    assert (got.done, got.skipped) == (1, 0)
    assert not [x for x in stored(cat)["rows"] if x.get("key") == "site_search"]
    assert [x["id"] for x in stored(cat)["rows"] if x.get("id")] == ["c-a"]


# п.2 — мягко удалённые объекты считаются ─────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6c2a: счёт мягко удалённых")
@pytest.mark.django_db
def test_m6_patch_counts_soft_deleted_as_gone(site):
    """Мягко удалённый объект не пишется (блокировки — у живых, §5.2 №3), но считается
    `gone`, а не пропадает из итога молча; битой копией (`skipped`) он не считается."""
    dead, live = category(slug="tot"), category(slug="lebt")
    r_dead = _own(site, "category", dead, [text_block("c-t", "T")], SEARCH_ROW)
    r_live = _own(site, "category", live, [text_block("c-l", "L")], SEARCH_ROW)
    type(dead)._base_manager.filter(pk=dead.pk).update(deleted_at=timezone.now())
    before = stored(dead)
    got = os_.patch_system([r_dead, r_live], _drop_search, caller="site_search")
    assert (got.done, got.skipped, got.gone) == (1, 0, 1)
    assert stored(dead) == before
    assert os_.Patched(0, 0, []).gone == 0, "старые вызывающие строят итог без `gone`"


# п.3 — ошибка одной копии — `skipped` на копию ───────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6c2a: skipped на копию")
@pytest.mark.django_db
def test_m6_patch_one_refused_copy_skips_only_it(site, caplog):
    """Результат одной копии не проходит проверку (другая старая строка осталась) — эта копия
    `skipped`, остальные записаны; вызов целиком не откатывается."""
    sick, well = category(slug="krank"), category(slug="gesund")
    r_sick = _own(site, "category", sick, [text_block("c-k", "K")], SEARCH_ROW, HERO_ROW)
    r_well = _own(site, "category", well, [text_block("c-g", "G")], SEARCH_ROW)
    before = stored(sick)
    got = os_.patch_system([r_sick, r_well], _drop_search, caller="site_search")
    assert (got.done, got.skipped) == (1, 1)
    assert stored(sick) == before
    assert not [x for x in stored(well)["rows"] if x.get("key") == "site_search"]
    assert any("skipped" in m for m in caplog.messages)


# п.4 — превью старой формы через `page()` ────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6c2a: превью старой формы через page()")
@pytest.mark.django_db
def test_m6_legacy_preview_draft_through_page(site):
    """Черновик старой формы (`DRAFT_KEY`) объекта `{}` виден `page()` так же, как прямым
    `effective_*` (§19.11 M6b1a-7); у объекта с `v` он не читается нигде."""
    p = legacy(product())
    cfg = {"_object_override": {p.pk.hex: {"hidden": ["description"], "layout": "tabs"}}}
    set_config(site, **cfg)
    raw = site.site_config
    assert "description" in os_.effective_hidden(raw, "catalog", p)
    page = os_.page(raw, "product", p)
    assert page.state == os_.STATE_LEGACY
    assert "description" in page.hidden
    assert page.layout == "tabs"
    assert set(page.hidden) == set(os_.effective_hidden(raw, "catalog", p))
    q = product()  # объект с `v` — черновик старой формы не читается
    raw = {"_object_override": {q.pk.hex: {"hidden": ["description"]}}}
    assert "description" not in os_.page(raw, "product", q).hidden


# п.6 — `own_q` публичная ─────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6c2a: own_q публичная")
def test_m6_own_q_is_public():
    """Условие «своя копия» зовут вне ядра (`lmiv_info_audit`) — оно публичное."""
    assert callable(getattr(os_, "own_q", None))
    assert not hasattr(os_, "_own_q")
    for path in (ROOT / "apps").rglob("*.py"):
        if "/tests/" in str(path):
            continue
        assert "_own_q" not in path.read_text(), path


# п.7 — превью охвата типа не пишет в базу ────────────────────────────────────────────────


@pytest.mark.django_db
def test_m6_type_scope_preview_never_writes(site, django_assert_num_queries):
    """`apply_type_scope` (превью черновика и показ) — без запросов: копии объектов пишет
    только `apply_type_scope_copies` на Save Студии."""
    from apps.core import list_blocks

    row = {
        "key": "list",
        "id": "l1",
        "data": {"source": "promotions", "type": "T", "cols": 3, "scope": "type"},
    }
    cfg = {"page_blocks": {"promos": [row]}}
    with django_assert_num_queries(0):
        list_blocks.apply_type_scope(cfg, {"l1": "T"}, cfg["page_blocks"]["promos"])
        list_blocks.apply_type_scope(cfg)
    tree = ast.parse((ROOT / "apps/core/list_blocks.py").read_text())
    fn = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "apply_type_scope"
    )
    names = {
        getattr(c.func, "attr", None) or getattr(c.func, "id", None)
        for c in ast.walk(fn)
        if isinstance(c, ast.Call)
    }
    names = {n for n in names if n}
    assert not names & {"patch_system", "apply_type_scope_copies", "write_system", "write"}


# п.8 — пачки для команд деплоя ───────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6c2a: пачки команд деплоя")
@pytest.mark.django_db
def test_m6_patch_deploy_callers_batched(site, monkeypatch):
    """Команда деплоя (`site_search`, `quick_links`) правит копии пачками по `MIGRATE_BATCH`,
    каждая — своя транзакция под блокировкой `Tenant`, строки объекта — `SKIP LOCKED`:
    2·`MIGRATE_BATCH`+1 копий → ≥ 3 транзакций."""
    from django.test.utils import CaptureQueriesContext

    monkeypatch.setattr(os_, "MIGRATE_BATCH", 2)
    refs = []
    for i in range(2 * 2 + 1):
        cat = category(slug=f"p{i}")
        refs.append(_own(site, "category", cat, [text_block(f"c-{i}", "E")], SEARCH_ROW))
    locks = []
    real = os_._lock_tenant

    def spy(**kw):
        locks.append(kw)
        return real(**kw)

    monkeypatch.setattr(os_, "_lock_tenant", spy)
    with CaptureQueriesContext(connection) as ctx:
        got = os_.patch_system(refs, _drop_search, caller="site_search")
    assert (got.done, got.skipped, got.remaining) == (5, 0, [])
    assert len(locks) >= 3
    sqls = [q["sql"] for q in ctx.captured_queries]
    obj_locks = [s for s in sqls if "FOR NO KEY UPDATE" in s]
    assert obj_locks and all("SKIP LOCKED" in s for s in obj_locks)
    # вызывающий из веба — одна транзакция, без пропуска занятых строк
    locks.clear()
    for r in refs:
        cat = os_.model_of("category").objects.get(pk=r.key)
        _own(site, "category", cat, [], SEARCH_ROW)
    with CaptureQueriesContext(connection) as ctx:
        os_.patch_system(refs, _drop_search, caller="type_scope")
    assert len(locks) == 1
    assert not [q for q in ctx.captured_queries if "SKIP LOCKED" in q["sql"]]


@pytest.mark.xfail(strict=True, reason="M6c2a: код выхода при занятых копиях")
@pytest.mark.django_db
@pytest.mark.parametrize("command", ["drop_stray_site_search", "detach_quick_links"])
def test_m6_deploy_command_busy_copies_fail(site, monkeypatch, command):
    """Занятые копии (`remaining`) — код выхода ≠ 0: шаг деплоя показывает WARN, повтор
    дочищает."""
    import importlib

    from apps.core import quick_links_migration as qlm

    mod = importlib.import_module(f"apps.core.management.commands.{command}")
    left = [os_.Ref("category", "x")]
    monkeypatch.setattr(mod, "patch_copies", lambda t, dry_run=False: (2, os_.Patched(1, 0, left)))
    if command == "detach_quick_links":
        from types import SimpleNamespace

        monkeypatch.setattr(
            qlm,
            "apply_tenant",
            lambda t, dry_run=False: SimpleNamespace(action="none", changed=False),
        )
    with pytest.raises(CommandError, match="занято копий: 1"):
        call_command(command, schema=site.schema_name)


# п.9 — два потока писателя ───────────────────────────────────────────────────────────────


def _run_pair(first, second, *, tenant):
    """`first` держит блокировки до старта `second`; итоги — по порядку потоков."""
    results: dict = {}
    hold = threading.Event()
    release = threading.Event()
    real_store = os_._store

    def store(r, value, *, touch):
        if threading.current_thread().name == "first":
            hold.set()
            release.wait(5)
        return real_store(r, value, touch=touch)

    def run(name, fn):
        connection.tenant = tenant
        try:
            results[name] = fn()
        except Exception as exc:  # noqa: BLE001 — итог потока сверяет тест
            results[name] = exc
        finally:
            connection.close()

    os_._store = store
    try:
        t1 = threading.Thread(target=run, args=("first", first), name="first")
        t1.start()
        assert hold.wait(5), "первый поток не дошёл до записи"
        t2 = threading.Thread(target=run, args=("second", second), name="second")
        t2.start()
        t2.join(0.5)  # второй ждёт блокировку `Tenant`
        assert t2.is_alive(), "второй поток не ждал блокировки"
        release.set()
        t1.join(10)
        t2.join(10)
    finally:
        os_._store = real_store
        release.set()
    return results["first"], results["second"]


@pytest.mark.django_db(transaction=True)
def test_m6_write_concurrent_threads(tx_site, monkeypatch):
    """`write` против `write` и `write` против `write_system` по одному отпечатку: вторая
    запись получает `DraftConflict` (видит первую), копия первой не теряется."""
    tenant = tx_site
    user = full_rights(monkeypatch)
    p = product()
    r = os_.ref("product", p)
    base = os_.fingerprint(stored(p))
    one = os_.candidate(tenant.site_config, r, p)
    one["rows"] = [*one["rows"], text_block("a", "Eins")]
    two = os_.candidate(tenant.site_config, r, p)
    two["rows"] = [*two["rows"], text_block("b", "Zwei")]

    first, second = _run_pair(
        lambda: os_.write(r, one, user=user, base=base),
        lambda: os_.write(r, two, user=user, base=base),
        tenant=tenant,
    )
    assert isinstance(first, dict), first
    assert isinstance(second, DraftConflict), second
    assert [x["id"] for x in stored(p)["rows"] if x.get("id")] == ["a"]

    base = os_.fingerprint(stored(p))
    three = body(stored(p))
    three["rows"] = [*three["rows"], text_block("c", "Drei")]
    first, second = _run_pair(
        lambda: os_.write(r, three, user=user, base=base),
        lambda: os_.write_system(r, None, caller="seed", src="seed", base=base),
        tenant=tenant,
    )
    assert isinstance(first, dict), first
    assert isinstance(second, DraftConflict), second
    assert [x["id"] for x in stored(p)["rows"] if x.get("id")] == ["a", "c"]


@pytest.mark.xfail(strict=True, reason="M6c2a: skip_locked команд деплоя")
@pytest.mark.django_db(transaction=True)
def test_m6_patch_deploy_skips_busy_rows(tx_site):
    """Команда деплоя не ждёт строку, занятую соседней транзакцией: она — в `remaining`,
    свободные записаны."""
    tenant = tx_site
    busy, free = category(slug="busy"), category(slug="free")
    r_busy = _own(tenant, "category", busy, [text_block("c-b", "B")], SEARCH_ROW)
    r_free = _own(tenant, "category", free, [text_block("c-f", "F")], SEARCH_ROW)
    held = threading.Event()
    done = threading.Event()

    def hold():
        from django.db import transaction

        connection.tenant = tenant
        try:
            with transaction.atomic():
                type(busy).objects.select_for_update().filter(pk=busy.pk).first()
                held.set()
                done.wait(3)
        finally:
            connection.close()

    t = threading.Thread(target=hold)
    t.start()
    try:
        assert held.wait(5)
        got = os_.patch_system([r_busy, r_free], _drop_search, caller="site_search")
    finally:
        done.set()
        t.join(10)
    assert got.done == 1 and got.remaining == [r_busy]
    assert [x for x in stored(busy)["rows"] if x.get("key") == "site_search"]
    assert not [x for x in stored(free)["rows"] if x.get("key") == "site_search"]

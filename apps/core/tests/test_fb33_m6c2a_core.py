"""FB-33 M6c2a: ядро писателя своей структуры — `patch_system` и превью старой формы.

План `docs/fb33-m6-plan-2026-11-27.md` §5.2a (узкий вход обходчиков), §8.1 (пачки
`MIGRATE_BATCH`, `skip_locked`), §15 «M6c2» (семь отложенных пунктов передачи 18a, пачки
команд деплоя, замок двух потоков писателя), §19.11 M6b1a-7 (превью старой формы через `page()`).
"""

from __future__ import annotations

import ast
import re
import threading
import time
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
#: чужая грязь (не служебный ключ обходчика): нормализация срезает поле — проверка отказывает
BAD_ROW = {"key": "text", "id": "b1", "data": {"title": "x", "bogus": 1}}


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


@pytest.mark.django_db
def test_m6_patch_one_refused_copy_skips_only_it(site, caplog):
    """Результат одной копии не проходит проверку (осталась чужая грязь — не служебный ключ
    обходчика) — эта копия `skipped`, остальные записаны; вызов целиком не откатывается."""
    sick, well = category(slug="krank"), category(slug="gesund")
    r_sick = _own(site, "category", sick, [text_block("c-k", "K")], SEARCH_ROW, BAD_ROW)
    r_well = _own(site, "category", well, [text_block("c-g", "G")], SEARCH_ROW)
    before = stored(sick)
    got = os_.patch_system([r_sick, r_well], _drop_search, caller="site_search")
    assert (got.done, got.skipped) == (1, 1)
    assert stored(sick) == before
    assert not [x for x in stored(well)["rows"] if x.get("key") == "site_search"]
    assert any("skipped" in m for m in caplog.messages)


# п.4 — превью старой формы через `page()` ────────────────────────────────────────────────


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


def test_m6_own_q_is_public():
    """Условие «своя копия» зовут вне ядра (`lmiv_info_audit` — единственный внешний
    вызывающий, grep среза M6c2a) — оно публичное."""
    assert callable(getattr(os_, "own_q", None))
    assert not hasattr(os_, "_own_q")
    for rel in (
        "apps/core/object_structure.py",
        "apps/catalog/management/commands/lmiv_info_audit.py",
    ):
        assert not re.search(r"\b_own_q\b", (ROOT / rel).read_text()), rel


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
    assert len(locks) == 3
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


def _run_pair(first, second, *, tenant, probe=None):
    """`first` держит блокировки до старта `second`; итоги — по порядку потоков. `probe` —
    проверка, пока `second` ждёт (до отпускания `first`)."""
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
        if probe is not None:
            probe()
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


# правки ревью M6c2a ──────────────────────────────────────────────────────────────────────

_XF = pytest.mark.xfail(strict=True, reason="FB-33 M6c2a: правки ревью — поведения ещё нет")


def _search_left(obj) -> bool:
    return bool([x for x in stored(obj)["rows"] if x.get("key") == "site_search"])


# №1 — Tenant у деплой-вызывающих под `lock_timeout`, занятый сайт — вся пачка в `remaining`


@_XF
@pytest.mark.django_db(transaction=True)
def test_m6_patch_deploy_busy_tenant_is_remaining(tx_site, monkeypatch):
    """Команда деплоя не висит на сайте, строку `Tenant` которого держит соседняя транзакция:
    блокировка — с `lock_timeout` (как перенос), по таймауту пачка целиком в `remaining`, не
    исключение."""
    from apps.core import config_migration as cm
    from apps.tenants.models import Tenant

    tenant = tx_site
    monkeypatch.setattr(cm, "LOCK_TIMEOUT", "200ms")
    cat = category(slug="t-busy")
    r = _own(tenant, "category", cat, [text_block("c-t", "T")], SEARCH_ROW)
    held, done = threading.Event(), threading.Event()

    def hold():
        from django.db import transaction

        try:
            with transaction.atomic():
                Tenant.objects.select_for_update().filter(pk=tenant.pk).first()
                held.set()
                done.wait(3)
        finally:
            connection.close()

    t = threading.Thread(target=hold)
    t.start()
    try:
        assert held.wait(5)
        started = time.monotonic()
        got = os_.patch_system([r], _drop_search, caller="site_search")
        elapsed = time.monotonic() - started
    finally:
        done.set()
        t.join(10)
    assert (got.done, got.skipped, got.remaining) == (0, 0, [r])
    assert elapsed < 2, "команда ждала блокировку Tenant без lock_timeout"
    assert _search_left(cat)


# №2 — исключение `transform` — `skipped` на копию ────────────────────────────────────────


@_XF
@pytest.mark.django_db
def test_m6_patch_transform_error_skips_one_copy(site):
    """`transform` упал на одной копии (данные) — она `skipped`, остальные записаны."""
    sick, well = category(slug="t-krank"), category(slug="t-gesund")
    r_sick = _own(site, "category", sick, [text_block("c-k", "K")], SEARCH_ROW)
    r_well = _own(site, "category", well, [text_block("c-g", "G")], SEARCH_ROW)

    def transform(copy):
        if any(x.get("id") == "c-k" for x in copy["rows"]):
            raise ValueError("kaputt")
        return _drop_search(copy)

    got = os_.patch_system([r_sick, r_well], transform, caller="site_search")
    assert (got.done, got.skipped) == (1, 1)
    assert _search_left(sick) and not _search_left(well)


# №3 — журнал пропуска с адресом и кодом; ошибка кода — со стеком; блокировка — не `gone`


@_XF
@pytest.mark.django_db
def test_m6_patch_skip_log_names_key_and_code(site, caplog):
    """Пропуск копии — `warning` с вызывающим, видом, ключом и кодом отказа (без содержимого
    копии); итог несёт ключи пропущенных; команда печатает `вид:ключ`."""
    import io

    sick = category(slug="log-krank")
    r_sick = _own(site, "category", sick, [text_block("c-k", "K")], SEARCH_ROW, BAD_ROW)
    got = os_.patch_system([r_sick], _drop_search, caller="site_search")
    assert got.skipped == 1
    assert list(got.skipped_refs) == [r_sick]
    hits = [
        rec.getMessage()
        for rec in caplog.records
        if rec.levelname == "WARNING" and str(sick.pk) in rec.getMessage()
    ]
    assert hits, caplog.messages
    assert "site_search" in hits[0] and "category" in hits[0] and "rows" in hits[0]
    assert "bogus" not in hits[0], "содержимое копии в журнал не идёт"
    out = io.StringIO()
    with pytest.raises(CommandError, match="битых копий"):
        call_command("drop_stray_site_search", schema=site.schema_name, stdout=out)
    assert f"category:{sick.pk}" in out.getvalue()


@_XF
@pytest.mark.django_db
def test_m6_patch_programming_error_logged_with_stack(site, caplog):
    """Ошибка кода на копии (`TypeError` в `transform`) — `skipped`, но в журнал со стеком
    (`logger.exception`), а не тихим «битая копия»; деплой не падает."""
    sick, well = category(slug="bug-a"), category(slug="bug-b")
    r_sick = _own(site, "category", sick, [text_block("c-k", "K")], SEARCH_ROW)
    r_well = _own(site, "category", well, [text_block("c-g", "G")], SEARCH_ROW)

    def transform(copy):
        if any(x.get("id") == "c-k" for x in copy["rows"]):
            raise TypeError("ошибка кода")
        return _drop_search(copy)

    got = os_.patch_system([r_sick, r_well], transform, caller="site_search")
    assert (got.done, got.skipped) == (1, 1)
    errors = [rec for rec in caplog.records if rec.levelname == "ERROR"]
    assert errors and errors[0].exc_info, caplog.messages
    assert str(sick.pk) in errors[0].getMessage()


@_XF
@pytest.mark.django_db
def test_m6_patch_lock_error_not_gone(site, monkeypatch):
    """Ошибка блокировки строки объекта — не «исчез»: вызов падает (не `gone` молча);
    `SchemaError("gone")` (битый ключ) — по-прежнему `gone`."""
    cat = category(slug="lock-err")
    r = _own(site, "category", cat, [text_block("c-l", "L")], SEARCH_ROW)
    bad = os_.Ref("category", "kein-uuid")
    got = os_.patch_system([bad], _drop_search, caller="site_search")
    assert got.gone == 1

    def boom(*a, **kw):
        raise TypeError("lock")

    monkeypatch.setattr(os_, "_lock_object", boom)
    with pytest.raises(TypeError):
        os_.patch_system([r], _drop_search, caller="site_search")


# №4 — обходчики — только по живым ────────────────────────────────────────────────────────


@_XF
@pytest.mark.django_db
def test_m6_walk_live_only(site):
    """`walk(live=True)` не отдаёт мягко удалённые копии; предпроверка `scope` Студии — тоже."""
    from apps.core import list_blocks

    dead, live = category(slug="w-tot"), category(slug="w-lebt")
    scope_row = {
        "key": "list",
        "id": "l1",
        "data": {"source": "promotions", "type": "T", "cols": 3, "scope": "type"},
    }
    r_dead = _own(site, "category", dead, [text_block("c-t", "T")], scope_row)
    r_live = _own(site, "category", live, [text_block("c-l", "L")])
    type(dead)._base_manager.filter(pk=dead.pk).update(deleted_at=timezone.now())
    found = {r for r, _v in os_.walk(("category",), live=True)}
    assert r_live in found and r_dead not in found
    assert list_blocks._scope_copy_kinds() == ()


@_XF
@pytest.mark.django_db
def test_m6_residue_ignores_soft_deleted_copies(site):
    """Мягко удалённая копия со старым ключом — не остаток: `--residue` зелёный, команды её
    не находят."""
    from apps.core.management.commands import detach_quick_links, drop_stray_site_search

    dead = category(slug="r-tot")
    _own(site, "category", dead, [text_block("c-t", "T")], SEARCH_ROW, HERO_ROW)
    type(dead)._base_manager.filter(pk=dead.pk).update(deleted_at=timezone.now())
    assert detach_quick_links.patch_copies(site, dry_run=True) == (0, None)
    assert drop_stray_site_search.patch_copies(site, dry_run=True) == (0, None)
    call_command("detach_quick_links", "--residue", schema=site.schema_name)


# №5 — грязь двух обходчиков в одной копии сходится ───────────────────────────────────────


@_XF
@pytest.mark.django_db
def test_m6_two_walkers_one_copy_converges(site):
    """Копия с «Suche» и `hero_widget`: один проход любого обходчика снимает служебные ключи
    обоих (пишется то, что оставляет нормализация читателя), второй проход — 0."""
    from apps.core.management.commands import detach_quick_links, drop_stray_site_search

    both = category(slug="beide")
    _own(site, "category", both, [text_block("c-b", "B")], SEARCH_ROW, HERO_ROW)
    found, got = drop_stray_site_search.patch_copies(site)
    assert found == 1 and (got.done, got.skipped) == (1, 0)
    rows = stored(both)["rows"]
    assert not [x for x in rows if x.get("key") == "site_search"]
    assert not [x for x in rows if "hero_widget" in (x.get("data") or {})]
    assert [x["id"] for x in rows if x.get("id")] == ["c-b", "h1"]
    assert detach_quick_links.patch_copies(site) == (0, None)
    assert drop_stray_site_search.patch_copies(site) == (0, None)


@pytest.mark.django_db
def test_m6_two_walkers_foreign_dirt_still_skipped(site):
    """Канонизация перед проверкой — только служебные ключи обходчиков: чужая грязь (поле,
    которое нормализация срезала бы) по-прежнему отказ копии, а не тихая чистка."""
    sick = category(slug="fremd")
    r = _own(site, "category", sick, [text_block("c-f", "F")], SEARCH_ROW, BAD_ROW)
    before = stored(sick)
    got = os_.patch_system(r, _drop_search, caller="site_search")
    assert (got.done, got.skipped) == (0, 1)
    assert stored(sick) == before


# №6 — «только сужение» — по записываемому значению ───────────────────────────────────────


@_XF
@pytest.mark.django_db
def test_m6_patch_written_value_still_narrows(site, monkeypatch):
    """Сужение проверяется по тому, что пишется (после проверки писателя): прибавка в
    нормализованном значении — `SchemaError("widen")`, копия не записана."""
    from apps.core.site_schema import SchemaError

    cat = category(slug="weit")
    r = _own(site, "category", cat, [text_block("c-w", "W")], SEARCH_ROW)
    before = stored(cat)
    real = os_._check

    def wider(*a, **kw):
        out = real(*a, **kw)
        if kw.get("system"):
            out["rows"] = [*out["rows"], *os_.canonical_rows("catalog", [text_block("x", "X")])]
        return out

    monkeypatch.setattr(os_, "_check", wider)
    with pytest.raises(SchemaError, match="widen"):
        os_.patch_system(r, _drop_search, caller="site_search")
    assert stored(cat) == before


@pytest.mark.django_db
def test_m6_patch_widen_still_aborts_batch(site):
    """Расширение от `transform` — ошибка кода вызывающего: вызов откатывается (fail-closed),
    ни одна копия пачки не записана."""
    from apps.core.site_schema import SchemaError

    a, b = category(slug="w-a"), category(slug="w-b")
    r_a = _own(site, "category", a, [text_block("c-a", "A")], SEARCH_ROW)
    r_b = _own(site, "category", b, [text_block("c-b", "B")], SEARCH_ROW)

    def transform(copy):
        out = _drop_search(copy)
        if any(x.get("id") == "c-b" for x in copy["rows"]):
            out["rows"] = [*out["rows"], text_block("neu", "N")]
        return out

    with pytest.raises(SchemaError, match="widen"):
        os_.patch_system([r_a, r_b], transform, caller="banner_delete")
    assert _search_left(a) and _search_left(b)


@pytest.mark.django_db
def test_m6_patch_registry_sections_allowed(site):
    """Разрешённое расширение: разделы, которые реестр добавил после записи копии
    (`materialize`), появляются в записанном значении — это не `widen`."""
    cat = product()
    _own(site, "product", cat, [text_block("c-r", "R")], SEARCH_ROW)
    value = stored(cat)
    sec = value["sections"]
    assert sec["seen"], "у вида есть разделы реестра"
    gone = sec["seen"][-1]
    for k in ("hidden", "order", "seen"):
        sec[k] = [x for x in sec[k] if x != gone]
    type(cat)._base_manager.filter(pk=cat.pk).update(structure=value)
    got = os_.patch_system(os_.ref("product", cat), _drop_search, caller="site_search")
    assert (got.done, got.skipped) == (1, 0)
    assert gone in stored(cat)["sections"]["seen"]


# №7 — вид типа — только из записанных копий ──────────────────────────────────────────────


@_XF
@pytest.mark.django_db
def test_m6_type_scope_skipped_copy_does_not_touch_promo_groups(site):
    """`apply_type_scope_copies`: копия, которая не записана (`skipped`), вид своему типу в
    `promo_groups` не отдаёт; записанная — отдаёт."""
    from apps.core import list_blocks

    def scoped(t):
        return {
            "key": "list",
            "id": f"l-{t}",
            "data": {"source": "promotions", "type": t, "cols": 3, "scope": "type"},
        }

    sick, well = category(slug="ts-krank"), category(slug="ts-gesund")
    _own(site, "category", sick, [text_block("c-k", "K")], scoped("A"), BAD_ROW)
    _own(site, "category", well, [text_block("c-g", "G")], scoped("B"))
    cfg = dict(site.site_config or {})
    got = list_blocks.apply_type_scope_copies(cfg)
    assert (got.done, got.skipped) == (1, 1)
    groups = cfg.get("promo_groups") or {}
    assert "B" in groups and "A" not in groups


# №8 — `src`/`lh` — только допустимые ──────────────────────────────────────────────────────


@_XF
@pytest.mark.django_db
def test_m6_patch_keeps_only_valid_src_lh(site):
    """Маркеры копии переносятся только в допустимой форме (правило `write_system`):
    `src` из `SOURCES`, `lh` — строка и только при `src="migrate"`."""
    ok, bad = category(slug="m-ok"), category(slug="m-bad")
    for obj, extra in ((ok, {"src": "migrate", "lh": "abc"}), (bad, {"src": "x", "lh": 5})):
        _own(site, "category", obj, [text_block(f"c-{obj.slug}", "M")], SEARCH_ROW)
        value = {**stored(obj), **extra}
        type(obj)._base_manager.filter(pk=obj.pk).update(structure=value)
    refs = [os_.ref("category", ok), os_.ref("category", bad)]
    got = os_.patch_system(refs, _drop_search, caller="site_search")
    assert got.done == 2
    assert (stored(ok).get("src"), stored(ok).get("lh")) == ("migrate", "abc")
    assert "src" not in stored(bad) and "lh" not in stored(bad)


# №9 — порядок блокировок Tenant → объект против `write` ──────────────────────────────────


@pytest.mark.django_db(transaction=True)
def test_m6_patch_system_vs_write_two_threads(tx_site, monkeypatch):
    """`patch_system` против `write`: второй ждёт на строке `Tenant` (порядок Tenant →
    объект), перечитывает копию под блокировкой и не теряет записи первого."""
    tenant = tx_site
    user = full_rights(monkeypatch)
    p = product()
    r = os_.ref("product", p)
    base = os_.fingerprint(stored(p))
    one = os_.candidate(tenant.site_config, r, p)
    one["rows"] = [*one["rows"], text_block("a", "Eins")]
    seen: list = []

    def transform(copy):
        seen.append([x["id"] for x in copy["rows"] if x.get("id")])
        return None

    def probe():
        with connection.cursor() as cur:
            cur.execute(
                "SELECT query FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                "AND datname = current_database()"
            )
            waiting = [q for (q,) in cur.fetchall()]
        assert waiting and all("tenants_tenant" in q for q in waiting), waiting

    first, second = _run_pair(
        lambda: os_.write(r, one, user=user, base=base),
        lambda: os_.patch_system(r, transform, caller="banner_delete"),
        tenant=tenant,
        probe=probe,
    )
    assert isinstance(first, dict), first
    assert isinstance(second, os_.Patched), second
    assert seen == [["a"]]
    assert [x["id"] for x in stored(p)["rows"] if x.get("id")] == ["a"]


# №10 — мелочи ─────────────────────────────────────────────────────────────────────────────


@_XF
@pytest.mark.django_db
def test_m6_patch_not_own_under_lock_is_gone(site):
    """Копия, переставшая быть «своей» к блокировке (сброс в «наследует»), — `gone`, а не
    молча мимо итога."""
    cat = category(slug="nicht-eigen")
    type(cat)._base_manager.filter(pk=cat.pk).update(structure={"v": 1})
    got = os_.patch_system(os_.ref("category", cat), _drop_search, caller="site_search")
    assert (got.done, got.skipped, got.gone) == (0, 0, 1)


@_XF
@pytest.mark.django_db
def test_m6_patch_batch_size_must_be_positive(site, monkeypatch):
    """`MIGRATE_BATCH` ≤ 0 — `ValueError` вызывающему, а не тихая пачка по одной."""
    cat = category(slug="null-batch")
    r = _own(site, "category", cat, [text_block("c-n", "N")], SEARCH_ROW)
    monkeypatch.setattr(os_, "MIGRATE_BATCH", 0)
    with pytest.raises(ValueError):
        os_.patch_system(r, _drop_search, caller="site_search")
    assert _search_left(cat)

"""FB-33 стопка 20, срез O2 — хвосты переноса своих структур и сидера (план
`docs/fb33-stack20-plan-2026-12-02.md`, «Пункты по срезам»: 18c-5, 18d-5, 18d-7, 19-claim-kinds).

- 18c-5: незнакомая версия поля (`NOTE version`) — код выхода ≠ 0 (объект не читается и не
  правится как задумано); `overcap`/`ghost` — заметки о данных, которых посетитель и так не
  видит, код выхода не меняют. Шаг деплоя ограничен по времени: `--max-seconds` — между
  схемами, недошедшие схемы — «НЕ ГОТОВО». Памятка пропусков без текста ключа группы.
- 18d-7: запись сидера — с `lock_timeout` (как у переноса), занятая строка — хост остаётся
  старым, посев идёт дальше; приватных имён `object_structure` сидер не зовёт.
- 19-claim-kinds: `CLAIM_KINDS` выводится из `KINDS`; откат не трогает системные страницы
  (`not_objects_q`) — копия на ставшей системной странице не висит в `left`.
"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path

import pytest
from django.core.management import call_command

from apps.core import config_migration
from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    legacy,
    promo,
    set_config,
    site_ctx,
    stored,
    text_block,
)

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def site():
    yield from site_ctx()


@pytest.fixture
def sm():
    from apps.core import structure_migration

    return structure_migration


def _lock_timeout():
    from django.db import OperationalError

    class _LockNotAvailable(Exception):
        sqlstate = config_migration.LOCK_NOT_AVAILABLE

    exc = OperationalError("canceling statement due to lock timeout")
    exc.__cause__ = _LockNotAvailable()
    return exc


def _page(slug):
    from apps.core.models import ContentPage

    return ContentPage.objects.create(
        slug=slug, title="Seite", body="<p>Text</p>", is_published=True
    )


# ───────── 18c-5: код выхода ─────────


def _fake_report(sm, monkeypatch, note: str):
    def fake(tenant, **kw):
        report = sm.Report(schema=tenant.schema_name)
        report.notes[note].append(("product", "x"))
        return report

    monkeypatch.setattr(sm, "migrate_schema", fake)
    monkeypatch.setattr(sm, "residue_schema", lambda tenant: sm.Report(schema=tenant.schema_name))


def test_o2_unknown_version_fails_exit_code(site, sm, monkeypatch, capsys):
    _fake_report(sm, monkeypatch, "version")
    with pytest.raises(SystemExit) as exc:
        call_command("migrate_object_structures", schema=site.schema_name)
    assert exc.value.code != 0
    out = capsys.readouterr()
    assert "Готово" not in out.out


@pytest.mark.parametrize("note", ["overcap", "ghost"])
def test_o2_data_notes_keep_exit_code(site, sm, monkeypatch, capsys, note):
    _fake_report(sm, monkeypatch, note)
    call_command("migrate_object_structures", schema=site.schema_name)
    assert "Готово" in capsys.readouterr().out


# ───────── 18c-5: таймаут шага ─────────


def test_o2_max_seconds_stops_between_schemas(site, sm, monkeypatch, capsys):
    """Время вышло после первой схемы — вторая не начинается, названа «не дошли», код ≠ 0;
    повтор берёт непернесённое (каждая схема — свои транзакции)."""
    from apps.core.management.commands import migrate_object_structures as cmd

    seen: list = []
    clock = {"now": 0.0}

    def fake(tenant, **kw):
        seen.append(tenant.schema_name)
        clock["now"] += 100.0  # схема шла дольше бюджета
        return sm.Report(schema=tenant.schema_name)

    monkeypatch.setattr(sm, "migrate_schema", fake)
    monkeypatch.setattr(sm, "residue_schema", lambda tenant: sm.Report(schema=tenant.schema_name))
    second = type(site)(schema_name="o2_second", name="Zweite")
    monkeypatch.setattr(cmd.Command, "_tenants", lambda self, schema: [site, second])
    monkeypatch.setattr(cmd.connection, "set_tenant", lambda tenant: None)
    monkeypatch.setattr(cmd.time, "monotonic", lambda: clock["now"])
    with pytest.raises(SystemExit) as exc:
        call_command("migrate_object_structures", max_seconds="60")
    assert exc.value.code != 0
    assert seen == [site.schema_name]
    out = capsys.readouterr()
    assert "o2_second" in out.err and "Готово" not in out.out


def test_o2_max_seconds_rejects_garbage(site):
    from django.core.management.base import CommandError

    for bad in ("-1", "x"):
        with pytest.raises(CommandError):
            call_command("migrate_object_structures", schema=site.schema_name, max_seconds=bad)


# ───────── 18c-5: памятка без текста ключа группы ─────────


@pytest.mark.xfail(
    strict=True,
    reason="O2/18c-5: ключ памятки — в `object_structure.was_skipped` (файл среза M7a, "
    "plan_check: параллельные срезы) — к координатору",
)
def test_o2_skipped_memo_has_no_group_key_text(site, sm):
    from django.core.cache import cache

    from apps.tenants import siteconfig

    key = "Geheimgruppe"
    promo(group=key)
    host = siteconfig.promo_group_host(key)
    set_config(site, page_blocks={host: [text_block("pb-g", "Gruppe")]})
    report = sm.migrate_schema(site, render_check=lambda r, obj, v, **kw: False)
    assert report.skipped
    raw = repr(cache.get(os_.SKIPPED_CACHE.format(schema=site.schema_name)))
    assert key not in raw
    assert hashlib.md5(key.encode()).hexdigest() in raw  # noqa: S324 — не защита, а имя
    assert os_.was_skipped(os_.ref("promo_group", key))


# ───────── 18d-5: остаток в деплое обходится один раз ─────────
# (замок исполнения шага — `test_fb33_m6b3_deploy.py::test_deploy_step_warns_by_exit_code`)


# ───────── 18d-7: сидер ─────────


def test_o2_seed_writes_under_lock_timeout(monkeypatch):
    from django.db import connection

    from apps.catalog.models import Category
    from apps.tenants import demo_kits
    from apps.tenants.tests.factories import TenantFactory

    tenant = TenantFactory(schema_name="public", slug="o2lt", name="K", business_type="retail")
    Category.objects.create(name="A", slug="o2a")
    seen: list = []
    real = os_.write_system

    def spy(r, body, **kw):
        with connection.cursor() as cur:
            cur.execute("SHOW lock_timeout")
            seen.append(cur.fetchone()[0])
        return real(r, body, **kw)

    monkeypatch.setattr(os_, "write_system", spy)
    cfg = {"page_blocks": {"catalog:o2a": [text_block("pb-a", "A")]}}
    out = demo_kits._hosts_to_structures(tenant, cfg, "t")
    assert seen == [config_migration.LOCK_TIMEOUT]
    assert "catalog:o2a" not in out["page_blocks"]


def test_o2_seed_busy_row_keeps_host(monkeypatch, caplog):
    from apps.catalog.models import Category
    from apps.tenants import demo_kits
    from apps.tenants.tests.factories import TenantFactory

    tenant = TenantFactory(schema_name="public", slug="o2bz", name="K", business_type="retail")
    a = Category.objects.create(name="A", slug="o2x")
    b = Category.objects.create(name="B", slug="o2y")
    real = os_.write_system

    def busy(r, body, **kw):
        if r.key == b.pk:
            raise _lock_timeout()
        return real(r, body, **kw)

    monkeypatch.setattr(os_, "write_system", busy)
    cfg = {
        "page_blocks": {
            "catalog:o2x": [text_block("pb-x", "X")],
            "catalog:o2y": [text_block("pb-y", "Y")],
        }
    }
    out = demo_kits._hosts_to_structures(tenant, cfg, "t")
    assert set(out["page_blocks"]) == {"catalog:o2y"}
    a.refresh_from_db()
    assert a.structure.get("src") == "seed"
    assert "catalog:o2y" in caplog.text


def test_o2_seed_other_db_error_not_swallowed(monkeypatch):
    from django.db import OperationalError

    from apps.catalog.models import Category
    from apps.tenants import demo_kits
    from apps.tenants.tests.factories import TenantFactory

    tenant = TenantFactory(schema_name="public", slug="o2db", name="K", business_type="retail")
    Category.objects.create(name="A", slug="o2d")

    def down(*a, **kw):
        raise OperationalError("server closed the connection")

    monkeypatch.setattr(os_, "write_system", down)
    with pytest.raises(OperationalError):
        demo_kits._hosts_to_structures(
            tenant, {"page_blocks": {"catalog:o2d": [text_block("pb-d", "D")]}}, "t"
        )


def test_o2_seeder_calls_no_private_object_structure_names():
    tree = ast.parse((ROOT / "apps" / "tenants" / "demo_kits.py").read_text())
    private = sorted(
        {
            node.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "os_"
            and node.attr.startswith("_")
        }
    )
    assert private == []


# ───────── 19-claim-kinds ─────────


def test_o2_claim_kinds_derived_from_kinds(sm):
    tree = ast.parse((ROOT / "apps" / "core" / "structure_migration.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "CLAIM_KINDS" for t in node.targets
        ):
            literals = [n for n in ast.walk(node.value) if isinstance(n, ast.Set)]
            assert not literals, "CLAIM_KINDS — из KINDS, не списком видов"
            break
    else:
        raise AssertionError("CLAIM_KINDS в structure_migration")
    assert sm.CLAIM_KINDS == {"category", "text"}
    assert sm.BORN_KINDS is os_.BORN_KINDS


def test_o2_undo_skips_system_text_page(site, sm):
    """Копия от переноса на странице, чей слаг стал системным («Über uns»), — не объект
    своей структуры: откат её не трогает и не держит в `left` (код выхода)."""
    about = legacy(_page("ueber-uns"))
    copy = {"v": os_.VERSION, "src": "migrate", "lh": "0" * 64, "rows": []}
    type(about)._base_manager.filter(pk=about.pk).update(structure=copy)
    report = sm.undo_schema(site)
    assert not report.left["text"]
    assert not report.notes.get("lh_mismatch")
    assert stored(about) == copy
    # ревью O2 №5: обход не молчаливый — заметка-сведение в выводе, код выхода не меняет
    from apps.core.management.commands import migrate_object_structures as cmd

    assert report.notes["system"] == [("text", str(about.pk))]
    assert f"{site.schema_name} NOTE system text {about.pk}" in report.lines()
    assert "system" not in cmd.FAILING_NOTES


# ───────── ревью O2, круг 1 ─────────


def _kit_tenant(slug):
    from apps.tenants.tests.factories import TenantFactory

    return TenantFactory(schema_name="public", slug=slug, name="K", business_type="retail")


def test_o2_seed_group_lookup_failure_fails_kit(monkeypatch):
    """Ревью O2 №1: сбой чтения групп акций — не «групп нет»: исключение наверх, `apply_kit`
    (зовёт `_mark_legacy_groups` без перехвата) падает, `_seed_known` до отпечатка не доходит
    — кит в сбоях, `--changed` его повторит."""
    from django.db import DatabaseError

    from apps.core import site_schema
    from apps.tenants import demo_kits

    tenant = _kit_tenant("o2gl")

    def down():
        raise DatabaseError("lookup failed")

    monkeypatch.setattr(site_schema, "_live_promo_groups", down)
    with pytest.raises(DatabaseError):
        demo_kits._mark_legacy_groups(tenant, {"promo_groups": {"o2g": "tiles"}}, "t")

    # ревью O2, круг 2 №5: на уровне команды — «✗», код ≠ 0, отпечаток не записан
    stamps = _seed_command_env(monkeypatch, tenant)

    def fake_apply(t, key, busy=None):
        demo_kits._mark_legacy_groups(t, {"promo_groups": {"o2g": "tiles"}}, key, busy)
        return True

    monkeypatch.setattr(demo_kits, "apply_kit", fake_apply)
    err = _seed_cafe_fails()
    assert "✗" in err and "lookup failed" in err
    assert stamps == []


def test_o2_seed_busy_reported_to_operator(monkeypatch):
    """Ревью O2 №2: занятая строка при записи структуры — не тихий пропуск: хост назван в
    `busy` (хост остаётся старым), а пересев выводит «✗», кит — в сбоях (код ≠ 0) без
    отпечатка."""
    from io import StringIO

    from django.core.management.base import CommandError

    from apps.catalog.models import Category
    from apps.tenants import demo_fingerprint, demo_kits
    from apps.tenants.management.commands import seed_demo_tenants as cmd

    tenant = _kit_tenant("o2bs")
    Category.objects.create(name="A", slug="o2bs")

    def busy_write(r, body, **kw):
        raise _lock_timeout()

    monkeypatch.setattr(os_, "write_system", busy_write)
    busy: list = []
    out = demo_kits._hosts_to_structures(
        tenant, {"page_blocks": {"catalog:o2bs": [text_block("pb-b", "B")]}}, "t", busy=busy
    )
    assert busy == ["catalog:o2bs"]
    assert "catalog:o2bs" in out["page_blocks"]

    # оператор: «✗», кит в сбоях, отпечатка нет
    from apps.aggregator import tasks as agg_tasks
    from apps.core import ops_lock

    monkeypatch.setenv(ops_lock.ENV_HELD, "1")
    monkeypatch.setattr(cmd.services, "create_business", lambda **kw: (tenant, "/login/"))

    def fake_apply(t, key, busy=None):
        if busy is not None:
            busy.append("catalog:o2bs")
        return True

    monkeypatch.setattr(cmd.demo_kits, "apply_kit", fake_apply)
    stamps: list = []
    monkeypatch.setattr(demo_fingerprint, "stamp", lambda *a, **kw: stamps.append(a))
    monkeypatch.setattr(agg_tasks, "reconcile_schema", lambda schema: None)
    for name in ("_ensure_city_portal", "_ensure_theme_portal", "_ensure_hotel_portal"):
        monkeypatch.setattr(cmd.Command, name, lambda self, *a: None)
    err = StringIO()
    with pytest.raises(CommandError):
        call_command("seed_demo_tenants", "--kit", "cafe", stdout=StringIO(), stderr=err)
    assert "✗" in err.getvalue() and "cafe" in err.getvalue()
    assert stamps == []


@pytest.mark.django_db(transaction=True)
def test_o2_seed_busy_real_row_lock():
    """Ревью O2 №2: настоящая блокировка — вторая сессия держит строку Tenant `FOR UPDATE`:
    запись сидера укладывается в `LOCK_TIMEOUT` (не висит), хост остаётся, занятость названа."""
    import threading
    import time

    from django.db import connection, transaction

    from apps.catalog.models import Category
    from apps.tenants import demo_kits
    from apps.tenants.models import Tenant

    before = getattr(connection, "tenant", None)
    tenant = _kit_tenant("o2rl")
    Category.objects.create(name="A", slug="o2rl")
    held, release = threading.Event(), threading.Event()

    def hold():
        try:
            with transaction.atomic():
                Tenant.objects.select_for_update().get(pk=tenant.pk)
                held.set()
                release.wait(30)
        finally:
            connection.close()

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(10), "вторая сессия не взяла строку"
        busy: list = []
        started = time.monotonic()
        out = demo_kits._hosts_to_structures(
            tenant, {"page_blocks": {"catalog:o2rl": [text_block("pb-r", "R")]}}, "t", busy=busy
        )
        elapsed = time.monotonic() - started
    finally:
        release.set()
        holder.join(30)
        connection.tenant = before
    assert busy == ["catalog:o2rl"]
    assert "catalog:o2rl" in out["page_blocks"]
    assert elapsed < 10, elapsed


def test_o2_max_seconds_bounds_schema_tail(site, sm, monkeypatch, capsys):
    """Ревью O2 №3: срок шага действует и внутри начатой схемы — после него объекты не
    начинаются, названы `left` (код ≠ 0); ops-блокировка не держится дольше срока."""
    from apps.catalog.models import Category
    from apps.core.management.commands import migrate_object_structures as cmd

    for n in "abc":
        legacy(Category.objects.create(name=n, slug=f"o2t{n}"))
    set_config(site, page_blocks={f"catalog:o2t{n}": [text_block(f"pb-{n}", n)] for n in "abc"})
    clock = {"now": 0.0}
    seen: list = []

    def one(tenant, state, r, obj, lh, report, *a):
        seen.append(r.key)
        clock["now"] += 100.0  # объект шёл долго (занятая строка — 2 с на копию)

    monkeypatch.setattr(sm, "_one", one)
    monkeypatch.setattr(cmd.time, "monotonic", lambda: clock["now"])
    with pytest.raises(SystemExit) as exc:
        call_command(
            "migrate_object_structures",
            schema=site.schema_name,
            max_seconds="150",
            verify_render="0",
        )
    assert exc.value.code != 0
    assert len(seen) == 2
    out = capsys.readouterr()
    assert f"{site.schema_name} category: left=1" in out.out
    assert "Готово" not in out.out
    # ревью O2, круг 2 №3: не дошедшие по сроку — не «заняты»
    assert "срок" in out.out
    assert "заняты" not in out.out


def test_o2_deploy_max_seconds_within_ops_lock_timeout():
    """Ревью O2 №3: срок шага [8] по умолчанию не больше ожидания ops-блокировки — иначе
    ждущие её пересев и повтор деплоя падают с 75, пока перенос ещё идёт."""
    import re

    text = (ROOT / "scripts" / "deploy.sh").read_text()
    budget = int(re.search(r"STRUCTURES_MAX_SECONDS:-(\d+)", text).group(1))
    wait = int(re.search(r"OPS_LOCK_TIMEOUT:-(\d+)", text).group(1))
    # ревью O2, круг 2 №4: строго с запасом — начатый объект доигрывает после срока
    assert budget > 0 and wait - budget >= DEPLOY_LOCK_MARGIN


def test_o2_seed_lock_timeout_not_leaking():
    """Ревью O2 №6: `lock_timeout` записи сидера не переживает её во внешней транзакции."""
    from django.db import connection

    from apps.catalog.models import Category
    from apps.tenants import demo_kits

    def current():
        with connection.cursor() as cur:
            cur.execute("SHOW lock_timeout")
            return cur.fetchone()[0]

    tenant = _kit_tenant("o2lk")
    Category.objects.create(name="A", slug="o2lk")
    was = current()
    assert was != config_migration.LOCK_TIMEOUT
    out = demo_kits._hosts_to_structures(
        tenant, {"page_blocks": {"catalog:o2lk": [text_block("pb-l", "L")]}}, "t"
    )
    assert "catalog:o2lk" not in out["page_blocks"]
    assert current() == was


# ───────── ревью O2, круг 2 ─────────

DEPLOY_LOCK_MARGIN = 60  # с: запас ожидания ops-блокировки над сроком шага [8]


def _seed_command_env(monkeypatch, tenant) -> list:
    """Пересев одного кита без тяжёлых шагов: тенант готов, порталы и агрегатор — заглушки.
    → список вызовов `demo_fingerprint.stamp`."""
    from apps.aggregator import tasks as agg_tasks
    from apps.core import ops_lock
    from apps.tenants import demo_fingerprint
    from apps.tenants.management.commands import seed_demo_tenants as cmd

    monkeypatch.setenv(ops_lock.ENV_HELD, "1")
    monkeypatch.setattr(cmd.services, "create_business", lambda **kw: (tenant, "/login/"))
    stamps: list = []
    monkeypatch.setattr(demo_fingerprint, "stamp", lambda *a, **kw: stamps.append(a))
    monkeypatch.setattr(agg_tasks, "reconcile_schema", lambda schema: None)
    for name in ("_ensure_city_portal", "_ensure_theme_portal", "_ensure_hotel_portal"):
        monkeypatch.setattr(cmd.Command, name, lambda self, *a: None)
    return stamps


def _seed_cafe_fails() -> str:
    from io import StringIO

    from django.core.management.base import CommandError

    err = StringIO()
    with pytest.raises(CommandError):
        call_command("seed_demo_tenants", "--kit", "cafe", stdout=StringIO(), stderr=err)
    return err.getvalue()


def _draft_conflict():
    from apps.core.aufbau_draft import DraftConflict

    return DraftConflict()


@pytest.mark.parametrize(
    "boom, reason",
    [(_draft_conflict, "DraftConflict"), (lambda: ValueError("bad kit"), "ValueError")],
    ids=["conflict", "value"],
)
def test_o2_seed_conflict_not_stamped(monkeypatch, boom, reason):
    """Ревью O2, круг 2 №1: параллельный писатель (`DraftConflict`) и ошибка данных кита
    (`ValueError`/`SchemaError`) при записи структуры хоста — не тихий пропуск: хост в
    `busy` с причиной, пересев выводит «✗», отпечаток не ставится."""
    from apps.catalog.models import Category
    from apps.tenants import demo_kits

    tenant = _kit_tenant("o2cf")
    Category.objects.create(name="A", slug="o2cf")

    def write(r, body, **kw):
        raise boom()

    monkeypatch.setattr(os_, "write_system", write)
    cfg = {"page_blocks": {"catalog:o2cf": [text_block("pb-c", "C")]}}
    busy: list = []
    out = demo_kits._hosts_to_structures(tenant, cfg, "t", busy=busy)
    assert "catalog:o2cf" in out["page_blocks"]
    assert len(busy) == 1 and "catalog:o2cf" in busy[0] and reason in busy[0]

    stamps = _seed_command_env(monkeypatch, tenant)

    def fake_apply(t, key, busy=None):
        demo_kits._hosts_to_structures(t, dict(cfg), key, busy)
        return True

    monkeypatch.setattr(demo_kits, "apply_kit", fake_apply)
    err = _seed_cafe_fails()
    assert "✗" in err and "cafe" in err and reason in err
    assert stamps == []
    # ревью O2, круг 2 №2: простой `--kit X` пропустил бы существующий тенант
    assert "--recreate" in err and "--changed" in err


@pytest.mark.parametrize(
    "boom, reason",
    [(_draft_conflict, "DraftConflict"), (lambda: ValueError("bad kit"), "ValueError")],
    ids=["conflict", "value"],
)
def test_o2_seed_group_conflict_named(monkeypatch, sm, boom, reason):
    """Ревью O2, круг 2 №1: то же для пометки группы акций «наследует»."""
    from apps.tenants import demo_kits, siteconfig

    tenant = _kit_tenant("o2cg")
    monkeypatch.setattr(sm, "live_groups", lambda: [("o2g", "G")])
    monkeypatch.setattr(sm, "legacy_hash", lambda cfg, r, page: "1" * 64)

    def write(r, body, **kw):
        raise boom()

    monkeypatch.setattr(os_, "write_system", write)
    busy: list = []
    demo_kits._mark_legacy_groups(tenant, {"promo_groups": {"o2g": "tiles"}}, "t", busy)
    host = siteconfig.promo_group_host("o2g")
    assert len(busy) == 1 and host in busy[0] and reason in busy[0]

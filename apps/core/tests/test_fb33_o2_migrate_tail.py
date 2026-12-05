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

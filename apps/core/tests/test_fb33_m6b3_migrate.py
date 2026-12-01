"""FB-33 M6b3: перенос старых данных страниц в свою структуру — ядро
`apps/core/structure_migration.py` и команда `migrate_object_structures`.

План `docs/fb33-m6-plan-2026-11-27.md` §8.1 (перенос), §8.3 (откат), §7.1 (кандидат), замки
§15 №80–89 и №125–129. Замки, идущие через команду (аргументы, вывод, обход схем), —
через `call_command`. Ядро проверяется напрямую: схема —
сайт соединения (тесты проекта держат TENANT-приложения как SHARED, `CLAUDE.md` §5).
"""

from __future__ import annotations

import logging

import pytest
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext

from apps.core import config_migration
from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    category,
    event,
    legacy,
    make_tenant,
    product,
    promo,
    set_config,
    site_ctx,
    stored,
    text_block,
)

pytestmark = pytest.mark.django_db

CORE = "M6b3/C1: ядро `structure_migration` ещё не написано"


@pytest.fixture
def site():
    yield from site_ctx()


@pytest.fixture
def sm():
    from apps.core import structure_migration

    return structure_migration


def _own_host(kind, obj, *rows):
    return {f"{kind}:{obj.pk.hex}": list(rows)}


def _two_products(site):
    """Товар со своими блоками (отличие) и товар без старых данных."""
    mine = legacy(product())
    plain = legacy(product())
    set_config(site, page_blocks=_own_host("product", mine, text_block("pb-own", "Nur hier")))
    return mine, plain


# 80 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_migrate_dry_run_writes_nothing(site, sm):
    mine, plain = _two_products(site)
    report = sm.migrate_schema(site, dry_run=True)
    assert stored(mine) == {} and stored(plain) == {}
    assert report.own["product"] == 1 and report.inherit["product"] == 1
    assert report.dry_run and not report.bumped


def test_m6_migrate_second_run_is_noop(site, sm):
    mine, plain = _two_products(site)
    first = sm.migrate_schema(site)
    assert first.own["product"] == 1 and first.inherit["product"] == 1
    after = (stored(mine), stored(plain))
    second = sm.migrate_schema(site)
    assert (stored(mine), stored(plain)) == after
    assert not second.own and not second.inherit and not second.skipped
    assert not second.bumped


# 81 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_migrate_writes_copy_only_on_difference_else_inherit_marked(site, sm):
    mine = legacy(product())
    plain = legacy(product())
    same = legacy(product())
    # старые данные есть, но страница выглядит как общая: свой хост пуст по блокам
    set_config(
        site,
        page_blocks={
            **_own_host("product", mine, text_block("pb-own", "Nur hier")),
            # только якорь раздела, блоков нет — вид как у общей
            **_own_host("product", same, {"key": os_._registry("product")[1][0]}),
        },
    )
    report = sm.migrate_schema(site)
    value = stored(mine)
    assert value["v"] == 1 and value["src"] == "migrate" and "rows" in value
    assert value["lh"] == sm.legacy_hash(site.site_config, os_.ref("product", mine), mine)
    assert any(r.get("id") == "pb-own" for r in value["rows"])
    assert stored(plain) == {"v": 1, "src": "migrate", "lh": sm.EMPTY_LH}
    kept = stored(same)
    assert "rows" not in kept and kept["src"] == "migrate", "отличий нет — наследует"
    assert kept["lh"] != sm.EMPTY_LH, "старые данные были — их отпечаток"
    assert report.own["product"] == 1 and report.inherit["product"] == 2


# 82 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_migrate_rechecks_config_and_object_under_lock(site, sm, monkeypatch):
    from apps.tenants.models import Tenant

    mine = legacy(product())
    taken = legacy(product())
    blocks = {
        **_own_host("product", mine, text_block("pb-own", "Alt")),
        **_own_host("product", taken, text_block("pb-t", "Weg")),
    }
    set_config(site, page_blocks=blocks)
    real = os_.candidate
    calls: list = []

    def candidate(config, r, obj, *, legacy=False):
        calls.append(r)
        if r.key == mine.pk and sum(1 for x in calls if x.key == mine.pk) == 1:
            # пока кандидат строится без блокировок, сайт сохранили: под блокировкой конфиг
            # другой — кандидат строится заново (один повтор)
            changed = {**blocks, **_own_host("product", mine, text_block("pb-own", "Neu"))}
            Tenant.objects.filter(pk=site.pk).update(site_config={"page_blocks": changed})
        if r.key == taken.pk:
            # объект успел получить свою копию у пользователя — перенос его не трогает
            type(taken)._base_manager.filter(pk=taken.pk).update(structure={"v": 1})
        return real(config, r, obj, legacy=legacy)

    monkeypatch.setattr(os_, "candidate", candidate)
    report = sm.migrate_schema(site)
    rows = stored(mine)["rows"]
    assert [r["data"]["title"] for r in rows if r.get("id") == "pb-own"] == ["Neu"]
    assert sum(1 for r in calls if r.key == mine.pk) == 2
    assert stored(taken) == {"v": 1}
    assert ("product", str(taken.pk)) in report.skipped["changed"]


# 83 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_render_identical_after_transfer(site, sm):
    """Те же фикстуры, что режим «legacy» сторожей: вид страниц до и после команды один."""
    mine = legacy(product())
    ev = legacy(event(page_override={"hidden": ["faq"]}))
    cat = legacy(category(slug="brot"))
    set_config(
        site,
        page_blocks={
            **_own_host("product", mine, text_block("pb-p", "Produkt")),
            **_own_host("event", ev, text_block("pb-e", "Abend")),
            "catalog:brot": [text_block("pb-c", "Brot")],
        },
    )
    before = {
        kind: sm.signature(site.site_config, kind, obj)
        for kind, obj in (("product", mine), ("event", ev), ("category", cat))
    }
    call_command("migrate_object_structures", schema=site.schema_name)
    for kind, obj in (("product", mine), ("event", ev), ("category", cat)):
        obj.refresh_from_db()
        assert os_.state_of(obj) == os_.STATE_OWN, kind
        assert sm.signature(site.site_config, kind, obj) == before[kind], kind


def test_m6_migrate_skips_on_signature_mismatch(site, sm, monkeypatch):
    mine, _plain = _two_products(site)
    real = os_.candidate

    def lossy(config, r, obj, *, legacy=False):
        value = real(config, r, obj, legacy=legacy)
        value["rows"] = [x for x in value["rows"] if x.get("id") != "pb-own"]
        return value

    monkeypatch.setattr(os_, "candidate", lossy)
    report = sm.migrate_schema(site)
    assert stored(mine) == {}, "расхождение подписи — объект не трогается"
    assert ("product", str(mine.pk)) in report.skipped["signature"]
    assert report.own["product"] == 0
    # памятка: следующий прогон не сверяет заново тот же объект при том же конфиге
    again = sm.migrate_schema(site)
    assert ("product", str(mine.pk)) in again.skipped["unchanged"]


# 84 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_migrate_category_slug_reuse_goes_to_alive(site, sm):
    dead = legacy(category(slug="brot"))
    dead.delete()
    alive = legacy(category(slug="brot"))
    set_config(site, page_blocks={"catalog:brot": [text_block("pb-c", "Brot")]})
    report = sm.migrate_schema(site)
    assert any(r.get("id") == "pb-c" for r in stored(alive)["rows"])
    assert stored(dead) == {}, "мягко удалённая категория не переносится"
    assert ("category", str(dead.pk)) in report.notes["dead_category"]


@pytest.mark.xfail(
    strict=True,
    reason="M6b3: писатель (`_lock_object`, `mark_inherit_batch`) берёт только живые строки "
    "(`objects`) — перенос корзины товаров и акций ждёт правки `object_structure` (all_objects)",
)
def test_m6_migrate_trashed_products_promos_transferred(site, sm):
    trashed = legacy(product())
    gone_promo = legacy(promo())
    plain = legacy(product())
    set_config(site, page_blocks=_own_host("product", trashed, text_block("pb-x", "Korb")))
    trashed.delete()
    gone_promo.delete()
    plain.delete()
    sm.migrate_schema(site)
    assert "rows" in stored(trashed), "мягко удалённый восстановится со своей структурой"
    assert stored(plain)["src"] == "migrate"
    assert stored(gone_promo)["src"] == "migrate"


# 85 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_migrate_undo_restores_inherit_marked(site, sm):
    mine, plain = _two_products(site)
    born = product()  # рождён новым кодом: `{"v": 1}` без `src` — не наш
    sm.migrate_schema(site)
    report = sm.undo_schema(site)
    assert stored(plain) == {} and stored(mine) == {}
    assert stored(born) == {"v": 1}
    assert report.undone["product"] == 2 and not report.left


def test_m6_residue_reports_legacy_edits_on_marked(site, sm):
    mine, plain = _two_products(site)
    sm.migrate_schema(site)
    assert not sm.residue_schema(site).residue
    # откат кода: старый web правит старые данные объектам, уже помеченным переносом
    type(mine)._base_manager.filter(pk=mine.pk).update(page_override={"hidden": ["faq"]})
    blocks = {
        **_own_host("product", mine, text_block("pb-own", "Nur hier")),
        **_own_host("product", plain, text_block("pb-new", "Neu")),
    }
    set_config(site, page_blocks=blocks)
    report = sm.residue_schema(site)
    got = {(kind, ident) for kind, ident, _why in report.residue}
    assert got == {("product", str(mine.pk)), ("product", str(plain.pk))}
    assert report.notes["dead_host"], "мёртвые хосты помеченных — в отчёте (числом)"


def test_m6_undo_batches_inherit_and_reports_lh_mismatch(site, sm, monkeypatch):
    monkeypatch.setattr(os_, "MIGRATE_BATCH", 2)
    plain = [legacy(product()) for _ in range(5)]
    kept = legacy(product())
    back = legacy(product())
    set_config(
        site,
        page_blocks={
            **_own_host("product", kept, text_block("pb-k", "Alt")),
            **_own_host("product", back, text_block("pb-b", "Zurück")),
        },
    )
    sm.migrate_schema(site)
    # после переноса старый web правил старые данные `kept`: `lh` не совпал — копия остаётся
    cfg = dict(site.site_config)
    cfg["page_blocks"] = {
        **cfg["page_blocks"],
        **_own_host("product", kept, text_block("pb-k", "Neu")),
    }
    set_config(site, **cfg)
    locks: list = []
    real_lock = config_migration.lock
    monkeypatch.setattr(
        config_migration, "lock", lambda m, pk: locks.append(pk) or real_lock(m, pk)
    )
    report = sm.undo_schema(site)
    assert all(stored(o) == {} for o in plain)
    assert stored(back) == {}, "копия от переноса с тем же `lh` — снова `{}`"
    assert stored(kept)["src"] == "migrate" and "rows" in stored(kept)
    assert ("product", str(kept.pk)) in report.notes["lh_mismatch"]
    assert len(locks) >= 3, "пачки по MIGRATE_BATCH — каждая своя короткая транзакция"
    assert report.undone["product"] == 6 and report.left["product"] == 1


def test_m6_residue_marked_without_lh(site, sm):
    born = product()  # `{"v": 1}`: старых данных не было — любые старые данные теперь остаток
    marked = legacy(product())
    sm.migrate_schema(site)
    assert stored(marked)["lh"] == sm.EMPTY_LH
    assert not sm.residue_schema(site).residue
    set_config(
        site,
        page_blocks={
            **_own_host("product", born, text_block("pb-b", "Alt")),
            **_own_host("product", marked, text_block("pb-m", "Alt")),
        },
    )
    got = {(kind, ident, why) for kind, ident, why in sm.residue_schema(site).residue}
    assert ("product", str(born.pk), "no_lh") in got
    assert ("product", str(marked.pk), "lh") in got


# 86 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_migrate_schema_isolation_two_tenants(site, sm, monkeypatch):
    """Команда идёт только по названной схеме, в соединении — её сайт; памятка — с именем схемы
    в ключе. Строки объектов в тестах общие (TENANT-приложения как SHARED, `CLAUDE.md` §5) —
    изоляцию строк доказывает прогон на стенде ≥ 2 схем (§8.1), поэтому чужая схема здесь —
    `--dry-run`."""
    from django.core.cache import cache

    first = site
    mine = legacy(product())
    set_config(first, page_blocks=_own_host("product", mine, text_block("pb-own", "Eins")))
    second = make_tenant()
    set_config(second, page_blocks={})
    seen: list = []
    real = sm.migrate_schema

    def spy(tenant, **kw):
        seen.append((tenant.schema_name, connection.schema_name, connection.tenant.pk))
        return real(tenant, **kw)

    monkeypatch.setattr(sm, "migrate_schema", spy)
    call_command("migrate_object_structures", schema=second.schema_name, dry_run=True)
    assert seen == [(second.schema_name, second.schema_name, second.pk)]
    assert stored(mine) == {}, "прогон чужой схемы этот сайт не трогает"
    call_command("migrate_object_structures", schema=first.schema_name)
    assert seen[1:] == [(first.schema_name, first.schema_name, first.pk)]
    assert "rows" in stored(mine)
    keys = [os_.SKIPPED_CACHE.format(schema=t.schema_name) for t in (first, second)]
    assert keys[0] != keys[1] and all(
        cache.get(k) is None or isinstance(cache.get(k), dict) for k in keys
    )


def test_m6_migrate_output_has_no_business_text(site, capsys):
    mine = legacy(product(name={"de": "Geheimtorte"}))
    set_config(site, page_blocks=_own_host("product", mine, text_block("pb-own", "Sommer Sale")))
    call_command("migrate_object_structures", schema=site.schema_name, dry_run=True)
    out = capsys.readouterr()
    text = out.out + out.err
    assert "Geheimtorte" not in text and "Sommer Sale" not in text
    assert str(mine.pk) in text and site.schema_name in text


def test_m6_migrate_failure_does_not_poison_next_schema(site, sm, monkeypatch):
    first = site
    second = make_tenant()
    mine = legacy(product())
    set_config(second, page_blocks=_own_host("product", mine, text_block("pb-own", "Zwei")))
    real = sm.migrate_schema

    def boom(tenant, **kw):
        if tenant.pk == first.pk:
            raise RuntimeError("schema down")
        return real(tenant, **kw)

    monkeypatch.setattr(sm, "migrate_schema", boom)
    with pytest.raises(SystemExit) as exc:
        call_command("migrate_object_structures")
    assert exc.value.code != 0
    assert "rows" in stored(mine), "следующая схема доиграла"


def test_m6_migrate_rejects_public(site):
    from django.core.management import get_commands
    from django.core.management.base import CommandError

    assert "migrate_object_structures" in get_commands()
    for name in ("public", "no_such_schema"):
        with pytest.raises((CommandError, SystemExit)) as exc:
            call_command("migrate_object_structures", schema=name)
        if isinstance(exc.value, SystemExit):
            assert exc.value.code != 0
    mine = legacy(product())
    call_command("migrate_object_structures", schema=site.schema_name, dry_run=True)
    assert stored(mine) == {}


def test_m6_migrate_command_residue_undo_and_verify_render(site, capsys):
    """Режимы команды: остаток до переноса — код ≠ 0, после — «residue: 0»; `--undo` возвращает
    перенесённое; `--verify-render` — число или all."""
    from django.core.management.base import CommandError

    mine, plain = _two_products(site)
    with pytest.raises(SystemExit) as exc:
        call_command("migrate_object_structures", schema=site.schema_name, residue=True)
    assert exc.value.code != 0
    assert f"RESIDUE legacy product {mine.pk}" in capsys.readouterr().out
    call_command("migrate_object_structures", schema=site.schema_name, verify_render="all")
    assert "rows" in stored(mine) and stored(plain)["src"] == "migrate"
    assert "Готово" in capsys.readouterr().out
    call_command("migrate_object_structures", schema=site.schema_name, residue=True)
    assert "residue: 0" in capsys.readouterr().out
    call_command("migrate_object_structures", schema=site.schema_name, undo=True)
    assert stored(mine) == {} and stored(plain) == {}
    for bad in ("x", "-1"):
        with pytest.raises(CommandError):
            call_command("migrate_object_structures", schema=site.schema_name, verify_render=bad)
    with pytest.raises(CommandError):
        call_command("migrate_object_structures", residue=True, undo=True)


# 87 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_migrate_bumps_cache_once_per_schema(site, sm, monkeypatch):
    a = legacy(product())
    b = legacy(product())
    set_config(
        site,
        page_blocks={
            **_own_host("product", a, text_block("pb-a", "A")),
            **_own_host("product", b, text_block("pb-b", "B")),
        },
    )
    bumps: list = []
    monkeypatch.setattr(config_migration, "bump", lambda schema, *, label: bumps.append(schema))
    from apps.core import pagecache

    direct: list = []
    monkeypatch.setattr(pagecache, "bump_storefront_cache", lambda s: direct.append(s) or True)
    report = sm.migrate_schema(site)
    assert report.own["product"] == 2
    assert bumps == [site.schema_name] and direct == []
    bumps.clear()
    sm.migrate_schema(site)
    assert bumps == [], "ничего не записано — сброса нет"


def test_m6_migrate_no_post_save_no_updated_at(site, sm):
    from django.db.models.signals import post_save

    mine, plain = _two_products(site)
    before = {o.pk: type(o)._base_manager.get(pk=o.pk).updated_at for o in (mine, plain)}
    seen: list = []

    def spy(sender, instance, **kw):
        seen.append(sender)

    post_save.connect(spy)
    try:
        sm.migrate_schema(site)
    finally:
        post_save.disconnect(spy)
    assert seen == []
    for o in (mine, plain):
        assert type(o)._base_manager.get(pk=o.pk).updated_at == before[o.pk]
    assert stored(mine)["src"] == "migrate" and stored(plain)["src"] == "migrate"


# 89 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_migrate_reports_ghosts_overcap_series_unknown_version(site, sm, monkeypatch):
    import uuid

    from apps.tenants import siteconfig

    ghost = f"product:{uuid.uuid4().hex}"
    odd = legacy(product())
    type(odd)._base_manager.filter(pk=odd.pk).update(structure={"v": 99})
    series = uuid.uuid4()
    evs = [legacy(event(series_id=series)) for _ in range(2)]
    raw = {
        ghost: [text_block("pb-g", "Geist")],
        "promo_group:" + "0" * 32: [text_block("pb-u", "Gruppe")],
        **{f"event:{e.pk.hex}": [text_block("pb-e", "Serie")] for e in evs},
    }
    over = legacy(product())
    raw[f"product:{over.pk.hex}"] = [text_block("pb-o", "Zu viel")]
    real_normalize = siteconfig.normalize

    def capped(cfg, *a, **kw):
        out = real_normalize(cfg, *a, **kw)
        (out.get("page_blocks") or {}).pop(f"product:{over.pk.hex}", None)
        return out

    monkeypatch.setattr(siteconfig, "normalize", capped)
    os_._NORM.__dict__.clear()
    set_config(site, page_blocks=raw)
    report = sm.migrate_schema(site, dry_run=True)
    assert report.notes["ghost"] == [ghost.split(":", 1)[1]] or ghost.split(":", 1)[1] in str(
        report.notes["ghost"]
    )
    assert ("product", str(over.pk)) in report.notes["overcap"]
    assert report.notes["group_unknown"] == ["0" * 32]
    assert len(report.notes["series"]) == 2
    assert ("product", str(odd.pk)) in report.notes["version"]
    assert stored(odd) == {"v": 99}


# 125 ──────────────────────────────────────────────────────────────────────────────────────


def test_m6_migrate_mass_mark_batched_skip_locked_under_tenant_lock(site, sm, monkeypatch):
    monkeypatch.setattr(os_, "MIGRATE_BATCH", 2)
    objs = [legacy(product()) for _ in range(5)]
    order: list = []
    real_lock = config_migration.lock
    monkeypatch.setattr(
        config_migration, "lock", lambda m, pk: order.append("tenant") or real_lock(m, pk)
    )
    with CaptureQueriesContext(connection) as ctx:
        report = sm.migrate_schema(site)
    sqls = [q["sql"] for q in ctx.captured_queries]
    marks = [s for s in sqls if "FOR NO KEY UPDATE SKIP LOCKED" in s]
    assert len(marks) == 3, "5 объектов пачками по 2 — три пачки"
    assert order.count("tenant") >= 3, "каждая пачка — под блокировкой сайта"
    assert not any(
        s.lstrip().upper().startswith("UPDATE") and "structure" in s and "IN" not in s.upper()
        for s in sqls
    ), "не один UPDATE на весь вид"
    assert all(stored(o)["src"] == "migrate" for o in objs)
    assert report.inherit["product"] == 5 and not report.busy


# 126 ──────────────────────────────────────────────────────────────────────────────────────


def test_m6_migrate_object_tx_is_outermost(site, sm, monkeypatch):
    a = legacy(product())
    b = legacy(product())
    set_config(
        site,
        page_blocks={
            **_own_host("product", a, text_block("pb-a", "A")),
            **_own_host("product", b, text_block("pb-b", "B")),
        },
    )
    with pytest.raises(RuntimeError), transaction.atomic():
        sm.migrate_schema(site)
    assert stored(a) == {} and stored(b) == {}
    real = os_.write_system
    failed: list = []

    def flaky(r, structure, **kw):
        if not failed:
            failed.append(r.key)
            raise ValueError("boom")
        return real(r, structure, **kw)

    monkeypatch.setattr(os_, "write_system", flaky)
    report = sm.migrate_schema(site)
    ok = b if failed[0] == a.pk else a
    assert "rows" in stored(ok), "после сбоя одного объекта следующий записан"
    assert report.own["product"] == 1 and len(report.failed) == 1


# 127 ──────────────────────────────────────────────────────────────────────────────────────


def test_m6_migrate_skips_host_claimed_by_marked(site, sm):
    owner = legacy(category(slug="brot"))
    set_config(site, page_blocks={"catalog:brot": [text_block("pb-c", "Brot")]})
    sm.migrate_schema(site)
    assert "rows" in stored(owner)
    # владелицу переименовали новым кодом; откат кода — новая категория `{}` со старым слагом
    type(owner)._base_manager.filter(pk=owner.pk).update(slug="brot-alt")
    newcomer = legacy(category(slug="brot"))
    report = sm.migrate_schema(site)
    value = stored(newcomer)
    assert "rows" not in value and value["src"] == "migrate", "чужие блоки не копируются"
    assert ("category", str(newcomer.pk)) in report.notes["claimed"]


# 128 ──────────────────────────────────────────────────────────────────────────────────────


def _noop_queries(site, sm, monkeypatch, n: int) -> int:
    real = os_.candidate

    def lossy(config, r, obj, *, legacy=False):
        value = real(config, r, obj, legacy=legacy)
        value["rows"] = [x for x in value["rows"] if not str(x.get("id", "")).startswith("pb-")]
        return value

    monkeypatch.setattr(os_, "candidate", lossy)
    objs = [legacy(product()) for _ in range(n)]
    blocks = {}
    for i, o in enumerate(objs):
        blocks.update(_own_host("product", o, text_block(f"pb-{i}", "X")))
    set_config(site, page_blocks=blocks)
    first = sm.migrate_schema(site)
    assert len(first.skipped["signature"]) == n
    with CaptureQueriesContext(connection) as ctx:
        again = sm.migrate_schema(site)
    assert len(again.skipped["unchanged"]) == n
    for o in objs:
        type(o)._base_manager.filter(pk=o.pk).delete()
    return len(ctx.captured_queries)


def test_m6_migrate_noop_run_query_budget(site, sm, monkeypatch):
    small = _noop_queries(site, sm, monkeypatch, 2)
    monkeypatch.undo()
    big = _noop_queries(site, sm, monkeypatch, 6)
    assert small == big, "прогон без работы — число запросов не зависит от пропущенных"


# 129 ──────────────────────────────────────────────────────────────────────────────────────


def test_m6_migrate_log_has_no_business_text(site, sm, monkeypatch, caplog):
    mine = legacy(product())
    set_config(site, page_blocks=_own_host("product", mine, text_block("pb-own", "Eigen")))

    def broken(r, structure, **kw):
        raise IntegrityError(
            "duplicate key value violates unique constraint\nDETAIL:  Key (key)=(Sommer Sale) "
            "already exists."
        )

    monkeypatch.setattr(os_, "write_system", broken)
    with caplog.at_level(logging.INFO):
        report = sm.migrate_schema(site)
    assert len(report.failed) == 1
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "Sommer Sale" not in text and "DETAIL" not in text
    assert "IntegrityError" in text and str(mine.pk) in text
    assert all(r.exc_info is None for r in caplog.records)

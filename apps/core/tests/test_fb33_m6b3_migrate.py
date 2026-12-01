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


# ───────── ревью M6b3 (находки 1–16 сводки ревьюеров) ─────────

REVIEW = "M6b3 ревью: поведение ещё не исправлено"


def _lock_timeout():
    from types import SimpleNamespace

    from django.db import OperationalError

    exc = OperationalError("canceling statement due to lock timeout")
    exc.__cause__ = SimpleNamespace(sqlstate=config_migration.LOCK_NOT_AVAILABLE)
    return exc


def _fake_renderer(monkeypatch, at):
    from types import SimpleNamespace

    from apps.core import page_axes_migration

    monkeypatch.setattr(page_axes_migration, "renderer", lambda tenant: SimpleNamespace(at=at))


@pytest.mark.xfail(strict=True, reason=f"{REVIEW} (1: claimed по одному lh)")
def test_m6_review_same_override_not_claimed(site, sm):
    """№1: `lh` без хоста — два объекта с одинаковым `page_override` дают один `lh`; второй,
    пропущенный в первый прогон, не «наследует» мимо подписи из-за копии первого."""
    first = legacy(event(page_override={"hidden": ["faq"]}))
    second = legacy(event(page_override={"hidden": ["faq"]}))
    report = sm.migrate_schema(site, render_check=lambda r, obj, v: r.key != second.pk)
    assert ("event", str(second.pk)) in report.skipped["render"]
    assert os_.state_of(type(first)._base_manager.get(pk=first.pk)) == os_.STATE_OWN
    sm._memo_set(site.schema_name, {})
    again = sm.migrate_schema(site)
    assert ("event", str(second.pk)) not in again.notes["claimed"]
    assert os_.state_of(type(second)._base_manager.get(pk=second.pk)) == os_.STATE_OWN


@pytest.mark.xfail(strict=True, reason=f"{REVIEW} (2: сбой рендера = расхождение + памятка)")
def test_m6_review_render_failure_paths(site, sm):
    """№2: занятость при сверке — busy без памятки; сбой рендера — своя причина без памятки;
    памятка только у настоящего расхождения и несёт версию кода."""
    mine, _plain = _two_products(site)
    ident = ("product", str(mine.pk))

    def busy(r, obj, v):
        raise _lock_timeout()

    report = sm.migrate_schema(site, render_check=busy)
    assert ident in report.skipped["busy"] and stored(mine) == {}
    assert not sm._memo_get(site.schema_name)

    def broken(r, obj, v):
        raise RuntimeError("template down")

    report = sm.migrate_schema(site, render_check=broken)
    assert ident in report.skipped[sm.SKIP_RENDER_ERROR] and stored(mine) == {}
    assert not sm._memo_get(site.schema_name)

    report = sm.migrate_schema(site, render_check=lambda r, obj, v: False)
    assert ident in report.skipped["render"]
    memo = sm._memo_get(site.schema_name)
    assert memo and all(stamp[0] == sm.MEMO_VERSION for stamp in memo.values())
    again = sm.migrate_schema(site, render_check=lambda r, obj, v: False)
    assert ident in again.skipped["unchanged"]


@pytest.mark.parametrize("field", ["skipped", "busy", "left", "residue"])
def test_m6_review_command_not_done_on_leftovers(site, sm, monkeypatch, capsys, field):
    """№3: пропуск, занятые строки, недоделанный откат, остаток — код ≠ 0 и без «Готово»."""
    from collections import Counter

    def fake(tenant, **kw):
        report = sm.Report(schema=tenant.schema_name)
        if field == "skipped":
            report.skipped["busy"].append(("product", "x"))
        elif field == "residue":
            report.residue.append(("product", "x", "legacy"))
        else:
            setattr(report, field, Counter({"product": 1}))
        return report

    monkeypatch.setattr(sm, "migrate_schema", fake)
    with pytest.raises(SystemExit) as exc:
        call_command("migrate_object_structures", schema=site.schema_name)
    assert exc.value.code != 0
    out = capsys.readouterr()
    assert "Готово" not in out.out + out.err


@pytest.mark.xfail(strict=True, reason=f"{REVIEW} (4: страница без HTML = «сверено»)")
def test_m6_review_render_without_page_not_verified_no_quota(site, sm, monkeypatch):
    """№4: пара без HTML — «не сверено (нет страницы)», квоту `--verify-render` не тратит;
    у команды обе стороны None — None, одна — расхождение."""
    from apps.core.management.commands import migrate_object_structures as cmd

    a = legacy(product())
    b = legacy(product())
    set_config(
        site,
        page_blocks={
            **_own_host("product", a, text_block("pb-a", "A")),
            **_own_host("product", b, text_block("pb-b", "B")),
        },
    )
    calls: list = []

    def check(r, obj, v):
        calls.append(r.key)
        return None if len(calls) == 1 else True

    report = sm.migrate_schema(site, render_check=check, verify_render=1)
    assert len(calls) == 2, "пара без HTML квоту не тратит"
    assert len(report.notes["render_unverified"]) == 1
    assert report.own["product"] == 2

    pages = iter([None, None, None, "<p>x</p>"])
    _fake_renderer(monkeypatch, lambda config, path: next(pages))
    fresh = legacy(product())
    check = cmd.render_check(site)
    assert check(os_.ref("product", fresh), fresh, {"v": 1}) is None
    assert check(os_.ref("product", fresh), fresh, {"v": 1}) is False


@pytest.mark.xfail(strict=True, reason=f"{REVIEW} (5: группа без строки — без lh)")
def test_m6_review_group_without_row_marked_with_lh(site, sm, monkeypatch):
    """№5: группа без строки `PromoGroupPage`, совпавшая с общей при старых данных, — строка
    «наследует» с `lh` (иначе вечный остаток `no_lh`)."""
    from apps.promotions.models import PromoGroupPage
    from apps.tenants import siteconfig

    promo(group="Sommer")
    host = siteconfig.promo_group_host("Sommer")
    set_config(site, page_blocks={host: [text_block("pb-g", "Gruppe")]})
    r = os_.ref("promo_group", "Sommer")
    lh = sm.legacy_hash(site.site_config, r, None)
    assert lh != sm.EMPTY_LH
    monkeypatch.setattr(sm, "_prepare", lambda state, r, obj: (None, lh))
    monkeypatch.setattr(sm, "signature", lambda *a, **kw: ())
    report = sm.migrate_schema(site)
    assert report.inherit["promo_group"] == 1
    page = PromoGroupPage.objects.get(key="Sommer")
    assert page.structure == {"v": 1, "src": "migrate", "lh": lh}
    assert not [x for x in sm.residue_schema(site).residue if x[0] == "promo_group"]


@pytest.mark.xfail(strict=True, reason=f"{REVIEW} (6: сбой вида без сброса кэша)")
def test_m6_review_bump_in_finally_and_kind_failure_isolated(site, sm, monkeypatch):
    """№6: сбой массовой пометки одного вида — копии уже записаны: кэш сбрасывается, другие
    виды доигрывают; `bumped` — по результату сброса."""
    mine, _plain = _two_products(site)
    ev = legacy(event())
    set_config(
        site,
        page_blocks={
            **_own_host("product", mine, text_block("pb-own", "Nur hier")),
            **_own_host("event", ev, text_block("pb-e", "Abend")),
        },
    )
    real = sm._mark_mass

    def boom(tenant, state, kind, items, report):
        if kind == "product":
            raise RuntimeError("mass down")
        return real(tenant, state, kind, items, report)

    bumps: list = []
    monkeypatch.setattr(sm, "_mark_mass", boom)
    monkeypatch.setattr(
        config_migration, "bump", lambda schema, *, label: bumps.append(schema) or False
    )
    report = sm.migrate_schema(site)
    assert "rows" in stored(mine) and "rows" in stored(ev)
    assert bumps == [site.schema_name] and report.bumped is False
    assert any(kind == "product" for kind, _i, _e in report.failed)


@pytest.mark.xfail(strict=True, reason=f"{REVIEW} (7: поля объекта не перепроверяются)")
def test_m6_review_object_fields_rechecked_under_lock(site, sm, monkeypatch):
    """№7: `page_override` поменяли между кандидатом и записью — копия по старому значению
    не пишется (SKIP_CHANGED), правка владельца цела."""
    mine = legacy(product())
    set_config(site, page_blocks=_own_host("product", mine, text_block("pb-own", "Nur hier")))
    real = os_.candidate

    def candidate(config, r, obj, *, legacy=False):
        value = real(config, r, obj, legacy=legacy)
        type(mine)._base_manager.filter(pk=mine.pk).update(page_override={"hidden": ["faq"]})
        return value

    monkeypatch.setattr(os_, "candidate", candidate)
    report = sm.migrate_schema(site)
    assert stored(mine) == {}
    assert ("product", str(mine.pk)) in report.skipped["changed"]


@pytest.mark.xfail(strict=True, reason=f"{REVIEW} (8/16: ложный busy в массовой пометке)")
def test_m6_review_mass_busy_vs_changed(site, sm, monkeypatch):
    """№8/№16: не помеченные пачкой — занятые (busy, числом) и изменившиеся (SKIP_CHANGED)
    различаются; построчного «SKIPPED busy» у пачки нет."""
    busy, changed, ok = (legacy(product()) for _ in range(3))
    real = os_.mark_inherit_batch

    def fake(kind, pks, *, config_hash):
        if kind != "product":
            return real(kind, pks, config_hash=config_hash)
        type(changed)._base_manager.filter(pk=changed.pk).update(structure={"v": 1})
        return real(kind, [pk for pk in pks if pk != busy.pk], config_hash=config_hash)

    monkeypatch.setattr(os_, "mark_inherit_batch", fake)
    report = sm.migrate_schema(site)
    assert report.busy["product"] == 1
    assert ("product", str(changed.pk)) in report.skipped["changed"]
    assert stored(ok)["src"] == "migrate"
    assert not any("SKIPPED busy" in line for line in report.lines())


@pytest.mark.xfail(strict=True, reason=f"{REVIEW} (8: после _Stale объекты выпадают)")
def test_m6_review_mass_stale_changed_reported(site, sm, monkeypatch):
    """№8: под блокировкой конфиг другой и у объекта пачки появились старые данные — он в
    отчёте (SKIP_CHANGED), а не пропал."""
    from apps.tenants.models import Tenant

    grown = legacy(product())
    plain = legacy(product())
    real = sm._locked_config
    calls: list = []

    def locked(tenant, chash):
        calls.append(chash)
        if len(calls) == 1:
            cfg = {"page_blocks": _own_host("product", grown, text_block("pb-n", "Neu"))}
            Tenant.objects.filter(pk=site.pk).update(site_config=cfg)
        return real(tenant, chash)

    monkeypatch.setattr(sm, "_locked_config", locked)
    report = sm.migrate_schema(site)
    assert ("product", str(grown.pk)) in report.skipped["changed"]
    assert stored(grown) == {} and stored(plain)["src"] == "migrate"


@pytest.mark.xfail(strict=True, reason=f"{REVIEW} (10: --help молчит о сверке в --dry-run)")
def test_m6_review_render_check_leaves_no_trace(site, sm):
    """№10: сверка рендера «после» — в откатываемой транзакции: поле объекта на диске прежнее,
    строка `PromoGroupPage` не создана; `--help` говорит, что `--dry-run` тоже сверяет."""
    from apps.core.management.commands import migrate_object_structures as cmd
    from apps.promotions.models import PromoGroupPage
    from apps.tenants import siteconfig

    mine = legacy(product())
    promo(group="Herbst")
    group_host = siteconfig.promo_group_host("Herbst")
    set_config(
        site,
        page_blocks={
            **_own_host("product", mine, text_block("pb-x", "X")),
            group_host: [text_block("pb-g", "G")],
        },
    )
    seen: list = []
    try:
        check = cmd.render_check(site)
        for r, obj in (
            (os_.ref("product", mine), mine),
            (os_.ref("promo_group", "Herbst"), None),
        ):
            value = {"v": 1, **os_.candidate(site.site_config, r, obj, legacy=True)}
            seen.append(check(r, obj, value))
    finally:
        connection.set_schema_to_public()
        connection.tenant = site
    assert stored(mine) == {}
    assert not PromoGroupPage.objects.filter(key="Herbst").exists()
    help_text = cmd.Command().create_parser("manage.py", "migrate_object_structures").format_help()
    assert "откатываемой" in help_text


@pytest.mark.xfail(strict=True, reason=f"{REVIEW} (11: сбой помощника рендера глотается)")
@pytest.mark.parametrize("mode", ["differs", "error"])
def test_m6_review_command_render_check_html(site, sm, monkeypatch, mode):
    """№11/№2: помощник рендера реально отдаёт разный HTML — SKIP_RENDER; падает — сбой
    доходит до ядра (своя причина, не «расхождение»)."""
    from apps.core.management.commands import migrate_object_structures as cmd

    mine, _plain = _two_products(site)
    seen: list = []

    def at(config, path):
        if mode == "error":
            raise RuntimeError("render down")
        seen.append(path)
        return f"<p>{len(seen)}</p>"

    _fake_renderer(monkeypatch, at)
    report = sm.migrate_schema(site, render_check=cmd.render_check(site))
    want = "render" if mode == "differs" else sm.SKIP_RENDER_ERROR
    assert ("product", str(mine.pk)) in report.skipped[want]
    assert stored(mine) == {}


@pytest.mark.xfail(strict=True, reason=f"{REVIEW} (13/14: SchemaError в журнале, сбой lh)")
def test_m6_review_invalid_log_and_bad_legacy_hash(site, sm, monkeypatch, caplog):
    """№13: в журнал — только тип SchemaError (текст несёт id блоков); №14: сбой отпечатка
    старых данных у объекта — «invalid» на объект, а не FAILED / сбой схемы."""
    from apps.core.site_schema import SchemaError

    mine, plain = _two_products(site)

    def bad_prepare(state, r, obj):
        raise SchemaError("pb-secret-id")

    monkeypatch.setattr(sm, "_prepare", bad_prepare)
    with caplog.at_level(logging.INFO):
        report = sm.migrate_schema(site, dry_run=True)
    assert ("product", str(mine.pk)) in report.skipped["invalid"]
    assert "pb-secret-id" not in "\n".join(r.getMessage() for r in caplog.records)
    monkeypatch.undo()
    real = sm.legacy_hash

    def flaky(config, r, obj):
        if r.key == plain.pk:
            raise AttributeError("'list' object has no attribute 'get'")
        return real(config, r, obj)

    monkeypatch.setattr(sm, "legacy_hash", flaky)
    report = sm.migrate_schema(site)
    assert ("product", str(plain.pk)) in report.skipped["invalid"]
    assert not report.failed and "rows" in stored(mine)

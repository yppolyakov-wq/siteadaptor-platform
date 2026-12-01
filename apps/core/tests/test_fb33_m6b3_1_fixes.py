"""FB-33 M6b3.1: находки репетиции переноса своих структур (117 схем демо).

R1 (HIGH, данные): категория со своими осями (`catalog:<slug>` только со строками осей) и без
   своих блоков — блоки общего хоста, стоявшие над ★, в копии остаются над ★ (старая витрина
   делит их маркером ★: `siteui.category_blocks` → `siteconfig.split_at_main`). Поведенческий
   замок — сверка рендера категории до/после переноса (`render_check` команды).
R2 (MEDIUM): `--undo` снимает памятку пропусков схемы — повторный перенос сверяет заново,
   а не пишет «SKIPPED unchanged».
R3 (MEDIUM): перенос и `--residue` согласны: остаток после переноса (`no_lh`) — код ≠ 0 и без
   «Готово» (план §8.2: шаг `--residue` → `warn_step` при остатке).
"""

from __future__ import annotations

import pytest
from django.core.management import call_command

from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    category,
    legacy,
    product,
    set_config,
    site_ctx,
    stored,
    text_block,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def site():
    yield from site_ctx()


@pytest.fixture
def sm():
    from apps.core import structure_migration

    return structure_migration


#: общий хост «Alle Kategorien»: два блока над ★ и один под ним
SHARED = [
    {"key": "page_head"},
    text_block("l1", "Eins"),
    text_block("l2", "Zwei"),
    {"key": "categories"},
    {"key": "main"},
    text_block("l3", "Drei"),
    {"key": "combos"},
]
#: свои оси категории (вид задан — хост читается витриной), своих блоков нет
OWN_AXES = [
    {"key": "page_head", "style": "titelbild"},
    {"key": "categories", "style": "tabs"},
    {"key": "main", "style": "magazin"},
    {"key": "combos", "style": "below"},
]


def _names(rows):
    return [x.get("id") or x["key"] for x in rows]


def _transfer_with_render(site, sm, cat):
    from django.db import connection

    from apps.core.management.commands import migrate_object_structures as cmd

    try:
        report = sm.migrate_schema(site, render_check=cmd.render_check(site), verify_render=None)
    finally:
        connection.set_schema_to_public()
        connection.tenant = site
    ident = ("category", str(cat.pk))
    skipped = {why for why, items in report.skipped.items() if ident in items}
    return report, skipped


# R1 ───────────────────────────────────────────────────────────────────────────────────────


def test_legacy_category_axes_only_keeps_shared_blocks_above_main(site):
    cat = legacy(category(slug="herren"))
    set_config(site, page_blocks={"category": SHARED, "catalog:herren": OWN_AXES})
    rows = os_.candidate(site.site_config, os_.ref("category", cat), cat, legacy=True)["rows"]
    assert _names(rows) == ["page_head", "categories", "l1", "l2", "main", "combos", "l3"]


#: (общий хост «Alle Kategorien», свой хост категории) — показ старой витрины задают
#: `siteui.category_blocks` (блоки: свои при `has_own_schema`, делит ★) и
#: `catalog_parts.category_host` (оси: свои при `has_parts`)
RENDER_CASES = {
    # R1 репетиции: свои оси, своих блоков нет — блоки общего хоста над ★ остаются над ★
    "axes_only": (SHARED, OWN_AXES),
    # обратная ветка: свои блоки со своим ★, осей нет (голый ★ — не ось)
    "blocks_only": (
        [
            {"key": "page_head", "style": "titelbild"},
            text_block("s1", "Gemeinsam"),
            {"key": "categories", "style": "tabs"},
            {"key": "main", "style": "magazin"},
            {"key": "combos", "style": "below"},
        ],
        [text_block("o1", "Oben"), {"key": "main"}, text_block("o2", "Unten")],
    ),
    # у общего хоста нет ★ — его блоки под списком
    "shared_without_main": (
        [{"key": "page_head"}, text_block("x1", "A"), text_block("x2", "B")],
        [{"key": "categories", "style": "tabs"}, {"key": "main", "style": "magazin"}],
    ),
    # у своих осей нет ★, у общего хоста есть — место списка между блоками
    "axes_without_main": (
        [text_block("x1", "A"), {"key": "main"}, text_block("x2", "B")],
        [{"key": "page_head", "style": "titelbild"}, {"key": "combos", "style": "above"}],
    ),
    "several_below_main": (
        [text_block("x1", "A"), {"key": "main"}, text_block("x2", "B"), text_block("x3", "C")],
        [
            {"key": "combos", "style": "above"},
            {"key": "categories", "style": "regale"},
            {"key": "main", "style": "mosaik"},
        ],
    ),
    # свои блоки без ★ — все под списком
    "own_blocks_without_main": (
        [
            {"key": "categories", "style": "tabs"},
            {"key": "main", "style": "magazin"},
            {"key": "combos", "style": "below"},
        ],
        [text_block("o1", "A"), text_block("o2", "B")],
    ),
    # свои блоки со ★, у осей общего хоста ★ нет
    "own_main_shared_axes_without_main": (
        [{"key": "page_head", "style": "titelbild"}],
        [text_block("o1", "A"), {"key": "main"}, text_block("o2", "B")],
    ),
}


@pytest.mark.parametrize("case", list(RENDER_CASES))
def test_legacy_category_render_same_after_transfer(site, sm, case):
    """Поведенческий замок: страница категории до переноса и с копией одна (HTML-сверка
    команды по всем объектам) — категория получает свою копию, а не «SKIPPED render»."""
    shared, own = RENDER_CASES[case]
    cat = legacy(category(slug="herren"))
    set_config(site, page_blocks={"category": shared, "catalog:herren": own})
    _report, skipped = _transfer_with_render(site, sm, cat)
    assert not skipped, case
    cat.refresh_from_db()
    assert os_.state_of(cat) == os_.STATE_OWN, case


# R2 ───────────────────────────────────────────────────────────────────────────────────────


def test_undo_clears_skipped_memo_so_rerun_rechecks(site, sm):
    mine = legacy(product())
    set_config(site, page_blocks={f"product:{mine.pk.hex}": [text_block("pb-own", "Nur hier")]})
    first = sm.migrate_schema(site, render_check=lambda r, obj, v: False)
    assert ("product", str(mine.pk)) in first.skipped[sm.SKIP_RENDER]
    sm.undo_schema(site)
    again = sm.migrate_schema(site, render_check=lambda r, obj, v: True)
    assert not again.skipped.get(sm.SKIP_UNCHANGED)
    assert "rows" in stored(mine)


# R3 ───────────────────────────────────────────────────────────────────────────────────────


def test_migrate_exit_agrees_with_residue_on_no_lh(site, capsys):
    born = product()  # `{"v": 1}` без `lh`: старых данных не было
    set_config(site, page_blocks={f"product:{born.pk.hex}": [text_block("pb-b", "Alt")]})
    codes = {}
    for mode in ("residue", "migrate"):
        kw = {"residue": True} if mode == "residue" else {}
        try:
            call_command("migrate_object_structures", schema=site.schema_name, **kw)
            codes[mode] = 0
        except SystemExit as exc:
            codes[mode] = exc.code
        out = capsys.readouterr()
        assert f"RESIDUE no_lh product {born.pk}" in out.out, mode
        if mode == "migrate":
            assert "Готово" not in out.out + out.err
    assert codes["residue"] != 0 and codes["migrate"] != 0, codes


# ревью среза ─────────────────────────────────────────────────────────────────────────────


def _call(site, capsys):
    try:
        call_command("migrate_object_structures", schema=site.schema_name)
        code = 0
    except SystemExit as exc:
        code = exc.code
    out = capsys.readouterr()
    return code, out.out, out.err


@pytest.mark.xfail(strict=True, reason="M1: занятый объект считается дважды")
def test_busy_transfer_does_not_count_residue_twice(site, sm, capsys, monkeypatch):
    from collections import Counter

    monkeypatch.setattr(
        sm,
        "migrate_schema",
        lambda tenant, **kw: sm.Report(schema=tenant.schema_name, busy=Counter({"product": 1})),
    )
    monkeypatch.setattr(
        sm,
        "residue_schema",
        lambda tenant: sm.Report(
            schema=tenant.schema_name, residue=[("product", "p-busy", "legacy")]
        ),
    )
    code, out, err = _call(site, capsys)
    assert code != 0
    assert "RESIDUE" not in out
    assert "остаток не сверен" in out + err
    assert "Готово" not in out + err


@pytest.mark.xfail(strict=True, reason="M2: сбой обхода остатка теряет отчёт переноса")
def test_residue_failure_after_transfer_keeps_report(site, sm, capsys, monkeypatch):
    from collections import Counter

    def fake_migrate(tenant, **kw):
        report = sm.Report(schema=tenant.schema_name, own=Counter({"product": 1}), bumped=True)
        report.owned.append(("product", "p-own"))
        return report

    def boom(tenant):
        raise RuntimeError("secret business text")

    monkeypatch.setattr(sm, "migrate_schema", fake_migrate)
    monkeypatch.setattr(sm, "residue_schema", boom)
    code, out, err = _call(site, capsys)
    assert code != 0
    assert f"{site.schema_name} OWN product p-own" in out
    assert f"{site.schema_name} FAILED - - RuntimeError" in out
    assert "своих 1" in out
    assert "secret business text" not in out + err


@pytest.mark.xfail(strict=True, reason="L1: памятка, записанная во время отката, остаётся")
def test_undo_clears_memo_written_during_pass(site, sm, monkeypatch):
    schema = site.schema_name
    real = sm._fresh_config

    def racing(tenant):
        sm._memo_set(schema, {"product:x": ["v", "h", ""]})  # параллельный перенос
        return real(tenant)

    monkeypatch.setattr(sm, "_fresh_config", racing)
    sm.undo_schema(site)
    assert sm._memo_get(schema) == {}

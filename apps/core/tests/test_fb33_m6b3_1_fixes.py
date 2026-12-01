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


@pytest.mark.xfail(strict=True, reason="M6b3.1 R1: блоки над ★ уходят под оси")
def test_legacy_category_axes_only_keeps_shared_blocks_above_main(site):
    cat = legacy(category(slug="herren"))
    set_config(site, page_blocks={"category": SHARED, "catalog:herren": OWN_AXES})
    rows = os_.candidate(site.site_config, os_.ref("category", cat), cat, legacy=True)["rows"]
    names = _names(rows)
    assert names.index("l1") < names.index("l2") < names.index("main") < names.index("l3"), names


@pytest.mark.xfail(strict=True, reason="M6b3.1 R1: сверка рендера пропускает категорию")
def test_legacy_category_axes_only_render_same_after_transfer(site, sm):
    cat = legacy(category(slug="herren"))
    set_config(site, page_blocks={"category": SHARED, "catalog:herren": OWN_AXES})
    _report, skipped = _transfer_with_render(site, sm, cat)
    assert not skipped
    cat.refresh_from_db()
    assert os_.state_of(cat) == os_.STATE_OWN


@pytest.mark.xfail(strict=True, reason="M6b3.1 R1: свой ★ без осей теряется, блоки под осями")
def test_legacy_category_own_blocks_without_axes_render_same_after_transfer(site, sm):
    """Обратная ветка: свои блоки категории без осей — оси общего хоста, блоки свои; вид
    страницы до и после переноса один."""
    cat = legacy(category(slug="damen"))
    shared_axes = [
        {"key": "page_head", "style": "titelbild"},
        text_block("s1", "Gemeinsam"),
        {"key": "categories", "style": "tabs"},
        {"key": "main", "style": "magazin"},
        {"key": "combos", "style": "below"},
    ]
    own_blocks = [text_block("o1", "Oben"), {"key": "main"}, text_block("o2", "Unten")]
    set_config(site, page_blocks={"category": shared_axes, "catalog:damen": own_blocks})
    _report, skipped = _transfer_with_render(site, sm, cat)
    assert not skipped
    cat.refresh_from_db()
    assert os_.state_of(cat) == os_.STATE_OWN


# R2 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6b3.1 R2: памятка пропусков переживает --undo")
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


@pytest.mark.xfail(strict=True, reason="M6b3.1 R3: перенос «Готово» при остатке no_lh")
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

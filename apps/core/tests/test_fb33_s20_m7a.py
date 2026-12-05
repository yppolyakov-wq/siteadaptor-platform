"""FB-33 стопка 20, срез M7a — хвосты своей структуры (план
`docs/fb33-stack20-plan-2026-12-02.md`, «Пункты по срезам»: M6c2b-7, 18c-6, 18d-2, 18d-6, 18d-9,
19-text-flow; дополнение координатора: ключ памятки 18c-5, `BORN_KINDS` из `KINDS`, публичные
живые группы, `lock_timeout` отката).

- M6c2b-7: старый путь записи разделов объекта (`_commit_object`/`_commit_sections`) снят —
  коды объектов идут своей структурой (`is_own_code`).
- 18c-6: без обёртки `events/views.py::_page_row`, без `deviations()` и второго способа кода
  категории (`site_schema.category_code`; код — `object_structure.code_of`).
- 18d-2: «старые данные» — одно определение (`object_structure.legacy_data`): и строка
  «Seite im Shop», и клон, и `lh` переноса видят код шаблона и группы.
- 18d-6: шапка `_object_page_row.html` не обещает «Kartenform» там, где его нет.
- 19-text-flow: поток своей страницы — `detail_parts.flow_ctx`; «черновик применится» —
  одно правило с `object_structure.page`.
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from apps.core import object_structure as os_

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def site():
    from apps.core.tests.test_fb33_m6a2_support import site_ctx

    yield from site_ctx()


def _tree(rel: str) -> ast.Module:
    return ast.parse((ROOT / rel).read_text(encoding="utf-8"))


def _defs(rel: str) -> set[str]:
    return {
        n.name
        for n in _tree(rel).body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def _func(rel: str, name: str) -> ast.FunctionDef:
    return next(n for n in _tree(rel).body if isinstance(n, ast.FunctionDef) and n.name == name)


# ───────── M6c2b-7 ─────────


def test_m7a_old_object_commit_path_removed():
    names = _defs("apps/core/aufbau_draft.py")
    assert "_commit_object" not in names
    assert "_commit_sections" not in names


# ───────── 18c-6 ─────────


def test_m7a_no_page_row_wrapper_in_event_views():
    assert "_page_row" not in _defs("apps/events/views.py")


def test_m7a_no_dead_deviations_and_second_category_code():
    assert "deviations" not in _defs("apps/core/object_structure.py")
    assert "category_code" not in _defs("apps/core/site_schema.py")


# ───────── 18d-2 ─────────


def _category(**kw):
    base = {"pk": None, "slug": "tee", "page_style": "", "page_override": {}, "structure": {}}
    return SimpleNamespace(**{**base, **kw})


@pytest.mark.parametrize(
    ("kind", "obj", "config"),
    [
        # код шаблона категории без хоста и без `page_override`
        ("category", _category(page_style="magazin"), {}),
        # переводы старого хоста без строк
        ("category", _category(), {"i18n": {"en": {"page_blocks": {"catalog:tee": [{}]}}}}),
    ],
)
def test_m7a_legacy_data_single_definition(kind, obj, config):
    r = os_.Ref(kind, obj.pk)
    assert os_.has_legacy_data(config, r, obj)
    assert os_.has_legacy_data(config, r, obj) == bool(os_.legacy_data(config, r, obj))


def test_m7a_legacy_data_group_style():
    config = {"promo_groups": {"Sale": {"style": "kacheln"}}}
    r = os_.Ref("promo_group", "Sale")
    assert os_.legacy_data(config, r, None) == {"group_style": "kacheln"}
    assert os_.has_legacy_data(config, r, None)


def test_m7a_migration_reads_the_same_legacy_data():
    """`lh` переноса — отпечаток того же определения (второго списка частей нет)."""
    assert "_legacy_data" not in _defs("apps/core/structure_migration.py")


# ───────── 18d-6 ─────────


def test_m7a_page_row_header_names_where_kartenform_is():
    head = (ROOT / "templates/tenant/_object_page_row.html").read_text(encoding="utf-8")
    head = head.split("{% endcomment %}", 1)[0]
    assert "здесь же поле «Kartenform»" not in head
    assert "Marketing" in head  # у товара «Kartenform» — во вкладке «Marketing» (M6c4.1)


# ───────── 19-text-flow ─────────


def test_m7a_text_page_flow_is_flow_ctx():
    assert "_text_flow" not in _defs("apps/core/content_page_views.py")
    src = (ROOT / "apps/core/content_page_views.py").read_text(encoding="utf-8")
    assert "detail_parts.flow_ctx(" in src


def test_m7a_flow_ctx_keeps_saved_order_of_orderable_page():
    """Своя страница (модуль `page`, порядок не закреплён): порядок разделов — сохранённый
    (`full_order` с закреплёнными на месте), как было у `_text_flow`."""
    from apps.core import detail_parts

    src = ast.unparse(_func("apps/core/detail_parts.py", "flow_ctx"))
    assert "full_order" in src and "locked_in_place" in src
    host = "textseite"
    config = {"page_blocks": {host: []}}
    assert detail_parts.flow_ctx(config, host) == {"page_flow": [], "tail_part": "after"}


def test_m7a_draft_applies_shares_rule_with_page():
    src = ast.unparse(_func("apps/core/detail_parts.py", "draft_applies"))
    assert "reset" not in src and "copy" not in src
    assert "object_structure.applies_draft(" in src
    page_src = ast.unparse(_func("apps/core/object_structure.py", "page"))
    assert "applies_draft(" in page_src


def test_m7a_applies_draft_rule():
    r = os_.Ref("product", None)
    obj = SimpleNamespace(pk=None)
    assert not os_.applies_draft(None, r, obj)
    code = os_.code_of(r, obj)  # "" — у объекта без pk кода нет
    assert not os_.applies_draft({"code": code, "reset": True}, r, obj)


# ───────── дополнение координатора ─────────


def test_m7a_born_kinds_derived_from_kinds():
    """Новый вид в `KINDS` не требует правки `BORN_KINDS`: признак — у вида в реестре."""
    for node in _tree("apps/core/object_structure.py").body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "BORN_KINDS" for t in node.targets
        ):
            literals = [n for n in ast.walk(node.value) if isinstance(n, ast.Set)]
            assert not literals, "BORN_KINDS — из KINDS, не списком видов"
            break
    else:
        raise AssertionError("BORN_KINDS в object_structure")
    assert os_.BORN_KINDS == {c for c, k in os_.KINDS.items() if k.born_legacy}
    assert os_.BORN_KINDS == {"text"}


def test_m7a_live_groups_public_single_entry():
    assert "_live_groups" not in _defs("apps/core/object_structure.py")
    assert "live_groups" in _defs("apps/core/object_structure.py")
    assert "live_groups" not in _defs("apps/core/structure_migration.py")
    for rel in ("apps/core/structure_migration.py", "apps/tenants/demo_kits.py"):
        assert "_live_groups(" not in (ROOT / rel).read_text(encoding="utf-8"), rel


@pytest.mark.django_db
def test_m7a_undo_write_is_bounded_by_lock_timeout(site, monkeypatch):
    """`write_system(caller="undo")` берёт строку сайта с `lock_timeout` деплоя
    (`config_migration.lock`), а не ждёт без срока."""
    from apps.core import config_migration

    seen = []

    class _Stop(Exception):
        pass

    def fake_lock(model, pk):
        seen.append(pk)
        raise _Stop()

    monkeypatch.setattr(config_migration, "lock", fake_lock)
    r = os_.Ref("product", uuid.uuid4())
    with pytest.raises(_Stop):
        os_.write_system(r, None, caller="undo", src="migrate", base="x")
    assert seen == [site.pk]


@pytest.mark.django_db
def test_m7a_undo_busy_row_is_reported_busy(site, monkeypatch):
    """Занятая строка при откате — `busy` у вида (понятный итог, код ≠ 0), не сбой; в `left`
    не идёт (остаток команды не двоится)."""
    from django.db import OperationalError

    from apps.core import config_migration, structure_migration
    from apps.core.tests.test_fb33_m6a2_support import (
        legacy,
        product,
        set_config,
        text_block,
    )

    mine = legacy(product())
    set_config(site, page_blocks={f"product:{mine.pk.hex}": [text_block("pb-own", "Nur hier")]})
    structure_migration.migrate_schema(site)

    class _LockNotAvailable(Exception):
        sqlstate = config_migration.LOCK_NOT_AVAILABLE

    def busy(*a, **kw):
        exc = OperationalError("canceling statement due to lock timeout")
        exc.__cause__ = _LockNotAvailable()
        raise exc

    monkeypatch.setattr(os_, "write_system", busy)
    report = structure_migration.undo_schema(site)
    assert report.busy["product"] == 1
    assert not report.left["product"]
    assert not report.failed

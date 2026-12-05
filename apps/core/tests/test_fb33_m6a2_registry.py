"""FB-33 M6a2: единый реестр видов `KINDS` и замки «один писатель» по коду (AST).

План `docs/fb33-m6-plan-2026-11-27.md` §3 №3 (шесть списков видов), §5.1 (`KINDS`), §5.2 №3
(порядок блокировок, `no_key`), §5.2a (вызывающие системных входов), §5.6; замки §15 11, 12,
16, 24, 110. Замена шести списков выводом — в срезах-владельцах файлов (M6b1a, M6b2, M6c2):
до тех пор замок держит РАВЕНСТВО состава.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils.functional import Promise

from apps.core import object_structure as os_

ROOT = Path(__file__).resolve().parents[3]
WRITER = "apps/core/object_structure.py"


def _app_files():
    for path in sorted((ROOT / "apps").rglob("*.py")):
        rel = str(path.relative_to(ROOT))
        if "/tests/" in rel or "/migrations/" in rel:
            continue
        yield rel, ast.parse(path.read_text(), filename=rel)


# 16 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_kind_registry_is_single_source():
    """Шесть прежних списков видов = выводы из `KINDS` (замена списка выводом — срез-владелец)."""
    from apps.core import aufbau_draft, detail_parts, site_schema
    from apps.tenants import siteconfig

    assert site_schema.OBJECT_KINDS == os_.object_kinds()
    assert {k: v for k, v in site_schema._OBJECT_MODELS.items()} == os_.object_models()
    assert detail_parts.OBJECT_SHARED == os_.object_shared()
    assert os_.MODULES == os_.modules()
    assert os_.LAYOUT_KINDS == os_.layout_kinds()
    assert aufbau_draft.OBJECT_EDIT_VIEWS == os_.object_edit_views()
    assert siteconfig.OBJECT_HOST_KINDS == os_.object_host_kinds()
    # признаки состава реестра совпадают с тем, что сегодня решают модули страниц
    for code, spec in os_.KINDS.items():
        if spec.shared:
            assert detail_parts.fixed_order(spec.shared) == spec.fixed_order, code
            assert (detail_parts.module_of(spec.shared) in os_.ORDERABLE_MODULES) == (
                spec.orderable
            ), code
        assert os_.model_of(code)._meta.get_field("structure"), code


def test_m6_registry_preserves_current_membership():
    """Состав поимённо (Р1-4): у `OBJECT_SHARED` и `OBJECT_EDIT_VIEWS` нет акции. Стопка 19
    M6d1: + Kombi, запись блога, учитель (хост `<kind>:<hex>`) и своя страница (по слагу)."""
    six = ("product", "service", "stay", "event", "promo", "tour")
    m6d = ("combo", "blog_post", "teacher")
    assert os_.object_kinds() == (*six, *m6d)
    assert os_.object_host_kinds() == (*six, *m6d)
    assert set(os_.object_models()) == {*six, *m6d}
    assert os_.object_shared() == {
        "product": "product_detail",
        "service": "service_detail",
        "stay": "stay_detail",
        "event": "event_detail",
        "tour": "event_detail",
        "combo": "combo_detail",
        "blog_post": "blog_post",
        "teacher": "teacher_detail",
        "text": "textseite",
    }
    assert os_.modules() == {
        "product": "catalog",
        "service": "booking",
        "stay": "stays",
        "event": "events",
        "promo": "",
        "tour": "events",
        "combo": "",
        "blog_post": "",
        "teacher": "",
    }
    assert os_.layout_kinds() == ("product", "service", "stay", "event", "tour")
    assert os_.object_edit_views() == {
        "product": "catalog:product-edit",
        "service": "booking:service-edit",
        "stay": "stays:unit-edit",
        "event": "events:edit",
        "tour": "events:tour-edit",
        "combo": "catalog:combo-edit",
        "blog_post": "blog-edit",
        "teacher": "events:teacher-edit",
        "text": "content-page-edit",
    }
    assert tuple(os_.KINDS) == (*six, "category", "promo_group", *m6d, "text")


def test_m6_kind_labels_are_lazy():
    import polib

    from apps.core import view_perms

    msgids = {e.msgid for e in polib.pofile(str(ROOT / "locale/ru/LC_MESSAGES/django.po"))}
    for code, spec in os_.KINDS.items():
        for label in (spec.objects, spec.for_all):
            assert isinstance(label, Promise), code
            assert label._args[0] in msgids, (code, label._args[0])
        for route in (spec.edit_route, spec.list_route):
            assert view_perms.rule_for(route) is not None, (code, route)
    for label in os_.SHARED_OBJECTS.values():
        assert isinstance(label, Promise) and label._args[0] in msgids


# 11 (сквозной) ────────────────────────────────────────────────────────────────────────────

_CREATE_LIKE = {"create", "update", "update_or_create", "get_or_create", "bulk_create"}


def _structure_writes(tree):
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Attribute) and t.attr == "structure":
                    yield node.lineno, ".structure ="
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            name = node.func.attr
            if name in _CREATE_LIKE and any(k.arg == "structure" for k in node.keywords):
                yield node.lineno, f"{name}(structure=)"
            if name == "bulk_update":
                parts = [*node.args[1:2], *(k.value for k in node.keywords)]
                lits = [c.value for a in parts for c in ast.walk(a) if isinstance(c, ast.Constant)]
                if "structure" in lits:
                    yield node.lineno, "bulk_update(structure)"
        if isinstance(node, ast.keyword) and node.arg == "update_fields":
            for c in ast.walk(node.value):
                if isinstance(c, ast.Constant) and c.value == "structure":
                    yield c.lineno, "update_fields=[structure]"


def test_m6_structure_single_writer():
    """Поле `structure` пишет только `apps/core/object_structure.py` (§5.6)."""
    found = [
        (rel, line, what)
        for rel, tree in _app_files()
        if rel != WRITER
        for line, what in _structure_writes(tree)
    ]
    assert found == []
    assert list(_structure_writes(ast.parse("o.structure = {}\nM.objects.update(structure=1)")))


# 12 (сквозной) ────────────────────────────────────────────────────────────────────────────

#: файлы, которым разрешено звать системные входы (заполняют срезы M6b1b, M6b2, M6b3, M6b4)
SYSTEM_CALLER_FILES = {
    "apps/core/object_structure.py",
    "apps/core/banners.py",
    "apps/core/list_blocks.py",
    "apps/core/management/commands/drop_stray_site_search.py",
    "apps/core/management/commands/detach_quick_links.py",
    "apps/tenants/demo_i18n.py",
    "apps/tenants/demo_kits.py",
    "apps/promotions/tasks.py",
    "apps/core/management/commands/migrate_object_structures.py",
    "apps/core/structure_migration.py",
}
#: обходчик формата блоков, который пишет (§6.2 Б) → его строка `PATCH_CALLERS`
WALKERS = {
    "apps/core/banners.py": "banner_delete",
    "apps/core/list_blocks.py": "type_scope",
    "apps/core/management/commands/detach_quick_links.py": "quick_links",
    "apps/core/management/commands/drop_stray_site_search.py": "site_search",
}


def _system_calls(tree):
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        if name in ("write_system", "patch_system"):
            caller = next((k.value for k in node.keywords if k.arg == "caller"), None)
            yield name, caller.value if isinstance(caller, ast.Constant) else None


def test_m6_system_callers_cover_walkers():
    used: dict = {}
    for rel, tree in _app_files():
        for name, caller in _system_calls(tree):
            allowed = os_.SYSTEM_CALLERS if name == "write_system" else tuple(os_.PATCH_CALLERS)
            if rel == WRITER and caller is None:
                continue  # внутренние делегаты ядра (`clone` → `write_system("clone")`)
            assert caller in allowed, (rel, name, caller)
            assert rel in SYSTEM_CALLER_FILES, (rel, name)
            used.setdefault(rel, set()).add(caller)
    assert set(WALKERS.values()) == set(os_.PATCH_CALLERS)
    # стопка 20 M7a (18d-9): в перечне нет лишних — каждый зовёт системный вход сам или
    # через клон ядра (`object_structure.clone` → `write_system(caller="clone")`)
    for rel in SYSTEM_CALLER_FILES - set(used) - {WRITER}:
        assert "object_structure.clone(" in (ROOT / rel).read_text(), f"{rel} без вызовов"
    for rel, caller in WALKERS.items():
        assert caller in used.get(rel, set()), f"обходчик {rel} не пишет через patch_system"


# 24, 110 ──────────────────────────────────────────────────────────────────────────────────


def _writer_tree():
    return ast.parse((ROOT / WRITER).read_text())


def _is_tenant_lock(call) -> bool:
    text = ast.unparse(call.func)
    return (
        text.endswith("_lock_tenant")
        or text == "config_migration.lock"
        or ("Tenant.objects" in text and text.endswith("select_for_update"))
    )


def _is_object_lock(call) -> bool:
    text = ast.unparse(call.func)
    if text.endswith("_lock_object"):
        return True
    return text.endswith("select_for_update") and "Tenant" not in text


def test_m6_lock_order_tenant_then_object():
    """Блокировки в неизменном порядке: строка `Tenant` → строка объекта (D-15)."""
    checked = 0
    for fn in ast.walk(_writer_tree()):
        if not isinstance(fn, ast.FunctionDef) or fn.name in ("_lock_object", "_lock_tenant"):
            continue
        calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)]
        objects = [c.lineno for c in calls if _is_object_lock(c)]
        if not objects:
            continue
        tenants = [c.lineno for c in calls if _is_tenant_lock(c)]
        assert tenants and min(tenants) < min(objects), fn.name
        checked += 1
    assert checked >= 5  # write, write_system, patch_system, mark, unmark


def test_m6_write_locks_object_no_key(monkeypatch):
    """Объект — `FOR NO KEY UPDATE` (совместим с `FOR KEY SHARE` вставок дочерних строк)."""
    locks = 0
    for node in ast.walk(_writer_tree()):
        if isinstance(node, ast.Call) and _is_object_lock(node):
            if ast.unparse(node.func).endswith("select_for_update"):
                locks += 1
                kw = {k.arg: k.value for k in node.keywords}
                assert isinstance(kw.get("no_key"), ast.Constant) and kw["no_key"].value is True, (
                    node.lineno
                )
    assert locks >= 4, "объект блокируют `_lock_object` и массовые входы переноса"


@pytest.mark.django_db
def test_m6_write_locks_object_no_key_sql(monkeypatch):
    from apps.core.tests.test_fb33_m6a2_support import full_rights, product, site_ctx

    gen = site_ctx()
    next(gen)
    try:
        user = full_rights(monkeypatch)
        p = product()
        r = os_.ref("product", p)
        tenant = connection.tenant
        value = os_.candidate(tenant.site_config, r, p)
        with CaptureQueriesContext(connection) as ctx:
            os_.write(r, value, user=user, base=os_.fingerprint({"v": 1}))
        sqls = [q["sql"] for q in ctx.captured_queries]
        tenant_lock = next(
            i for i, s in enumerate(sqls) if "tenants_tenant" in s and "FOR UPDATE" in s
        )
        obj_lock = next(i for i, s in enumerate(sqls) if "FOR NO KEY UPDATE" in s)
        assert tenant_lock < obj_lock
        assert "catalog_product" in sqls[obj_lock]
    finally:
        next(gen, None)

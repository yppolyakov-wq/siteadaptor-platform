"""FB-33 M6a1 — замки правок ревью (django-reviewer, database-reviewer; план fb33-m6 §5.3, §4.1).

1. `save()` экземпляра из `.defer(…)`: Django сам выводит `update_fields` из загруженных полей —
   предупреждение только по ЯВНОМУ `update_fields` вызывающего.
2. `bulk_update(…, ["structure"])` и `QuerySet.update(structure=…)` мимо писателя.
3. Шов тестов: явное значение `create(structure=…)` не сбрасывается молча; приёмник — первым.
4. `PromoGroupPage`: пустой ключ и пустой `host` не сохраняются.
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path

import pytest
from django.db import IntegrityError, transaction
from django.db.models.signals import post_save

from apps.core.tests.test_fb33_m6a1_field import MODELS, OWN, _db_structure, _make, _own

ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.django_db


# 1 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="правка ревью M6a1: update_fields от defer — не явный")
@pytest.mark.parametrize("label", MODELS)
def test_m6_defer_save_neither_warns_nor_writes(label, caplog):
    """`.defer(<поле>).get().save()` — `update_fields` выводит Django, не вызывающий:
    ни предупреждения (в тестах — ошибки), ни записи `structure`."""
    obj, field = _make(label)
    _own(obj, OWN)
    M = type(obj)
    inst = M._base_manager.defer(field).get(pk=obj.pk)
    inst.structure = {"v": 1, "rows": [{"key": "stale"}]}
    with caplog.at_level("WARNING", logger="apps.core.models"):
        inst.save()
    assert not [r for r in caplog.records if r.getMessage().startswith("M6:")]
    assert _db_structure(obj) == OWN


@pytest.mark.parametrize("label", MODELS)
def test_m6_explicit_update_fields_structure_warns_every_model(label):
    """Явный `save(update_fields=["structure"])` предупреждает у всех двенадцати моделей
    (собственные `save()` моделей доходят до миксина)."""
    obj, _f = _make(label)
    obj.structure = OWN
    with pytest.raises(AssertionError, match="structure"), transaction.atomic():
        obj.save(update_fields=["structure"])


# 2 ───────────────────────────────────────────────────────────────────────────────────────

# Единственный файл, которому разрешено `QuerySet.update(structure=…)` (писатель, M6a2).
STRUCTURE_UPDATE_ALLOWED = frozenset({"apps/core/object_structure.py"})


def _bypass_calls(source: str) -> tuple[list[int], list[int]]:
    """Строки `bulk_update(…)`, называющих "structure", и `.update(structure=…)`."""
    bulk, update = [], []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr == "bulk_update":
            consts = [
                c.value
                for arg in [*node.args[1:], *(k.value for k in node.keywords)]
                for c in ast.walk(arg)
                if isinstance(c, ast.Constant)
            ]
            if "structure" in consts:
                bulk.append(node.lineno)
        elif node.func.attr == "update" and any(k.arg == "structure" for k in node.keywords):
            update.append(node.lineno)
    return bulk, update


def test_m6_bypass_checker_sees_both_forms():
    bulk, update = _bypass_calls(
        "P.objects.bulk_update(objs, ['sku', 'structure'])\n"
        "P.objects.bulk_update(objs, fields=('structure',))\n"
        "P.objects.filter(pk=1).update(structure={})\n"
        "P.objects.bulk_update(objs, ['sku'])\n"
        "d.update(other=1)\n"
    )
    assert bulk == [1, 2] and update == [3]


def test_m6_no_structure_write_bypasses_save_outside_writer():
    """Охрана `_do_update` не видит `bulk_update` и `QuerySet.update` — их держит этот замок."""
    bad = []
    for path in sorted(ROOT.glob("apps/**/*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if "tests" in path.relative_to(ROOT).parts or "/migrations/" in rel:
            continue
        bulk, update = _bypass_calls(path.read_text())
        bad += [f"{rel}:{n} bulk_update(…structure…)" for n in bulk]
        if rel not in STRUCTURE_UPDATE_ALLOWED:
            bad += [f"{rel}:{n} update(structure=…)" for n in update]
    assert not bad, bad


# 3 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="правка ревью M6a1: шов молча сбрасывал явное значение")
def test_m6_seam_explicit_structure_on_create_is_error():
    import conftest
    from apps.events.models import Teacher

    with conftest.legacy_objects_seam():
        with pytest.raises(AssertionError, match="structure"), transaction.atomic():
            Teacher.objects.create(name="Eigen", structure=OWN)
        # `{}` явно — то же, что даёт шов: не ошибка
        Teacher.objects.create(name="Leer", structure={})


@pytest.mark.xfail(strict=True, reason="правка ревью M6a1: приёмник шва подключался последним")
def test_m6_seam_receiver_runs_before_other_post_save():
    import conftest
    from apps.events.models import Teacher

    seen = []

    def spy(sender, instance, created, **kw):
        if created:
            seen.append(instance.structure)

    post_save.connect(spy, sender=Teacher, weak=False, dispatch_uid="m6-review-spy")
    try:
        with conftest.legacy_objects_seam():
            Teacher.objects.create(name="Alt")
    finally:
        post_save.disconnect(sender=Teacher, dispatch_uid="m6-review-spy")
    assert seen == [{}]


@pytest.mark.xfail(strict=True, reason="правка ревью M6a1: ограничение bulk_create не описано")
def test_m6_seam_documents_bulk_create_limit():
    conf = (ROOT / "conftest.py").read_text()
    assert "bulk_create" in conf.split("def legacy_objects_seam", 1)[1].split("@pytest", 1)[0]


# 4 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="правка ревью M6a1: пустой ключ давал host=''")
def test_m6_promo_group_page_empty_key_is_error():
    from apps.promotions.models import PromoGroupPage

    with pytest.raises(ValueError):
        PromoGroupPage(key="").save()
    assert not PromoGroupPage.objects.exists()


@pytest.mark.xfail(strict=True, reason="правка ревью M6a1: CheckConstraint key/host")
@pytest.mark.parametrize("empty", ["key", "host"])
def test_m6_promo_group_page_empty_key_or_host_rejected_by_db(empty):
    from apps.promotions.models import PromoGroupPage

    row = {"key": f"Gruppe {uuid.uuid4().hex[:6]}", "host": f"h{uuid.uuid4().hex[:8]}"}
    row[empty] = ""
    with pytest.raises(IntegrityError), transaction.atomic():
        PromoGroupPage.objects.bulk_create([PromoGroupPage(**row)])


@pytest.mark.xfail(strict=True, reason="правка ревью M6a1: ограничения — в миграции 0039")
def test_m6_promo_group_page_constraints_in_migration_0039():
    from apps.promotions.models import PromoGroupPage

    names = {c.name for c in PromoGroupPage._meta.constraints}
    src = (ROOT / "apps/promotions/migrations/0039_fb33_m6_promo_group_page.py").read_text()
    assert names >= {"promo_group_page_key_nonempty", "promo_group_page_host_nonempty"}
    for name in names:
        assert name in src, name

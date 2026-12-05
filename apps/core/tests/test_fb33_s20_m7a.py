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


def test_m7a_legacy_data_single_definition():
    """`legacy_data` — части старых данных для отпечатка `lh` переноса: код шаблона и
    переводы старого хоста без строк входят (их смена — «данные поменялись»), хотя страница
    от них своей не выглядит (`looks_own`, ревью M7a №1)."""
    styled = _category(page_style="magazin")
    assert os_.legacy_data({}, os_.Ref("category", None), styled) == {"style": "magazin"}
    orphan = {"i18n": {"en": {"page_blocks": {"catalog:tee": [{}]}}}}
    assert os_.legacy_data(orphan, os_.Ref("category", None), _category()) == {"i18n": {"en": [{}]}}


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


def _page_registry(monkeypatch):
    """Регистр своей страницы (модуль `page`) из трёх разделов, средний закреплён 🔒: у
    настоящей «Textseite» раздел один — порядок на ней не виден (ревью M7a №3)."""
    from apps.core import detail_parts, detail_sections

    keys = ("pagetext", "pb", "pc")
    real_flow, real_keys = detail_sections.flow_keys, detail_sections.section_keys
    monkeypatch.setattr(
        detail_sections, "flow_keys", lambda m: keys if m == "page" else real_flow(m)
    )
    monkeypatch.setattr(
        detail_sections, "section_keys", lambda m: keys if m == "page" else real_keys(m)
    )
    monkeypatch.setattr(detail_parts, "locked_keys", lambda host: ("pb",))


def test_m7a_flow_ctx_seite_saved_order(monkeypatch):
    """Своя страница (модуль `page`, порядок не закреплён) со своими строками: поток — в
    сохранённом `page_detail.order`, закреплённый 🔒 раздел — на месте реестра."""
    from apps.core import detail_parts

    _page_registry(monkeypatch)
    host = "textseite"
    config = {
        "page_blocks": {host: [{"key": "text", "id": "b1", "data": {}}, {"key": "pc"}]},
        "page_detail": {"order": ["pc", "pb", "pagetext"]},
    }
    ctx = detail_parts.flow_ctx(config, host)
    assert ctx["page_flow"][0] == {"part": "ids:b1"}
    sections = [x["section"] for x in ctx["page_flow"] if "section" in x]
    assert sections == ["pc", "pb", "pagetext"]
    # 🔒 на месте реестра (второй), свободные — в сохранённом порядке
    config["page_detail"]["order"] = ["pb", "pc", "pagetext"]
    ctx = detail_parts.flow_ctx(config, host)
    assert [x["section"] for x in ctx["page_flow"] if "section" in x] == ["pc", "pb", "pagetext"]


def test_m7a_flow_ctx_without_own_rows_is_old_markup():
    from apps.core import detail_parts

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
    mine = SimpleNamespace(pk=uuid.uuid4())
    r = os_.Ref("product", mine.pk)
    code = os_.code_of(r, mine)
    # E9: код совпал, но нет ни сброса, ни копии — страница сохранённая
    assert not os_.applies_draft({"code": code}, r, mine)
    assert not os_.applies_draft({"code": code, "copy": None}, r, mine)
    assert os_.applies_draft({"code": code, "reset": True}, r, mine)
    assert os_.applies_draft({"code": code, "copy": {}}, r, mine)
    other = SimpleNamespace(pk=uuid.uuid4())
    assert not os_.applies_draft({"code": code, "reset": True}, os_.Ref("product", other.pk), other)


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


# ───────── ревью M7a, круг 1 ─────────
# №1: «страница выглядит своей» — одно правило с переносом (`_prepare`): строка «Seite im Shop»,
# клон и счёт «Gilt für» не называют своей страницу, которую перенос сделает «наследует».


def _row(site, kind, obj, monkeypatch):
    monkeypatch.setattr(os_, "_may_open_page", lambda *a: True)
    req = SimpleNamespace(tenant=site, user=None, method="GET")
    return os_.page_row(req, kind, obj)


def _migrated_own(site, kind, obj) -> bool:
    """Решение переноса: `_prepare` → своя копия (не None) или «наследует»."""
    from apps.core import structure_migration

    state = {"config": site.site_config}
    value, _lh = structure_migration._prepare(state, os_.ref(kind, obj), obj)
    return value is not None


@pytest.mark.django_db
def test_m7a_page_row_style_only_category_inherits(site, monkeypatch):
    from apps.core.tests.test_fb33_m6a2_support import category, legacy

    cat = legacy(category(page_style="magazin"))
    assert not _migrated_own(site, "category", cat)
    assert _row(site, "category", cat, monkeypatch)["own"] is False


@pytest.mark.django_db
def test_m7a_page_row_orphan_i18n_inherits(site, monkeypatch):
    from apps.core.tests.test_fb33_m6a2_support import legacy, product, set_config

    p = legacy(product())
    host = f"product:{p.pk.hex}"
    set_config(site, i18n={"en": {"page_blocks": {host: [{"data": {"title": "Only"}}]}}})
    assert not _migrated_own(site, "product", p)
    assert _row(site, "product", p, monkeypatch)["own"] is False


@pytest.mark.django_db
def test_m7a_clone_style_only_promo_inherits(site):
    from apps.core.tests.test_fb33_m6a2_support import legacy, promo

    src = legacy(promo(page_style="tiles"))
    assert not _migrated_own(site, "promo", src)
    assert os_._clone_value(site.site_config, "promo", src) == {"v": 1}


@pytest.mark.django_db
def test_m7a_clone_of_source_equal_to_shared_inherits(site):
    """Старые данные есть (`page_override`), но страница по ним та же, что общая: перенос —
    «наследует», клон серии — тоже (правки типа доходят до наследника)."""
    from apps.core import detail_sections
    from apps.core.tests.test_fb33_m6a2_support import event, legacy

    shown = list(detail_sections.section_keys("events"))[:1]
    src = legacy(event(page_override={"shown": shown}))
    assert os_.legacy_data(site.site_config, os_.ref("event", src), src)
    assert not _migrated_own(site, "event", src)
    assert os_._clone_value(site.site_config, "event", src) == {"v": 1}


def _own_case(site, case):
    from apps.core.tests.test_fb33_m6a2_support import (
        category,
        legacy,
        product,
        set_config,
        text_block,
    )

    if case == "style":
        cat = legacy(category(page_style="magazin"))
        set_config(site)
        return "category", cat
    p = legacy(product())
    host = f"product:{p.pk.hex}"
    if case == "i18n":
        set_config(site, i18n={"en": {"page_blocks": {host: [{"data": {"title": "X"}}]}}})
    elif case == "empty_host":
        set_config(site, page_blocks={host: []})
    elif case == "host":
        set_config(site, page_blocks={host: [text_block("pb-own", "Nur hier")]})
    else:
        from apps.core import detail_sections

        hide = list(detail_sections.section_keys("catalog"))[-1:]
        type(p)._base_manager.filter(pk=p.pk).update(page_override={"hidden": hide})
        p.page_override = {"hidden": hide}
        set_config(site)
    return "product", p


@pytest.mark.django_db
@pytest.mark.parametrize("case", ["style", "i18n", "empty_host", "host", "override"])
def test_m7a_page_row_matches_own_filter(site, monkeypatch, case):
    """Строка «Eigene Struktur» ⇔ объект в `own_filter` / `counted_own` ⇔ перенос пишет копию."""
    from apps.core import site_schema

    kind, obj = _own_case(site, case)
    config = site.site_config
    model = type(obj)
    listed = model.objects.filter(site_schema.own_filter(config, kind), pk=obj.pk).exists()
    own = _row(site, kind, obj, monkeypatch)["own"]
    expected = case in ("host", "override")
    assert _migrated_own(site, kind, obj) is expected, case
    assert own is expected, case
    assert listed is expected, case
    assert site_schema.counted_own(config, os_.ref(kind, obj), obj) is expected, case


# №2/№4: откат — занятая строка пачки «наследует от переноса» — `busy`, а не сбой схемы


def _lock_timeout(*a, **kw):
    from django.db import OperationalError

    from apps.core import config_migration

    class _LockNotAvailable(Exception):
        sqlstate = config_migration.LOCK_NOT_AVAILABLE

    exc = OperationalError("canceling statement due to lock timeout")
    exc.__cause__ = _LockNotAvailable()
    raise exc


@pytest.mark.django_db
def test_m7a_undo_plain_batch_busy_is_busy_not_failed(site, monkeypatch):
    from apps.core import structure_migration
    from apps.core.tests.test_fb33_m6a2_support import legacy, product, stored

    p = legacy(product())
    structure_migration.migrate_schema(site)
    assert stored(p).get("src") == "migrate" and "rows" not in stored(p)
    monkeypatch.setattr(os_, "unmark_batch", _lock_timeout)
    report = structure_migration.undo_schema(site)
    assert report.busy["product"] >= 1
    assert not report.failed


@pytest.mark.django_db
def test_m7a_undo_busy_exits_nonzero(site, monkeypatch):
    from io import StringIO

    from django.core.management import call_command

    from apps.core import structure_migration
    from apps.core.tests.test_fb33_m6a2_support import legacy, product, set_config, text_block

    mine = legacy(product())
    set_config(site, page_blocks={f"product:{mine.pk.hex}": [text_block("pb-own", "Nur hier")]})
    structure_migration.migrate_schema(site)
    monkeypatch.setattr(os_, "write_system", _lock_timeout)
    out, err = StringIO(), StringIO()
    with pytest.raises(SystemExit) as exit_:
        call_command(
            "migrate_object_structures", undo=True, schema=site.schema_name, stdout=out, stderr=err
        )
    assert exit_.value.code != 0
    assert "НЕ ГОТОВО" in err.getvalue()
    assert "busy=" in out.getvalue()


# №5: `_own_commit` передаёт пользователя запроса писателю своих вопросов


def test_m7a_own_commit_passes_request_user_to_faq():
    fn = _func("apps/core/aufbau_draft.py", "_own_commit")
    user_from_request = any(
        isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "user" for t in n.targets)
        and ast.unparse(n.value) == "getattr(request, 'user', None)"
        for n in ast.walk(fn)
    )
    assert user_from_request
    calls = [
        n
        for n in ast.walk(fn)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name)
        and n.func.id == "_commit_own_faq"
    ]
    assert len(calls) == 1
    args = calls[0].args
    assert isinstance(args[2], ast.Name) and args[2].id == "user"
    faq = _func("apps/core/aufbau_draft.py", "_commit_own_faq")
    assert [a.arg for a in faq.args.args][:3] == ["host", "draft", "user"]


# №6: литерал `OBJECT_EDIT_VIEWS` снят (код его не читал; право — `KINDS[...].edit_route`)


def test_m7a_no_object_edit_views_literal():
    names = {
        t.id
        for n in _tree("apps/core/aufbau_draft.py").body
        if isinstance(n, ast.Assign)
        for t in n.targets
        if isinstance(t, ast.Name)
    }
    assert "OBJECT_EDIT_VIEWS" not in names


# ───────── ревью M7a, круг 2 ─────────
# №1: занятая пачка отката не стирает уже записанные — они в `undone` и в аудите, в `busy` —
# только остаток.


@pytest.mark.django_db
def test_m7a_undo_partial_busy_keeps_done_and_audit(site, monkeypatch):
    from apps.audit import services as audit_services
    from apps.core import structure_migration
    from apps.core.tests.test_fb33_m6a2_support import legacy, product, stored

    items = [legacy(product()) for _ in range(3)]
    structure_migration.migrate_schema(site)
    assert all(stored(p).get("src") == "migrate" and "rows" not in stored(p) for p in items)
    size = 1
    monkeypatch.setattr(os_, "MIGRATE_BATCH", size)
    real = os_._lock_tenant
    calls = []

    def lock(*a, **kw):
        calls.append(1)
        if len(calls) >= 2:
            _lock_timeout()
        return real(*a, **kw)

    monkeypatch.setattr(os_, "_lock_tenant", lock)
    events = []
    monkeypatch.setattr(audit_services, "audit_event", lambda **kw: events.append(kw))
    report = structure_migration.undo_schema(site)
    assert report.undone["product"] == size
    assert report.busy["product"] == len(items) - size
    assert not report.failed
    rows = [
        e for e in events if e["action"] == "m6_migrate_undo" and e["resource_type"] == "product"
    ]
    assert len(rows) == 1
    assert rows[0]["context"] == {"rows": size}
    assert sum(1 for p in items if stored(p) == {}) == size


# №2: `looks_own` без старых данных — сразу «наследует», как первый шаг переноса (`_step`)


@pytest.mark.django_db
def test_m7a_looks_own_short_circuits_empty_legacy(site, monkeypatch):
    from apps.core import structure_migration as sm
    from apps.core.tests.test_fb33_m6a2_support import legacy, product, promo, set_config
    from apps.tenants import siteconfig

    promo(group="Sommer")
    set_config(site, page_blocks={siteconfig.promo_group_host("Sommer"): []})
    p = legacy(product())
    config = site.site_config

    def boom(*a, **kw):
        raise AssertionError("materialize must not run without legacy data")

    monkeypatch.setattr(os_, "materialize", boom)
    group = os_.ref("promo_group", "Sommer")
    assert sm.legacy_hash(config, group, None) == sm.EMPTY_LH  # перенос: «наследует» массово
    assert os_.looks_own(config, group, None) is False
    assert os_.looks_own(config, os_.ref("product", p), p) is False


# №3: клон пишет ту же копию, что перенос (`_prepare`), — проверенную писателем


@pytest.mark.django_db
@pytest.mark.parametrize("case", ["host", "override", "both"])
def test_m7a_clone_value_equals_migration_value(site, case):
    from apps.core import detail_sections, structure_migration
    from apps.core.tests.test_fb33_m6a2_support import event, legacy, set_config, text_block

    hide = list(detail_sections.section_keys("events"))[-1:]
    src = legacy(event(page_override={"hidden": hide} if case != "host" else {}))
    host = f"event:{src.pk.hex}"
    rows = [text_block("pb-own", "Nur hier", "<p>Text</p>")]
    set_config(site, page_blocks={host: rows} if case != "override" else {})
    state = {"config": site.site_config}
    value, _lh = structure_migration._prepare(state, os_.ref("event", src), src)
    assert value is not None
    assert os_._clone_value(site.site_config, "event", src) == {"v": os_.VERSION, **value}


# №4: `legacy_blocks` — по нормализованному конфигу, как кандидат: хост только из блоков,
# которые `normalize` выбрасывает, страницу своей не делает


@pytest.mark.django_db
def test_m7a_legacy_blocks_follow_normalized_config(site):
    from apps.core import site_schema
    from apps.core.tests.test_fb33_m6a2_support import legacy, product, set_config

    p = legacy(product())
    host = f"product:{p.pk.hex}"
    set_config(site, page_blocks={host: [{"foo": 1}]})
    config = site.site_config
    assert host not in os_.legacy_blocks(config)
    assert not _migrated_own(site, "product", p)
    assert not type(p).objects.filter(site_schema.own_filter(config, "product"), pk=p.pk).exists()
    assert site_schema.counted_own(config, os_.ref("product", p), p) is False
    assert os_.counts(config, "product", None)["own"] == 0


# №5 (сведение, не правка): счёт запросом (`counts`/`own_filter`/`counted_own`) считает «своим»
# объект `{}` с `page_override`, по которому страница та же, что общая; перенос, строка и клон —
# «наследует» (ловушка 20 карты своей структуры).


@pytest.mark.django_db
def test_m7a_noop_override_counted_own_but_inherits(site):
    from apps.core import detail_sections, site_schema
    from apps.core.tests.test_fb33_m6a2_support import event, legacy

    shown = list(detail_sections.section_keys("events"))[:1]
    src = legacy(event(page_override={"shown": shown}))
    config = site.site_config
    assert not _migrated_own(site, "event", src)
    assert os_.looks_own(config, os_.ref("event", src), src) is False
    assert site_schema.counted_own(config, os_.ref("event", src), src) is True

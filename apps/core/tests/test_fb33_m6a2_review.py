"""FB-33 M6a2: замки правок ревью ядра своей структуры (django-reviewer, security-reviewer).

Пункты пачки ревью M6a2: системная запись не затирает свежую копию (1), обходчик читает
мягко и пропускает битый объект (2), кандидат «своей» — через мягкое чтение (3), строки осей
без `id` переводов не несут (4), черновик превью без запросов и памятка по черновику (5),
одна нормализация конфига на запрос (6), проверка под блокировкой (7), строки копии
сверяются полно (8), остаток потолка обходчика (9), тип выключен — страницы нет (11), мусор
в разделах — отказ, не 500 (12), размер и число строк до разбора (14), сужение — по
структуре (15), системные входы не из вьюх (16), `states` и `state_of` согласны (17),
памятка не портится вызывающим (18), pk не UUID — `gone` (19).
"""

from __future__ import annotations

import ast
import copy
import logging
from pathlib import Path

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.core import object_structure as os_
from apps.core.aufbau_draft import DraftConflict
from apps.core.site_schema import SchemaError
from apps.core.tests.test_fb33_m6a2_support import (
    body,
    event,
    full_rights,
    legacy,
    product,
    promo,
    set_config,
    site_ctx,
    stored,
    text_block,
)

ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.django_db
_RED = pytest.mark.xfail(strict=True, reason="M6a2: правка ревью ещё не сделана")  # M6a2-REVIEW-RED


@pytest.fixture
def site():
    yield from site_ctx()


def _own(site, user, obj, kind="product", mutate=None):
    r = os_.ref(kind, obj)
    value = os_.candidate(site.site_config, r, obj)
    if mutate:
        mutate(value)
    os_.write(r, value, user=user, base=os_.fingerprint(stored(obj)))
    obj.refresh_from_db()
    return r


# 1 ────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6a2: правка ревью ещё не сделана")  # M6a2-REVIEW-RED
def test_m6_system_write_keeps_user_copy_written_after_candidate(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = legacy(product())
    r = os_.ref("product", p)
    seen = os_.fingerprint(stored(p))
    value = os_.candidate(site.site_config, r, p, legacy=True)  # перенос взял кандидата
    type(p)._base_manager.filter(pk=p.pk).update(structure={"v": 1})
    p.refresh_from_db()  # пользователь тем временем сохранил свою копию
    _own(site, user, p, mutate=lambda v: v["rows"].append(text_block("u", "Mein")))
    mine = stored(p)
    with pytest.raises(DraftConflict):
        os_.write_system(r, value, caller="migrate", src="migrate", base=seen)
    for caller in ("migrate", "seed", "undo"):
        with pytest.raises(SchemaError, match="base"):
            os_.write_system(r, value, caller=caller)  # без отпечатка — не пишет
    assert stored(p) == mine


# 2 ────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6a2: правка ревью ещё не сделана")  # M6a2-REVIEW-RED
def test_m6_patch_skips_broken_object_writes_healthy(site, monkeypatch, caplog):
    user = full_rights(monkeypatch)
    rows = [text_block("a", "Eins"), text_block("b", "Zwei")]
    sick, well = product(), product()

    def put(v):
        v["rows"] = copy.deepcopy(rows)
        v["i18n"] = {"en": {"a": {"data": {"title": "One"}}}}

    r1 = _own(site, user, sick, mutate=put)
    r2 = _own(site, user, well, mutate=put)
    gone = stored(sick)
    gone["sections"]["seen"].append("old_section")  # раздел снят из реестра релизом
    type(sick)._base_manager.filter(pk=sick.pk).update(structure=gone)
    from apps.tenants.models import Tenant

    Tenant.objects.filter(pk=site.pk).update(enabled_locales=["de"])  # и язык снят с сайта
    site.enabled_locales = ["de"]

    def drop_b(c):
        c["rows"] = [x for x in c["rows"] if x.get("id") != "b"]
        return c

    with caplog.at_level(logging.WARNING, logger="apps.core.object_structure"):
        result = os_.patch_system([r1, r2], drop_b, caller="banner_delete")
    assert result.done == 2
    assert [x["id"] for x in stored(sick)["rows"]] == ["a"]
    assert [x["id"] for x in stored(well)["rows"]] == ["a"]
    broken = product()
    type(broken)._base_manager.filter(pk=broken.pk).update(
        structure={"v": 1, "rows": "kaputt", "sections": {}, "settings": {}}
    )
    result = os_.patch_system([os_.ref("product", broken), r2], drop_b, caller="type_scope")
    assert result.skipped == 1
    assert any("skipped" in m for m in caplog.messages)


# 3 ────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6a2: правка ревью ещё не сделана")  # M6a2-REVIEW-RED
def test_m6_candidate_of_own_after_language_removed_writes(site, monkeypatch):
    user = full_rights(monkeypatch)
    set_config(site, page_blocks={"product_detail": [text_block("pb-a", "A")]})
    p = product()
    r = _own(
        site, user, p, mutate=lambda v: v.update(i18n={"en": {"pb-a": {"data": {"title": "E"}}}})
    )
    from apps.tenants.models import Tenant

    Tenant.objects.filter(pk=site.pk).update(enabled_locales=["de"])
    site.enabled_locales = ["de"]
    value = os_.candidate(site.site_config, r, p)
    assert value["i18n"] == {}
    os_.write(r, value, user=user, base=os_.fingerprint(stored(p)))


# 4 ────────────────────────────────────────────────────────────────────────────────────────


def test_m6_axis_rows_carry_no_translatable_fields():
    """`TRANSLATABLE` нет — переводимые поля задаёт `block_i18n.TEXT_FIELDS`; строки осей и
    встроенные строки без `id` после нормализации текстов не несут — позиционных переводов
    им нечем держать (кандидат их не переносит)."""
    from apps.core import block_i18n
    from apps.tenants import siteconfig

    texts = {f: "Text" for fields in block_i18n.TEXT_FIELDS.values() for f in fields}
    texts |= {"subtitle": "Text", "intro": "Text", "label": "Text"}
    hosts = ["catalog", "category", "promo_detail", "promo_group", "promos"]
    hosts += [k.shared for k in os_.KINDS.values() if k.shared]
    checked = 0
    for host in hosts:
        for key in siteconfig.page_builtin_keys(host):
            styles = siteconfig.part_styles(host, key) or ("",)
            row = {"key": key, "enabled": True, "style": styles[0], **texts, "data": dict(texts)}
            out = siteconfig.normalize_page_blocks({host: [row, text_block("x", "X")]}).get(host)
            for item in out or []:
                if item.get("id"):
                    continue
                checked += 1
                leaks = [
                    k for k, v in item.items() if isinstance(v, (str, dict)) and v and k in texts
                ]
                assert not leaks and "data" not in item, (host, key, item)
    assert checked >= 3


# 5 ────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6a2: правка ревью ещё не сделана")  # M6a2-REVIEW-RED
def test_m6_page_draft_check_without_queries(site):
    items = [product() for _ in range(20)]
    draft = {"code": os_.code_of(os_.ref("product", items[0]), items[0]), "reset": True}
    cfg = site.site_config
    with CaptureQueriesContext(connection) as ctx:
        pages = [os_.page(cfg, "product", p, draft=draft) for p in items]
    assert len(ctx.captured_queries) == 0, [q["sql"] for q in ctx.captured_queries][:3]
    assert pages[0].state == "inherit"


@pytest.mark.xfail(strict=True, reason="M6a2: правка ревью ещё не сделана")  # M6a2-REVIEW-RED
def test_m6_page_memo_keyed_by_draft(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    _own(site, user, p)
    code = os_.code_of(os_.ref("product", p), p)
    cfg = site.site_config
    a = os_.page(cfg, "product", p, draft={"code": code, "reset": False, "copy": None})
    b = os_.page(cfg, "product", p, draft={"code": code, "reset": True})
    assert a.state == "own" and b.state == "inherit"


# 6 ────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6a2: правка ревью ещё не сделана")  # M6a2-REVIEW-RED
def test_m6_page_normalizes_config_once(site, monkeypatch):
    from apps.tenants import siteconfig

    user = full_rights(monkeypatch)
    items = [product() for _ in range(20)]
    for p in items:
        _own(site, user, p)
    cfg = dict(site.site_config)
    real = siteconfig.normalize
    calls = []

    def counting(config):
        calls.append(1)
        return real(config)

    monkeypatch.setattr(siteconfig, "normalize", counting)
    for p in items:
        page = os_.page(cfg, "product", p)
        os_.setting(page, cfg, "product_related")
    assert len(calls) <= 1


# 7 ────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6a2: правка ревью ещё не сделана")  # M6a2-REVIEW-RED
def test_m6_write_revalidates_under_lock(site, monkeypatch):
    from apps.tenants.models import Tenant

    user = full_rights(monkeypatch)
    set_config(site, page_blocks={"product_detail": [text_block("pb-a", "A")]})
    p = product()
    r = os_.ref("product", p)
    value = os_.candidate(site.site_config, r, p)
    value["i18n"] = {"en": {"pb-a": {"data": {"title": "E"}}}}
    Tenant.objects.filter(pk=site.pk).update(enabled_locales=["de"])  # язык сняли соседом
    with pytest.raises(SchemaError, match="i18n"):
        os_.write(r, value, user=user, base=os_.fingerprint(stored(p)))
    assert stored(p) == {"v": 1}


# 8 ────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6a2: правка ревью ещё не сделана")  # M6a2-REVIEW-RED
def test_m6_validate_refuses_row_field_and_plain_row_loss(site):
    p = product()
    r = os_.ref("product", p)
    value = os_.candidate(site.site_config, r, p)
    bad_width = {**value, "rows": [{**text_block("a", "A"), "width": "riesig"}]}
    with pytest.raises(SchemaError, match="rows"):
        os_.validate(r, bad_width)
    pr = promo()
    rp = os_.ref("promo", pr)
    pv = os_.candidate(site.site_config, rp, pr)
    lost_style = {**pv, "rows": [{"key": "offer", "style": "nope"}, text_block("a", "A")]}
    with pytest.raises(SchemaError, match="rows"):
        os_.validate(rp, lost_style)
    from apps.core.tests.test_fb33_m6a2_support import category

    cat = category()
    rc = os_.ref("category", cat)
    cv = os_.candidate(site.site_config, rc, cat)
    twice = {**cv, "rows": [{"key": "categories", "style": "regale"}] * 2}
    with pytest.raises(SchemaError, match="rows"):
        os_.validate(rc, twice)
    ok = {**cv, "rows": [{"key": "categories", "style": "regale"}, text_block("a", "A")]}
    os_.validate(rc, ok)


# 9 ────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6a2: правка ревью ещё не сделана")  # M6a2-REVIEW-RED
def test_m6_patch_reports_remaining_over_web_cap(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    r = _own(site, user, p, mutate=lambda v: v.update(rows=[text_block("a", "A")]))
    refs = [r] * 60
    result = os_.patch_system(refs, lambda c: None, caller="type_scope")
    assert result.done == 0 and len(result.remaining) == 10
    assert os_.patch_system(refs, lambda c: None, caller="quick_links").remaining == []


# 11 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6a2: правка ревью ещё не сделана")  # M6a2-REVIEW-RED
def test_m6_ref_for_code_inactive_type_none(site):
    ev = event()
    code = os_.code_of(os_.ref("event", ev), ev)
    site.disabled_modules = [*(site.disabled_modules or []), "events"]
    site.enabled_modules = [m for m in (site.enabled_modules or []) if m != "events"]
    assert not site.is_module_active("events")
    assert os_.ref_for_code(code) is None


# 12 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "sections",
    [
        pytest.param({"hidden": 5, "order": [], "seen": [], "layout": "standard"}, marks=_RED),
        pytest.param(
            {"hidden": [], "order": [["x"]], "seen": [], "layout": "standard"}, marks=_RED
        ),
        pytest.param(
            {"hidden": [], "order": [], "seen": [["faq"]], "layout": "standard"}, marks=_RED
        ),
        {"hidden": [{"a": 1}], "order": [], "seen": "faq", "layout": "standard"},
    ],
)
def test_m6_materialize_garbage_sections_refused(site, sections):
    ev = event()
    r = os_.ref("event", ev)
    value = {**os_.candidate(site.site_config, r, ev), "sections": sections}
    with pytest.raises(SchemaError):
        os_.validate(r, os_.materialize("event", value))


# 14 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6a2: правка ревью ещё не сделана")  # M6a2-REVIEW-RED
def test_m6_input_size_and_row_count_checked_first(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    r = os_.ref("product", p)
    value = os_.candidate(site.site_config, r, p)
    called = []
    monkeypatch.setattr(os_, "materialize", lambda k, s: called.append(1) or s)
    huge = {**value, "junk": "x" * (os_.DRAFT_MAX_BYTES + 1)}
    with pytest.raises(SchemaError, match="too_big"):
        os_.write(r, huge, user=user, base=os_.fingerprint(stored(p)))
    assert called == []
    monkeypatch.undo()
    many = {**value, "rows": [{"key": "main"}] * (os_.MAX_ROWS + 1)}
    with pytest.raises(SchemaError, match="too_many"):
        os_.validate(r, many)


# 15 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6a2: правка ревью ещё не сделана")  # M6a2-REVIEW-RED
def test_m6_narrows_compares_block_data_by_key(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    r = _own(site, user, p, mutate=lambda v: v.update(rows=[text_block("a", "Titel", "Rumpf")]))

    def swap(c):
        c["rows"][0]["data"]["title"] = "Rumpf"  # текст из другого поля — не сужение
        return c

    with pytest.raises(SchemaError, match="widen"):
        os_.patch_system(r, swap, caller="banner_delete")


# 16 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_views_never_import_system_writers():
    names = {"write_system", "mark_inherit_batch", "unmark_batch"}
    for path in sorted((ROOT / "apps").rglob("*.py")):
        rel = str(path.relative_to(ROOT))
        if "/tests/" in rel or "/migrations/" in rel:
            continue
        tree = ast.parse(path.read_text(), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
                if func == "patch_system":
                    caller = next((k.value for k in node.keywords if k.arg == "caller"), None)
                    assert isinstance(caller, ast.Constant), (rel, node.lineno)
                    assert caller.value in os_.PATCH_CALLERS, (rel, node.lineno)
                if "views" in Path(rel).name and func in names:
                    pytest.fail(f"{rel}:{node.lineno} зовёт {func}")
            if "views" in Path(rel).name and isinstance(node, ast.ImportFrom):
                assert not names & {a.name for a in node.names}, rel


# 17 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "value",
    [
        pytest.param({"x": 1}, marks=_RED),
        pytest.param(None, marks=_RED),
        pytest.param([], marks=_RED),
        {"v": 1, "rows": []},
        {"v": 3},
        {},
    ],
)
def test_m6_states_agree_with_state_of_on_garbage(site, value):
    from django.db.models import Value
    from django.db.models.fields.json import JSONField

    p = product()
    type(p)._base_manager.filter(pk=p.pk).update(
        structure=Value(value, output_field=JSONField()) if value is None else value
    )
    p.refresh_from_db()
    assert os_.states("product", [p.pk])[p.pk] == os_.state_of(p)
    assert os_._marked(p) == (os_.state_of(p) != "legacy")


# 18 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6a2: правка ревью ещё не сделана")  # M6a2-REVIEW-RED
def test_m6_page_memo_not_corrupted_by_caller(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    _own(site, user, p, mutate=lambda v: v.update(rows=[text_block("a", "A")]))
    cfg = site.site_config
    first = os_.page(cfg, "product", p)
    first.rows[0]["data"]["title"] = "kaputt"
    assert os_.page(cfg, "product", p).rows[0]["data"]["title"] == "A"


# 19 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6a2: правка ревью ещё не сделана")  # M6a2-REVIEW-RED
def test_m6_lock_object_bad_pk_is_gone(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    value = os_.candidate(site.site_config, os_.ref("product", p), p)
    with pytest.raises(SchemaError, match="gone"):
        os_.write(os_.Ref("product", "kein-uuid"), value, user=user, base="")
    assert body(stored(p)) == {}

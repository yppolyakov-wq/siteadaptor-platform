"""FB-33 M6b1a: замки правок ревью (django-reviewer) читателей деталей своей структуры.

План `docs/fb33-m6-plan-2026-11-27.md` §6.1 (одна точка чтения), §7.4 (черновик в превью),
§8.5 (права, решение 11), Р3-A11 (у объекта с `v` старого кода шаблона нет), §19.
Объекты рождаются новым кодом (`{"v": 1}`), флага шва у модуля нет.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from types import MappingProxyType

import pytest
from django.contrib.auth.models import AnonymousUser
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import translation

from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    WEBSITE,
    legacy,
    rights,
    set_config,
    text_block,
)
from apps.core.tests.test_fb33_m6b1_storefront import (
    KINDS6,
    SHARED,
    _make,
    _own,
    _render,
    _req,
)

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture
def site():
    from apps.core.tests import test_fb33_m6b1_storefront as sf

    yield from sf.site.__wrapped__()


# ───────── 1: код шаблона акции — только у не тронутой (Р3-A11) ─────────


@pytest.mark.xfail(strict=True, reason="ревью M6b1a п.1: старый `page_style` у акции с `v`")
@pytest.mark.parametrize("structure", [{"v": 1}, {"v": 1, "inherit": True}])
def test_m6_promo_with_v_ignores_old_page_style(site, structure):
    from apps.core.page_axes_migration import legacy_view

    promo = _make("promo")
    type(promo)._base_manager.filter(pk=promo.pk).update(structure=structure, page_style="kompakt")
    promo.refresh_from_db()
    assert os_.state_of(promo) == "inherit"
    with legacy_view(True):
        _html, ctx = _render("promo", promo, site)
        assert ctx["promo_detail_style"] != "kompakt"
        legacy(promo)
        _html, ctx = _render("promo", promo, site)
        assert ctx["promo_detail_style"] == "kompakt", "не тронутая — свой код, как прежде"


# ───────── 2: черновик копии в превью — и право на вид объекта (§8.5) ─────────


def _draft_req(site, obj, user):
    from apps.core import detail_parts

    code = os_.code_of(os_.ref("product", obj), obj)
    copy_ = os_.candidate(site.site_config, os_.ref("product", obj), obj)
    copy_["rows"].append(text_block("pb-draft", "Entwurf"))
    session = {detail_parts.OWN_DRAFT_KEY: {code: {"sv": 1, "copy": copy_, "reset": False}}}
    request = _req("/x/", site, get={"preview": "1", "aufbau": code}, session=session)
    request.user = user
    return request


def _draft_shown(site, obj, user) -> bool:
    from apps.core import detail_parts

    request = _draft_req(site, obj, user)
    page = detail_parts.object_page(request, site.site_config, "product", obj)
    return any(r.get("id") == "pb-draft" for r in page.rows)


def test_m6_preview_draft_anonymous_not_applied(site):
    obj = _make("product")
    assert not _draft_shown(site, obj, AnonymousUser())


@pytest.mark.xfail(strict=True, reason="ревью M6b1a п.2: превью черновика без права вида")
def test_m6_preview_draft_needs_object_view_right(site, monkeypatch):
    from apps.core import page_settings

    monkeypatch.setattr(page_settings, "_may_preview", lambda request: True)
    obj = _make("product")
    user = rights(monkeypatch, WEBSITE)  # только «website.view»
    assert not _draft_shown(site, obj, user), "без права вида объекта черновик не применяется"


def test_m6_preview_draft_with_object_view_right(site, monkeypatch):
    from apps.core import page_settings

    monkeypatch.setattr(page_settings, "_may_preview", lambda request: True)
    obj = _make("product")
    user = rights(monkeypatch, WEBSITE, os_.KINDS["product"].list_route)
    assert _draft_shown(site, obj, user)


# ───────── 3: `page_config` — один раз на запрос детали ─────────


def _five(value):
    for n in range(5):
        value["rows"].append(text_block(f"pb-own{n}", f"Nur hier {n}"))


@pytest.mark.xfail(strict=True, reason="ревью M6b1a п.3: `page_config` на каждый вызов тега")
@pytest.mark.parametrize("kind", KINDS6)
def test_m6_page_config_once_per_request(site, monkeypatch, kind):
    from apps.core import detail_parts

    set_config(site, page_blocks={SHARED[kind]: [text_block("pb-a", "Gemeinsam")]})
    obj = _make(kind)
    _own(site, monkeypatch, kind, obj, _five)
    calls = []
    real = detail_parts.page_config

    def counted(config, own_page):
        if own_page is not None and own_page.state == "own":
            calls.append(1)
        return real(config, own_page)

    monkeypatch.setattr(detail_parts, "page_config", counted)
    html, _c = _render(kind, obj, site)
    assert "Nur hier 4" in html
    assert len(calls) <= 1, len(calls)


@pytest.mark.xfail(strict=True, reason="ревью M6b1a п.3: `page_flow` мимо памятки запроса")
def test_m6_page_flow_uses_request_memo(site, monkeypatch):
    from django.template import Context

    from apps.core import detail_parts
    from apps.tenants.templatetags import siteui

    obj = _make("product")
    _own(site, monkeypatch, "product", obj, _five)
    own_page = os_.page(site.site_config, "product", obj)
    request = _req("/x/", site)
    calls = []
    real = detail_parts.page_config
    monkeypatch.setattr(detail_parts, "page_config", lambda c, p: calls.append(1) or real(c, p))
    ctx = Context({"request": request, "own_page": own_page})
    for _ in range(3):
        siteui.page_flow(ctx, "info")
    siteui.page_blocks(ctx, "product_detail")
    assert len(calls) <= 1, len(calls)


@pytest.mark.parametrize("kind", ["product", "event"])
def test_m6_detail_query_budget_five_blocks(site, monkeypatch, kind):
    """Бюджет «+0» и на копии с ≥ 5 блоками (блоков столько же, сколько у общей)."""
    rows = [text_block(f"pb-{n}", f"Gemeinsam {n}") for n in range(6)]
    set_config(site, page_blocks={SHARED[kind]: rows})
    obj = _make(kind)
    counts = {}
    for state in ("legacy", "own"):
        if state == "legacy":
            legacy(obj)
        else:

            def mutate(value):
                value["rows"][-1]["data"]["title"] = "Nur hier"

            _own(site, monkeypatch, kind, obj, mutate)
        _render(kind, obj, site)
        with CaptureQueriesContext(connection) as ctx:
            html, _c = _render(kind, obj, site)
        counts[state] = len(ctx.captured_queries)
    assert "Nur hier" in html
    assert counts["own"] == counts["legacy"], counts


# ───────── 4: пустые слои переводов не пишутся ─────────


@pytest.mark.xfail(strict=True, reason="ревью M6b1a п.4: пустой слой `{}` в `i18n`")
def test_m6_page_config_writes_no_empty_i18n_layers(site, monkeypatch):
    from apps.core import detail_parts

    obj = _make("product")
    _own(site, monkeypatch, "product", obj)
    page = os_.page(site.site_config, "product", obj)
    page = dataclasses.replace(page, i18n=MappingProxyType({"ru": {}}))
    config = {"i18n": {"en": {"page_blocks": {"product_detail": [{"data": {"title": "X"}}]}}}}
    out = detail_parts.page_config(config, page)
    assert all(out.get("i18n", {}).values()), out.get("i18n")
    assert "page_blocks" in config["i18n"]["en"], "исходный конфиг не тронут"


# ───────── 5: аудит LMIV — состояние по правилу `state_of` ─────────


@pytest.mark.xfail(strict=True, reason="ревью M6b1a п.5: свой фильтр копии вместо `_own_q`")
def test_m6_lmiv_audit_filter_is_state_of_rule():
    text = (ROOT / "apps/catalog/management/commands/lmiv_info_audit.py").read_text("utf-8")
    assert 'has_key="rows"' not in text
    assert "_own_q()" in text


def test_m6_lmiv_audit_copy_without_rows_is_inherit(site):
    """Копия без `rows` (или незнакомой версии) — «наследует» (`state_of`): своё скрытие не
    читается, аудит её не считает — как страница."""
    from apps.catalog.management.commands import lmiv_info_audit

    a, b = _make("product"), _make("product")
    hidden = {"sections": {"hidden": ["info"], "order": [], "seen": []}}
    type(a)._base_manager.filter(pk=a.pk).update(structure={"v": 1, **hidden})
    type(b)._base_manager.filter(pk=b.pk).update(structure={"v": 2, "rows": [], **hidden})
    a.refresh_from_db()
    b.refresh_from_db()
    assert os_.state_of(a) == os_.state_of(b) == "inherit"
    assert lmiv_info_audit.products_hiding_info(site.site_config) == 0


# ───────── 6: `lang="de"` — и текст во вложенных списках ─────────


@pytest.mark.xfail(strict=True, reason="ревью M6b1a п.6: вложенные списки не учтены")
def test_m6_untranslated_nested_list_marked(site, monkeypatch):
    from apps.tenants.templatetags import siteui

    obj = _make("product")
    _own(site, monkeypatch, "product", obj)
    page = os_.page(site.site_config, "product", obj)
    nested = {
        "key": "faq",
        "id": "pb-faq",
        "enabled": True,
        "data": {"items": [{"q": "Frage?", "a": "Antwort."}]},
    }
    flat = {"key": "text", "id": "pb-empty", "enabled": True, "data": {"title": " "}}
    with translation.override("en"):
        got = siteui._untranslated_ids(page, [nested, flat])
    assert got == {"pb-faq"}


def test_m6_untranslated_nested_list_translated_not_marked(site, monkeypatch):
    from apps.tenants.templatetags import siteui

    obj = _make("product")
    _own(site, monkeypatch, "product", obj)
    page = os_.page(site.site_config, "product", obj)
    page = dataclasses.replace(
        page, i18n=MappingProxyType({"en": {"pb-faq": {"data": {"items": [{"q": "Q?"}]}}}})
    )
    nested = {"key": "faq", "id": "pb-faq", "enabled": True, "data": {"items": [{"q": "F?"}]}}
    with translation.override("en"):
        assert siteui._untranslated_ids(page, [nested]) == set()

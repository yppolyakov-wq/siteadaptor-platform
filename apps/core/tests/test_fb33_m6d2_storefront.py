"""FB-33 стопка 19 M6d2: витрина Kombi, записи блога и учителя читает свою структуру через
`object_structure.page()` (`detail_parts.object_page`): наследующий объект — блоки общего хоста
вида (`combo_detail`, `blog_post`, `teacher_detail`), своя копия — свои строки и свой порядок
разделов (решение 14: порядок Kombi — `combo_detail.order` в общей, `sections.order` в копии).

План `docs/fb33-stack19-plan-2026-12-02.md` §3 (К10), §4.1 «M6d2»; рамка —
`docs/fb33-m6-plan-2026-11-27.md` §10 «M6d».
"""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection
from django.test import RequestFactory
from django.utils import translation

from apps.core import detail_sections
from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import make_tenant, set_config, stored, text_block

pytestmark = pytest.mark.django_db

SHARED = {"combo": "combo_detail", "blog_post": "blog_post", "teacher": "teacher_detail"}
#: заголовки разделов Kombi на витрине (немецкие msgid шаблонов)
EXAMPLES = "Beispiele unserer Arbeit"
RELATED = "Weitere Menüs aus dieser Kategorie"


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture
def site():
    before = getattr(connection, "tenant", None)
    tenant = make_tenant("online_shop")
    from apps.tenants.models import Tenant

    Tenant.objects.filter(pk=tenant.pk).update(disabled_modules=[])
    tenant.disabled_modules = []
    yield tenant
    connection.tenant = before


def _make(kind, **kw):
    tag = uuid.uuid4().hex[:6]
    if kind == "combo":
        from apps.catalog.models import Combo

        return Combo.objects.create(
            name=f"Menü {tag}", price=Decimal("19.00"), is_active=True, **kw
        )
    if kind == "blog_post":
        from apps.events.models import BlogPost

        return BlogPost.objects.create(
            title=f"Beitrag {tag}", slug=f"beitrag-{tag}", body="Text", is_published=True
        )
    from apps.events.models import Teacher

    return Teacher.objects.create(name=f"Lehrerin {tag}", is_active=True)


def _html(kind, obj, tenant, get=None, session=None, user=None) -> str:
    request = RequestFactory().get("/x/", get or {})
    request.META["REMOTE_ADDR"] = "10.1.2.3"
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    for key, value in (session or {}).items():
        request.session[key] = value
    if user is not None:
        request.user = user
    request.tenant = tenant
    with translation.override("de"):
        if kind == "combo":
            from apps.orders import public_views

            response = public_views.combo_detail_public(request, obj.pk)
        else:
            from apps.events import public_views

            if kind == "blog_post":
                response = public_views.blog_detail(request, obj.slug)
            else:
                response = public_views.lehrer_detail(request, obj.pk)
    assert response.status_code == 200
    return response.content.decode()


def _copy(tenant, kind, obj, rows=None, order=None):
    """Своя копия через системный вход (как кит): кандидат + свои строки / свой порядок."""
    r = os_.ref(kind, obj)
    value = os_.candidate(tenant.site_config, r, obj)
    if rows is not None:
        value["rows"] = rows
    if order is not None:
        value["sections"]["order"] = order
    os_.write_system(r, value, caller="seed", base=os_.fingerprint(stored(obj)))
    obj.refresh_from_db()
    assert os_.state_of(obj) == os_.STATE_OWN


@pytest.mark.parametrize("kind", list(SHARED))
def test_m6d2_combo_blog_teacher_storefront_reads_structure(site, kind):
    """Наследует — блоки общего хоста вида; своя копия — только свои строки (К10: экземпляр
    без отложенного поля, иначе `state_of` бросает `StructureDeferred`)."""
    set_config(site, page_blocks={SHARED[kind]: [text_block("pb-a", "Gemeinsam M6d2")]})
    obj = _make(kind)
    assert os_.state_of(obj) == os_.STATE_INHERIT
    html = _html(kind, obj, site)
    assert "Gemeinsam M6d2" in html
    _copy(site, kind, obj, rows=[text_block("pb-own", "Nur hier M6d2")])
    html = _html(kind, obj, site)
    assert "Nur hier M6d2" in html
    assert "Gemeinsam M6d2" not in html


def test_m6d2_combo_section_order_from_structure(site):
    """Решение 14: витрина Kombi рисует разделы в сохранённом порядке — общем
    (`combo_detail.order`) у наследующего и своём (`sections.order`) у копии."""
    from apps.catalog.models import Category

    flow = list(detail_sections.flow_keys("combo"))
    assert {"examples", "related"} <= set(flow)
    rest = [k for k in flow if k not in ("examples", "related")]
    related_first = [*rest, "related", "examples"]
    examples_first = [*rest, "examples", "related"]
    set_config(
        site,
        gallery=[{"url": "/media/g/1.jpg", "alt": {"de": "Buffet"}}],
        combo_detail={"order": related_first},
    )
    cat = Category.objects.create(slug=f"menues-{uuid.uuid4().hex[:6]}", name={"de": "Menüs"})
    main = _make("combo", category=cat)
    _make("combo", category=cat)
    html = _html("combo", main, site)
    assert RELATED in html and EXAMPLES in html
    assert html.index(RELATED) < html.index(EXAMPLES)
    _copy(site, "combo", main, order=examples_first)
    html = _html("combo", main, site)
    assert html.index(EXAMPLES) < html.index(RELATED)


# ───────── ревью M6d2: замки на существующее поведение ─────────

CTA = "Sie planen eine Veranstaltung?"


def _draft(tenant, kind, obj, marker):
    """Черновик своей копии в сессии (как пишет экран «Seitenaufbau», M6c2) → (код, сессия)."""
    from apps.core import detail_parts

    r = os_.ref(kind, obj)
    code = os_.code_of(r, obj)
    value = os_.candidate(tenant.site_config, r, obj)
    value["rows"].append(text_block("pb-draft", marker))
    return code, {detail_parts.OWN_DRAFT_KEY: {code: {"sv": 1, "copy": value, "reset": False}}}


@pytest.mark.parametrize("kind", list(SHARED))
def test_m6d2_preview_draft_gated_by_code_and_kind_right(site, monkeypatch, kind):
    """`?preview=1&aufbau=<код>` применяет черновик из сессии только к объекту этого кода и
    только сотруднику с правом просмотра вида; аноним, сотрудник без права, чужой код и
    `stand=saved` — сохранённое."""
    from types import SimpleNamespace

    from django.contrib.auth.models import AnonymousUser

    from apps.core import page_settings
    from apps.core.tests.test_fb33_m6a2_support import WEBSITE, rights
    from apps.core.tests.test_fb33_m6d1_kinds import NEW

    a, b = _make(kind), _make(kind)
    code, session = _draft(site, kind, a, "Entwurf M6d2")
    get = {"preview": "1", "aufbau": code}
    staff = SimpleNamespace(is_authenticated=True)
    monkeypatch.setattr(page_settings, "_may_preview", lambda request: True)
    rights(monkeypatch, WEBSITE, NEW[kind][2])
    assert "Entwurf M6d2" in _html(kind, a, site, get=get, session=session, user=staff)
    assert "Entwurf M6d2" not in _html(kind, b, site, get=get, session=session, user=staff)
    saved = {**get, "stand": "saved"}
    assert "Entwurf M6d2" not in _html(kind, a, site, get=saved, session=session, user=staff)
    rights(monkeypatch, WEBSITE)
    assert "Entwurf M6d2" not in _html(kind, a, site, get=get, session=session, user=staff)
    monkeypatch.undo()
    html = _html(kind, a, site, get=get, session=session, user=AnonymousUser())
    assert "Entwurf M6d2" not in html


def _combo_ctx(monkeypatch):
    from apps.orders import public_views

    seen = {}
    real = public_views.render

    def spy(request, template, context=None, *args, **kw):
        seen.update(context or {})
        return real(request, template, context, *args, **kw)

    monkeypatch.setattr(public_views, "render", spy)
    return seen


def test_m6d2_combo_copy_hidden_section_flow(site, monkeypatch):
    """Копия Kombi со скрытым разделом: в своём порядке скрытый раздел не выводится, порядок
    копии соблюдён; в порядке реестра — прежняя разметка (пустой поток) без скрытого."""
    from apps.catalog.models import Category

    set_config(site, gallery=[{"url": "/media/g/1.jpg", "alt": {"de": "Buffet"}}])
    cat = Category.objects.create(slug=f"menues-{uuid.uuid4().hex[:6]}", name={"de": "Menüs"})
    main = _make("combo", category=cat)
    _make("combo", category=cat)
    assert CTA in _html("combo", main, site)
    r = os_.ref("combo", main)
    value = os_.candidate(site.site_config, r, main)
    value["sections"]["order"] = ["related", "examples", "config", "reviews", "cta"]
    value["sections"]["hidden"] = ["cta"]
    os_.write_system(r, value, caller="seed", base=os_.fingerprint(stored(main)))
    main.refresh_from_db()
    html = _html("combo", main, site)
    assert CTA not in html
    assert html.index(RELATED) < html.index(EXAMPLES), "порядок копии, не реестра"
    registry = list(detail_sections.flow_keys("combo"))
    value = os_.candidate(site.site_config, r, main)
    value["sections"]["order"] = registry
    value["sections"]["hidden"] = ["cta"]
    os_.write_system(r, value, caller="seed", base=os_.fingerprint(stored(main)))
    main.refresh_from_db()
    ctx = _combo_ctx(monkeypatch)
    html = _html("combo", main, site)
    assert CTA not in html
    assert ctx["combo_flow"]["page_flow"] == []
    assert html.index(EXAMPLES) < html.index(RELATED)


def test_m6d2_blog_show_more_copy_and_inherit_independent(site):
    """«More posts» (`blog_show_more`): копия со скрытым показом и наследующая запись —
    независимо в обе стороны."""
    own, inherit, other = _make("blog_post"), _make("blog_post"), _make("blog_post")
    r = os_.ref("blog_post", own)
    value = os_.candidate(site.site_config, r, own)
    value["sections"]["hidden"] = ["more"]
    os_.write_system(r, value, caller="seed", base=os_.fingerprint(stored(own)))
    own.refresh_from_db()
    assert other.title not in _html("blog_post", own, site)
    assert other.title in _html("blog_post", inherit, site)
    set_config(site, blog_show_more=False)
    assert other.title not in _html("blog_post", inherit, site)
    value = os_.candidate(site.site_config, r, own)
    value["sections"]["hidden"] = []
    os_.write_system(r, value, caller="seed", base=os_.fingerprint(stored(own)))
    own.refresh_from_db()
    assert other.title in _html("blog_post", own, site)


def test_m6d2_combo_flow_failure_falls_back(site, monkeypatch, caplog):
    """Сбой построения потока Kombi — warning и прежняя разметка (как у тега `page_flow`),
    не 500."""
    import logging

    from apps.core import detail_parts

    def boom(*args, **kwargs):
        raise RuntimeError("flow")

    set_config(site, combo_detail={"order": ["related", "config", "reviews", "examples", "cta"]})
    combo = _make("combo")
    monkeypatch.setattr(detail_parts, "flow", boom)
    ctx = _combo_ctx(monkeypatch)
    with caplog.at_level(logging.WARNING, logger="apps.orders.public_views"):
        html = _html("combo", combo, site)
    assert ctx["combo_flow"]["page_flow"] == []
    assert CTA in html
    assert any("page flow failed" in r.getMessage() for r in caplog.records)

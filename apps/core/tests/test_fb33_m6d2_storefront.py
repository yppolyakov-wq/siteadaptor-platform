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


def _html(kind, obj, tenant) -> str:
    request = RequestFactory().get("/x/")
    request.META["REMOTE_ADDR"] = "10.1.2.3"
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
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


@pytest.mark.xfail(strict=True, reason="M6d2: витрина Kombi/блога/учителя читает через page()")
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


@pytest.mark.xfail(strict=True, reason="M6d2: порядок разделов Kombi — из сохранённого порядка")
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

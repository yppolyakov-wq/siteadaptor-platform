"""FB-33 стопка 19 M6f1: строка «Seite im Shop» в формах Kombi, блога, учителя и своей страницы.

Образец — M6c4 (`apps/catalog/tests/test_fb33_m6c4_form_row.py`): партиал
`tenant/_object_page_row.html`, данные `object_structure.page_row`. У нового объекта строки нет
(Y-21); ссылка — только при праве (`view_perms`, `may_view`); форма структуру не пишет (охрана
`save()`, единственный писатель — `object_structure`). План — `docs/fb33-stack19-plan-2026-12-02.md`
§4.1 «M6f1».
"""

from __future__ import annotations

import re
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.utils.translation import override

from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import WEBSITE, rights, site_ctx, text_block

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[3]

XF = pytest.mark.xfail(strict=True, reason="M6f1: строки в формах ещё нет")

#: значение «в окне» (записано мимо формы, пока она открыта)
WINDOW = {"v": 1, "rows": [], "src": "window"}


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture
def site():
    ctx = site_ctx()
    yield next(ctx)
    next(ctx, None)


@pytest.fixture
def user(db):
    from apps.core.models import Membership

    u = get_user_model().objects.create_user(
        username=f"m6f1-{uuid.uuid4().hex[:6]}", email="m6f1@test.de", password="pw12345678"
    )
    Membership.objects.create(user=u, role=Membership.ROLE_OWNER)
    return u


def _req(user, method="get", data=None, tenant=None):
    from django.contrib.messages.middleware import MessageMiddleware
    from django.contrib.sessions.middleware import SessionMiddleware

    req = getattr(RequestFactory(), method)("/x/", data or {})
    SessionMiddleware(lambda r: None).process_request(req)
    MessageMiddleware(lambda r: None).process_request(req)
    req.user = user
    if tenant is not None:
        req.tenant = tenant
    return req


def _combo():
    from apps.catalog.models import Combo

    return Combo.objects.create(name="Menü", price=Decimal("42.00"))


def _blog():
    from apps.events.models import BlogPost

    return BlogPost.objects.create(
        title="Hallo", slug=f"hallo-{uuid.uuid4().hex[:6]}", is_published=True
    )


def _teacher():
    from apps.events.models import Teacher

    return Teacher.objects.create(name="Anna")


def _text():
    from apps.core.models import ContentPage

    tag = uuid.uuid4().hex[:6]
    return ContentPage.objects.create(slug=f"seite-{tag}", title=f"Seite {tag}", body="<p>x</p>")


def _get(kind, obj, user, tenant=None) -> str:
    from apps.catalog import views as cat
    from apps.core import content_page_views
    from apps.events import views as ev

    req = _req(user, tenant=tenant)
    with override("de"):
        if kind == "combo":
            resp = cat.combo_edit(req, pk=obj.pk)
        elif kind == "blog_post":
            resp = ev.blog_edit(req, pk=obj.pk)
        elif kind == "teacher":
            resp = ev.teacher_edit(req, pk=obj.pk)
        else:
            resp = content_page_views.page_edit(req, obj.pk)
    assert resp.status_code == 200
    return resp.content.decode()


def _row(html: str) -> str:
    m = re.search(r"<fieldset[^>]*data-object-page-row.*?</fieldset>", html, re.S)
    assert m, "строки «Seite im Shop» нет"
    return m.group(0)


KINDS = [
    pytest.param("combo", _combo, "Wie alle Kombiseiten", id="combo"),
    pytest.param("blog_post", _blog, "Wie alle Blogbeiträge", id="blog"),
    pytest.param("teacher", _teacher, "Wie alle Lehrerseiten", id="teacher"),
    pytest.param("text", _text, "Wie alle Textseiten", id="text"),
]


@pytest.mark.parametrize(("kind", "make", "like"), KINDS)
@XF
def test_m6f1_form_has_page_row_with_link(kind, make, like, user, site):
    """Сохранённый объект: fieldset/legend «Seite im Shop», состояние «наследует» и ссылка
    на его страницу в «Seitenaufbau» (≥ 44 px, `data-ps-leave`, описана состоянием)."""
    obj = make()
    html = _get(kind, obj, user, site)
    row = _row(html)
    assert re.search(r"<legend[^>]*>\s*Seite im Shop\s*</legend>", row)
    assert like in row and "Im Seitenaufbau ansehen" in row
    code = os_.code_of(os_.ref(kind, obj), obj)
    link = re.search(r"<a [^>]*href=\"([^\"]+)\"[^>]*>", row)
    assert link and f"seite={code}" in link.group(1).replace("%40", "@").replace("%3A", ":")
    assert "min-h-[44px]" in link.group(0) and "data-ps-leave=" in link.group(0)
    assert html.count('id="object-page-row-state"') == 1
    assert "Eigene Struktur" not in row


@XF
def test_m6f1_own_structure_state(user, site):
    """Своя структура: «Eigene Struktur», число блоков и «bearbeiten» (на примере Kombi)."""
    from apps.catalog.models import Combo

    combo = _combo()
    value = os_.candidate(site.site_config, os_.ref("combo", combo), combo)
    value["rows"] = [*value["rows"], text_block("o1", "Menü"), text_block("o2", "Preis")]
    Combo._base_manager.filter(pk=combo.pk).update(structure={"v": 1, **value})
    row = _row(_get("combo", combo, user, site))
    assert "Eigene Struktur" in row and "2 Blöcke nur für diese Seite" in row
    assert "Im Seitenaufbau bearbeiten" in row and "Wie alle" not in row


def test_m6f1_no_row_for_new_object(user, site):
    """Y-21: у нового Kombi, учителя и своей страницы строки нет."""
    from apps.catalog import views as cat
    from apps.core import content_page_views
    from apps.events import views as ev

    with override("de"):
        pages = [
            cat.combo_create(_req(user, tenant=site)).content.decode(),
            ev.teacher_create(_req(user, tenant=site)).content.decode(),
            content_page_views.page_new(_req(user, tenant=site)).content.decode(),
        ]
    for html in pages:
        assert "data-object-page-row" not in html and "Seite im Shop" not in html


def test_m6f1_system_page_has_no_row(user, site):
    """«Über uns» — хост типа, а не страница вида `text`: строка вводила бы в заблуждение."""
    from apps.core.models import ContentPage

    page = ContentPage.objects.create(slug="ueber-uns", title="Über uns", body="<p>x</p>")
    assert "data-object-page-row" not in _get("text", page, user, site)


@pytest.mark.parametrize(("kind", "make", "like"), KINDS)
def test_m6f1_link_needs_rights(kind, make, like, user, site, monkeypatch):
    """Без права на «Seitenaufbau» или на вид — состояние без ссылки."""
    from apps.core.models import Membership

    Membership.objects.filter(user=user).update(role=Membership.ROLE_STAFF)
    obj = make()
    list_route = os_.KINDS[kind].list_route
    for granted, linked in (((WEBSITE, list_route), True), ((list_route,), False), ((), False)):
        rights(monkeypatch, *granted)
        row = os_.page_row(_req(user, tenant=site), kind, obj)
        assert bool(row["url"]) is linked, (kind, granted)
        assert str(row["like_all"]) == like


@pytest.mark.parametrize(("kind", "make", "like"), KINDS)
def test_m6f1_form_save_never_writes_structure(kind, make, like, user, site):
    """Сохранение формы не трогает `structure`, записанную в окне, пока форма была открыта."""
    from apps.catalog import views as cat
    from apps.core import content_pages
    from apps.events import views as ev

    obj = make()
    model = type(obj)
    model._base_manager.filter(pk=obj.pk).update(structure=WINDOW)
    if kind == "combo":
        data = {"name": "Menü neu", "price": "42,00", "is_active": "on"}
        assert cat.combo_edit(_req(user, "post", data, site), pk=obj.pk).status_code == 302
    elif kind == "blog_post":
        data = {"title": "Neu", "body": "Text", "publish": "on"}
        assert ev.blog_edit(_req(user, "post", data, site), pk=obj.pk).status_code == 302
    elif kind == "teacher":
        data = {"name": "Anna B", "is_active": "on"}
        assert ev.teacher_edit(_req(user, "post", data, site), pk=obj.pk).status_code == 302
    else:
        content_pages.save_page(obj, title="Neu", slug=obj.slug, body="<p>y</p>", is_published=True)
    assert model._base_manager.filter(pk=obj.pk).values_list("structure", flat=True).get() == WINDOW


@XF
def test_m6f1_templates_use_shared_partial():
    """Четыре формы берут строку из общего партиала (одна точка, не копии разметки)."""
    for rel in (
        "templates/catalog/combo_form.html",
        "templates/events/blog_edit.html",
        "templates/events/teacher_form.html",
        "templates/tenant/content_page_form.html",
    ):
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert 'include "tenant/_object_page_row.html"' in src, rel

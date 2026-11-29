"""FB-33 M6b1a: детальные страницы объектов читают свою структуру через `page()`.

План `docs/fb33-m6-plan-2026-11-27.md` §6.1 (одна точка чтения, черновик в превью, 404),
§6.3 (`detail_related_layout` через `setting()`), §6.4 (бюджет запросов «+0»); §15 замки 39,
42–46, 49, 115. Объекты рождаются новым кодом (`{"v": 1}`), флага шва у модуля нет;
«не тронуто» — явно `legacy(obj)`.
"""

from __future__ import annotations

import re
import uuid
from datetime import timedelta

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection
from django.test import RequestFactory
from django.test.signals import template_rendered
from django.test.utils import CaptureQueriesContext
from django.utils import timezone, translation

from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    full_rights,
    legacy,
    make_tenant,
    set_config,
    stored,
    text_block,
)

pytestmark = pytest.mark.django_db

SHARED = {
    "product": "product_detail",
    "service": "service_detail",
    "stay": "stay_detail",
    "event": "event_detail",
    "tour": "event_detail",
    "promo": "promo_detail",
}
TEMPLATE = {
    "product": "storefront/product_detail.html",
    "service": "storefront/service_detail.html",
    "stay": "storefront/stay_detail.html",
    "event": "storefront/event_detail.html",
    "tour": "storefront/tour_detail.html",
    "promo": "storefront/promotion_detail.html",
}


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture
def site():
    before = getattr(connection, "tenant", None)
    tenant = make_tenant("online_shop")
    tenant.disabled_modules = []
    from apps.tenants.models import Tenant

    Tenant.objects.filter(pk=tenant.pk).update(disabled_modules=[])
    yield tenant
    connection.tenant = before


def _make(kind):
    from apps.booking.models import Service
    from apps.catalog.tests.factories import ProductFactory
    from apps.events.models import Event, Tour
    from apps.promotions.tests.factories import PromotionFactory
    from apps.stays.models import StayUnit

    tag = uuid.uuid4().hex[:6]
    if kind == "product":
        return ProductFactory(name={"de": f"Brot {tag}"}, sku=f"sku-{tag}")
    if kind == "service":
        return Service.objects.create(
            name=f"Schnitt {tag}", duration_minutes=30, price_cents=4900, is_active=True
        )
    if kind == "stay":
        return StayUnit.objects.create(name=f"FeWo {tag}", price_cents=9000)
    if kind == "event":
        return Event.objects.create(
            title=f"Konzert {tag}",
            starts_at=timezone.now() + timedelta(days=7),
            status=Event.STATUS_PUBLISHED,
        )
    if kind == "tour":
        return Tour.objects.create(title=f"Tour {tag}", slug=f"tour-{tag}", is_published=True)
    return PromotionFactory()


def _req(path, tenant, get=None, session=None):
    request = RequestFactory().get(path, get or {})
    request.META["REMOTE_ADDR"] = "10.1.2.3"
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    for key, value in (session or {}).items():
        request.session[key] = value
    request.tenant = tenant
    return request


def _call(kind, obj, request):
    if kind == "product":
        from apps.promotions import public_views

        return public_views.product_detail(request, pk=obj.pk)
    if kind == "promo":
        from apps.promotions import public_views

        return public_views.promotion_detail(request, pk=obj.pk)
    if kind == "service":
        from apps.booking import public_views

        return public_views.service_detail(request, pk=obj.pk)
    if kind == "stay":
        from apps.stays import public_views

        return public_views.unterkunft_unit(request, pk=obj.pk)
    from apps.events import public_views

    if kind == "event":
        return public_views.veranstaltung_detail(request, pk=obj.pk)
    return public_views.tour_detail(request, slug=obj.slug)


def _render(kind, obj, tenant, **kw):
    """(HTML, контекст шаблона детали)."""
    seen = {}

    def grab(sender, template, context, **_kw):
        if template.name == TEMPLATE[kind] and not seen:
            seen.update(context.flatten())

    template_rendered.connect(grab)
    try:
        response = _call(kind, obj, _req("/x/", tenant, **kw))
    finally:
        template_rendered.disconnect(grab)
    return response.content.decode(), seen


def _own(tenant, monkeypatch, kind, obj, mutate=None):
    """Своя копия объекта через писателя (как правка на странице объекта)."""
    r = os_.ref(kind, obj)
    value = os_.candidate(tenant.site_config, r, obj)
    if mutate:
        mutate(value)
    os_.write(r, value, user=full_rights(monkeypatch), base=os_.fingerprint(stored(obj)))
    obj.refresh_from_db()
    assert os_.state_of(obj) == "own"
    return value


def _add_own_block(title):
    def mutate(value):
        value["rows"].append(text_block("pb-own", title))

    return mutate


KINDS6 = ["product", "service", "stay", "event", "tour", "promo"]


# 39 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6b1a: детали ещё не читают копию через `page()`")
@pytest.mark.parametrize("kind", KINDS6)
def test_m6_detail_query_budget(site, monkeypatch, kind):
    """Своя копия рисуется без лишних запросов: «+0» против не тронутого и наследующего."""
    set_config(site, page_blocks={SHARED[kind]: [text_block("pb-a", "Gemeinsam")]})
    obj = _make(kind)
    counts = {}
    for state in ("legacy", "inherit", "own"):
        if state == "legacy":
            legacy(obj)
        elif state == "inherit":
            type(obj)._base_manager.filter(pk=obj.pk).update(structure={"v": 1})
            obj.refresh_from_db()
        else:
            _own(site, monkeypatch, kind, obj, _add_own_block("Nur hier"))
        _render(kind, obj, site)  # прогрев кэшей процесса
        with CaptureQueriesContext(connection) as ctx:
            html, _c = _render(kind, obj, site)
        counts[state] = len(ctx.captured_queries)
        assert "Gemeinsam" in html
    assert "Nur hier" in html, "копия рисуется"
    assert counts["own"] == counts["legacy"] == counts["inherit"], counts


@pytest.mark.parametrize("kind", ["category", "promo_group"])
@pytest.mark.xfail(strict=True, reason="M6b1b: категория «+0», группа «+1»")
def test_m6_detail_query_budget_listing_pages(kind):
    pytest.fail("M6b1b: бюджет страницы категории и группы акций")


# 42 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6b1a: детали ещё не читают копию через `page()`")
def test_m6_own_page_replaces_shared_rows(site, monkeypatch):
    """Правка общей после копии до «своей» страницы не доходит: строки, разделы, настройки."""
    from apps.tenants import siteconfig

    def related(cols):
        key = "detail_related_layout"
        return siteconfig.normalize({key: {"preset": f"cols{cols}"}})[key]

    set_config(
        site,
        page_blocks={"product_detail": [text_block("pb-a", "Gemeinsam")]},
        detail_related_layout=related(4),
    )
    own, other = _make("product"), _make("product")

    def mutate(value):
        value["rows"].append(text_block("pb-own", "Nur hier"))
        value["sections"]["hidden"] = ["reviews"]
        value["settings"]["product_related"] = related(3)

    _own(site, monkeypatch, "product", own, mutate)
    set_config(
        site,
        page_blocks={
            "product_detail": [text_block("pb-a", "Neu gemeinsam"), text_block("pb-b", "Zusatz")]
        },
        product_detail={"hidden": ["description"]},
        detail_related_layout=related(2),
    )
    html, ctx = _render("product", own, site)
    assert "Gemeinsam" in html and "Nur hier" in html
    assert "Neu gemeinsam" not in html and "Zusatz" not in html
    assert "reviews" in ctx["product_detail_hidden"]
    assert "description" not in ctx["product_detail_hidden"]
    assert ctx["related_layout"]["cols"] == 3
    assert ctx["own_page"].state == "own"
    html, ctx = _render("product", other, site)
    assert "Neu gemeinsam" in html and "Zusatz" in html and "Nur hier" not in html
    assert "description" in ctx["product_detail_hidden"]
    assert ctx["related_layout"]["cols"] == 2


@pytest.mark.xfail(strict=True, reason="M6b1a: детали ещё не читают копию через `page()`")
@pytest.mark.parametrize("kind", ["event", "tour", "service"])
def test_m6_own_page_order_from_copy(site, monkeypatch, kind):
    """Свой порядок разделов копии (событие, тур, услуга) — не общий."""
    set_config(site, page_blocks={SHARED[kind]: [text_block("pb-a", "Gemeinsam")]})
    obj = _make(kind)
    shared_order = list(os_.page(site.site_config, kind, obj).order)

    def mutate(value):
        value["sections"]["order"] = list(reversed(value["sections"]["order"]))

    _own(site, monkeypatch, kind, obj, mutate)
    page = os_.page(site.site_config, kind, obj)
    assert list(page.order) == list(reversed(shared_order))
    _html, ctx = _render(kind, obj, site)
    got = (
        [s["key"] for s in ctx["body_sections"]]
        if kind == "service"
        else list(ctx["event_detail_order"])
    )
    expected = [k for k in page.order if k not in page.hidden or kind == "service"]
    assert got == [k for k in expected if k in got]
    assert got != [k for k in shared_order if k in got]


# 43 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6b1a: старый хост объекта ещё рисуется")
@pytest.mark.parametrize("kind", KINDS6)
def test_m6_inherit_ignores_old_host_and_override(site, kind):
    obj = _make(kind)
    type(obj)._base_manager.filter(pk=obj.pk).update(
        page_override={"hidden": ["description"], "layout": "tabs"}
    )
    obj.refresh_from_db()
    assert os_.state_of(obj) == "inherit"
    host = os_.legacy_host(os_.ref(kind, obj), obj)
    set_config(
        site,
        page_blocks={
            SHARED[kind]: [text_block("pb-a", "Gemeinsam")],
            host: [text_block("pb-old", "Alter Block")],
        },
    )
    html, ctx = _render(kind, obj, site)
    assert "Gemeinsam" in html
    assert "Alter Block" not in html
    assert ctx["own_page"].state == "inherit"
    assert ctx.get("detail_layout", "") == ""


# 44 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6b1a: черновик копии в превью ещё не читается")
def test_m6_preview_draft_of_other_object_not_applied(site, monkeypatch):
    from apps.core import detail_parts, page_settings

    monkeypatch.setattr(page_settings, "_may_preview", lambda request: True)
    set_config(site, page_blocks={"product_detail": [text_block("pb-a", "Gemeinsam")]})
    a, b = _make("product"), _make("product")
    code_a = os_.code_of(os_.ref("product", a), a)
    copy_a = os_.candidate(site.site_config, os_.ref("product", a), a)
    copy_a["rows"].append(text_block("pb-draft", "Entwurf A"))
    session = {detail_parts.OWN_DRAFT_KEY: {code_a: {"sv": 1, "copy": copy_a, "reset": False}}}
    get = {"preview": "1", "aufbau": code_a}
    html, _c = _render("product", b, site, get=get, session=session)
    assert "Entwurf A" not in html, "черновик A на странице B не применяется"
    html, _c = _render("product", a, site, get=get, session=session)
    assert "Entwurf A" in html
    html, _c = _render("product", a, site, session=session)
    assert "Entwurf A" not in html, "без превью — сохранённое"
    monkeypatch.setattr(page_settings, "_may_preview", lambda request: False)
    html, _c = _render("product", a, site, get=get, session=session)
    assert "Entwurf A" not in html, "без права на превью черновик не применяется"


# 45 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6b1a: тег блоков ещё не знает своей страницы")
def test_m6_404_never_sees_own_page(site, monkeypatch):
    from django.template import Context

    from apps.core import not_found_views
    from apps.tenants.templatetags import siteui

    set_config(
        site,
        page_blocks={
            "product_detail": [text_block("pb-a", "Gemeinsam")],
            "not_found": [text_block("pb-nf", "Nicht gefunden")],
        },
    )
    obj = _make("product")
    _own(site, monkeypatch, "product", obj, _add_own_block("Nur hier"))
    request = _req("/x/", site)
    own_page = os_.page(site.site_config, "product", obj)
    # контроль: тег со страницей объекта в контексте рисует копию
    html = siteui.page_blocks(Context({"request": request, "own_page": own_page}), "product_detail")
    assert "Nur hier" in html
    # тот же запрос без страницы в контексте — общие строки (привязки к запросу нет)
    html = siteui.page_blocks(Context({"request": request}), "product_detail")
    assert "Gemeinsam" in html and "Nur hier" not in html
    response = not_found_views._page(request, 404)
    body = response.content.decode()
    assert "Nicht gefunden" in body and "Nur hier" not in body


# 46 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6b1a: своя страница ещё печатает `data-pb-host`")
@pytest.mark.parametrize("kind", ["product", "event", "promo"])
def test_m6_own_page_has_no_pb_host(site, monkeypatch, kind):
    set_config(site, page_blocks={SHARED[kind]: [text_block("pb-a", "Gemeinsam")]})
    shared_obj, own = _make(kind), _make(kind)
    html, _c = _render(kind, shared_obj, site)
    assert f'data-pb-host="{SHARED[kind]}"' in html
    _own(site, monkeypatch, kind, own, _add_own_block("Nur hier"))
    html, _c = _render(kind, own, site)
    assert "Nur hier" in html
    assert "data-pb-host" not in html
    assert "pbhost:" not in html


# 49 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6b1a: переводы копии ещё не накладываются")
def test_m6_copy_overlay_localized_german_fallback_marked(site, monkeypatch):
    set_config(
        site,
        page_blocks={"product_detail": [text_block("pb-a", "Gemeinsam")]},
        i18n={"en": {"page_blocks": {"product_detail": [{"data": {"title": "Shared EN"}}]}}},
    )
    obj = _make("product")

    def mutate(value):
        value["rows"].append(text_block("pb-own", "Nur hier"))
        value["i18n"] = {"en": {"pb-a": {"data": {"title": "Copied EN"}}}}

    _own(site, monkeypatch, "product", obj, mutate)
    with translation.override("en"):
        html, _c = _render("product", obj, site)
    assert "Copied EN" in html and "Shared EN" not in html and "Gemeinsam" not in html
    marked = r'<div class="contents" lang="de">\s*<div data-sf-section="{}"'
    assert re.search(marked.format("pb-own"), html), "немецкий запасной текст помечен"
    assert not re.search(marked.format("pb-a"), html), "переведённый блок не помечен"
    with translation.override("de"):
        html, _c = _render("product", obj, site)
    assert "Gemeinsam" in html and "Nur hier" in html
    assert '<div class="contents" lang="de">' not in html


# 115 ──────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6c2: `preview_raw` накладывает части черновика копии")
def test_m6_object_preview_shows_side_parts(site, monkeypatch):
    """Превью страницы объекта — и структура копии, и части (FAQ, заголовок FAQ, свои
    вопросы, охват); сохранённая страница — ничего из черновика."""
    from apps.core import detail_parts, page_settings

    monkeypatch.setattr(page_settings, "_may_preview", lambda request: True)
    faq = {"key": "faq_ref", "id": "pb-faq", "enabled": True, "data": {}}
    set_config(
        site,
        page_blocks={"product_detail": [text_block("pb-a", "Gemeinsam"), faq]},
        faq=[{"q": "Alte Frage?", "a": "Ja."}],
    )
    obj = _make("product")
    code = os_.code_of(os_.ref("product", obj), obj)
    copy_ = os_.candidate(site.site_config, os_.ref("product", obj), obj)
    copy_["rows"][0]["data"]["title"] = "Entwurf"
    draft = {
        "sv": 1,
        "copy": copy_,
        "reset": False,
        "faq": [{"q": "Neue Frage?", "a": "Ja."}],
        "faq_title": "Fragen hier",
        "ofaq": {"items": [{"q": "Eigene Frage?", "a": "Ja."}], "src": [None], "obj": obj.pk.hex},
    }
    session = {detail_parts.OWN_DRAFT_KEY: {code: draft}}
    html, _c = _render("product", obj, site, get={"preview": "1", "aufbau": code}, session=session)
    assert "Entwurf" in html
    assert "Neue Frage?" in html and "Fragen hier" in html and "Eigene Frage?" in html
    html, _c = _render("product", obj, site, session=session)
    assert "Entwurf" not in html and "Neue Frage?" not in html

"""Тесты P2.1b: подмена urlconf на портальном хосте + portal_home.

Вьюхи — напрямую через RequestFactory с ручным request.portal (как в
test_pages.py); подмену urlconf проверяем через middleware с заглушкой
get_response. ROOT_URLCONF переопределяем на config.urls_portal, чтобы
{% url 'portal-home' %} в шаблонах резолвился.
"""

import types
import uuid

import pytest
from django.core.cache import cache
from django.http import Http404, HttpResponse
from django.test import RequestFactory, override_settings

from apps.aggregator import middleware, portal_views
from apps.aggregator.middleware import AggregatorPortalMiddleware
from apps.aggregator.models import AggregatorListing, AggregatorPortal

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_portal_cache():
    cache.delete(middleware._CACHE_KEY)
    yield
    cache.delete(middleware._CACHE_KEY)


def _portal(**kw):
    defaults = {
        "host": "muenchen.siteadaptor.de",
        "kind": "city",
        "city": "München",
        "title": {"de": "Angebote München"},
        "tagline": {"de": "Lokale Deals"},
        "is_active": True,
    }
    defaults.update(kw)
    return AggregatorPortal.objects.create(**defaults)


def _listing(**kw):
    defaults = {
        "tenant_schema": "t1",
        "tenant_slug": "x",
        "business_name": "X",
        "business_type": "bakery",
        "city": "München",
        "promo_uuid": uuid.uuid4(),
        "title": {"de": "Brot -20%"},
        "detail_url": "https://x.siteadaptor.de/p/1/",
        "is_active": True,
    }
    defaults.update(kw)
    return AggregatorListing.objects.create(**defaults)


def _get(portal, path="/", **params):
    req = RequestFactory().get(path, params)
    req.portal = portal
    return req


# --- middleware: подмена urlconf ---------------------------------------------


def _pass_through(request):
    captured = {}

    def get_response(req):
        captured["urlconf"] = getattr(req, "urlconf", None)
        return HttpResponse("ok")

    AggregatorPortalMiddleware(get_response)(request)
    return captured


def test_middleware_swaps_urlconf_on_portal_host():
    _portal()
    req = RequestFactory().get("/", HTTP_HOST="muenchen.siteadaptor.de")
    req.tenant = types.SimpleNamespace(schema_name="public")
    assert _pass_through(req)["urlconf"] == "config.urls_portal"


def test_middleware_keeps_urlconf_on_main_domain():
    _portal()
    req = RequestFactory().get("/", HTTP_HOST="siteadaptor.de")
    req.tenant = types.SimpleNamespace(schema_name="public")
    assert _pass_through(req)["urlconf"] is None


# --- portal_home: городской портал --------------------------------------------


@override_settings(ROOT_URLCONF="config.urls_portal")
def test_city_portal_shows_only_its_city_and_branding():
    p = _portal()
    _listing(city="München", title={"de": "MuenchenDeal"})
    _listing(city="Köln", title={"de": "KoelnDeal"})
    resp = portal_views.portal_home(_get(p))
    assert resp.status_code == 200
    assert b"MuenchenDeal" in resp.content
    assert b"KoelnDeal" not in resp.content
    assert "Angebote München".encode() in resp.content  # брендированный заголовок


@override_settings(ROOT_URLCONF="config.urls_portal")
def test_city_portal_facet_filters_by_business_type():
    p = _portal()
    _listing(business_type="bakery", title={"de": "BakeryDeal"})
    _listing(business_type="butcher", title={"de": "ButcherDeal"})
    resp = portal_views.portal_home(_get(p, "/bakery/"), facet="bakery")
    assert b"BakeryDeal" in resp.content
    assert b"ButcherDeal" not in resp.content


@override_settings(ROOT_URLCONF="config.urls_portal")
def test_city_portal_type_pages_stay_in_sitemap():
    """2026-11-09: «Branche» убран из подвала (решение владельца) — страницы отраслей живы и
    находятся роботом через sitemap."""
    p = _portal()
    _listing(business_type="bakery")
    _listing(business_type="butcher")
    urls = [u for u, _m in portal_views._sitemap_urls(_get(p), p)]
    assert any(u.endswith("/bakery/") for u in urls)
    assert any(u.endswith("/butcher/") for u in urls)


def test_unknown_facet_raises_404():
    p = _portal()
    _listing(business_type="bakery")
    with pytest.raises(Http404):
        portal_views.portal_home(_get(p, "/florist/"), facet="florist")


@override_settings(ROOT_URLCONF="config.urls_portal")
def test_facet_is_case_insensitive():
    p = _portal()
    _listing(business_type="bakery", title={"de": "BakeryDeal"})
    resp = portal_views.portal_home(_get(p, "/Bakery/"), facet="Bakery")
    assert b"BakeryDeal" in resp.content


# --- portal_home: вертикальный и combo -----------------------------------------


@override_settings(ROOT_URLCONF="config.urls_portal")
def test_vertical_portal_facet_is_city():
    p = _portal(
        host="baeckerei.siteadaptor.de",
        kind="vertical",
        city="",
        business_type="bakery",
        title={"de": "Bäckereien"},
    )
    _listing(city="München", business_type="bakery", title={"de": "MuenchenBrot"})
    _listing(city="Köln", business_type="bakery", title={"de": "KoelnBrot"})
    _listing(city="München", business_type="butcher", title={"de": "FleischDeal"})

    resp = portal_views.portal_home(_get(p))  # корень: вся вертикаль
    assert b"MuenchenBrot" in resp.content
    assert b"KoelnBrot" in resp.content
    assert b"FleischDeal" not in resp.content

    resp = portal_views.portal_home(_get(p, "/K%C3%B6ln/"), facet="Köln")
    assert b"KoelnBrot" in resp.content
    assert b"MuenchenBrot" not in resp.content


@override_settings(ROOT_URLCONF="config.urls_portal")
def test_combo_portal_filters_both_axes_and_rejects_facet():
    p = _portal(
        host="baeckerei-muenchen.siteadaptor.de",
        kind="combo",
        city="München",
        business_type="bakery",
        title={"de": "Bäckereien München"},
    )
    _listing(city="München", business_type="bakery", title={"de": "ComboDeal"})
    _listing(city="München", business_type="butcher", title={"de": "FleischDeal"})
    _listing(city="Köln", business_type="bakery", title={"de": "KoelnBrot"})

    resp = portal_views.portal_home(_get(p))
    assert b"ComboDeal" in resp.content
    assert b"FleischDeal" not in resp.content
    assert b"KoelnBrot" not in resp.content

    with pytest.raises(Http404):
        portal_views.portal_home(_get(p, "/bakery/"), facet="bakery")


def test_portal_home_404_without_portal():
    with pytest.raises(Http404):
        portal_views.portal_home(_get(None))


def test_portal_urlconf_keeps_health_probes():
    from django.urls import resolve

    from apps.core import health

    assert resolve("/health/", urlconf="config.urls_portal").func is health.liveness
    assert resolve("/health/ready/", urlconf="config.urls_portal").func is health.readiness


# --- P0-1 (аудит 2026-09-03 §9.3): сквозной замок «кэш молча умер / молча ожил» ---

_LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


@override_settings(ROOT_URLCONF="config.urls_portal", CACHES=_LOCMEM, PUBLIC_PAGE_CACHE_TTL=60)
def test_portal_home_stays_cached_after_csrf_guard(_clear_portal_cache):
    """На портале карточки без формы «В подборку» (shortlist только на главном
    домене) → в разметке нет токена → общий HTML, кэш жив."""
    cache.clear()
    p = _portal(host="cache-e2e.siteadaptor.de")
    _listing(city="München")
    body = portal_views.portal_home(_get(p)).content.decode()
    assert "csrfmiddlewaretoken" not in body
    assert cache.get("pubpage2:testserver:/:de") is not None


@override_settings(ROOT_URLCONF="config.urls_public", CACHES=_LOCMEM, PUBLIC_PAGE_CACHE_TTL=60)
def test_city_listing_with_shortlist_forms_is_cached_with_own_tokens():
    """На главном домене у карточки форма «В подборку» с {% csrf_token %}: у каждого визита
    свой токен, а в кэше (SE-5a.1) — тело с меткой вместо токена и nonce, подстановка на выдаче."""
    import re
    from importlib import import_module

    from django.conf import settings as dj_settings

    from apps.aggregator import views

    cache.clear()
    _listing(city="Hilden")

    def req():
        request = RequestFactory().get("/entdecken/Hilden/")
        request.session = import_module(dj_settings.SESSION_ENGINE).SessionStore()
        return request

    first = views.city_listing(req(), "Hilden").content.decode()
    second = views.city_listing(req(), "Hilden").content.decode()
    assert "csrfmiddlewaretoken" in first
    assert first != second  # у каждого посетителя свой токен
    record = cache.get("pubpage2:testserver:/entdecken/Hilden/:de")
    assert record is not None
    stored = record[0].decode()
    assert "sfslot-" in stored
    assert "csrf" in {kind for kind, _label in record[3]}
    tokens = re.findall(r'name="csrfmiddlewaretoken" value="([^"]+)"', first)
    assert tokens and not any(token in stored for token in tokens)
    # nonce здесь не проверяем: вьюха зовётся без middleware CSP, `request.csp_nonce` нет и
    # в теле его нет — проверка была бы холостой (ревью A). Nonce в записи меткой держат замки
    # `apps/core/tests/test_se5a1_csrf_slot.py` (ручной стек и полный стек на хосте тенанта).


@override_settings(ROOT_URLCONF="config.urls_public", CACHES=_LOCMEM, PUBLIC_PAGE_CACHE_TTL=60)
def test_made_up_cities_do_not_mint_cache_entries():
    """Роут листинга принимает ЛЮБУЮ строку и отдаёт пустую страницу с кодом 200
    — значит аноним (или краулер) минтил бы по записи кэша на каждый выдуманный
    адрес, в том же Redis, где сессии. Ось хоста закрыта нормализацией домена,
    ось пути — отказом кэшировать пустую выдачу."""
    from importlib import import_module

    from django.conf import settings as dj_settings

    from apps.aggregator import views

    cache.clear()
    _listing(city="Hilden")

    def req(path):
        request = RequestFactory().get(path)
        request.session = import_module(dj_settings.SESSION_ENGINE).SessionStore()
        return request

    for i in range(5):
        assert views.city_listing(req(f"/entdecken/muell-{i}/"), f"muell-{i}").status_code == 200
    assert len(cache._cache) == 0, [str(k) for k in cache._cache]

    # И с параметрами тоже: сегодня query и так уводит мимо кэша, но признак
    # «пусто» считается по фактическим карточкам, а не по политике декоратора —
    # расширение кэша на сортировку/фильтры не должно открывать вектор заново.
    marked = views.city_listing(req("/entdecken/muell-9/?sort=neueste"), "muell-9")
    assert getattr(marked, "no_store", False) is True

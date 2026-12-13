"""FB-33 стопка 23, срез 23p (19-blog-draft-preview, решение владельца №11: A).

Черновик записи блога (`is_published=False`) на витрине видит вошедший с правом `website.edit`;
аноним и сотрудник без права получают тот же 404, что у несуществующего адреса. Ответ на черновик
— вне индекса и вне кэша (`X-Robots-Tag`, `Cache-Control: private, no-store`,
`response.no_store`). Вторая точка 404 (ловушка Л42) — образец типа «Beitrag» в «Seitenaufbau»
(`site_schema._SAMPLES`): без опубликованных записей образцом служит черновик."""

import uuid

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.http import Http404
from django.test import RequestFactory
from django.utils import translation

from apps.core import pagecache, permissions, site_schema
from apps.core.models import Membership
from apps.events import public_views
from apps.events.models import BlogPost
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

EDIT = "website.edit"
#: замок до кода: поведения ещё нет (снимается коммитом реализации)
NEW = pytest.mark.xfail(strict=True, reason="23p: черновик владельцу ещё не показан")


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture(autouse=True)
def _fresh_cache():
    """Запись 404 живёт в кэше дольше прогона, имена схем фабрики повторяются."""
    from django.core.cache import cache

    cache.clear()


@pytest.fixture(autouse=True)
def _german():
    with translation.override("de"):
        yield


@pytest.fixture
def tenant():
    return TenantFactory(disabled_modules=[], business_type="bakery")


def _user(role=None, delta=None):
    tag = uuid.uuid4().hex[:8]
    user = get_user_model().objects.create_user(
        username=f"u-{tag}", email=f"u-{tag}@test.de", password="pw12345678"
    )
    if role:
        Membership.objects.create(user=user, role=role, permissions=delta or {})
    return user


def _owner():
    user = _user(Membership.ROLE_OWNER)
    assert permissions.has_perm(user, EDIT)
    return user


def _staff_without_edit():
    """Сотрудник команды: сайт видит (`website.view`), править не может."""
    user = _user(Membership.ROLE_STAFF, {"add": ["website.view"], "remove": [EDIT]})
    assert permissions.has_perm(user, "website.view")
    assert not permissions.has_perm(user, EDIT)
    return user


def _request(tenant, slug, user=None, query=None):
    request = RequestFactory().get(f"/blog/{slug}/", query or {})
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = user or AnonymousUser()
    request.portal = None
    request.tenant = tenant
    if user is not None:  # вошедший: кука сессии и непустая сессия — как в браузере
        request.COOKIES["sessionid"] = "s" * 32
        request.session["_auth_user_id"] = str(user.pk)
    return request


def _serve(tenant, slug, user=None, query=None):
    """Запрос адреса записи так, как его отдаёт Django: `Http404` вьюхи — в `handler404`."""
    from apps.core import not_found_views

    request = _request(tenant, slug, user, query)
    try:
        response = public_views.blog_detail(request, slug=slug)
    except Http404 as exc:
        response = not_found_views.storefront_404(request, exc)
    return request, response


def _draft(**kw):
    kw.setdefault("title", "Geheimer Entwurf")
    kw.setdefault("slug", "entwurf")
    kw.setdefault("body", "<p>Noch nicht fertig.</p>")
    return BlogPost.objects.create(is_published=False, **kw)


def _live(**kw):
    kw.setdefault("title", "Offen für alle")
    kw.setdefault("slug", "offen")
    return BlogPost.objects.create(is_published=True, **kw)


def _private(response) -> bool:
    cc = response.get("Cache-Control", "")
    return "private" in cc and "no-store" in cc


# ── 1. кто видит черновик ───────────────────────────────────────────────────────────


@NEW
def test_draft_is_shown_to_member_with_website_edit(tenant):
    _draft()
    _req, resp = _serve(tenant, "entwurf", _owner())
    assert resp.status_code == 200
    assert "Geheimer Entwurf" in resp.content.decode()


def test_draft_is_404_for_anonymous_and_looks_like_unknown_slug(tenant):
    """Аноним не отличает черновик от несуществующего адреса: тот же код и то же тело."""
    _draft()
    _req, resp = _serve(tenant, "entwurf")
    _req, ghost = _serve(tenant, "gibt-es-nicht")
    assert resp.status_code == ghost.status_code == 404
    assert resp.content == ghost.content
    assert "Geheimer Entwurf" not in resp.content.decode()
    assert resp.get("X-Robots-Tag") == ghost.get("X-Robots-Tag")
    assert resp.get("Cache-Control") == ghost.get("Cache-Control")


def test_draft_is_404_for_staff_without_website_edit(tenant):
    _draft()
    _req, resp = _serve(tenant, "entwurf", _staff_without_edit())
    assert resp.status_code == 404
    assert "Geheimer Entwurf" not in resp.content.decode()


def test_draft_is_404_for_signed_in_user_without_membership(tenant):
    """Вошедший без членства в бизнесе (в том числе сотрудник платформы) — как аноним:
    право решает `permissions.has_perm`, отдельного правила для `is_superuser` нет."""
    _draft()
    for flags in ({}, {"is_staff": True, "is_superuser": True}):
        user = _user()
        for name, value in flags.items():
            setattr(user, name, value)
        user.save()
        _req, resp = _serve(tenant, "entwurf", user)
        assert resp.status_code == 404, flags


def test_draft_is_404_when_rights_check_fails(tenant, monkeypatch):
    """Сбой проверки права — отказ (fail closed), а не страница и не ошибка 500."""
    _draft()

    def boom(user, key):
        raise RuntimeError("no membership table")

    owner = _owner()
    monkeypatch.setattr(permissions, "has_perm", boom)
    _req, resp = _serve(tenant, "entwurf", owner)
    assert resp.status_code == 404


@NEW
def test_right_taken_away_hides_the_draft_on_the_next_request(tenant):
    _draft()
    user = _user(Membership.ROLE_STAFF, {"add": ["website.view", EDIT]})
    assert permissions.has_perm(user, EDIT)
    assert _serve(tenant, "entwurf", user)[1].status_code == 200
    Membership.objects.filter(user=user).update(permissions={"remove": [EDIT]})
    fresh = get_user_model().objects.get(pk=user.pk)  # новый запрос — новый объект пользователя
    assert _serve(tenant, "entwurf", fresh)[1].status_code == 404


# ── 2. ответ на черновик: вне индекса и вне кэша ────────────────────────────────────


@NEW
def test_draft_response_is_noindex_private_and_never_cached(tenant, settings):
    settings.PUBLIC_PAGE_CACHE_TTL = 60  # в тестах TTL 0 — кэш выключен, замок не упал бы
    _draft()
    owner = _owner()
    req, resp = _serve(tenant, "entwurf", owner)
    assert resp.status_code == 200
    assert resp["X-Robots-Tag"].startswith("noindex")
    assert '<meta name="robots" content="noindex' in resp.content.decode()
    assert _private(resp)
    # отказ вьюхи от кэша страниц: в общий кэш ответ не пойдёт и под декоратором кэша
    assert getattr(resp, "no_store", False) is True
    assert pagecache._cacheable(req, resp) is False
    # аноним по тому же адресу — 404, а не страница владельца
    _req, anon = _serve(tenant, "entwurf")
    assert anon.status_code == 404 and b"Geheimer Entwurf" not in anon.content
    # повторный заход владельца — снова страница, снова мимо кэша
    req, again = _serve(tenant, "entwurf", owner)
    assert again.status_code == 200 and _private(again)
    assert again["X-Robots-Tag"].startswith("noindex")


@NEW
def test_draft_under_page_cache_decorator_is_not_stored(tenant, settings):
    """Вьюха под `cache_storefront_page` (как главная): запрос без сессии, которому черновик
    всё же показан, в кэш не кладётся — следующий получает свежий ответ вьюхи."""
    settings.PUBLIC_PAGE_CACHE_TTL = 60
    _draft()
    owner = _owner()
    calls = []

    @pagecache.cache_storefront_page
    def view(request, slug):
        calls.append(slug)
        return public_views.blog_detail(request, slug=slug)

    for _i in range(2):
        request = _request(tenant, "entwurf")
        request.user = owner  # право есть, а сессия пуста и куки нет — кэш не обойдён сам
        assert view(request, slug="entwurf").status_code == 200
    assert calls == ["entwurf", "entwurf"]


# ── 3. запись `sf404` анонима не подменяет черновик владельцу ───────────────────────


@NEW
def test_cached_anonymous_404_does_not_replace_the_draft_for_the_owner(tenant, settings):
    settings.PUBLIC_PAGE_CACHE_TTL = 60
    _draft()
    req, first = _serve(tenant, "entwurf")
    assert first.status_code == 404
    key = pagecache._nf_lookup_key(req)
    assert key and pagecache._read_not_found(key) is not None, "404 анонима не в кэше"
    _req, resp = _serve(tenant, "entwurf", _owner())
    assert resp.status_code == 200 and "Geheimer Entwurf" in resp.content.decode()
    # и запись 404 цела: аноним получает её же
    assert _serve(tenant, "entwurf")[1].status_code == 404


# ── 4. опубликованная запись — как было ─────────────────────────────────────────────


def test_published_post_keeps_its_headers_for_everyone(tenant, settings):
    settings.PUBLIC_PAGE_CACHE_TTL = 60
    _live()
    for user in (None, _owner()):
        _req, resp = _serve(tenant, "offen", user)
        html = resp.content.decode()
        assert resp.status_code == 200 and "Offen für alle" in html
        assert "X-Robots-Tag" not in resp
        assert '<meta name="robots"' not in html
        assert not _private(resp) and "no-store" not in resp.get("Cache-Control", "")
        assert getattr(resp, "no_store", False) is False


@NEW
def test_unpublishing_hides_the_post_from_anonymous(tenant, settings):
    """Отмена публикации: страницы записи в кэше страниц нет (вьюха без декоратора кэша) —
    аноним получает 404 сразу, владелец продолжает видеть запись как черновик."""
    settings.PUBLIC_PAGE_CACHE_TTL = 60
    post = _live()
    assert _serve(tenant, "offen")[1].status_code == 200
    post.is_published = False
    post.save()
    assert _serve(tenant, "offen")[1].status_code == 404
    _req, resp = _serve(tenant, "offen", _owner())
    assert resp.status_code == 200 and _private(resp)


# ── краевые случаи ──────────────────────────────────────────────────────────────────


@NEW
def test_renamed_draft_slug_old_address_is_404_for_the_owner(tenant):
    post = _draft()
    owner = _owner()
    post.slug = "neuer-name"
    post.save()
    assert _serve(tenant, "entwurf", owner)[1].status_code == 404
    assert _serve(tenant, "neuer-name", owner)[1].status_code == 200


@pytest.mark.parametrize("lang", ["de", "en", "ru"])
@NEW
def test_draft_renders_in_any_storefront_language(tenant, lang):
    _draft()
    with translation.override(lang):
        request = _request(tenant, "entwurf", _owner())
        request.LANGUAGE_CODE = lang
        resp = public_views.blog_detail(request, slug="entwurf")
    assert resp.status_code == 200 and _private(resp)
    assert "Geheimer Entwurf" in resp.content.decode()


@NEW
def test_draft_with_broken_data_still_renders(tenant):
    """Пустой текст, нет обложки, нет анонса и даты публикации — страница рисуется."""
    BlogPost.objects.create(title="Leer", slug="leer", body="", excerpt="", is_published=False)
    _req, resp = _serve(tenant, "leer", _owner())
    assert resp.status_code == 200 and "Leer" in resp.content.decode()


@NEW
def test_draft_stays_out_of_lists_even_for_the_owner(tenant):
    """Черновик открывается только по своему адресу: в списке блога, в «More posts» и в
    sitemap его нет и у владельца."""
    from apps.promotions.public_views import sitemap_xml

    _draft()
    _live()
    owner = _owner()
    index_req = _request(tenant, "x", owner)
    index = public_views.blog_index(index_req).content.decode()
    assert "Offen für alle" in index and "Geheimer Entwurf" not in index
    _req, live = _serve(tenant, "offen", owner)
    assert "Geheimer Entwurf" not in live.content.decode()  # «More posts» у опубликованной
    _req, draft = _serve(tenant, "entwurf", owner)
    assert "Offen für alle" in draft.content.decode()  # у черновика «More posts» — прежний
    sitemap = sitemap_xml(_request(tenant, "x", owner)).content.decode()
    assert "/blog/offen/" in sitemap and "/blog/entwurf/" not in sitemap


def test_preview_query_does_not_open_the_draft_to_anonymous(tenant):
    """Параметры превью редактора права не дают: аноним с `?preview=1` — тот же 404."""
    _draft()
    _req, resp = _serve(tenant, "entwurf", query={"preview": "1", "aufbau": "blog_post"})
    assert resp.status_code == 404


# ── 5. вторая точка 404: образец и адрес превью в «Seitenaufbau» ────────────────────


def _blog_type():
    return next(p for p in site_schema.studio_pages.PAGE_TYPES if p.code == "blog_post")


@NEW
def test_type_sample_falls_back_to_a_draft_when_nothing_is_published(tenant):
    """Блог из одних черновиков: превью общего типа «Beitrag» — черновик (раньше превью не
    было вовсе), и по этому адресу владелец получает страницу."""
    _draft()
    url = site_schema._preview_url(_blog_type())
    assert url == "/blog/entwurf/"
    _req, resp = _serve(tenant, "entwurf", _owner(), query={"preview": "1", "aufbau": "blog_post"})
    assert resp.status_code == 200 and _private(resp)


def test_type_sample_prefers_a_published_post(tenant):
    """Опубликованная запись есть — образец типа она, сколько бы черновиков ни было раньше
    по `pk` (в том числе больше окна `PREVIEW_SCAN`)."""
    for i in range(site_schema.PREVIEW_SCAN + 2):
        BlogPost.objects.create(
            pk=uuid.UUID(int=i + 1), title=f"E{i}", slug=f"e-{i}", is_published=False
        )
    BlogPost.objects.create(pk=uuid.UUID(int=2**100), title="Live", slug="live", is_published=True)
    assert site_schema._preview_url(_blog_type()) == "/blog/live/"


def test_type_sample_among_published_still_prefers_an_inheriting_post(tenant):
    """Прежнее правило образца (§7.2) цело: среди опубликованных — первая наследующая тип."""
    from apps.core import object_structure

    own = BlogPost.objects.create(
        pk=uuid.UUID(int=1), title="Eigen", slug="eigen", is_published=True
    )
    BlogPost.objects.create(pk=uuid.UUID(int=2), title="Erbt", slug="erbt", is_published=True)
    assert site_schema._preview_url(_blog_type()) in ("/blog/eigen/", "/blog/erbt/")
    if object_structure.state_of(own) == object_structure.STATE_OWN:
        assert site_schema._preview_url(_blog_type()) == "/blog/erbt/"


@NEW
def test_type_sample_costs_one_query(tenant, django_assert_num_queries):
    """Запасной образец-черновик — тем же запросом (экран считает запросы)."""
    with django_assert_num_queries(1):
        assert site_schema._preview_url(_blog_type()) == ""
    _draft()
    with django_assert_num_queries(1):
        assert site_schema._preview_url(_blog_type()) == "/blog/entwurf/"


def test_other_type_samples_keep_their_filter(tenant):
    """Запасной образец — только у записи блога: выключенный товар образцом не становится
    (его страница — 404 для всех)."""
    from apps.catalog.tests.factories import ProductFactory

    ProductFactory(sku=f"sku-{uuid.uuid4().hex[:8]}", is_active=False)
    pt = next(p for p in site_schema.studio_pages.PAGE_TYPES if p.code == "product")
    assert site_schema._preview_url(pt) == ""


@NEW
def test_own_page_row_of_a_draft_previews_the_draft(tenant):
    """Строка своей страницы записи-черновика: адрес превью — её адрес по слагу
    (`_OBJECT_PREVIEW_ROUTES`), и кадр «Vorschau» по нему открывается владельцу."""
    post = _draft()
    code = f"blog_post@blog_post:{post.pk.hex}"
    row = site_schema.object_row({}, code)
    assert row is not None and row.preview_url == "/blog/entwurf/"
    _req, resp = _serve(tenant, "entwurf", _owner(), query={"preview": "1", "aufbau": code})
    assert resp.status_code == 200 and "Geheimer Entwurf" in resp.content.decode()

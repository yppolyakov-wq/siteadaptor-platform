"""FB-33 стопка 20, срез S1: своя структура объекта — данные и права.

- M6c2b-2: `object_structure.write` перепроверяет, что тип страницы у бизнеса есть, ПОД
  блокировкой сайта (модуль выключили между разбором кода и записью — отказ `page`, как у
  обычного «тип не активен»).
- M6c2b-4: `site_schema.code_for_path` без пользователя не отдаёт строку своей структуры
  неактивного объекта (только с правом просмотра вида, `may_view`).
- G10: `site_schema.page_row_ref(None, code)` отвечает `__page` только там, где у типа такая
  строка бывает (настройки типа, «Design» или своя шапка).

Все проверки — на всех двенадцати видах `object_structure.KINDS`.
"""

from __future__ import annotations

import uuid

import pytest
from django.db import connection
from django.urls import reverse

from apps.core import modules, page_settings, site_schema, storefront_profile, studio_pages
from apps.core import object_structure as os_
from apps.core.site_schema import SchemaError
from apps.core.tests.test_fb33_m6a2_support import (
    full_rights,
    make_tenant,
    rights,
    stored,
)
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db

KINDS = list(os_.KINDS)
PAGE = site_schema.PAGE_REF


@pytest.fixture
def site():
    before = getattr(connection, "tenant", None)
    tenant = make_tenant("online_shop")
    Tenant.objects.filter(pk=tenant.pk).update(disabled_modules=[])
    tenant.disabled_modules = []
    yield tenant
    connection.tenant = before


def _obj(kind):
    """Живой объект вида (у группы акций — строка `PromoGroupPage` живой группы)."""
    from apps.core.tests.test_fb33_m6c2_rights import _obj as make

    obj = make(kind)
    if kind in ("combo", "teacher"):
        type(obj)._base_manager.filter(pk=obj.pk).update(is_active=True)
    if kind in ("blog_post", "text"):
        type(obj)._base_manager.filter(pk=obj.pk).update(is_published=True)
    obj.refresh_from_db()
    return obj


def _own(site, kind, obj):
    """Своя копия через системный вход (как кит)."""
    r = os_.ref(kind, obj)
    value = os_.candidate(site.site_config, r, obj)
    os_.write_system(r, value, caller="seed", base=os_.fingerprint(stored(obj)))
    obj.refresh_from_db()
    assert os_.state_of(obj) == os_.STATE_OWN
    return os_.code_of(r, obj)


def _path(kind, obj) -> str:
    """Путь витрины объекта; товар — по pk (SEO-адрес ищет только активные, `_path_object`)."""
    if kind == "promo_group":
        return f"{reverse('storefront-aktionen')}?gruppe={obj.key}"
    slugged = {
        "tour": "storefront-tour",
        "category": "storefront-category",
        "blog_post": "storefront-blog-post",
        "text": "storefront-content-page",
    }
    if kind in slugged:
        return reverse(slugged[kind], args=[obj.slug])
    by_pk = {
        "product": "storefront-product",
        "service": "storefront-service-detail",
        "stay": "storefront-unterkunft-unit",
        "event": "storefront-event",
        "promo": "storefront-promotion",
        "combo": "storefront-combo",
        "teacher": "storefront-teacher",
    }
    return reverse(by_pk[kind], args=[obj.pk])


def _deactivate(kind, obj) -> None:
    """Объект скрыт от посетителя полями модели (`site_schema._object_live`); у группы
    акций — живой группы больше нет (акций с этим ключом нет)."""
    if kind == "promo_group":
        from apps.promotions.models import Promotion

        Promotion.all_objects.filter(group=obj.key).delete()
        return
    model = type(obj)
    names = {f.name for f in model._meta.concrete_fields}
    fields = {}
    if "is_active" in names:
        fields["is_active"] = False
    if "is_published" in names:
        fields["is_published"] = False
    if "status" in names:
        fields["status"] = "draft"
    assert fields, kind
    model._base_manager.filter(pk=obj.pk).update(**fields)


# ───────── M6c2b-2: `write` — тип страницы под блокировкой ─────────


def _module(kind) -> str | None:
    return page_settings.TYPE_MODULES.get(os_.KINDS[kind].page_type)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("reset", [False, True], ids=["copy", "reset"])
def test_s1_write_rechecks_type_under_lock(site, monkeypatch, kind, reset):
    """Модуль вида выключили после разбора кода (до блокировки сайта): запись — отказ
    `page` (как у `ref_for_code` на неактивном типе), поле не тронуто. Выключение
    моделируется внутри `_lock_tenant` ДО блокировки — писатель видит его только под ней."""
    user = full_rights(monkeypatch)
    obj = _obj(kind)
    r = os_.ref(kind, obj)
    code = os_.code_of(r, obj)
    assert os_.ref_for_code(code, site) == r, "до гонки тип активен"
    value = None if reset else os_.candidate(site.site_config, r, obj)
    before = stored(obj)
    module = _module(kind)
    if module is None:
        # «Seite» (`text`) — тип без модуля: выключить нечего, запись идёт как прежде
        os_.write(r, value, user=user, base=os_.fingerprint(before), tenant=site)
        return
    real = os_._lock_tenant
    config = dict(site.site_config or {})

    def switch_off():
        if modules._BY_KEY[module].core:
            # каталог выключить нельзя — тип снимает лёгкий профиль витрины («Nur Aktionen»)
            off = {**config, "profile": storefront_profile.AKTIONEN}
            Tenant.objects.filter(pk=site.pk).update(site_config=off)
        else:
            Tenant.objects.filter(pk=site.pk).update(disabled_modules=[module])

    def racing(**kw):
        switch_off()
        return real(**kw)

    monkeypatch.setattr(os_, "_lock_tenant", racing)
    with pytest.raises(SchemaError, match="^page$"):
        os_.write(r, value, user=user, base=os_.fingerprint(before), tenant=site)
    assert stored(obj) == before
    # повторная запись после включения типа — проходит
    monkeypatch.setattr(os_, "_lock_tenant", real)
    Tenant.objects.filter(pk=site.pk).update(disabled_modules=[], site_config=config)
    os_.write(r, value, user=user, base=os_.fingerprint(before), tenant=site)


def test_s1_write_type_check_between_tenant_and_object_locks(site, monkeypatch):
    """Порядок блокировок прежний (Tenant → объект): проверка типа — после блокировки сайта
    и до блокировки объекта, по заблокированной строке сайта."""
    user = full_rights(monkeypatch)
    obj = _obj("event")
    r = os_.ref("event", obj)
    calls = []
    real_tenant, real_object, real_active = os_._lock_tenant, os_._lock_object, os_._type_active

    def lock_tenant(**kw):
        calls.append("tenant")
        return real_tenant(**kw)

    def lock_object(*a, **kw):
        calls.append("object")
        return real_object(*a, **kw)

    def active(code, tenant=None):
        calls.append(("active", tenant is not site and tenant is not None))
        return real_active(code, tenant)

    monkeypatch.setattr(os_, "_lock_tenant", lock_tenant)
    monkeypatch.setattr(os_, "_lock_object", lock_object)
    monkeypatch.setattr(os_, "_type_active", active)
    os_.write(r, None, user=user, base=os_.fingerprint(stored(obj)), tenant=site)
    assert calls == ["tenant", ("active", True), "object"]


# ───────── M6c2b-4: `code_for_path` — неактивный объект без права ─────────


@pytest.mark.parametrize("kind", KINDS)
def test_s1_code_for_path_inactive_object_needs_view_right(site, monkeypatch, kind):
    """Живой объект со своей структурой — его строка у всех (как прежде); скрытый от
    посетителя — только у пользователя с правом просмотра вида; без пользователя и без
    права — не его строка."""
    strong = full_rights(monkeypatch)
    if kind in ("combo", "teacher"):
        _obj(kind)  # тип живёт, пока есть активный объект (`page_settings._storefront_shows`)
    obj = _obj(kind)
    code = _own(site, kind, obj)
    path = _path(kind, obj)
    live = site_schema.code_for_path(site, path)
    _deactivate(kind, obj)
    assert live == code, f"{kind}: путь витрины живого объекта ведёт к его строке"
    assert site_schema.code_for_path(site, path, user=strong) == code
    # ревью S1: без права — точный ответ (закреплено как есть): у объектов и группы акций —
    # общий код типа, у категории и своей страницы `seite:` — "" (общей строки у пути нет)
    if kind in ("category", "text"):
        hidden = ""
    else:
        hidden = site_schema.OBJECT_PAGE_TYPES.get(kind, os_.KINDS[kind].page_type)
    weak = rights(monkeypatch, "site-schema")
    assert site_schema.code_for_path(site, path, user=weak) == hidden
    assert site_schema.code_for_path(site, path) == hidden


def test_s1_code_for_path_live_object_without_user_unchanged(site, monkeypatch):
    """Живой объект — его строка и без пользователя (поведение не меняется)."""
    full_rights(monkeypatch)
    obj = _obj("product")
    code = _own(site, "product", obj)
    assert site_schema.code_for_path(site, obj.get_absolute_url()) == code


def test_s1_code_for_path_soft_deleted_and_renamed(site, monkeypatch):
    """Мягко удалённый товар и старый слаг тура — не строка объекта, без 500."""
    full_rights(monkeypatch)
    p = _obj("product")
    p_code = _own(site, "product", p)
    path = p.get_absolute_url()
    p.delete()
    assert site_schema.code_for_path(site, path) != p_code
    t = _obj("tour")
    t_code = _own(site, "tour", t)
    old = _path("tour", t)
    type(t)._base_manager.filter(pk=t.pk).update(slug=f"neu-{uuid.uuid4().hex[:6]}")
    assert site_schema.code_for_path(site, old) != t_code


def test_s1_code_for_path_broken_structure_no_500(site, monkeypatch):
    """Битое поле одной записи (незнакомая версия) — «наследует», не 500; соседний объект
    со своей копией — его строка."""
    full_rights(monkeypatch)
    bad, good = _obj("product"), _obj("product")
    type(bad)._base_manager.filter(pk=bad.pk).update(structure={"v": 99, "rows": "x"})
    code = _own(site, "product", good)
    assert "@" not in site_schema.code_for_path(site, bad.get_absolute_url())
    assert site_schema.code_for_path(site, good.get_absolute_url()) == code


# ───────── G10: `page_row_ref` без тенанта ─────────


def _everything_applies(monkeypatch):
    """Тенант, у которого любой тип активен и любая настройка применима: ответ правила с
    тенантом — «бывает ли у типа такая строка вообще»."""
    monkeypatch.setattr(page_settings, "type_active", lambda tenant, code: True)
    monkeypatch.setattr(page_settings, "applies", lambda tenant, s: True)


#: ревью S1: подстраницы (хост после «@»), в том числе несуществующие — правило без тенанта
#: берёт хост так же, как с тенантом (`host_for`)
SUBPAGE_CODES = [
    "category@catalog:gibtsnicht",
    "text@versand",
    "text@seite:gibtsnicht",
    f"promo_group@promo_group:{'0' * 32}",
]


@pytest.mark.parametrize("code", [pt.code for pt in studio_pages.PAGE_TYPES] + SUBPAGE_CODES)
def test_s1_static_page_row_matches_most_capable_tenant(site, monkeypatch, code):
    """Без тенанта — тот же ответ, что у бизнеса, где всё включено и применимо: `__page`
    только у типа, у которого такая строка бывает («Bestätigung», 404 — нет)."""
    _everything_applies(monkeypatch)
    assert site_schema.page_row_ref(None, code) == site_schema.page_row_ref(site, code)


@pytest.mark.parametrize("code", ["confirmation", "not_found"])
def test_s1_static_page_row_absent_without_settings(code):
    assert site_schema.page_row_ref(None, code) == ""


@pytest.mark.parametrize("kind", KINDS)
def test_s1_static_page_row_of_object_matches_tenant(site, monkeypatch, kind):
    """Страница объекта каждого вида: без тенанта — как с тенантом, где всё применимо."""
    _everything_applies(monkeypatch)
    obj = _obj(kind)
    code = os_.code_of(os_.ref(kind, obj), obj)
    assert site_schema.page_row_ref(None, code) == site_schema.page_row_ref(site, code)


@pytest.mark.parametrize("code", [None, "", "gibtsnicht", "home@x"])
def test_s1_static_page_row_garbage(code):
    assert site_schema.page_row_ref(None, code) == ""


def test_s1_title_alias_still_page_row():
    """Псевдоним старого `__title` (стопка 10) читается как ★-строка, как прежде."""
    assert site_schema.page_ref(site_schema.TITLE_REF) == PAGE
    assert site_schema.is_title_alias(site_schema.TITLE_REF)
    assert site_schema.page_row_ref(None, "catalog") == PAGE
    assert site_schema.page_row_ref(None, "home") == "hero"


def test_s1_studio_gear_passes_user_for_inactive_object(site, monkeypatch):
    """⚙ Студии (`window_links.studio_settings_url`) зовёт `code_for_path` с пользователем:
    владелец с правом вида на скрытой услуге со старыми своими блоками попадает на её строку;
    без права вида — не на неё."""
    from urllib.parse import parse_qs, urlsplit

    from django.contrib.messages.middleware import MessageMiddleware
    from django.contrib.sessions.middleware import SessionMiddleware
    from django.test import RequestFactory

    from apps.core import window_links
    from apps.core.tests.test_fb33_m6a2_support import set_config, text_block

    user = full_rights(monkeypatch)
    obj = _obj("service")
    host = f"service:{obj.pk.hex}"
    set_config(site, page_blocks={host: [text_block("pb-own", "Nur hier")]})
    _deactivate("service", obj)
    request = RequestFactory().get("/x/")
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = user
    request.tenant = site
    url = window_links.studio_settings_url(request, _path("service", obj))
    assert parse_qs(urlsplit(url).query).get("seite") == [f"service@{host}"]
    request.user = rights(monkeypatch, "site-schema")
    url = window_links.studio_settings_url(request, _path("service", obj))
    assert parse_qs(urlsplit(url).query).get("seite") != [f"service@{host}"]


def _gear_request(site, user):
    from django.contrib.messages.middleware import MessageMiddleware
    from django.contrib.sessions.middleware import SessionMiddleware
    from django.test import RequestFactory

    request = RequestFactory().get("/x/")
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = user
    request.tenant = site
    return request


def test_s1_studio_gear_own_copy_hidden_object_weak_user(site, monkeypatch):
    """Ревью S1 (sec L): ⚙ Студии у скрытой услуги со своей копией В ПОЛЕ — строка объекта
    только с правом вида (`own_structure_code` ищет объект по пути с той же проверкой, что
    `_own_code`); без права — не раскрывает объект."""
    from urllib.parse import parse_qs, urlsplit

    from apps.core import window_links

    user = full_rights(monkeypatch)
    obj = _obj("service")
    code = _own(site, "service", obj)
    _deactivate("service", obj)
    path = _path("service", obj)
    url = window_links.studio_settings_url(_gear_request(site, user), path)
    assert parse_qs(urlsplit(url).query).get("seite") == [code]
    weak = rights(monkeypatch, "site-schema")
    url = window_links.studio_settings_url(_gear_request(site, weak), path)
    assert parse_qs(urlsplit(url).query).get("seite") != [code]
    assert code.split("@", 1)[1] not in url


def test_s1_text_page_published_one_helper(site, monkeypatch):
    """Ревью S1: правило «своя страница `seite:` опубликована» — один помощник
    (`_text_page_published`): его зовут и `code_for_path` (через `_structure_page_live`),
    и `path_page_visible`."""
    calls = []
    monkeypatch.setattr(
        site_schema, "_text_page_published", lambda *a, **kw: calls.append(a) or True
    )
    assert site_schema._structure_page_live("text@seite:gibtsnicht")
    assert site_schema.path_page_visible("/seite/gibtsnicht/", "text@seite:gibtsnicht")
    assert len(calls) == 2


def test_s1_text_page_published_once_per_path(site, django_assert_num_queries):
    """Ревью S1: в одном разборе пути (`seen_objects`, как `_page_path`) публикацию своей
    страницы спрашивает один запрос — второй вопрос берёт ответ из `seen`."""
    code = "text@seite:gibtsnicht"
    with site_schema.seen_objects() as seen:
        with django_assert_num_queries(1):
            assert not site_schema._structure_page_live(code)
    with django_assert_num_queries(0):
        assert not site_schema.path_page_visible("/seite/gibtsnicht/", code, seen)

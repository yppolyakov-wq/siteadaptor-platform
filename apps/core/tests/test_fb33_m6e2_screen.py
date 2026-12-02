"""FB-33 стопка 19 M6e2: экран «Seitenaufbau» и черновик — `von` только существующей видимой
страницы (S15-von), «только чтение» страницы объекта без права на объект (решение 30, 18c-1),
учитель в типах страниц (R6), SEO своей страницы `seite:` — часть «не структура» (К13).

План `docs/fb33-stack19-plan-2026-12-02.md` §1 (18c-1, S15-von), §2ж, §3 (К13, К19), §4.1
«M6e2», §4.3 R6; рамка — `docs/fb33-m6-plan-2026-11-27.md` §1 (решения 19, 28, 29, 30).
Виды из `aufbau_draft.NOT_YET_EDITABLE` проверяются с набором, подменённым пустым (его снимает
координатор после свода волны).
"""

from __future__ import annotations

import re
import uuid
from types import SimpleNamespace

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection
from django.test import RequestFactory
from django.utils import translation

from apps.core import aufbau_draft, site_schema
from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    WEBSITE,
    full_rights,
    product,
    rights,
    set_config,
    site_ctx,
    stored,
    text_block,
)

pytestmark = pytest.mark.django_db

READONLY_TITLE = "Nur ansehen"
READONLY_TEXT = (
    "Sie können diese Seite ansehen, aber nicht ändern. Dafür brauchen Sie das Recht, "
    "dieses Objekt zu bearbeiten."
)


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture(autouse=True)
def _german():
    with translation.override("de"):
        yield


@pytest.fixture
def site():
    for tenant in site_ctx():
        tenant.disabled_modules = []
        tenant.save(update_fields=["disabled_modules"])
        yield tenant


def _get(site, user, query):
    from apps.core.site_schema_views import site_schema_view

    request = RequestFactory().get("/dashboard/site/aufbau/", query)
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = user
    site.refresh_from_db()
    connection.tenant = site
    request.tenant = site
    return site_schema_view(request)


def _code(kind, obj):
    return os_.code_of(os_.ref(kind, obj), obj)


# ───────────── S15-von ─────────────


def test_m6e_von_unknown_text_page_rejected(site):
    """`von` принимается только у существующей видимой страницы: несуществующий
    `seite:<slug>`, неопубликованная своя страница, выключенный или несуществующий объект — ""."""
    from apps.core.models import ContentPage
    from apps.core.site_schema_views import _page_path

    ContentPage.objects.create(slug="da", title="Da", is_published=True)
    ContentPage.objects.create(slug="entwurf", title="Entwurf", is_published=False)
    assert _page_path(site, "/seite/da/", "text@seite:da") == "/seite/da/"
    assert _page_path(site, "/seite/nope/", "text@seite:nope") == ""
    assert _page_path(site, "/seite/entwurf/", "text@seite:entwurf") == ""
    on, off = product(), product(is_active=False)
    assert _page_path(site, on.get_absolute_url(), "product") == on.get_absolute_url()
    assert _page_path(site, off.get_absolute_url(), "product") == ""
    ghost = f"/sortiment/{uuid.uuid4()}/"
    assert _page_path(site, ghost, "product") == ""


def test_m6e2_blog_preview_and_von_by_slug(site):
    """Адрес превью записи блога — по слагу (`_OBJECT_PREVIEW_ROUTES`): строка объекта, образец
    общего типа, `von` со страницы записи; черновик записи — без `von`."""
    from apps.core.site_schema_views import _page_path
    from apps.events.models import BlogPost

    post = BlogPost.objects.create(title="Neu", slug="neu", is_published=True)
    BlogPost.objects.create(title="Entwurf", slug="entwurf", is_published=False)
    row = site_schema.object_row({}, _code("blog_post", post))
    assert row is not None and row.preview_url == "/blog/neu/"
    pt = next(p for p in site_schema.studio_pages.PAGE_TYPES if p.code == "blog_post")
    assert site_schema._preview_url(pt) == "/blog/neu/"
    assert _page_path(site, "/blog/neu/", "blog_post") == "/blog/neu/"
    assert _page_path(site, "/blog/entwurf/", "blog_post") == ""


# ───────────── «только чтение» (решение 30) ─────────────


def _viewer(monkeypatch, kind):
    """Сотрудник с `website.edit` и правом списка вида, без права формы объекта."""
    rights(monkeypatch, WEBSITE, os_.KINDS[kind].list_route)
    return SimpleNamespace(is_authenticated=True)


def test_m6e2_readonly_screen_has_no_edit_controls(site, monkeypatch):
    """Без права на объект: нет «⋯», «＋ Block», «Speichern», перетаскивания; плашка «Nur
    ansehen» текстом; окно блока — без правки (поля выключены, «Fertig» — ссылка). Сервер
    отказывает в операции и в «Speichern». С правом — экран как прежде."""
    set_config(site, page_blocks={"product_detail": [text_block("pb-a", "Gemeinsam")]})
    obj = product()
    code = _code("product", obj)
    user = _viewer(monkeypatch, "product")
    html = _get(site, user, {"seite": code}).content.decode()
    assert "data-schema-readonly" in html
    assert READONLY_TITLE in html and READONLY_TEXT in html
    for marker in (r"<details[^>]*data-schema-add", r"<details[^>]*data-schema-more"):
        assert not re.search(marker, html), marker
    for marker in ('value="save"', 'data-schema-drag="', 'value="toggle"'):
        assert marker not in html, marker
    html = _get(site, user, {"seite": code, "block": "description"}).content.decode()
    window = html.index("<fieldset disabled")
    assert html.index('value="window_done"') > window, "кнопки окна — внутри выключенного"
    assert 'name="op" value="window_done" class="inline-flex' not in html, "«Fertig» — ссылка"
    assert "data-schema-done>" in html
    # сервер: отказ на операцию и на «Speichern» остаётся
    request = RequestFactory().post("/dashboard/site/aufbau/", {})
    SessionMiddleware(lambda r: None).process_request(request)
    request.user, request.tenant = user, site
    with pytest.raises(site_schema.SchemaError, match="rights"):
        aufbau_draft.op(request, site, code, "toggle", ref="pb-a", notes=[])
    with pytest.raises(site_schema.SchemaError, match="rights"):
        aufbau_draft.commit(request, site, code, notes=[])
    assert stored(obj) == {"v": 1}
    # вид прежнего пути (`NOT_YET_EDITABLE`, плашки своей структуры нет) — та же плашка
    from apps.catalog.models import Combo

    combo = Combo.objects.create(name="Menü", price="19.00")
    user = _viewer(monkeypatch, "combo")
    html = _get(site, user, {"seite": _code("combo", combo)}).content.decode()
    assert "data-schema-readonly" in html
    assert not re.search(r"<details[^>]*data-schema-add", html)
    # с правом на объект — правка на месте
    full_rights(monkeypatch)
    owner = SimpleNamespace(is_authenticated=True)
    html = _get(site, owner, {"seite": code}).content.decode()
    assert "data-schema-readonly" not in html
    assert re.search(r"<details[^>]*data-schema-add", html)


# ───────────── R6: учитель в типах страниц ─────────────


@pytest.mark.xfail(
    strict=True,
    reason="M6e2: тип «Lehrerseite» требует строки `page_settings.TYPE_MODULES` (файл вне среза)",
)
def test_m6e2_teacher_ref_for_code(site):
    from apps.events.models import Teacher

    teacher = Teacher.objects.create(name="Anna")
    assert os_.ref_for_code(_code("teacher", teacher), site) is not None


# ───────────── E6 (ревью M6e1): системный слаг под кодом своей страницы ─────────────


@pytest.mark.xfail(strict=True, reason="M6e2 E6: text@seite:<системный слаг> — до правки")
def test_m6e2_system_slug_text_code_refused(site, monkeypatch):
    """Код `text@seite:<слаг системной страницы>` («Über uns») — не своя страница и не хост:
    с одним `website.edit` — отказ прав (как у своей страницы, `content-page-edit`); с правом
    страниц — отказ записи (хоста нет, блоки в мёртвый хост не пишутся); экран его не открывает."""
    from apps.core.models import ContentPage

    ContentPage.objects.create(slug="ueber-uns", title="Über uns")
    code = "text@seite:ueber-uns"
    assert site_schema.host_for(code) == ""
    request = RequestFactory().post("/dashboard/site/aufbau/", {})
    SessionMiddleware(lambda r: None).process_request(request)
    request.tenant = site
    request.user = rights(monkeypatch, WEBSITE)
    with pytest.raises(site_schema.SchemaError, match="rights"):
        aufbau_draft.op(request, site, code, "add", block_type="text", notes=[])
    request.user = rights(monkeypatch, WEBSITE, os_.KINDS["text"].edit_route)
    with pytest.raises(site_schema.SchemaError):
        aufbau_draft.op(request, site, code, "add", block_type="text", notes=[])
    site.refresh_from_db()
    assert "seite:ueber-uns" not in ((site.site_config or {}).get("page_blocks") or {})
    html = _get(site, SimpleNamespace(is_authenticated=True), {"seite": code}).content.decode()
    assert f'value="{code}" selected' not in html

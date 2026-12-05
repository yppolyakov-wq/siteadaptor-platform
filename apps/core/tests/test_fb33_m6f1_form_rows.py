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

import pytest
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.utils.translation import override

from apps.core import object_structure as os_
from apps.core.tests import dom
from apps.core.tests.test_fb33_m6a2_support import WEBSITE, rights, site_ctx, text_block

pytestmark = pytest.mark.django_db

#: значение «в окне» (записано мимо формы, пока она открыта)
WINDOW = {"v": 1, "rows": [], "src": "window"}


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture
def site():
    """Сайт со всеми модулями: ссылка строки — только при типе страницы у бизнеса (блог —
    модуль «blog», учитель — «events»; ревью M6f1 MEDIUM-2)."""
    from apps.tenants.models import Tenant

    ctx = site_ctx()
    tenant = next(ctx)
    Tenant.objects.filter(pk=tenant.pk).update(disabled_modules=[])
    tenant.disabled_modules = []
    yield tenant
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
    assert 'aria-describedby="object-page-row-state"' in link.group(0)
    assert html.count('id="object-page-row-state"') == 1
    # ревью M6f1 (a11y LOW-3): строка стоит до кнопки сохранения формы
    tree = dom.parse(html)
    page_row = tree.find("fieldset", data_object_page_row=True)
    form = next(a for a in page_row.ancestors() if a.tag == "form")
    submit = [b for b in form.find_all("button") if b.attrs.get("type", "submit") == "submit"]
    save = [b for b in submit if b.has_class("ui-btn-primary")]
    assert save, "кнопки сохранения в форме объекта нет"
    assert page_row.pos < min(b.pos for b in save), "строка стоит после кнопки сохранения её формы"
    assert "Eigene Struktur" not in row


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


@pytest.mark.parametrize(
    ("slug", "has_row"),
    [pytest.param("ueber-uns", False, id="ueber-uns"), pytest.param("versand", True, id="versand")],
)
def test_m6f1_system_page_has_no_row(slug, has_row, user, site):
    """«Über uns» — хост типа, а не страница вида `text`: строка вводила бы в заблуждение.
    Ревью M6f1 (LOW-4): «Versand» у магазина без модуля заказов — своя страница, строка есть."""
    from apps.core.models import ContentPage
    from apps.tenants.models import Tenant

    disabled = sorted({*(site.disabled_modules or []), "orders"})
    Tenant.objects.filter(pk=site.pk).update(disabled_modules=disabled)
    site.disabled_modules = disabled
    page = ContentPage.objects.create(slug=slug, title=slug, body="<p>x</p>")
    assert ("data-object-page-row" in _get("text", page, user, site)) is has_row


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


def _maker(kind):
    """Сохранённый объект вида с формой редактирования (замок полноты ниже)."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.booking.models import Service
    from apps.catalog.models import Category
    from apps.catalog.tests.factories import ProductFactory
    from apps.events.models import Event, Tour
    from apps.promotions.tests.factories import PromotionFactory
    from apps.stays.models import StayUnit

    tag = uuid.uuid4().hex[:6]
    makers = {
        "product": lambda: ProductFactory(name={"de": f"Brot {tag}"}, sku=f"sku-{tag}"),
        "service": lambda: Service.objects.create(
            name=f"Schnitt {tag}", duration_minutes=30, price_cents=4900, is_active=True
        ),
        "stay": lambda: StayUnit.objects.create(name=f"FeWo {tag}", price_cents=9000),
        "event": lambda: Event.objects.create(
            title=f"Konzert {tag}",
            starts_at=timezone.now() + timedelta(days=7),
            status=Event.STATUS_PUBLISHED,
        ),
        "tour": lambda: Tour.objects.create(
            title=f"Tour {tag}", slug=f"tour-{tag}", is_published=True
        ),
        "promo": PromotionFactory,
        "category": lambda: Category.objects.create(name=f"Brote {tag}", slug=f"brote-{tag}"),
        "combo": _combo,
        "blog_post": _blog,
        "teacher": _teacher,
        "text": _text,
    }
    return makers.get(kind)


#: виды, у которых общий маршрут формы с другим видом, — осознанно и поимённо: группа акций
#: формы не имеет, её `edit_route` — форма акции (19-f7-locks)
SHARED_FORM_ROUTE = {"promo_group": "promo"}


def _form_kinds() -> list[str]:
    """Виды реестра со своей формой: каждый, кроме видов из `SHARED_FORM_ROUTE`."""
    return [code for code in os_.KINDS if code not in SHARED_FORM_ROUTE]


def test_m6f1_shared_form_routes_are_named():
    """19-f7-locks: вид с общим маршрутом формы не пропускается молча — новое совпадение
    маршрутов красно, пока его не назвали в `SHARED_FORM_ROUTE`; названный делит маршрут с тем
    видом, которого проверяет замок полноты."""
    routes: dict[str, list[str]] = {}
    for code, spec in os_.KINDS.items():
        routes.setdefault(spec.edit_route, []).append(code)
    shared = {c: codes[0] for codes in routes.values() if len(codes) > 1 for c in codes[1:]}
    assert shared == SHARED_FORM_ROUTE, shared
    for kind, owner in SHARED_FORM_ROUTE.items():
        assert os_.KINDS[kind].edit_route == os_.KINDS[owner].edit_route
        assert owner in _form_kinds()


@pytest.mark.parametrize("kind", _form_kinds())
def test_m6f1_every_object_form_has_row(kind, user, site):
    """Ревью M6f1 (LOW-1): замок полноты по реестру `object_structure.KINDS` — отрисованная
    форма сохранённого объекта каждого вида содержит строку «Seite im Shop» из общего
    партиала (новый вид без строки — красный, без ручного списка шаблонов)."""
    from django.urls import resolve, reverse

    make = _maker(kind)
    assert make is not None, f"вид {kind} без образца объекта — дополни `_maker`"
    obj = make()
    url = reverse(os_.KINDS[kind].edit_route, kwargs={"pk": obj.pk})
    match = resolve(url)
    req = _req(user, tenant=site)
    req.path = req.path_info = url
    with override("de"):
        resp = match.func(req, *match.args, **match.kwargs)
    assert resp.status_code == 200, kind
    row = _row(resp.content.decode())
    assert re.search(r"<legend[^>]*>\s*Seite im Shop\s*</legend>", row), kind


def test_m6f1_post_error_row_keeps_saved_slug(user, site):
    """Ревью M6f1 (MEDIUM-1): ошибка POST своей страницы (пустой заголовок, новый слаг) — поле
    показывает набранный слаг, а ссылка строки ведёт на сохранённую страницу."""
    from apps.core import content_page_views

    page = _text()
    saved = page.slug
    data = {"title": "", "slug": "ganz-neu", "body": "<p>x</p>"}
    with override("de"):
        resp = content_page_views.page_edit(_req(user, "post", data, site), page.pk)
    assert resp.status_code == 200
    html = resp.content.decode()
    assert 'value="ganz-neu"' in html
    link = re.search(r"<a [^>]*href=\"([^\"]+)\"[^>]*>", _row(html))
    href = link.group(1).replace("%40", "@").replace("%3A", ":")
    assert f"seite=text@seite:{saved}" in href and "ganz-neu" not in href


@pytest.mark.parametrize(
    ("kind", "make", "like"),
    [
        pytest.param("combo", _combo, "Wie alle Kombiseiten", id="combo"),
        pytest.param("teacher", _teacher, "Wie alle Lehrerseiten", id="teacher"),
    ],
)
def test_m6f1_inactive_type_has_no_link(kind, make, like, user, site):
    """Ревью M6f1 (MEDIUM-2): единственный объект выключен — типа страницы у бизнеса нет
    (`page_settings.type_active`), экран открыл бы «Startseite»: ссылки нет, состояние есть."""
    obj = make()
    type(obj).objects.filter(pk=obj.pk).update(is_active=False)
    obj.refresh_from_db()
    row = _row(_get(kind, obj, user, site))
    assert "<a " not in row and like in row


def test_m6f1_bound_form_marks_row_dirty(user, site):
    """Ревью M6f1 (a11y MEDIUM-1): форма перерисована с ошибкой POST — несохранённый ввод в
    полях; строка помечена `data-ps-dirty`, и уход по ссылке спросит подтверждение. GET — нет."""
    from apps.events import views as ev

    teacher = _teacher()
    assert "data-ps-dirty" not in _row(_get("teacher", teacher, user, site))
    with override("de"):
        resp = ev.teacher_edit(_req(user, "post", {"name": ""}, site), pk=teacher.pk)
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "data-ps-dirty" in _row(html)
    assert 'hasAttribute("data-ps-dirty")' in html  # скрипт стартует «грязным»


@pytest.mark.parametrize(
    ("tab", "calls"),
    [("", 1), ("suche", 0), ("bloecke", 0)],
)
def test_m6f1_page_row_only_for_text_tab(tab, calls, user, site, monkeypatch):
    """Ревью M6f1 (LOW-2): строку своей страницы считают только для вкладки «Text»."""
    from apps.core import content_page_views

    real = os_.page_row
    seen = []

    def spy(*args, **kwargs):
        seen.append(args[1])
        return real(*args, **kwargs)

    monkeypatch.setattr(os_, "page_row", spy)
    page = _text()
    req = _req(user, "get", {"tab": tab} if tab else {}, site)
    with override("de"):
        assert content_page_views.page_edit(req, page.pk).status_code == 200
    assert len(seen) == calls


def test_m6f1_link_needs_rights_via_view(user, site, monkeypatch):
    """Ревью M6f1 (LOW-1): через вьюху — у сотрудника без права на список учителей строка с
    состоянием, но без ссылки."""
    from apps.core.models import Membership

    Membership.objects.filter(user=user).update(role=Membership.ROLE_STAFF)
    rights(monkeypatch, WEBSITE, os_.KINDS["teacher"].edit_route)
    row = _row(_get("teacher", _teacher(), user, site))
    assert "<a " not in row and "Wie alle Lehrerseiten" in row

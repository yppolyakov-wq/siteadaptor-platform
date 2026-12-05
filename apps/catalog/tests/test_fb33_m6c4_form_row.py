"""FB-33 M6c4: форма объекта без вкладки «Seitenaufbau» — строка «Seite im Shop».

План `docs/fb33-m6-plan-2026-11-27.md` §9.3 (форма объекта), §9.1 «M6Wo» (тексты), §15 M6c4
(замки 100–102). Форма структуру не пишет: ни поле `structure` (охрана `save()`, §5.3), ни
старое `page_override` устаревшими полями вкладки (`page_override_present`, `ps_*`).
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.utils import timezone
from django.utils.translation import override

from apps.catalog import views
from apps.catalog.tests.factories import CategoryFactory, ProductFactory
from apps.catalog.tests.test_views import _attach_session_user
from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import site_ctx, text_block

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[3]

#: устаревшие поля снятой вкладки — форма их больше не читает
STALE_TAB = {
    "page_override_present": "1",
    "ps_layout": "breit",
    "ps_reviews": "hide",
    "ps_blocks_first": "1",
}
#: значение «в окне» (записано мимо формы, пока она открыта)
WINDOW = {"v": 1, "rows": [], "src": "window"}

PRODUCT_POST = {
    "name_de": "Tee", "name_en": "", "description_de": "", "description_en": "",
    "base_price": "2.00", "currency": "EUR", "sku": "", "is_active": "on",
}  # fmt: skip

CATEGORY_POST = {"name_de": "Brot", "name_en": "", "sort_order": "0", "is_active": "on"}


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture
def user(db):
    return get_user_model().objects.create_user(
        username=f"m6c4-{uuid.uuid4().hex[:6]}", email="m6c4@test.de", password="pw12345678"
    )


@pytest.fixture
def site():
    ctx = site_ctx()
    yield next(ctx)
    next(ctx, None)


def _legacy_field(obj) -> bool:
    return any(f.name == "page_override" for f in type(obj)._meta.get_fields())


def _window(obj) -> None:
    extra = {"page_override": {}} if _legacy_field(obj) else {}
    type(obj)._base_manager.filter(pk=obj.pk).update(structure=WINDOW, **extra)


def _stored(obj) -> tuple:
    names = ("structure", "page_override") if _legacy_field(obj) else ("structure",)
    row = type(obj)._base_manager.filter(pk=obj.pk).values(*names).get()
    return row["structure"], row.get("page_override", {})


def _req(user, method="get", path="/x/", data=None, tenant=None):
    req = getattr(RequestFactory(), method)(path, data or {})
    _attach_session_user(req, user)
    if tenant is not None:
        req.tenant = tenant
    return req


# ───────── формы семи видов: POST со старыми полями вкладки ─────────


def _post_product(user):
    p = ProductFactory(name={"de": "Tee", "en": ""}, base_price="2.00")
    _window(p)
    req = _req(user, "post", data={**PRODUCT_POST, **STALE_TAB})
    assert views.product_edit(req, pk=p.pk).status_code == 302
    return p


def _post_category(user):
    cat = CategoryFactory()
    _window(cat)
    data = {**CATEGORY_POST, "slug": cat.slug, **STALE_TAB}
    assert views.category_edit(_req(user, "post", data=data), pk=cat.pk).status_code == 302
    return cat


def _post_service(user):
    from apps.booking.models import Service
    from apps.booking.tests.test_video_service import _req as svc_req
    from apps.booking.tests.test_video_service import _services_view

    s = Service.objects.create(name="Schnitt")
    _window(s)
    data = {"action": "update", "service": str(s.pk), "duration": "45", "price_eur": "10"}
    resp = _services_view(svc_req("post", {**data, **STALE_TAB, "ps_layout": "tabs"}))
    assert resp.status_code == 302
    s.refresh_from_db()
    assert s.duration_minutes == 45, "форма услуги сохранилась (ревью M6c4 django M1)"
    return s


def _post_stay(user):
    from apps.core.tests.test_fb33_m2b2b_forms import _req as stay_req
    from apps.stays import views as stay_views
    from apps.stays.models import StayUnit

    unit = StayUnit.objects.create(name="FeWo", price_cents=9000)
    _window(unit)
    data = {
        "action": "unit_settings", "unit": str(unit.pk), "price_eur": "90", "quantity": "1",
        "min_nights": "3",
    }  # fmt: skip
    resp = stay_views.units(
        stay_req("post", "/dashboard/stays/units/", {**data, **STALE_TAB, "ps_layout": "tabs"})
    )
    assert resp.status_code == 302
    unit.refresh_from_db()
    assert unit.min_nights == 3, "форма номера сохранилась"
    return unit


def _post_event(user):
    from apps.events import landing
    from apps.events.models import Event
    from apps.events.tests.test_fb33_e4_details_base import _data, _post

    ev = Event.objects.create(title="Konzert", starts_at=timezone.now())
    _window(ev)
    data = _data("event", ev, **{**STALE_TAB, "ps_layout": "tabs", "title": "Konzert neu"})
    data["details_base"] = landing.fingerprint(ev)  # FB-33 стопка 20 E2: без него — отказ
    assert _post("event", ev, data).status_code == 302
    ev.refresh_from_db()
    assert ev.title == "Konzert neu", "форма события сохранилась"
    return ev


def _post_tour(user):
    from apps.events import landing
    from apps.events.models import Tour
    from apps.events.tests.test_fb33_e4_details_base import _data, _post

    tour = Tour.objects.create(title="Rheinsteig", slug=f"rhein-{uuid.uuid4().hex[:6]}")
    _window(tour)
    data = _data("tour", tour, **{**STALE_TAB, "ps_layout": "tabs", "title": "Rheinsteig neu"})
    data["details_base"] = landing.fingerprint(tour)  # FB-33 стопка 20 E2: без него — отказ
    assert _post("tour", tour, data).status_code == 302
    tour.refresh_from_db()
    assert tour.title == "Rheinsteig neu", "форма тура сохранилась"
    return tour


def _post_promo(user):
    from apps.promotions import views as promo_views
    from apps.promotions.tests.factories import PromotionFactory

    promo = PromotionFactory()
    _window(promo)
    data = {
        "title_de": "Neu A", "promo_type": "reservation", "max_per_customer": "1",
        "reservation_ttl_hours": "24", **STALE_TAB,
    }  # fmt: skip
    assert promo_views.promotion_edit(_req(user, "post", data=data), pk=promo.pk).status_code == 302
    promo.refresh_from_db()
    assert promo.title.get("de") == "Neu A", "форма акции сохранилась"
    return promo


FORMS = [
    pytest.param(_post_product, id="product"),
    pytest.param(_post_category, id="category"),
    pytest.param(_post_service, id="service"),
    pytest.param(_post_stay, id="stay"),
    pytest.param(_post_event, id="event"),
    pytest.param(_post_tour, id="tour"),
    pytest.param(_post_promo, id="promo"),
]


@pytest.mark.parametrize("post", FORMS)
def test_m6_form_save_never_writes_structure(post, user):
    """100: сохранение формы не трогает ни `structure`, ни старое `page_override` — поля
    снятой вкладки не читаются (§9.3)."""
    obj = post(user)
    assert _stored(obj) == (WINDOW, {})


def test_m6_tour_form_does_not_overwrite_sections_written_in_window(user):
    """100: разделы тура, сохранённые в окне «Seitenaufbau», пока форма тура открыта,
    форма тура не затирает (половина S14-E4-route-fp)."""
    tour = _post_tour(user)
    tour.refresh_from_db()
    assert tour.structure == WINDOW and tour.page_override == {}


# ───────── 101: вкладка снята, форма карточки сохраняется ─────────


def test_m6_tab_partial_has_no_callers():
    """101: у партиала вкладки и разбора её полей нет вызовов (codemap + grep `include`)."""
    tpl = [
        str(p.relative_to(ROOT))
        for p in (ROOT / "templates").rglob("*.html")
        if "tenant/_object_structure.html" in p.read_text(encoding="utf-8")
    ]
    py = [
        str(p.relative_to(ROOT))
        for p in (ROOT / "apps").rglob("*.py")
        if "/tests/" not in str(p)
        and re.search(
            r"object_structure\.(apply_post|from_post|panel)\(|page_override_present",
            p.read_text(encoding="utf-8"),
        )
    ]
    assert tpl == [] and py == []


def test_m6_catalog_forms_have_no_tab():
    """101 (часть M6c4): каталог — без вкладки, без сентинела и без разбора её полей."""
    form = (ROOT / "templates/catalog/product_form.html").read_text(encoding="utf-8")
    assert 'data-pf-tab="aufbau"' not in form and "tenant/_object_structure.html" not in form
    src = (ROOT / "apps/catalog/views.py").read_text(encoding="utf-8")
    assert "apply_post" not in src and "object_structure.panel(" not in src


def test_m6_card_style_still_saved(user):
    """101: «Kartenform» сохраняется формой; у категории — в строке «Seite im Shop»."""
    p = ProductFactory(name={"de": "Tee", "en": ""}, base_price="2.00")
    req = _req(user, "post", data={**PRODUCT_POST, "card_style": "compact"})
    assert views.product_edit(req, pk=p.pk).status_code == 302
    p.refresh_from_db()
    assert p.card_style == "compact"
    cat = CategoryFactory()
    data = {**CATEGORY_POST, "slug": cat.slug, "card_style": "compact"}
    assert views.category_edit(_req(user, "post", data=data), pk=cat.pk).status_code == 302
    cat.refresh_from_db()
    assert cat.card_style == "compact"
    html = _category_page(user, cat)
    assert 'name="card_style"' in _row(html), "у категории Kartenform — в строке «Seite im Shop»"
    assert html.count('name="card_style"') == 1, "одно поле (плитки)"
    # у товара Kartenform — в «Marketing» (решение 32): замок test_m6c4_1_product_page_row_in_basics


# ───────── 102: строка «Seite im Shop» ─────────


def _product_page(user, p, tenant=None) -> str:
    with override("de"):
        resp = views.product_edit(_req(user, tenant=tenant), pk=p.pk)
        assert resp.status_code == 200
        return resp.content.decode()


def _category_page(user, cat, tenant=None) -> str:
    with override("de"):
        resp = views.category_edit(_req(user, tenant=tenant), pk=cat.pk)
        assert resp.status_code == 200
        return resp.content.decode()


def _row(html: str) -> str:
    m = re.search(r"<fieldset[^>]*data-object-page-row.*?</fieldset>", html, re.S)
    assert m, "строки «Seite im Shop» нет"
    return m.group(0)


def _own(site, kind, obj, *rows):
    r = os_.ref(kind, obj)
    value = os_.candidate(site.site_config, r, obj)
    value["rows"] = [*value["rows"], *rows]
    full = {"v": 1, **value}
    type(obj)._base_manager.filter(pk=obj.pk).update(structure=full)
    obj.structure = full


def test_m6_page_row_fieldset_and_link_targets(user, site):
    """102: fieldset/legend, оба состояния, ссылка на страницу объекта в «Seitenaufbau»
    (≥ 44 px, под `data-ps-leave`); у категории — та же строка."""
    p = ProductFactory(name={"de": "Tee", "en": ""}, base_price="2.00")
    row = _row(_product_page(user, p, tenant=site))
    assert re.search(r"<legend[^>]*>\s*Seite im Shop\s*</legend>", row)
    assert "Wie alle Produktseiten" in row and "Im Seitenaufbau ansehen" in row
    code = os_.code_of(os_.ref("product", p), p)
    link = re.search(r"<a [^>]*href=\"([^\"]+)\"[^>]*>", row)
    assert link and f"seite={code}" in link.group(1).replace("%40", "@").replace("%3A", ":")
    assert "min-h-[44px]" in link.group(0) and "data-ps-leave=" in link.group(0)
    assert "Eigene Struktur" not in row

    own = ProductFactory(name={"de": "Brot", "en": ""}, base_price="3.00")
    _own(site, "product", own, text_block("o1", "Sauerteig"), text_block("o2", "Backstube"))
    row = _row(_product_page(user, own, tenant=site))
    assert "Eigene Struktur" in row and "2 Blöcke nur für diese Seite" in row
    assert "Im Seitenaufbau bearbeiten" in row and "Wie alle" not in row

    cat = CategoryFactory()
    row = _row(_category_page(user, cat, tenant=site))
    assert "<legend" in row and "Wie alle Kategorieseiten" in row
    code = os_.code_of(os_.ref("category", cat), cat)
    link = re.search(r"<a [^>]*href=\"([^\"]+)\"[^>]*>", row)
    assert link and f"seite={code}" in link.group(1).replace("%40", "@").replace("%3A", ":")


def test_m6_page_row_absent_for_new_object(user):
    """102 (Y-21): у нового объекта строки нет, «Kartenform» остаётся."""
    with override("de"):
        html = views.product_create(_req(user)).content.decode()
        cat = views.category_create(_req(user)).content.decode()
    for page in (html, cat):
        assert "data-object-page-row" not in page and "Seite im Shop" not in page
        assert 'name="card_style"' in page


def test_m6_page_row_on_service_stay_and_promo_forms(user):
    """102 (B2a): услуга, номер и акция — та же строка «Seite im Shop» без вкладки; «Kartenform»
    у услуги и акции — в строке, одним полем."""
    from apps.booking.models import Service
    from apps.booking.tests.test_video_service import _req as svc_req
    from apps.booking.views import services_view
    from apps.promotions import views as promo_views
    from apps.promotions.tests.factories import PromotionFactory
    from apps.stays import views as stay_views
    from apps.stays.models import StayUnit
    from apps.stays.tests.test_cabinet import _req as stay_req
    from apps.tenants.tests.factories import TenantFactory

    s = Service.objects.create(name="Schnitt")
    unit = StayUnit.objects.create(name="FeWo", price_cents=9000)
    promo = PromotionFactory()
    # ревью M6f1 (MEDIUM-2): ссылка строки — только при типе страницы у бизнеса (модули
    # «stays», «promotions» включены); запрос кабинета всегда несёт сайт
    site = TenantFactory.build(disabled_modules=[])
    stay_req_on = stay_req()
    stay_req_on.tenant = site
    with override("de"):
        pages = {
            "service": services_view(svc_req(), pk=s.pk).content.decode(),
            "stay": stay_views.units(stay_req_on, pk=unit.pk).content.decode(),
            "promo": promo_views.promotion_edit(
                _req(user, tenant=site), pk=promo.pk
            ).content.decode(),
        }
    like = {
        "service": "Wie alle Leistungsseiten",
        "stay": "Wie alle Zimmerseiten",
        "promo": "Wie alle Aktionsseiten",
    }
    for kind, html in pages.items():
        assert "data-object-structure-section" not in html and "data-svc-structure" not in html
        assert 'name="page_override_present"' not in html, kind
        row = _row(html)
        assert like[kind] in row and "Im Seitenaufbau ansehen" in row, kind
        if kind != "stay":
            assert 'name="card_style"' in row and html.count('name="card_style"') == 1, kind


# ───────── ревью M6c4 (сессия 18c) ─────────


def _staff(user):
    """Сотрудник команды (права решает подменённый `view_perms.allowed`, `rights`)."""
    from apps.core.models import Membership

    Membership.objects.create(user=user, role=Membership.ROLE_STAFF)
    return user


def test_m6_page_row_link_needs_site_and_kind_rights(user, site, monkeypatch):
    """sec M1: ссылка на «Seitenaufbau» — только с правом экрана (W/WE) и правом вида
    (`may_view`, тот же гейт, что у GET экрана); без права — строка с состоянием, без ссылки."""
    from apps.core.tests.test_fb33_m6a2_support import WEBSITE, rights

    p = ProductFactory(name={"de": "Tee", "en": ""}, base_price="2.00")
    staff = _staff(user)
    list_route = os_.KINDS["product"].list_route
    cases = [((WEBSITE, list_route), True), ((list_route,), False), ((WEBSITE,), False)]
    for granted, linked in cases:
        rights(monkeypatch, *granted)
        row = os_.page_row(_req(staff, tenant=site), "product", p)
        assert bool(row["url"]) is linked, granted
        assert row["like_all"], "состояние показывается и без ссылки"


def test_m6_page_row_link_described_by_state(user, site):
    """a11y: имя ссылки одинаково во всех формах — её описывает `<p>` состояния (id на
    странице один, цель существует); между «Eigene Struktur» и числом блоков — пауза «, »."""
    own = ProductFactory(name={"de": "Brot", "en": ""}, base_price="3.00")
    _own(site, "product", own, text_block("o1", "Sauerteig"))
    for html in (_product_page(user, own, tenant=site), _category_page(user, CategoryFactory())):
        row = _row(html)
        link = re.search(r"<a [^>]*>", row).group(0)
        ref = re.search(r'aria-describedby="([^"]+)"', link)
        assert ref, "ссылка описана состоянием"
        assert html.count(f'id="{ref.group(1)}"') == 1
        assert re.search(rf'<p [^>]*id="{ref.group(1)}"[^>]*data-page-row-state', row)
    row = _row(_product_page(user, own, tenant=site))
    assert re.search(r'<span aria-hidden="true">·</span>\s*<span class="sr-only">, </span>', row)


def test_m6_product_faq_saved_whatever_page_structure(user, site):
    """a11y (FAQ переехал в «Marketing»): форма товара пишет свои вопросы при любой структуре
    страницы — наследует или своя (сентинел `faq_present` в `data-product-faq`)."""
    from apps.core import object_faq

    plain = ProductFactory(name={"de": "Tee", "en": ""}, base_price="2.00")
    own = ProductFactory(name={"de": "Brot", "en": ""}, base_price="3.00")
    _own(site, "product", own, text_block("o1", "Sauerteig"))
    for p in (plain, own):
        html = _product_page(user, p, tenant=site)
        box = re.search(r"<div data-product-faq>.*?name=\"faq_present\"", html, re.S)
        assert box, "редактор вопросов в форме"
        data = {**PRODUCT_POST, "faq_present": "1", "faq_q_0": "Bio?", "faq_a_0": "Ja."}
        resp = views.product_edit(_req(user, "post", data=data, tenant=site), pk=p.pk)
        assert resp.status_code == 302
        p.refresh_from_db()
        assert [x["q"] for x in object_faq.items(p, "product")] == ["Bio?"]


def test_m6_foreign_card_style_not_saved(user):
    """Чужой `card_style` (тег, неизвестный ключ) у товара, услуги и акции не сохраняется."""
    from apps.booking.models import Service
    from apps.booking.tests.test_video_service import _req as svc_req
    from apps.booking.tests.test_video_service import _services_view
    from apps.promotions import views as promo_views
    from apps.promotions.tests.factories import PromotionFactory

    for bad in ("<script>alert(1)</script>", "nope"):
        p = ProductFactory(name={"de": "Tee", "en": ""}, base_price="2.00")
        views.product_edit(_req(user, "post", data={**PRODUCT_POST, "card_style": bad}), pk=p.pk)
        p.refresh_from_db()
        assert p.card_style == "", bad
        s = Service.objects.create(name="Schnitt")
        data = {"action": "update", "service": str(s.pk), "duration": "30", "price_eur": "10"}
        _services_view(svc_req("post", {**data, "card_style": bad}))
        s.refresh_from_db()
        assert s.card_style == "", bad
        promo = PromotionFactory()
        data = {
            "title_de": "A", "promo_type": "reservation", "max_per_customer": "1",
            "reservation_ttl_hours": "24", "card_style": bad,
        }  # fmt: skip
        promo_views.promotion_edit(_req(user, "post", data=data), pk=promo.pk)
        promo.refresh_from_db()
        assert promo.card_style == "", bad


def test_m6_category_long_slug_row_explains(user, site):
    """Категория со слишком длинным для «Seitenaufbau» слагом: ссылки нет — есть подсказка."""
    cat = CategoryFactory(slug="k" * 80)
    assert os_.code_of(os_.ref("category", cat), cat) == ""
    row = _row(_category_page(user, cat, tenant=site))
    assert "<a " not in row
    assert "Nach dem Speichern im Seitenaufbau bearbeiten." in row


# ───────── M6c4.1 (решения владельца 31–32, план §1) ─────────


def _panel(html: str, name: str) -> str:
    """Панель вкладки формы товара: от `data-pf-panel="<name>"` до следующей панели."""
    start = html.find(f'data-pf-panel="{name}"')
    assert start != -1, name
    end = html.find('data-pf-panel="', start + 1)
    return html[start : end if end != -1 else len(html)]


def _after_fieldset(html: str, marker: str) -> str:
    """Разметка после закрытия fieldset с `marker` — по счёту вложенных fieldset (стопка 20
    M7a, 18d-6: не первый `</fieldset>`)."""
    pos = html.rfind("<fieldset", 0, html.find(marker))
    assert pos != -1, marker
    depth = 0
    for m in re.finditer(r"<fieldset\b|</fieldset>", html[pos:]):
        depth += -1 if m.group().startswith("</") else 1
        if depth == 0:
            return html[pos + m.end() :]
    raise AssertionError(f"fieldset {marker} не закрыт")


def test_m6c4_1_product_page_row_in_basics(user, site):
    """32: строка «Seite im Shop» товара — внизу вкладки «Basics», не в «Marketing»;
    Kartenform и FAQ — в «Marketing», поле `card_style` на странице ровно одно."""
    p = ProductFactory(name={"de": "Tee", "en": ""}, base_price="2.00")
    html = _product_page(user, p, tenant=site)
    grund, markt = _panel(html, "grund"), _panel(html, "markt")
    assert "data-object-page-row" in grund and "data-object-page-row" not in markt
    assert html.count("data-object-page-row") == 1
    row = _row(html)
    assert 'name="card_style"' not in row
    assert 'name="card_style"' in markt and html.count('name="card_style"') == 1
    assert "data-product-faq" in markt
    # строка — последняя в «Basics»: после её fieldset (с вложенными) в панели нет полей формы
    after = _after_fieldset(grund, "data-object-page-row")
    assert "<input" not in after.split("<script", 1)[0]


def test_m6c4_1_leave_texts():
    """31: у «Gemeinsame Struktur bearbeiten» — честный вопрос (черновик остаётся);
    у строки «Seite im Shop» формы объекта — прежний (поля формы теряются)."""
    leave = r"data-ps-leave=\"\{% trans '([^']+)' %\}\""
    own = (ROOT / "templates/tenant/_schema_own.html").read_text(encoding="utf-8")
    row = (ROOT / "templates/tenant/_object_page_row.html").read_text(encoding="utf-8")
    assert re.findall(leave, own) == [
        "Nicht gespeicherte Änderungen bleiben als Entwurf erhalten und werden noch nicht "
        "veröffentlicht. Weiter?"
    ]
    assert re.findall(leave, row) == ["Ungespeicherte Änderungen gehen verloren."]

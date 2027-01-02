"""FB-34.50.4: страница услуги, запись и подтверждение устройства «Preisliste».

Показанное = записанное: время, длина, доплаты и сумма со страницы доходят до брони; отказ не
стирает набранное; без скрипта всё — ссылки и одна форма; чужие сайты живут как раньше."""

import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.http import QueryDict
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone, translation

from apps.booking import public_views as views
from apps.booking import services
from apps.booking.models import Booking, ClosedDate, Resource
from apps.booking.tests.test_e44b_variants_s2 import _variant
from apps.booking.tests.test_services import _aware, _resource, _rule, _service
from apps.core.models import Extra
from apps.tenants import sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _env(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    with translation.override("de"):
        yield


@pytest.fixture
def salon():
    tenant = TenantFactory(business_type="friseur", address="Kirchstraße 12")
    assert sitetemplates.apply_bundle(tenant, "salon_preise")
    tenant.refresh_from_db()
    return tenant


def _request(tenant, method="get", data=None):
    request = getattr(RequestFactory(), method)("/", data or {})
    SessionMiddleware(lambda r: None).process_request(request)
    request._messages = FallbackStorage(request)
    request.user = SimpleNamespace(is_authenticated=False)
    request.tenant = tenant
    return request


def _html(view, tenant, pk, **params):
    return view(_request(tenant, data=params), pk).content.decode()


def _master(name, **kwargs):
    return Resource.objects.create(name=name, type="staff", **kwargs)


def _day(n):
    return timezone.localdate() + timedelta(days=n)


def _hidden(html) -> dict:
    out = {}
    for tag in re.findall(r'<input type="hidden"[^>]*>', html):
        name = re.search(r'name="([^"]+)"', tag).group(1)
        value = re.search(r'value="([^"]*)"', tag)
        out.setdefault(name, []).append(value.group(1) if value else "")
    return out


def _href(html, ident) -> str:
    tag = re.search(rf'<a [^>]*id="{ident}"[^>]*>', html).group(0)
    return re.search(r'href="([^"]*)"', tag).group(1).replace("&amp;", "&")


def _follow(view, tenant, pk, href):
    path, _, query = href.partition("?")
    request = _request(tenant)
    request.GET = QueryDict(query)
    return path, view(request, pk).content.decode()


def test_service_page_length_extra_and_total(salon):
    _rule(_resource(), _day(1), "09:00", "17:00", 30)
    cut = _service(name="Schnitt", duration_minutes=45, price_cents=4200)
    long = _variant(cut, "Lang", 2000, 30)
    care = Extra.objects.create(label="Pflegekur", price_cents=1400, scope="booking")
    html = _html(views.service_detail, salon, cut.pk)
    assert "42 €" in html and "62 €" in html and "75 Min." in html
    path, html = _follow(views.service_detail, salon, cut.pk, _href(html, "sp-v-2"))
    assert path == reverse("storefront-service-detail", args=[cut.pk])
    _path, html = _follow(views.service_detail, salon, cut.pk, _href(html, f"sp-x-{care.pk}"))
    assert '<span class="sp-total-price">76 €' in html
    # кнопка несёт весь выбор на страницу записи
    book = re.search(r'<a href="([^"]+)" class="sp-button"', html).group(1).replace("&amp;", "&")
    path, html = _follow(views.service_slots, salon, cut.pk, book)
    assert path == reverse("storefront-service-slots", args=[cut.pk])
    sent = _hidden(html)
    assert sent["variante"] == [str(long.pk)] and sent["extra"] == [str(care.pk)]
    assert "76 €" in html and "Verbindlich" not in html


def test_shown_is_booked(salon):
    _rule(_resource(), _day(1), "09:00", "17:00", 30)
    cut = _service(name="Schnitt", duration_minutes=45, price_cents=4200)
    long = _variant(cut, "Lang", 2000, 30)
    care = Extra.objects.create(label="Pflegekur", price_cents=1400, scope="booking")
    slot = _aware(_day(1), 10).isoformat()
    html = _html(
        views.service_slots, salon, cut.pk, variante=str(long.pk), extra=str(care.pk), slot=slot,
        tag=_day(1).isoformat(),
    )  # fmt: skip
    data = {**_hidden(html), "name": "Katrin"}
    response = views.service_book(_request(salon, "post", data), cut.pk)
    booking = Booking.objects.get()
    assert response.url == reverse("storefront-termin-ok", args=[booking.reference_code])
    assert booking.start.isoformat() and timezone.localtime(booking.start).hour == 10
    assert booking.end - booking.start == timedelta(minutes=75)
    assert booking.total_cents == 7600 and "76 €" in html


def test_refusal_keeps_what_was_typed(salon):
    anna = _resource()
    _rule(anna, _day(1), "09:00", "12:00", 60)
    cut = _service(name="Schnitt", duration_minutes=60)
    slot = _aware(_day(1), 9)
    services.book(anna, start=slot, end=slot + timedelta(hours=1), name="Erste", service=cut)
    request = _request(
        salon,
        "post",
        {
            "start": slot.isoformat(),
            "name": "Katrin Vogel",
            "phone": "0151 555",
            "email": "k@example.com",
            "note": "nur 3 cm",
            "marketing": "on",
        },
    )
    response = views.service_book(request, cut.pk)
    html = response.content.decode()
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert Booking.objects.count() == 1
    for typed in ("Katrin Vogel", "0151 555", "k@example.com", "nur 3 cm"):
        assert typed in html
    assert 'value="on" class="mt-0.5 rounded border-gray-300" checked' in html
    # каждое сообщение объявляется, а рамка с фокусом названа
    assert '<p role="alert">' in html and 'role="group" aria-label="' in html
    # другое время не подставлено молча: без выбора отправить нельзя
    assert "nicht mehr frei" in html
    assert "start" not in _hidden(html) and 'type="submit" class="sp-button"' not in html
    # личных данных нет ни в одной ссылке; ссылки ведут на страницу записи, а не на адрес формы
    links = re.findall(r'<a href="([^"]*)" (?:data-sp-go|id="sp-)', html)
    assert links and all("Vogel" not in x and "example" not in x for x in links)
    assert all(x.startswith(reverse("storefront-service-slots", args=[cut.pk])) for x in links)


def test_masters_days_and_day_parts(salon):
    mara = _master("Mara", title="Schnitt")
    jonas = _master("Jonas", title="Bart")
    away = _master("Elif", title="Farbe", bookable_online=False)
    _rule(mara, _day(1), "09:00", "11:00", 60)
    _rule(jonas, _day(2), "13:00", "18:00", 60)
    _rule(away, _day(1), "15:00", "16:00", 60)
    ClosedDate.objects.create(date=_day(9))
    cut = _service(name="Schnitt", duration_minutes=60)
    html = _html(views.service_slots, salon, cut.pk)
    assert "Mara" in html and "Jonas" in html and "Elif" not in html
    assert ">zuerst frei<" in html and html.count("Nichts frei.") == 2
    _path, html = _follow(views.service_slots, salon, cut.pk, _href(html, "sp-r-2"))
    assert _hidden(html)["resource"] == [str(jonas.pk)]
    assert 'id="sp-t-1300"' in html and 'id="sp-t-1700"' in html and "sp-t-0900" not in html
    assert ">zuerst frei<" not in html


def test_choice_part_has_no_personal_fields(salon):
    _rule(_resource(), _day(1), "09:00", "12:00", 60)
    cut = _service(name="Schnitt", duration_minutes=60)
    part = _html(views.service_slots, salon, cut.pk, box="1")
    assert 'data-sp-part="wahl"' in part and 'data-sp-part="besuch"' in part
    assert 'name="email"' not in part and "<html" not in part


def test_nothing_online_leaves_no_form(salon):
    _rule(_resource(bookable_online=False), _day(1))
    cut = _service(name="Schnitt")
    for view in (views.service_detail, views.service_slots):
        html = _html(view, salon, cut.pk)
        assert "nicht buchbar" in html and 'name="start"' not in html


def test_confirmation_and_calendar(salon):
    anna = _master("Mara", title="Schnitt")
    cut = _service(name="Schnitt, Wäsche", duration_minutes=60, price_cents=4200)
    start = _aware(_day(1), 9)
    booking = services.book(
        anna,
        start=start,
        end=start + timedelta(hours=1),
        name="Katrin Vogel",
        email="k@example.com",
        service=cut,
        price_cents=4200,
        auto_confirm=True,
    )
    html = views.termin_confirmation(_request(salon), booking.reference_code).content.decode()
    assert "Bis morgen um 09:00 Uhr" in html and "Mara" in html and "42 €" in html
    # короткий код можно подобрать: личного и ссылки управления на странице нет
    assert "Vogel" not in html and "k@example" not in html and "/termin/verwalten/" not in html
    response = views.termin_ics(_request(salon), booking.reference_code)
    body = response.content.decode()
    assert "SUMMARY:Schnitt\\, Wäsche" in body and "DTSTART:" in body and "Vogel" not in body
    Booking.objects.update(status="cancelled")
    html = views.termin_confirmation(_request(salon), booking.reference_code).content.decode()
    assert "abgesagt" in html and "termin.ics" not in html


def test_other_sites_and_the_widget_keep_the_old_page(salon):
    _rule(_resource(), _day(1))
    cut = _service(name="Schnitt")
    plain = TenantFactory(business_type="friseur")
    old = _html(views.service_slots, plain, cut.pk)
    assert 'id="svc-box"' in old and "sp-page" not in old
    assert 'id="svc-box"' in _html(views.service_slots, salon, cut.pk, embed="1")
    slot = _aware(_day(5), 9).isoformat()
    response = views.service_book(_request(plain, "post", {"start": slot, "name": "x"}), cut.pk)
    assert response.status_code == 302


@pytest.mark.parametrize("own", [True, False])
def test_total_with_extras_is_a_number_in_german(salon, own):
    """`firstof` превращал число в строку, и итог печатался пустым («Summe:  €»)."""
    tenant = salon if own else TenantFactory(business_type="friseur")
    start = _aware(_day(1), 9)
    booking = services.book(
        _resource(),
        start=start,
        end=start + timedelta(hours=1),
        name="x",
        service=_service(price_cents=4200),
        price_cents=4200,
        extras=[{"label": "Kur", "price_cents": 1450}],
    )
    html = views.termin_confirmation(_request(tenant), booking.reference_code).content.decode()
    assert "56,50 €" in html


def test_contact_fields_wait_even_when_a_master_has_no_time(salon):
    """Ревью (HIGH): выбор другого мастера приносил кнопку, а полей имени на странице не было."""
    free, busy = _master("Anna", title="Schnitt"), _master("Berta", title="Farbe")
    _rule(free, _day(1), "09:00", "12:00", 60)
    cut = _service(name="Schnitt", duration_minutes=60)
    html = _html(views.service_slots, salon, cut.pk, resource=str(busy.pk))
    assert "sp-none" in html and 'name="name"' in html and 'name="start"' not in html


def test_price_and_deposit_are_for_everyone(salon):
    """Ревью (HIGH): предоплата считалась от цены за одного и до акции."""
    salon.payments_enabled = True
    _rule(_resource(capacity=5), _day(1), "09:00", "12:00", 60)
    cut = _service(price_cents=3000, deposit_cents=5000, pricing_mode="per_person")
    care = Extra.objects.create(label="Tee", price_cents=500, scope="booking")
    html = _html(views.service_slots, salon, cut.pk, personen="2", extra=str(care.pk))
    assert "65 €" in html and "50,00 €" in html
    assert _hidden(html)["personen"] == ["2"]
    path, html = _follow(views.service_slots, salon, cut.pk, _href(html, "sp-minus"))
    assert "35 €" in html and "30,00 €" in html


def test_master_switched_off_meanwhile_is_not_replaced_silently(salon):
    anna, berta = _master("Anna", title="Schnitt"), _master("Berta", title="Farbe")
    for m in (anna, berta):
        _rule(m, _day(1), "09:00", "12:00", 60)
    cut = _service(name="Schnitt", duration_minutes=60)
    Resource.objects.filter(pk=anna.pk).update(is_active=False)
    data = {"start": _aware(_day(1), 9).isoformat(), "name": "Vogel", "resource": str(anna.pk)}
    html = views.service_book(_request(salon, "post", data), cut.pk).content.decode()
    assert not Booking.objects.exists() and "Bitte wählen Sie neu" in html and "Vogel" in html
    # и по ссылке: сказано, что выбран не тот, кого просили
    assert "gewünschte Person" in _html(views.service_slots, salon, cut.pk, resource=str(anna.pk))


def test_other_refusals_keep_the_form(salon):
    _rule(_resource(), _day(1), "09:00", "12:00", 60)
    cut = _service(name="Schnitt", duration_minutes=60, price_cents=4200)
    long = _variant(cut, "Lang", 2000, 0)
    data = {"start": _aware(_day(1), 10).isoformat(), "name": "Vogel", "voucher_code": "FALSCH"}
    html = views.service_book(_request(salon, "post", data), cut.pk).content.decode()
    assert "FALSCH" in html and _hidden(html)["start"] == [data["start"]]
    type(long).objects.update(is_active=False)
    data = {**data, "voucher_code": "", "variante": str(long.pk)}
    html = views.service_book(_request(salon, "post", data), cut.pk).content.decode()
    assert "Vogel" in html and str(long.pk) not in html and _hidden(html)["start"]
    assert not Booking.objects.exists()


def test_queries_do_not_grow_with_variants_and_extras(salon):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    _rule(_resource(), _day(1), "09:00", "12:00", 60)
    cut = _service(name="Schnitt")

    def count():
        with CaptureQueriesContext(
            connection,
        ) as ctx:
            _html(views.service_slots, salon, cut.pk)
            _html(views.service_detail, salon, cut.pk)
        return len(ctx)

    _variant(cut, "A", 100, 0)
    Extra.objects.create(label="E", price_cents=1, scope="booking")
    count()
    before = count()
    for n in range(4):
        _variant(cut, f"V{n}", 100, 0)
        Extra.objects.create(label=f"E{n}", price_cents=1, scope="booking")
    assert count() <= before


def test_too_many_requests_say_so(salon, monkeypatch):
    from apps.booking import salon_start

    monkeypatch.setattr(salon_start, "times_allowed", lambda request, picked=None: False)
    monkeypatch.setattr(views.readiness, "sell_allowed", lambda tenant, key: True)
    _rule(_resource(), _day(1))
    html = _html(views.service_slots, salon, _service().pk)
    assert "in einer Minute" in html and "kein Termin frei" not in html

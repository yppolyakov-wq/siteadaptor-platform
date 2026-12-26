"""FB-34.50.3: «Wann passt es?» — дни и времена в «Ihr Besuch».

Эталон — страница времени (`availability.service_slots`): предложенное здесь обязано там быть,
а цена — совпасть с тем, что спишет `service_book`."""

import re
from datetime import timedelta
from decimal import Decimal
from unittest import mock

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone, translation

from apps.booking import availability, free_days
from apps.booking.models import Booking, ClosedDate
from apps.booking.tests.test_e44b_variants_s2 import _variant
from apps.booking.tests.test_fb34_50_price_menu import _href, _html, _row, _season, _visit
from apps.booking.tests.test_fb34_next_free import _busy, _salon
from apps.booking.tests.test_services import _aware, _resource, _rule, _service
from apps.promotions.tests.factories import PromotionFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _env(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    with translation.override("de"):
        yield


def _day(n):
    return timezone.localdate() + timedelta(days=n)


def test_same_starts_as_the_time_page():
    from apps.booking.models import Service

    _salon()
    first, last = _day(0), _day(20)
    for service in Service.objects.filter(is_active=True):
        for minutes in (None, 90):
            found = availability.service_days(service, first, last, duration_minutes=minutes)
            assert len(found) == 21
            for day, info in found.items():
                slow = availability.service_slots(service, day, duration_minutes=minutes)
                assert info["starts"] == slow, (service.name, day)
                assert (info["state"] == "free") == bool(slow)


def test_every_empty_day_says_why():
    anna = _resource()
    _rule(anna, _day(1), "09:00", "10:00")
    _rule(anna, _day(2), "09:00", "10:00")
    _rule(anna, _day(3), "09:00", "10:00")
    cut = _service(duration_minutes=60, min_lead_minutes=0)
    _busy(anna, _aware(_day(1), 9))
    ClosedDate.objects.create(resource=anna, date=_day(2))

    def state(n, **kw):
        return availability.service_days(cut, _day(n), _day(n), **kw)[_day(n)]["state"]

    assert state(1) == "full"
    assert state(2) == "closed"  # закрыто, а не «voll»
    assert state(3) == "free"
    assert state(3, duration_minutes=90) == "short"
    assert state(4) == "closed"
    cut.min_lead_minutes = 60 * 24 * 5
    assert state(3) == "early"


def test_two_masters_do_not_double_the_times():
    for _i in range(2):
        _rule(_resource(), _day(1), "09:00", "11:00", 60)
    found = free_days.choice(_service(duration_minutes=60), 60)
    assert [t.strftime("%H") for t in map(timezone.localtime, found["times"])] == ["09", "10"]
    assert found["days"][0]["free"] == 2


def test_days_come_in_fives_and_bad_input_falls_back():
    anna = _resource()
    for n in range(1, 8):
        _rule(anna, _day(n))
    cut = _service(duration_minutes=60)
    found = free_days.choice(cut, 60)
    assert len(found["days"]) == 5 and found["day"] == found["days"][0]["day"]
    # выбор дня внутри пятёрки строку не двигает
    third = found["days"][2]["day"]
    again = free_days.choice(cut, 60, day=third.isoformat())
    assert [d["day"] for d in again["days"]] == [d["day"] for d in found["days"]]
    assert again["day"] == third
    # дальше — следующая пятёрка, из неё есть дорога назад
    later = free_days.choice(cut, 60, day=found["later"].isoformat())
    assert later["days"][0]["day"] == found["later"] and not later["from_start"]
    assert found["from_start"]
    # мусор, прошлое, далёкое будущее и чужое время — не ошибка
    for day, slot in (
        ("x", "y"),
        ("2001-01-01", "2001-01-01T09:00:00+01:00"),
        ("9999-12-31", ""),
        ("", "2026-01-01T09:00:00"),
        ("0001-01-01", "0001-01-01T00:00:00+14:00"),
    ):
        got = free_days.choice(cut, 60, day=day, slot=slot)
        assert got["slot"] == got["times"][0]


def test_fully_booked_fortnight_jumps_to_the_first_free_day():
    anna = _resource()
    _rule(anna, _day(1), "09:00", "10:00")
    cut = _service(duration_minutes=60)
    for n in (1, 8, 15):
        _busy(anna, _aware(_day(n), 9))
    found = free_days.choice(cut, 60)
    assert found["day"] == _day(22)
    Booking.objects.all().delete()
    ClosedDate.objects.bulk_create(ClosedDate(date=_day(n)) for n in range(0, 61))
    assert free_days.choice(cut, 60) is None


def test_panel_leads_to_the_chosen_time():
    anna = _resource()
    for n in range(1, 7):  # сегодня без часов: иначе ответ зависит от часа прогона
        _rule(anna, _day(n))
    cut = _service(name="Schneiden", duration_minutes=60, price_cents=5200)
    html = _html({"leistung": str(cut.pk)})
    part, text = _visit(html)
    slot = free_days.choice(cut, 60)["slot"]
    assert "um 09:00 Uhr buchen" in text and "Fertig um 10:00 Uhr." in text
    from urllib.parse import parse_qs, urlsplit

    book = re.search(r'href="([^"]+)" class="sp-button"', part).group(1).replace("&amp;", "&")
    assert urlsplit(book).path == reverse("storefront-service-slots", args=[cut.pk])
    assert parse_qs(urlsplit(book).query) == {
        "tag": [timezone.localtime(slot).date().isoformat()],
        "slot": [slot.isoformat()],
    }
    # страница времени открывает по этой ссылке уже форму записи на этот час
    from types import SimpleNamespace

    from django.contrib.sessions.middleware import SessionMiddleware
    from django.test import RequestFactory

    from apps.booking import public_views
    from apps.tenants.tests.factories import TenantFactory

    request = RequestFactory().get(book)
    SessionMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=False)
    request.tenant = TenantFactory.build(schema_name="salon", business_type="friseur")
    page = public_views.service_slots(request, cut.pk).content.decode()
    assert f'value="{slot.isoformat()}"' in page


def test_other_length_drops_the_old_time():
    _rule(_resource(), _day(1))
    cut = _service(name="Schneiden", duration_minutes=60, price_cents=5200)
    lang = _variant(cut, "Lang", price=8000, minutes=90)
    html = _html({"leistung": str(cut.pk), "slot": _aware(_day(1), 11).isoformat()})
    hrefs = re.findall(r'href="([^"]+)" data-sp-go id="sp-o-', html)
    assert hrefs and all("slot" not in h for h in hrefs)
    assert any(str(lang.pk) in h for h in hrefs)


def test_price_follows_the_chosen_day():
    anna = _resource()
    for n in range(1, 8):
        _rule(anna, _day(n))
    cut = _service(name="Schneiden", price_cents=5200)
    dye = _service(name="Farbe", price_cents=4000)
    _season(cut, start=_day(3), price=7000, label="")
    _season(dye, start=_day(3), price=6000, label="")
    base = {"leistung": str(cut.pk)}
    assert "52 €" in _visit(_html({**base, "tag": _day(2).isoformat()}))[1]
    html = _html({**base, "tag": _day(3).isoformat()})
    assert "70 €" in _visit(html)[1] and "52 €" not in _visit(html)[1]
    assert "Preis für den" in _visit(html)[1]
    # и строки прайса — на тот же день, иначе рядом стояли бы два правила
    assert "60 €" in _row(html, dye) and "70 €" in _row(html, cut)


def test_action_price_is_the_one_that_gets_booked():
    _rule(_resource(), _day(1))
    cut = _service(name="Schneiden", price_cents=5200)
    PromotionFactory(service=cut, price_override=Decimal("39.00"), status="active")
    html = _html({"leistung": str(cut.pk)})
    text = _visit(html)[1]
    assert "Statt 52 €" in text and "39 €" in text
    assert "Statt 52 €" in _row(html, cut)


def test_nothing_free_and_closed_till_do_not_promise_a_time():
    cut = _service(name="Schneiden")
    _rule(_resource(), _day(1))
    ClosedDate.objects.bulk_create(ClosedDate(date=_day(n)) for n in range(0, 61))
    text = _visit(_html({"leistung": str(cut.pk)}))[1]
    assert "Online ist gerade kein Termin frei" in text and "Termin wählen" in text
    ClosedDate.objects.all().delete()
    with mock.patch("apps.core.readiness.sell_allowed", return_value=False):
        text = _visit(_html({"leistung": str(cut.pk)}))[1]
    assert "Wann passt es?" not in text and "Online ist" not in text


def test_reading_a_fortnight_costs_the_same_for_any_team():
    cut = _service()

    def count():
        with CaptureQueriesContext(connection) as seen:
            free_days.choice(cut, 60)
        return len(seen)

    def hire(n):
        for _i in range(n):
            r = _resource()
            for d in range(1, 8):
                _rule(r, _day(d))

    hire(1)
    few = count()
    hire(4)
    assert count() == few


def test_day_links_keep_the_rest_of_the_choice():
    anna = _resource()
    for n in range(1, 8):
        _rule(anna, _day(n))
    cut = _service(name="Schneiden")
    html = _html({"leistung": str(cut.pk), "q": "schn", "tag": _day(2).isoformat()})
    href = _href(html, f"sp-d-{_day(3).isoformat()}")
    assert "q=schn" in href and f"leistung={cut.pk}" in href and f"tag={_day(3)}" in href


def test_too_many_requests_still_get_the_page_but_no_times(monkeypatch):
    from apps.booking import salon_start

    monkeypatch.setattr(salon_start, "TIMES_LIMIT", 1)
    monkeypatch.setattr(salon_start.ratelimit, "client_ip", lambda r: "203.0.113.77")
    _rule(_resource(), _day(1))
    cut = _service(name="Schneiden")
    params = {"leistung": str(cut.pk)}
    assert "Wann passt es?" in _html(params)
    assert "Wann passt es?" not in _html(params) and "Termin wählen" in _html(params)


def test_later_days_are_reachable_behind_a_busy_gap():
    """Ревью: отпуск во вторую неделю возвращал «Spätere Tage» к началу."""
    anna = _resource()
    for n in range(1, 8):
        _rule(anna, _day(n))
    cut = _service(duration_minutes=60)
    ClosedDate.objects.bulk_create(ClosedDate(date=_day(n)) for n in range(7, 20))
    first = free_days.choice(cut, 60)
    later = free_days.choice(cut, 60, day=first["later"].isoformat())
    if later["day"] < _day(20):  # второй пятёркой — остаток недели до отпуска
        later = free_days.choice(cut, 60, day=later["later"].isoformat())
    assert later["day"] == _day(20)
    # за последним свободным днём — он сам, и дальше не зовём
    ClosedDate.objects.bulk_create(ClosedDate(date=_day(n)) for n in range(21, 70))
    end = free_days.choice(cut, 60, day=_day(25).isoformat())
    assert end["day"] == _day(20) and end["later"] is None


def test_place_taken_meanwhile_is_not_an_error(monkeypatch):
    _rule(_resource(), _day(1))
    cut = _service(duration_minutes=60)
    monkeypatch.setattr(availability._Board, "starts", lambda self, job, day: [])
    assert free_days.choice(cut, 60) is None


def test_same_moment_in_another_zone_becomes_the_page_time():
    from datetime import UTC

    _rule(_resource(), _day(1))
    slot = _aware(_day(1), 11)
    found = free_days.choice(
        _service(duration_minutes=60), 60, slot=slot.astimezone(UTC).isoformat()
    )
    assert found["slot"].isoformat() == slot.isoformat()


def test_master_who_works_only_in_the_salon_is_not_offered():
    _rule(_resource(bookable_online=False), _day(1))
    cut = _service(duration_minutes=60)
    assert free_days.choice(cut, 60) is None
    _rule(_resource(), _day(2))
    assert free_days.choice(cut, 60)["day"] == _day(2)

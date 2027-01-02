"""FB-34.70.2: афиша — неделя, сильный вечер, лист месяца; время по Берлину, запросы не растут."""

from datetime import date, datetime
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from django.core.cache import cache
from django.db import connection, connections
from django.test.utils import CaptureQueriesContext
from django.utils import translation

from apps.booking.models import ClosedDate
from apps.events import public_views, schedule
from apps.events.models import Event
from apps.events.services import book_ticket
from apps.orders.tests.test_fb34_theke_checkout import _call
from apps.tenants import sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db
BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2027, 3, 9, 12, 0, tzinfo=BERLIN)  # вторник
GENRES = {"event_genres": [{"key": "Musik", "label": "Musik", "color": "blau", "home": True}]}
PHOTO = [{"id": "a", "url": "/static/a.webp", "is_primary": True}]


def _at(month, day, hour=20, minute=0, year=2027):
    return datetime(year, month, day, hour, minute, tzinfo=BERLIN)


def _event(title, starts_at, **kw):
    kw = {"status": Event.STATUS_PUBLISHED, "price_cents": 1800, "category": "Musik", **kw}
    return Event.objects.create(title=title, starts_at=starts_at, **kw)


@pytest.fixture
def house(monkeypatch, settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    cache.clear()
    tenant = TenantFactory(business_type="events")
    sitetemplates.apply_bundle(tenant, "spielplan")
    type(tenant).objects.filter(pk=tenant.pk).update(site_config={**tenant.site_config, **GENRES})
    tenant.refresh_from_db()
    monkeypatch.setattr(connections["default"], "tenant", tenant)
    with mock.patch("django.utils.timezone.now", return_value=NOW), translation.override("de"):
        yield tenant
    connection.set_schema_to_public()


def _names(rows):
    return [e.title for e in rows]


def _sheet(tenant, raw="", **kw):
    return schedule.month(GENRES, tenant, raw, **kw)


def _month_html(tenant, **get):
    def view(request):
        request.GET = get
        return public_views.veranstaltung_index(request)

    return _call(view, tenant)[1].content.decode()


def test_week_is_seven_berlin_days(house):
    _event("war schon", _at(3, 9, 11))
    _event("Mitternacht davor", _at(3, 15, 23, 59))
    _event("Mitternacht danach", _at(3, 16, 0, 0))
    found = schedule.week(GENRES)
    assert _names(found["rows"]) == ["Mitternacht davor"] and found["this_week"]


def test_quiet_week_shows_the_next_evenings_and_says_so(house):
    assert schedule.week(GENRES)["rows"] == []
    for day in range(1, 9):
        _event(f"April {day}", _at(4, day))
    found = schedule.week(GENRES)
    assert len(found["rows"]) == schedule.NEXT_ROWS and not found["this_week"]
    assert found["month"] == date(2027, 4, 1)


def test_strong_evening_has_a_photo_and_free_seats(house):
    _event("ohne Foto", _at(3, 10))
    full = _event("voll", _at(3, 11), images=PHOTO, capacity=1)
    book_ticket(full, name="A", email="a@example.com", quantity=1, auto_confirm=True)
    _event("stark", _at(3, 12), images=PHOTO)
    _event("später", _at(3, 13), images=PHOTO)
    found = schedule.week(GENRES)
    assert found["strong"].title == "stark"
    assert [getattr(e, "strong", False) for e in found["rows"]].count(True) == 1
    assert found["rows"][1].full


def test_month_sheet_keeps_summer_time(house):
    """28 марта 2027 часы переводят: 20:00 остаётся 20:00, вечер — в своём дне."""
    _event("vor der Umstellung", _at(3, 27))
    _event("nach der Umstellung", _at(3, 28))
    _event("letzte Minute", _at(3, 31, 23, 59))
    sheet = _sheet(house, "2027-03")
    days = {c["day"]: _names(c["events"]) for line in sheet["weeks"] for c in line if c}
    assert days[27] == ["vor der Umstellung"] and days[28] == ["nach der Umstellung"]
    assert days[31] == ["letzte Minute"]
    assert {e.local.hour for e in sheet["rows"]} == {20, 23}


@pytest.mark.parametrize("raw", ["", "2027-02", "1999-01", "2031-01", "2027-13", "x", "2027-3-1"])
def test_foreign_month_goes_to_the_nearest_with_evenings(house, raw):
    _event("Mai", _at(5, 2))
    assert _sheet(house, raw)["first"] == date(2027, 5, 1)


def test_month_arrows_stop_at_the_edges(house):
    _event("März", _at(3, 20))
    sheet = _sheet(house, "2027-03")
    assert sheet["prev"] is None and sheet["next"] is None
    _event("Mai", _at(5, 2))
    sheet = _sheet(house, "2027-03")
    assert sheet["next"] == date(2027, 4, 1) and _names(sheet["later"]) == ["Mai"]
    assert _sheet(house, "2027-04")["prev"] == date(2027, 3, 1)


def test_genre_pales_the_others_but_hides_nothing(house):
    _event("Konzert", _at(3, 10))
    _event("Lesung", _at(3, 12), category="Wort")
    sheet = _sheet(house, "2027-03", raw_genre="musik")
    assert [(e.title, e.pale) for e in sheet["rows"]] == [("Konzert", False), ("Lesung", True)]
    assert sheet["bright"] == 1
    empty = _sheet(house, "2027-03", raw_genre="Zirkus")  # жанр без вечеров: сказано, не «Alles»
    assert empty["bright"] == 0 and empty["chosen"]["key"] == "Zirkus"
    weekend = _sheet(house, "2027-03", weekend=True)
    assert [e.pale for e in weekend["rows"]] == [True, False]
    html = _month_html(house, monat="2027-03", cat="Musik")
    assert html.count("sp-pale") == 2 and "1 Abend passt" in html  # лист и список телефона


def test_closed_days_name_their_reason(house, monkeypatch):
    monkeypatch.setattr("apps.core.closures._own_schema", lambda tenant=None: True)
    _event("Abend", _at(3, 10))
    ClosedDate.objects.create(resource=None, date=date(2027, 3, 26), reason="Karfreitag")
    html = _month_html(house, monat="2027-03")
    assert "Karfreitag, geschlossen" in html and "26. März (Karfreitag)" in html


def test_every_date_of_a_series_has_its_own_row(house):
    from uuid import uuid4

    series = uuid4()
    for day in (10, 11, 12):
        _event("Kurs", _at(3, day), series_id=series)
    assert len(schedule.week(GENRES)["rows"]) == 3


def _queries(read):
    with CaptureQueriesContext(
        connection,
    ) as seen:
        read()
    return len(seen)


def test_queries_do_not_grow_with_evenings(house):
    tiers = [{"label": "Erwachsene", "price_cents": 1800, "capacity": 5}]
    for hour in range(13, 16):
        _event(f"a{hour}", _at(3, 10, hour), capacity=9, tiers=tiers)
    _month_html(house)
    few = (_queries(lambda: schedule.week(GENRES)), _queries(lambda: _month_html(house)))
    for day in range(11, 31):
        _event(f"b{day}", _at(3, day), capacity=9, tiers=tiers)
    many = (_queries(lambda: schedule.week(GENRES)), _queries(lambda: _month_html(house)))
    assert many == few


def test_price_of_the_cheapest_ticket_still_on_sale(house):
    tiers = [
        {"label": "früh", "price_cents": 900, "capacity": 1},
        {"label": "A", "price_cents": 1850},
    ]
    event = _event("Abend", _at(3, 10), tiers=tiers)
    (row,) = schedule.week(GENRES)["rows"]
    assert (row.price_from, row.price_varies) == (9, True)
    book_ticket(
        event, name="A", email="a@example.com", quantity=1, auto_confirm=True, tier_label="früh"
    )
    (row,) = schedule.week(GENRES)["rows"]
    assert (str(row.price_from), row.price_varies) == ("18.5", False)


def test_steps_split_name_and_detail():
    steps = schedule.evening([{"lead": "19:00", "body": "Einlass: Kasse öffnet"}])
    assert steps == [{"lead": "19:00", "name": "Einlass", "text": "Kasse öffnet"}]
    assert schedule.evening([{"lead": "", "body": "ohne Zeit"}])[0]["text"] == ""


def test_siblings_share_the_genre(house):
    one = _event("eins", _at(3, 10))
    _event("zwei", _at(3, 20), category="musik")
    _event("drei", _at(3, 21))
    _event("Lesung", _at(3, 22), category="Wort")
    assert _names(schedule.siblings(one, GENRES)) == ["zwei", "drei"]
    assert schedule.siblings(_event("ohne", _at(3, 23), category=""), GENRES) == []


def test_day_and_month_in_the_guests_language():
    from apps.tenants.templatetags.siteui import day_month

    words = {"de": "12. März", "en": "12 March", "ru": "12 марта", "uk": "12 березня"}
    for lang, text in words.items():
        with translation.override(lang):
            assert day_month(date(2027, 3, 12)) == text

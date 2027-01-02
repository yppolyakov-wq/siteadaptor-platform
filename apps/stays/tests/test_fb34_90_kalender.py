"""FB-34.90.3: календарь всего дома и главная «Direkt buchen»."""

import re
import uuid
from datetime import timedelta
from html import unescape

import pytest
from django.core.cache import cache
from django.db import connection
from django.http import Http404
from django.test.utils import CaptureQueriesContext
from django.utils import timezone, translation

from apps.promotions import public_views as home_views
from apps.stays import house_calendar, offers, public_views, services
from apps.stays.models import NightRate, RatePlan, StaySettings, StayUnit, UnitBlock
from apps.stays.tests.test_public import _req
from apps.tenants import sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

KEY = "hotel_direkt"
TODAY = timezone.localdate()
D0 = TODAY + timedelta(days=40)


@pytest.fixture(autouse=True)
def _env(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    cache.clear()
    with translation.override("de"):
        yield


@pytest.fixture
def hotel():
    tenant = TenantFactory(business_type="hotel", name="Hotel Immergrün")
    sitetemplates.apply_bundle(tenant, KEY)
    tenant.save()
    return tenant


def _unit(name="", **kw):
    data = {"price_cents": 10000, "max_guests": 2, "quantity": 2, **kw}
    return StayUnit.objects.create(name=name or f"Zimmer {uuid.uuid4().hex[:6]}", **data)


def _day(n):
    return D0 + timedelta(days=n)


def _block(unit, first, last, times=None):
    for _ in range(times or unit.quantity):
        UnitBlock.objects.create(unit=unit, start_date=_day(first), end_date=_day(last))


def _states(units, count=10, **kw):
    return [
        row["cents"] if row["cents"] is not None else row["state"]
        for row in house_calendar.house_days(units, D0, count, **kw)
    ]


def _rule(**kw):
    s = StaySettings.load()
    s.restriction_rules = [{"min_nights": 0, "max_nights": 0, **kw}]
    s.save()


# --- календарь ------------------------------------------------------------------


def test_day_shows_the_cheapest_room_that_can_be_bought():
    cheap, dear = _unit(price_cents=9000), _unit(price_cents=14000)
    _block(cheap, 2, 3)
    assert _states([cheap, dear], 5) == [9000, 9000, 14000, 14000, 9000]
    _block(dear, 3, 3)
    assert _states([cheap, dear], 5) == [9000, 9000, 14000, "full", 9000]


def test_tariff_discount_lowers_the_night_like_the_booking_does():
    unit = _unit(weekend_price_cents=12000)
    RatePlan.objects.create(name="Spar", percent_adjust=-10)
    RatePlan.objects.create(name="Flex")
    for offset, cents in enumerate(_states([unit], 7)):
        booking = services.book_stay(
            unit,
            arrival=_day(offset),
            departure=_day(offset + 1),
            name="A",
            email="a@example.com",
            rate_plan=RatePlan.objects.get(name="Spar"),
        )
        assert cents == booking.total_cents
        booking.delete()


def test_too_small_room_lends_no_price():
    small, big = _unit(price_cents=5000), _unit(price_cents=15000, max_guests=4)
    assert _states([small, big], 2, guests=3) == [15000, 15000]
    assert _states([small], 2, guests=3) == ["closed", "closed"]
    assert _states([small], 2, guests=3, rooms=2) == [5000, 5000]


def test_gap_shorter_than_the_minimum_stay_is_not_sold():
    unit = _unit(min_nights=3)
    _block(unit, 2, 2)
    _block(unit, 5, 5)
    assert _states([unit], 7) == [10000, 10000, "full", "closed", "closed", "full", 10000]


@pytest.mark.parametrize("seed", range(6))
def test_calendar_agrees_with_what_the_search_sells(seed):
    """Сверка перебором: у дня есть цена ровно тогда, когда есть проживание с этой ночью."""
    import random

    rnd = random.Random(seed)
    unit = _unit(min_nights=rnd.choice([1, 2, 3]))
    for first in rnd.sample(range(0, 16), 3):
        _block(unit, first, first)
    for n in rnd.sample(range(0, 16), 6):
        kind = rnd.choice(["stop_sell", "no_checkin", "no_checkout", "min_nights"])
        NightRate.objects.create(
            unit=unit, day=_day(n), **{kind: 4 if kind == "min_nights" else True}
        )
    _block(unit, -4, -4)  # короткий перебор: длиннее этих границ проживаний нет
    _block(unit, 16, 16)
    sold = set()
    for first in range(-3, 16):
        for nights in range(1, 20 - first):
            (offer,) = offers.offers_for([unit], _day(first), _day(first + nights), adults=1)
            if offer.available:
                sold |= set(range(first, first + nights))
    got = {n for n, state in enumerate(_states([unit], 16)) if isinstance(state, int)}
    assert got == sold & set(range(16))


def test_booking_window_closes_days():
    unit = _unit()
    s = StaySettings.load()
    s.max_advance_days, s.min_advance_days = 41, 0
    s.save()
    # заезд — не позже 41-го дня; следующую ночь продаёт заезд накануне
    assert _states([unit], 3)[:2] == [10000, 10000]
    s.max_advance_days = 20
    s.save()
    _rule(max_nights=2)
    assert _states([unit], 3) == ["closed"] * 3


def test_past_days_have_no_price():
    unit = _unit()
    rows = house_calendar.house_days([unit], TODAY - timedelta(days=1), 2)
    assert [r["cents"] for r in rows] == [None, 10000]


def test_queries_do_not_grow_with_rooms_or_days():
    def count(units, days):
        house_calendar.house_days(units, D0, days)
        with CaptureQueriesContext(
            connection,
        ) as ctx:
            house_calendar.house_days(list(StayUnit.objects.all()), D0, days)
        return len(ctx)

    for _ in range(3):
        _unit(min_nights=2)
    RatePlan.objects.create(name="Flex")
    small = count(list(StayUnit.objects.all()), 14)
    for _ in range(12):
        _unit(min_nights=2)
    assert count(list(StayUnit.objects.all()), 60) == small


# --- /unterkunft/tage/ ----------------------------------------------------------


def _tage(tenant, **data):
    resp = public_views.unterkunft_tage(_req(path="/unterkunft/tage/", data=data, tenant=tenant))
    assert resp.status_code == 200
    return resp, unescape(resp.content.decode())


def _dates(first=0, nights=2, **kw):
    return {"von": _day(first).isoformat(), "bis": _day(first + nights).isoformat(), **kw}


def _plain(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def test_sum_is_the_sum_of_the_booking(hotel):
    s = StaySettings.load()
    s.kurtaxe_cents = 250
    s.save()
    unit = _unit("Komfortzimmer")
    _unit("Eckzimmer", price_cents=15000)
    _resp, body = _tage(hotel, **_dates(nights=3), erw="2")
    booking = services.book_stay(
        unit, arrival=_day(0), departure=_day(3), name="A", email="a@example.com", adults=2
    )
    assert booking.total_cents == 31500
    assert "ab 315 €" in _plain(body) and "4 freie Zimmer ansehen" in body
    assert f"von={_day(0)}&bis={_day(3)}" in body


def test_other_days_are_compared_with_real_sums(hotel):
    unit = _unit()
    _unit(price_cents=20000)
    NightRate.objects.create(unit=unit, day=_day(-4), price_cents=7000)
    NightRate.objects.create(unit=unit, day=_day(3), price_cents=13000)
    text = _plain(_tage(hotel, **_dates())[1])
    assert "ab 170 € 30 € weniger" in text and "ab 230 € 30 € mehr" in text
    assert "Ihre Tage" in text


def test_nothing_free_says_so_and_still_offers_other_days(hotel):
    for _ in range(2):
        _block(_unit(), 0, 0)
    body = _tage(hotel, **_dates())[1]
    assert "Für diese Tage ist kein Zimmer buchbar" in body
    assert "Ihre Tage" not in body and "ab 200 €" in _plain(body)
    assert "weniger" not in body and "mehr</span>" not in body


def test_days_keep_guests_and_the_portal_mark(hotel):
    _unit(), _unit()
    body = _tage(hotel, **_dates(), erw="2", kinder="1", rooms="2", ch="portal")[1]
    links = re.findall(r'href="([^"]+)"[^>]*data-hd-go', body)
    assert len(links) > 5
    assert all("kinder=1" in x and "rooms=2" in x and "ch=portal" in x for x in links)


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"von": "x", "bis": "y"},
        {"von": "9999-12-30", "bis": "9999-12-31"},
        {"von": "2001-01-01", "bis": "2001-01-02", "ab": "9999-12-31"},
        {"ab": "0001-01-01", "erw": "-5", "rooms": "999999999999"},
    ],
)
def test_any_address_answers_with_the_next_two_nights(hotel, data):
    _unit(), _unit()
    body = _tage(hotel, **data)[1]
    assert f"von={TODAY + timedelta(days=1)}" in body


def test_answer_is_cached_for_a_minute_and_never_indexed(hotel, settings):
    settings.HOUSE_CALENDAR_TTL = 60
    _unit(), _unit()
    resp, first = _tage(hotel, **_dates())
    assert resp["Cache-Control"] == "private, no-store" and "noindex" in resp["X-Robots-Tag"]
    StayUnit.objects.update(price_cents=99900)
    with CaptureQueriesContext(connection) as ctx:
        assert _tage(hotel, **_dates())[1] == first
    assert len(ctx) < 5
    with translation.override("en"):
        assert _tage(hotel, **_dates())[1] != first
    assert _tage(hotel, **_dates(1))[1] != first


def test_days_are_gone_with_the_module():
    with pytest.raises(Http404):
        public_views.unterkunft_tage(_req(tenant=TenantFactory.build(disabled_modules=["stays"])))


# --- главная --------------------------------------------------------------------


def _home(tenant):
    resp = home_views.storefront_home(_req(path="/", tenant=tenant))
    return unescape(resp.content.decode())


def test_home_asks_for_days_once_and_works_without_scripts(hotel):
    _unit("Komfortzimmer"), _unit("Eckzimmer", price_cents=15000)
    body = _home(hotel)
    assert body.count('name="von"') == 1 and 'action="/unterkunft/"' in body
    assert "/unterkunft/tage/" in body
    assert body.index("Komfortzimmer") < body.index("Eckzimmer")
    assert "ab 100 €" in _plain(body)


def test_home_page_holds_no_sum_for_dates(hotel):
    """Главная лежит в кэше страниц: сумма на даты в ней устарела бы."""
    _unit(), _unit()
    body = _home(hotel)
    assert "hd-strip" not in body.split("<main")[1].split("<script")[0]


def test_house_without_rooms_keeps_the_usual_first_screen(hotel):
    body = _home(hotel)
    assert "hd-start" not in body and "storefront-unterkunft-tage" not in body


def test_list_has_the_same_days(hotel):
    _unit(), _unit()
    resp = public_views.unterkunft_index(_req(data=_dates(), tenant=hotel))
    body = unescape(resp.content.decode())
    assert body.count('aria-current="date"') == 1 and "Tage und Gäste ändern" in body


def test_single_room_takes_the_dates_to_its_page(hotel):
    unit = _unit()
    resp = public_views.unterkunft_index(_req(data=_dates(erw="2"), tenant=hotel))
    assert resp.status_code == 302
    assert resp.url.startswith(f"/unterkunft/{unit.pk}/?") and f"von={D0}" in resp.url

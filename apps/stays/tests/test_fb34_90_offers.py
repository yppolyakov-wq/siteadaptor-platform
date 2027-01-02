"""FB-34.90.1: одна честная цена — «ab …» списка, страница номера, портал и бронь.

Сверяем с ЗАПИСАННОЙ бронью, а не с самой `offers`."""

import json
import uuid
from datetime import timedelta

import pytest
from django.core.cache.backends.locmem import LocMemCache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.aggregator import hotel_search
from apps.promotions.models import Promotion
from apps.stays import offers, public_views, services
from apps.stays.models import (
    NightRate,
    RatePlan,
    SeasonRate,
    StayBooking,
    StaySettings,
    StayUnit,
    UnitBlock,
)
from apps.stays.tests.test_public import _req, _tenant

pytestmark = pytest.mark.django_db

D0 = timezone.localdate() + timedelta(days=40)


@pytest.fixture(autouse=True)
def _urlconf(settings, monkeypatch):
    settings.ROOT_URLCONF = "config.urls_tenant"
    # свой кэш портала: общий Redis помнит ответ соседнего теста на те же даты
    own = LocMemCache(uuid.uuid4().hex, {})
    monkeypatch.setattr(hotel_search, "cache", own)


def _unit(**kw):
    data = {"price_cents": 10000, "max_guests": 4, "quantity": 3, **kw}
    return StayUnit.objects.create(name=f"Zimmer {uuid.uuid4().hex[:6]}", **data)


def _settings(**kw):
    row = StaySettings.load()
    for key, value in kw.items():
        setattr(row, key, value)
    row.save()


def _promo(unit, percent=15):
    return Promotion.objects.create(
        title={"de": "Winter"},
        status="active",
        starts_at=timezone.now() - timedelta(days=1),
        ends_at=timezone.now() + timedelta(days=90),
        stay_unit=unit,
        discount_percent=percent,
    )


def _plain():
    return _unit()


def _kurtaxe():
    _settings(kurtaxe_cents=200)
    return _unit()


def _children():
    _settings(kurtaxe_cents=200, kurtaxe_children_free=False, kurtaxe_child_cents=100)
    return _unit()


def _season():
    unit = _unit(weekend_price_cents=13000)
    SeasonRate.objects.create(
        unit=unit,
        start_date=D0 + timedelta(days=1),
        end_date=D0 + timedelta(days=1),
        price_cents=9000,
    )
    return unit


def _night_rate():
    unit = _unit()
    NightRate.objects.create(unit=unit, day=D0 + timedelta(days=1), price_cents=7777)
    return unit


def _plans():
    _settings(kurtaxe_cents=200)
    RatePlan.objects.create(name="Flex", surcharge_cents=900, sort_order=1)
    RatePlan.objects.create(name="Fest", percent_adjust=-7, prepayment_percent=30, sort_order=2)
    return _unit(price_cents=9999)


def _demand():
    _settings(occupancy_rules=[{"occupancy": 30, "percent": 10}])
    unit = _unit()
    services.book_stay(unit, arrival=D0, departure=D0 + timedelta(days=1), name="Erste")
    return unit


def _long_stay():
    _settings(auto_discount_rules=[{"kind": "los", "threshold": 2, "percent": 10}])
    return _unit()


def _promotion():
    _settings(
        kurtaxe_cents=200, auto_discount_rules=[{"kind": "los", "threshold": 2, "percent": 10}]
    )
    unit = _unit()
    _promo(unit)
    return unit


def _gap():
    """Три ночи между двумя блокировками — «Lücken-Deal»."""
    _settings(gap_max_nights=3, gap_discount_percent=25)
    unit = _unit(quantity=1)
    for day in (D0 - timedelta(days=1), D0 + timedelta(days=3)):
        UnitBlock.objects.create(unit=unit, start_date=day, end_date=day)
    return unit


def _own_gap():
    """Настройка номера длиннее общей; гость берёт часть промежутка."""
    _settings(gap_max_nights=1, gap_discount_percent=5)
    unit = _unit(quantity=1, gap_max_nights=6, gap_discount_percent=20)
    for day in (D0 - timedelta(days=2), D0 + timedelta(days=4)):
        UnitBlock.objects.create(unit=unit, start_date=day, end_date=day)
    return unit


def _all_together():
    _settings(
        kurtaxe_cents=250,
        kurtaxe_children_free=False,
        kurtaxe_child_cents=50,
        occupancy_rules=[{"occupancy": 30, "percent": 10}],
        auto_discount_rules=[{"kind": "early", "threshold": 30, "percent": 5}],
    )
    RatePlan.objects.create(name="Halbpension", surcharge_cents=2400)
    unit = _unit(price_cents=8999, weekend_price_cents=11050)
    services.book_stay(unit, arrival=D0, departure=D0 + timedelta(days=2), name="Erste")
    _promo(unit)
    return unit


CASES = [
    _plain,
    _kurtaxe,
    _children,
    _season,
    _night_rate,
    _plans,
    _demand,
    _long_stay,
    _promotion,
    _gap,
    _own_gap,
    _all_together,
]


def _ctx(view, unit=None, **data):
    """Контекст страницы витрины."""
    seen = {}

    def fake(request, template, ctx, embed):
        from django.http import HttpResponse

        seen.update(ctx)
        return HttpResponse("")

    original, public_views._render_embed = public_views._render_embed, fake
    try:
        view(_req(data=data, tenant=_tenant()), **({"pk": unit.pk} if unit else {}))
    finally:
        public_views._render_embed = original
    return seen


@pytest.mark.parametrize("make", CASES, ids=lambda f: f.__name__.strip("_"))
@pytest.mark.parametrize("rooms", [1, 2])
def test_shown_is_what_the_booking_writes(make, rooms):
    unit = make()
    if unit.quantity < rooms:
        pytest.skip("номер один")
    bis, guests = D0 + timedelta(days=3), {"adults": 2, "children": 1}
    offer = offers.offers_for([unit], D0, bis, rooms=rooms, **guests)[0]
    assert offer.available
    page = _ctx(
        public_views.unterkunft_unit,
        unit,
        von=D0.isoformat(),
        bis=bis.isoformat(),
        erw="2",
        kinder="1",
        rooms=str(rooms),
    )
    shown = [o["price_cents"] for o in page["rate_options"]] or [
        round(page["quote"]["total_eur"] * 100)
    ]
    assert shown == [o.total_cents for o in offer.choices]
    for option in offer.choices:
        booking = services.book_stay(
            unit,
            arrival=D0,
            departure=bis,
            name="Gast",
            rooms=rooms,
            rate_plan=option.rate,
            dynamic_pricing=True,
            **guests,
        )
        assert booking.total_cents == option.total_cents
        assert booking.auto_discount_cents == option.discount_cents
        assert booking.auto_discount_label == option.discount_label
        StayBooking.objects.filter(pk=booking.pk).delete()


def test_list_page_portal_and_booking_name_one_sum():
    """Пример владельца: две ночи по 100 €, сбор 2 € с человека за ночь, двое → 208 €."""
    _settings(kurtaxe_cents=200)
    unit, _dearer = _unit(), _unit(price_cents=20000)
    bis = D0 + timedelta(days=2)
    query = {"von": D0.isoformat(), "bis": bis.isoformat(), "erw": "2"}
    listed = {
        r["unit"].pk: r["from_eur"] for r in _ctx(public_views.unterkunft_index, **query)["results"]
    }
    page = _ctx(public_views.unterkunft_unit, unit, **query)["quote"]["total_eur"]
    assert listed[unit.pk] == page == 208
    assert hotel_search.hotel_availability("public", D0, bis, 2) == (True, 20800)


def test_portal_knows_the_promotion_and_the_demand():
    unit = _all_together()
    bis = D0 + timedelta(days=3)
    booking = services.book_stay(
        unit,
        arrival=D0,
        departure=bis,
        name="Gast",
        adults=2,
        rate_plan=RatePlan.objects.get(),
        dynamic_pricing=True,
    )
    total = booking.total_cents
    StayBooking.objects.filter(pk=booking.pk).delete()
    assert hotel_search.hotel_availability("public", D0, bis, 2) == (True, total)


@pytest.mark.parametrize(
    "change, reason",
    [
        ({"min_nights": 5}, "min_nights"),
        ({"max_guests": 1}, "guests"),
        ({"quantity": 1}, "unavailable"),
    ],
)
def test_refused_room_names_the_reason_and_no_price(change, reason):
    unit = _unit(**change)
    if reason == "unavailable":
        UnitBlock.objects.create(unit=unit, start_date=D0, end_date=D0)
    offer = offers.offers_for([unit], D0, D0 + timedelta(days=2), adults=2)[0]
    assert (offer.available, offer.reason, offer.from_cents, offer.choices) == (
        False,
        reason,
        0,
        (),
    )


def _queries(count):
    StayUnit.objects.all().delete()
    for _ in range(count):
        unit = _unit(gap_max_nights=2, gap_discount_percent=10)
        _promo(unit)
        SeasonRate.objects.create(unit=unit, start_date=D0, end_date=D0, price_cents=9000)
        NightRate.objects.create(unit=unit, day=D0, price_cents=8000)
    units = list(StayUnit.objects.all())
    with CaptureQueriesContext(
        connection,
    ) as seen:
        found = offers.offers_for(units, D0, D0 + timedelta(days=3), adults=2)
    assert len(found) == count and all(o.available for o in found)
    return len(seen)


def test_queries_do_not_grow_with_the_house():
    _settings(kurtaxe_cents=200, occupancy_rules=[{"occupancy": 30, "percent": 10}])
    RatePlan.objects.create(name="Flex")
    assert _queries(1) == _queries(5) == _queries(70) <= 12


def test_feed_names_the_cheapest_bookable_night_and_the_tax():
    _settings(kurtaxe_cents=200, occupancy_rules=[{"occupancy": 30, "percent": 10}])
    unit = _unit()
    RatePlan.objects.create(name="Flex", surcharge_cents=1500)
    today = timezone.localdate()
    services.book_stay(unit, arrival=today, departure=today + timedelta(days=1), name="Erste")
    data = json.loads(public_views.stays_feed(_req(tenant=_tenant())).content)
    nights = data["rooms"][0]["nights"]
    assert nights[0]["price"] == 126.5  # (100 + 15 тариф) + 10 % спрос
    assert nights[1]["price"] == 115
    assert data["city_tax"] == {"included": False, "per_adult_night": 2, "per_child_night": 0}


def test_own_gap_setting_reaches_the_offer():
    offer = offers.offers_for([_own_gap()], D0, D0 + timedelta(days=3), adults=2)[0]
    assert offer.base.discount_cents == 6000


@pytest.mark.parametrize("von, bis", [("9999-12-29", "9999-12-31"), ("", "9999-12-31")])
def test_far_dates_are_answered_not_crashed(von, bis):
    unit, _second = _unit(), _unit()
    query = {"von": von or D0.isoformat(), "bis": bis, "erw": "2"}
    assert _ctx(public_views.unterkunft_unit, unit, **query)["quote"]
    assert len(_ctx(public_views.unterkunft_index, **query)["results"]) == 2
    day = hotel_search.parse_date
    hotel_search.hotel_availability("public", day(query["von"]), day(bis), 2)


def test_sale_rules_refuse_the_offer_and_the_booking_alike():
    unit = _unit()
    NightRate.objects.create(unit=unit, day=D0, no_checkin=True)
    bis = D0 + timedelta(days=2)
    offer = offers.offers_for([unit], D0, bis, adults=2)[0]
    with pytest.raises(services.RestrictionViolated) as hit:
        services.book_stay(unit, arrival=D0, departure=bis, name="G", enforce_restrictions=True)
    assert offer.reason == hit.value.code == "no_checkin"


def test_price_per_night_is_rounded_as_before():
    unit = _unit(price_cents=833)
    SeasonRate.objects.create(unit=unit, start_date=D0, end_date=D0, price_cents=836)
    bis = D0 + timedelta(days=6)
    quote = _ctx(
        public_views.unterkunft_unit, unit, von=D0.isoformat(), bis=bis.isoformat(), erw="1"
    )["quote"]
    assert quote["nightly_eur"] == 5001 / 6 / 1 / 100


def test_feed_queries_do_not_grow_with_the_house():
    def count(units):
        StayUnit.objects.all().delete()
        for _ in range(units):
            _unit()
        with CaptureQueriesContext(connection) as seen:
            public_views.stays_feed(_req(tenant=_tenant()))
        return len(seen)

    _settings(occupancy_rules=[{"occupancy": 30, "percent": 10}])
    assert count(1) == count(10)

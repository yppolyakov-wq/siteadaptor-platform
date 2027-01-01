"""FB-34.60.9.1: неделя «Mittagstisch» обещает только то, что заказ потом примет."""

from datetime import datetime, timedelta

import pytest
from django.db import connection, connections
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.booking.models import ClosedDate
from apps.catalog import lunch_week
from apps.catalog.tests.factories import ProductFactory
from apps.crm.models import Customer
from apps.orders.models import Order
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db
HOURS = {str(d): ["11:30", "14:30"] for d in range(5)}
SLOTS = {"on": True, "step": 15, "capacity": 2, "lead": 30, "days": 7}
WED = timezone.make_aware(datetime(2027, 1, 13, 12, 0))  # среда


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    _at(monkeypatch, WED)


def _at(monkeypatch, moment):
    monkeypatch.setattr("django.utils.timezone.now", lambda: moment)


@pytest.fixture
def cook(monkeypatch):
    """Бизнес, на схеме которого идёт запрос: закрытия и «ausverkauft» читают тенанта соединения."""

    def make(slots=SLOTS, hours=HOURS):
        tenant = TenantFactory(
            business_type="restaurant",
            opening_hours_structured=hours,
            site_config={"pickup_slots": slots} if slots else {},
        )
        tenant.schema_name = connection.schema_name
        monkeypatch.setattr(connections["default"], "tenant", tenant)
        return tenant

    return make


def _dish(name, *days, **kw):
    return ProductFactory(name={"de": name}, available_weekdays=list(days), **kw)


def _plan():
    return [_dish(n, d) for d, n in enumerate(("Dal", "Biryani", "Paneer", "Korma", "Fisch"))]


def test_week_opens_today_and_past_days_cannot_be_ordered(cook):
    _plan()
    week = lunch_week.week(cook())
    assert [d["state"] for d in week["days"]] == ["past", "past", "today", "ahead", "ahead"]
    assert [d["order"] for d in week["days"]] == [False, False, True, True, True]
    assert str(week["open"]["dish"]["product"]) == "Paneer"
    assert week["today"] and week["until"] == "14:30"
    times = week["open"]["times"] + week["open"]["later"]
    assert timezone.localtime(times[0]["at"]).strftime("%H:%M") == "12:30"
    assert [t["chosen"] for t in times].count(True) == 1


def test_a_dish_of_every_working_day_is_not_a_dish_of_the_day(cook):
    _dish("Suppe", 0, 1, 2, 3, 4)
    _dish("Lassi")
    assert lunch_week.week(cook()) is None
    _dish("Paneer", 2)
    week = lunch_week.week(cook())
    assert [str(d["dish"]["product"]) if d["dish"] else "" for d in week["days"]] == [
        *("", "", "Paneer", "", ""),
    ]


def test_after_the_last_pickup_the_next_day_opens(cook, monkeypatch):
    _plan()
    _at(monkeypatch, WED.replace(hour=14, minute=10))  # открыто, но забрать уже не успеть
    week = lunch_week.week(cook())
    assert week["days"][2]["state"] == "today" and not week["days"][2]["order"]
    assert str(week["open"]["dish"]["product"]) == "Korma" and not week["today"]


def test_on_friday_evening_next_week_is_shown(cook, monkeypatch):
    _plan()
    _at(monkeypatch, WED + timedelta(days=2, hours=6))
    week = lunch_week.week(cook())
    assert week["open"]["date"].isoformat() == "2027-01-18"
    assert {d["state"] for d in week["days"]} == {"ahead"}


def test_holiday_is_closed_and_not_opened(cook):
    _plan()
    ClosedDate.objects.create(resource=None, date=WED.date())
    week = lunch_week.week(cook())
    assert week["days"][2]["closed"] and not week["days"][2]["order"]
    assert str(week["open"]["dish"]["product"]) == "Korma"


def test_sold_out_dish_gives_way_to_the_second_one(cook):
    _dish("Paneer", 2, badge="tagesgericht", sold_out_until=WED.date())
    _dish("Aloo", 2)
    day = lunch_week.week(cook())["days"][2]
    assert str(day["dish"]["product"]) == "Aloo" and day["order"]
    assert [str(r["product"]) for r in day["also"]] == ["Paneer"]


def test_full_times_are_shown_but_never_chosen(cook):
    _plan()
    slot = WED.replace(hour=12, minute=30)
    guest = Customer.objects.create(name="Anna")
    for code in ("A1", "A2"):
        Order.objects.create(
            reference_code=code,
            customer=guest,
            fulfillment=Order.FULFILLMENT_PICKUP,
            pickup_slot=slot,
        )
    times = lunch_week.week(cook())["open"]["times"]
    assert times[0]["full"] and not times[0]["chosen"]
    assert times[1]["chosen"]


def test_guests_own_time_opens_its_day(cook):
    _plan()
    slot = (WED + timedelta(days=1)).replace(hour=13)
    week = lunch_week.week(cook(), chosen=slot)
    assert str(week["open"]["dish"]["product"]) == "Korma"
    picked = [t for t in week["open"]["times"] + week["open"]["later"] if t["chosen"]]
    assert [timezone.localtime(t["at"]) for t in picked] == [timezone.localtime(slot)]


def test_without_pickup_times_only_today_can_be_ordered(cook):
    _plan()
    week = lunch_week.week(cook(slots=None))
    assert [d["order"] for d in week["days"]] == [False, False, True, False, False]
    assert week["open"]["times"] == []


def test_without_working_hours_there_is_no_week(cook):
    _plan()
    assert lunch_week.week(cook(hours={})) is None
    assert lunch_week.week(cook(hours={"2": ["11:30", "14:30"]})) is None


def test_queries_do_not_grow_with_dishes(cook):
    tenant = cook()
    _plan()
    lunch_week.week(tenant)
    with CaptureQueriesContext(connection) as few:
        lunch_week.week(tenant)
    for _ in range(2):
        _plan()
    with CaptureQueriesContext(connection) as many:
        lunch_week.week(tenant)
    assert len(many) == len(few)

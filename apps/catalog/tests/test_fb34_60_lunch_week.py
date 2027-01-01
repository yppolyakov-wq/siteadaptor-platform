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


def test_a_dish_out_of_stock_gives_way_to_the_second_one(cook):
    _dish("Paneer", 2, badge="tagesgericht", stock_quantity=0)
    _dish("Aloo", 2)
    day = lunch_week.week(cook())["open"]
    assert str(day["dish"]["product"]) == "Aloo" and day["order"] and day["date"] == WED.date()


@pytest.mark.parametrize(
    "fields, said",
    [
        ({"stock_quantity": 0}, "sold_out"),
        ({"sold_out_until": WED.date()}, "sold_out"),
        ({"order_lead_days": 1}, "lead"),
    ],
)
def test_sold_out_is_said_only_when_it_is_sold_out(cook, fields, said):
    _dish("Paneer", 2, **fields)
    _dish("Korma", 3)
    days = lunch_week.week(cook())["days"]
    assert days[2]["refusal"] == said and not days[2]["order"]
    assert days[3]["refusal"] == "" and days[3]["order"]


def test_a_dish_too_far_ahead_is_not_sold_out(cook):
    _dish("Fisch", 4, order_ahead_days=1)
    _dish("Korma", 3)
    assert lunch_week.week(cook())["days"][4]["refusal"] == "ahead"


def test_next_week_opens_when_the_last_slot_of_friday_is_gone(cook, monkeypatch):
    _plan()
    _at(monkeypatch, WED + timedelta(days=2, minutes=45))
    shown = lunch_week.week(cook(slots={**SLOTS, "lead": 120, "days": 14}))
    assert shown["open"]["date"] == WED.date() + timedelta(days=5)
    assert shown["open"]["order"]


def test_all_dishes_of_a_closed_day_stay_in_the_sections():
    rows = [{"product": ProductFactory(name={"de": n})} for n in "ab"]
    day = {"dish": rows[0], "also": rows[1:], "closed": True}
    assert len(lunch_week.without_week({"days": [day]}, [{"rows": rows}])[0]["rows"]) == 2


def test_the_next_free_day_counts_from_the_asked_one(cook):
    dish = _dish("Suppe", 0, 1, 2, 4)
    when = lunch_week.times_for(cook(), dish, day=WED.date() + timedelta(days=1))
    assert when["day"] == WED.date() + timedelta(days=2) and when["asked"]


def test_a_far_day_is_among_the_links(cook):
    dish = ProductFactory()
    far = WED.date() + timedelta(days=12)
    when = lunch_week.times_for(cook(slots={**SLOTS, "days": 14}), dish, day=far)
    assert when["day"] == far and [d["date"] for d in when["days"] if d["on"]] == [far]


def test_checkout_keeps_only_days_that_have_every_dish(cook):
    from apps.orders import pickup_slots

    tenant = cook()
    both, late, early = _dish("Suppe", 3, 4), _dish("Korma", 3), _dish("Dal", 0)
    ctx = pickup_slots.context(tenant, products=[both, late])
    left = lunch_week.cart_days(tenant, [both, late], ctx)
    assert {day.weekday() for day, _row in left["pickup_slot_days"]} == {3}
    assert "preorder_text" not in left
    none = lunch_week.cart_days(tenant, [late, early], ctx)
    assert none["pickup_slot_days"] == [] and "nicht am selben Tag" in none["preorder_text"]
    assert lunch_week.cart_days(tenant, [ProductFactory()], ctx) == {}


def _full(day, hours=range(11, 15)):
    guest = Customer.objects.create(name="Anna")
    for hour in hours:
        for minute in (0, 15, 30, 45):
            for n in range(2):
                at = day.replace(hour=hour, minute=minute)
                Order.objects.create(
                    reference_code=f"{day:%d}{hour}{minute}{n}",
                    customer=guest,
                    fulfillment=Order.FULFILLMENT_PICKUP,
                    pickup_slot=at,
                )


def test_a_full_day_says_why(cook):
    _plan()
    _full(WED + timedelta(days=1))
    days = lunch_week.week(cook())["days"]
    assert days[3]["refusal"] == "full" and not days[3]["order"]


def test_a_chosen_time_that_is_gone_is_told(cook):
    _plan()
    tenant, at = cook(), WED.replace(hour=13)
    assert lunch_week.week(tenant, chosen=at)["lost"] is None
    dish = _dish("Suppe", 2, 3)
    assert lunch_week.times_for(tenant, dish, chosen=at)["lost"] is None
    _full(WED, hours=(13,))
    assert lunch_week.week(tenant, chosen=at)["lost"] == at
    assert lunch_week.times_for(tenant, dish, chosen=at)["lost"] == at
    assert lunch_week.times_for(tenant, dish, chosen=at, day=WED.date())["lost"] is None


def test_checkout_tells_that_the_chosen_time_is_gone(cook):
    from apps.orders import pickup_slots

    tenant, dish = cook(), _dish("Suppe", 2, 3)
    ctx = pickup_slots.context(tenant, products=[dish])
    at = WED.replace(hour=13)
    assert "preorder_text" not in lunch_week.cart_days(tenant, [dish], ctx, at)
    gone = lunch_week.cart_days(tenant, [dish], ctx, at - timedelta(hours=2))
    assert "nicht mehr möglich" in gone["preorder_text"]

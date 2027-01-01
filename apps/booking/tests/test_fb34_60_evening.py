"""FB-34.60.10.1: выбор стола «Abend» — «voll» только по настоящим броням."""

import uuid
from datetime import datetime, time, timedelta

import pytest
from django.db import connection, connections
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.booking import evening, occupancy, services, table_rules
from apps.booking.models import AvailabilityRule, ClosedDate, Resource
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

WED = datetime(2027, 1, 13, 12, 0, tzinfo=timezone.get_default_timezone())
HOURS = {str(wd): ["17:00", "23:30"] for wd in range(1, 6)}  # Sonntag und Montag Ruhetag


@pytest.fixture(autouse=True)
def _wednesday(monkeypatch):
    from unittest import mock

    with mock.patch("django.utils.timezone.now", return_value=WED):
        yield


@pytest.fixture
def house(monkeypatch):
    tenant = TenantFactory(business_type="restaurant", opening_hours_structured=HOURS)
    tenant.schema_name = connection.schema_name
    monkeypatch.setattr(connections["default"], "tenant", tenant)
    return tenant


def _table(seats, *starts, length=150, last=time(23, 30), days=range(1, 6), **kw):
    table = Resource.objects.create(
        name=uuid.uuid4().hex[:6], type=Resource.TYPE_TABLE, seats=seats, capacity=1, **kw
    )
    for start in starts:
        for wd in days:
            AvailabilityRule.objects.create(
                resource=table, weekday=wd, start_time=start, end_time=last, slot_minutes=length
            )
    return table


def _at(hour, minute=0, day=13):
    return WED.replace(day=day, hour=hour, minute=minute)


def _book(table, start, minutes=150):
    services.book(
        resource=table,
        start=start,
        end=start + timedelta(minutes=minutes),
        name="G",
        email=f"{uuid.uuid4().hex[:6]}@example.com",
    )


def _choice(tenant, party=2, **kw):
    return evening.choice(tenant, party, list(table_rules.online_tables()), **kw)


def _states(found):
    return {c["day"].day: c["state"] for c in found["strip"]}


def _full(found):
    return [timezone.localtime(t["start"]).strftime("%H:%M") for t in found["times"] if t["full"]]


def test_full_means_every_fitting_table_is_booked(house):
    one, two = _table(2, time(17), time(18)), _table(4, time(17), time(18))
    big = _table(8, time(17), min_seats=5)
    _book(one, _at(17))
    assert _full(_choice(house)) == []
    _book(two, _at(17))
    found = _choice(house)
    assert _full(found) == ["17:00", "18:00"]  # 17–19:30 задевает и 18 Uhr
    assert len(found["times"]) == 4  # 17:00, 18:00, 19:30, 20:30
    assert big.pk and "17:00" in _full(_choice(house, party=3))


def test_closed_past_and_rest_days_are_not_full(house):
    _table(2, time(17))
    ClosedDate.objects.create(date=_at(0, day=14).date(), reason="Betriebsferien")
    found = _choice(house)
    assert _states(found) == {
        13: "free", 14: "shut", 15: "free", 16: "free", 17: "rest", 18: "rest", 19: "free",
    }  # fmt: skip
    thursday = _choice(house, day=_at(0, day=14).date())
    assert thursday["times"] == [] and thursday["chosen"] is None and thursday["band"] is None


def test_day_without_online_table_is_not_called_rest_day(house):
    _table(2, time(17), days=[2])
    assert _states(_choice(house))[14] == "none"
    assert _choice(house, party=6)["times"] == []


def test_past_time_is_gone_not_full(house, monkeypatch):
    _table(2, time(11), last=time(16))
    times = _choice(house)["times"]
    assert [timezone.localtime(t["start"]).hour for t in times] == [13]
    assert not times[0]["full"]


def test_full_day_and_first_free_day(house):
    table = _table(2, time(19))
    _book(table, _at(19))
    found = _choice(house)
    assert _states(found)[13] == "full" and found["day"].day == 14
    assert _choice(house, day=WED.date())["day"].day == 13


def test_suggested_time_and_band(house):
    _table(2, time(17), time(18))
    found = _choice(house)
    assert found["chosen"]["start"] == _at(19, 30) and found["chosen"]["end"] == _at(22)
    assert found["band"]["from"] == _at(17) and found["band"]["to"] == _at(23)
    assert (found["band"]["left"], found["band"]["width"]) == (41.7, 41.7)
    assert _choice(house, suggest=False)["chosen"] is None


def test_time_from_the_link_is_kept_or_told(house):
    table = _table(2, time(17), time(18))
    at = _at(18)
    asked = {"day": WED.date(), "slot": timezone.localtime(at).isoformat()}
    assert _choice(house, **asked)["chosen"]["start"] == at
    _book(table, at)
    found = _choice(house, **asked)
    assert found["lost"] and found["chosen"] is None
    assert _choice(house, day=WED.date(), slot="quatsch")["lost"]


def test_end_belongs_to_the_table_the_guest_gets(house):
    small, big = _table(2, time(17), length=90), _table(4, time(17), length=180)
    assert _choice(house)["times"][0]["end"] == _at(18, 30)
    _book(small, _at(17), 90)
    assert _choice(house)["times"][0]["end"] == _at(20) and big.pk


def test_joined_tables_are_full_together(house):
    one, two = _table(2, time(19)), _table(2, time(19))
    joined = _table(4, time(19), min_seats=3)
    occupancy.set_parts(joined, [one.pk, two.pk])
    _book(one, _at(19))
    assert _full(_choice(house, party=4, day=WED.date())) == ["19:00"]
    assert _full(_choice(house, party=2)) == []


def test_queries_do_not_grow_with_tables_and_bookings(house):
    def count():
        tables = list(table_rules.online_tables())
        with CaptureQueriesContext(connection) as seen:
            evening.choice(house, 2, tables)
        return len(seen)

    _table(2, time(17))
    few = count()
    for _n in range(5):
        _book(_table(4, time(17)), _at(17))
    assert count() == few <= 5


def test_strip_goes_on_by_weeks(house):
    _table(2, time(17))
    far = _choice(house, day=WED.date() + timedelta(days=30))
    assert far["strip_next"] is None and len(far["strip"]) == 3
    assert far["strip_prev"] == WED.date() + timedelta(days=21)


def test_free_table_with_other_starts_is_not_full(house):
    """Один стол сидит с 18 и 20 Uhr и свободен, другой занят в 19:30 — это не «voll»."""
    _table(2, time(18), length=120)
    other = _table(2, time(19, 30), length=120)
    _book(other, _at(19, 30), 120)
    found = _choice(house, day=WED.date())
    assert _full(found) == []
    assert [timezone.localtime(t["start"]).strftime("%H:%M") for t in found["times"]] == [
        "18:00",
        "20:00",
        "21:30",
    ]


def test_table_without_own_rules_promises_no_end(house):
    _table(2)
    found = _choice(house)
    assert found["chosen"] and found["band"] is None


def test_suggestion_and_request_are_told(house):
    _table(6, time(19))
    house.site_config = {"booking": {"tables": {"instant_max": 2, "online_max": 6}}}
    found = _choice(house)
    assert found["suggested"] and not found["request_only"] and not found["any_full"]
    found = _choice(house, party=4, slot=timezone.localtime(_at(19)).isoformat())
    assert not found["suggested"] and found["request_only"]


def test_promise_follows_the_table_the_guest_will_get(house):
    """Маленький стол занят — достанется стол «подтверждает хозяин»; «sofort» обещать нельзя."""
    house.site_config = {"booking": {"tables": {"instant_max": 6, "online_max": 6}}}
    small = _table(2, time(19))
    _table(4, time(19), require_manual_confirm=True)
    slot = timezone.localtime(_at(19)).isoformat()
    assert not _choice(house, slot=slot)["request_only"]
    _book(small, _at(19))
    assert _choice(house, slot=slot)["request_only"]


def test_deposit_without_payments_waits_for_the_owner(house):
    house.site_config = {"booking": {"tables": {"instant_max": 6, "online_max": 6}}}
    _table(2, time(19), deposit_cents=2000)
    assert _choice(house)["request_only"]

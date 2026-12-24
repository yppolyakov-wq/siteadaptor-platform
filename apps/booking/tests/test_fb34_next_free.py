"""FB-34.10 (O1): ближайшее свободное время сразу по услугам и мастерам.

Эталон — прежний путь: день за днём через `service_slots`. Новый расчёт обязан дать то же
самое, но числом запросов, которое не зависит от числа услуг, мастеров и дней."""

from datetime import date, timedelta
from unittest import mock

import pytest
from django.core.cache import cache
from django.db import connection, connections
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.booking import availability, occupancy, services
from apps.booking.models import Booking, ClosedDate, Resource, Service
from apps.booking.tests.test_services import _aware, _future_day, _resource, _rule, _service
from apps.promotions.models import Customer

pytestmark = pytest.mark.django_db


def _busy(resource, start, minutes=60, until=None, **kwargs):
    customer = Customer.objects.create(name="Gast", email="gast@example.com")
    return Booking.objects.create(
        resource=resource,
        customer=customer,
        start=start,
        end=start + timedelta(minutes=minutes),
        occupied_until=until,
        reference_code=f"T{Booking.objects.count():07d}",
        status="confirmed",
        **kwargs,
    )


def _slow(service, resource, max_days=availability.NEXT_FREE_SCAN_DAYS):
    """Эталон: перебор дней прежней функцией слотов."""
    today = timezone.localdate()
    for i in range(max_days + 1):
        slots = availability.service_slots(service, today + timedelta(days=i), resource=resource)
        if slots:
            return slots[0]
    return None


def _week(resource, start="09:00", end="17:00", slot=30):
    for i in range(7):
        _rule(resource, timezone.localdate() + timedelta(days=i), start, end, slot)


def _assert_same_as_slow(found):
    masters = list(Resource.objects.all())
    for svc in Service.objects.filter(is_active=True):
        for res in masters:
            assert found.get((svc.pk, res.pk)) == _slow(svc, res), (svc.name, res.name)


def _salon():
    """Салон со всем, что меняет сетку: умения, буфер, срок записи, горизонт, закрытия, брони."""
    today = timezone.localdate()
    anna, ben, course = _resource(type="staff"), _resource(type="staff"), _resource(type="room")
    course.capacity, course.counts_party_size = 4, True
    course.save()
    _week(anna)
    _rule(ben, today + timedelta(days=5), "10:00", "12:00", 15)
    _week(course, "18:00", "20:00", 60)
    off = _resource(type="staff", is_active=False)
    _week(off)
    cut = _service(name="Schnitt", duration_minutes=45)
    colour = _service(name="Farbe", duration_minutes=120, buffer_after_minutes=30)
    late = _service(name="Beratung", duration_minutes=30, min_lead_minutes=3 * 24 * 60)
    short = _service(name="Kurz", duration_minutes=30, max_days_ahead=2)
    long = _service(name="Zu lang", duration_minutes=600)
    colour.resources.set([ben, off])
    short.resources.set([ben])
    ClosedDate.objects.create(date=today + timedelta(days=1))
    ClosedDate.objects.create(resource=anna, date=today + timedelta(days=2))
    day = today + timedelta(days=3)
    _busy(anna, _aware(day, 9), 180, until=_aware(day, 12, 30))
    _busy(course, _aware(today + timedelta(days=2), 18), party_size=4)
    _busy(course, _aware(today + timedelta(days=2), 19), party_size=3)
    return {"cut": cut, "colour": colour, "late": late, "short": short, "long": long}, (
        anna,
        ben,
        course,
        off,
    )


def test_map_equals_day_by_day_scan():
    svcs, (anna, ben, _course, off) = _salon()
    found = availability.next_free_map(list(svcs.values()))
    _assert_same_as_slow(found)
    # и сам расклад — не пустышка
    assert found[(svcs["colour"].pk, ben.pk)] == _aware(
        timezone.localdate() + timedelta(days=5), 10
    )
    assert (svcs["colour"].pk, anna.pk) not in found  # не умеет
    assert (svcs["short"].pk, ben.pk) not in found  # дальше своего горизонта
    assert not [key for key in found if key[1] == off.pk]  # выключенный мастер
    assert not [key for key in found if key[0] == svcs["long"].pk]


def test_map_uses_business_hours_when_resource_has_no_rules():
    from apps.tenants.tests.factories import TenantFactory

    day = _future_day()
    tenant = TenantFactory.build(opening_hours_structured={str(day.weekday()): ["10:00", "12:00"]})
    res, svc = _resource(type="staff"), _service(duration_minutes=60)
    found = availability.next_free_map([svc], tenant=tenant)
    assert timezone.localtime(found[(svc.pk, res.pk)]).hour == 10


def test_map_respects_table_combinations():
    a, b = _resource(type="table", seats=2), _resource(type="table", seats=2)
    combo = _resource(type="table")
    for r in (a, b, combo):
        _week(r)
    occupancy.set_parts(combo, [str(a.pk), str(b.pk)])
    day = timezone.localdate() + timedelta(days=1)
    for hour in range(9, 17):  # стол занят весь день — занята и комбинация
        _busy(a, _aware(day, hour))
    ClosedDate.objects.create(date=timezone.localdate())
    svc = _service(duration_minutes=60)
    found = availability.next_free_map([svc])
    _assert_same_as_slow(found)
    assert found[(svc.pk, b.pk)].date() == day
    assert found[(svc.pk, combo.pk)].date() > day


def test_two_equal_bookings_take_two_places():
    course = _resource(type="room", capacity=3)
    tomorrow = timezone.localdate() + timedelta(days=1)
    _rule(course, tomorrow, "18:00", "19:00", 60)
    svc = _service(duration_minutes=60)
    for _ in range(2):
        _busy(course, _aware(tomorrow, 18))
    assert availability.next_free_map([svc])[(svc.pk, course.pk)] == _aware(tomorrow, 18)
    _busy(course, _aware(tomorrow, 18))
    found = availability.next_free_map([svc])
    assert found[(svc.pk, course.pk)] == _aware(tomorrow + timedelta(days=7), 18)


def test_buffer_over_midnight_and_booking_from_yesterday():
    room = _resource(type="room")
    _week(room, "00:00", "23:30")
    svc = _service(duration_minutes=60, buffer_after_minutes=120)
    day = timezone.localdate() + timedelta(days=1)
    ClosedDate.objects.create(date=timezone.localdate())
    _busy(room, _aware(day - timedelta(days=1), 22), 60, until=_aware(day, 3))  # буфер до 3 ночи
    _busy(room, _aware(day, 4), 18 * 60 + 30)  # до 22:30
    # визит 22:30–23:30 с уборкой до 1:30 упирается в бронь следующего дня
    _busy(room, _aware(day + timedelta(days=1), 1))
    found = availability.next_free_map([svc])
    _assert_same_as_slow(found)
    assert found[(svc.pk, room.pk)] == _aware(day + timedelta(days=1), 2)


def test_overlapping_windows_give_the_earliest_start():
    res, svc = _resource(type="staff"), _service(duration_minutes=60)
    day = _future_day(3)
    _rule(res, day, "09:00", "18:00", 60)
    _rule(res, day, "09:30", "18:00", 30)
    _busy(res, _aware(day, 9), 90)
    found = availability.next_free_map([svc])
    assert found[(svc.pk, res.pk)] == _aware(day, 10, 30)
    assert availability.next_free_slot(svc) == _aware(day, 10, 30)


def test_cancelled_booking_frees_and_own_active_status_blocks():
    res, svc = _resource(type="staff"), _service(duration_minutes=60)
    day = _future_day(3)
    _rule(res, day, "09:00", "12:00", 60)
    booking = _busy(res, _aware(day, 9))
    Booking.objects.filter(pk=booking.pk).update(status="cancelled")
    assert availability.next_free_map([svc])[(svc.pk, res.pk)] == _aware(day, 9)
    Booking.objects.filter(pk=booking.pk).update(status="beim_waschen")
    with mock.patch(
        "apps.core.status_registry.active_statuses_for", return_value=("confirmed", "beim_waschen")
    ):
        assert availability.next_free_map([svc])[(svc.pk, res.pk)] == _aware(day, 10)


def test_booking_across_the_chunk_border():
    room, svc = _resource(type="room"), _service(duration_minutes=60)
    today = timezone.localdate()
    _rule(room, today, "00:00", "23:00", 60)
    ClosedDate.objects.create(date=today)
    # бронь с последнего дня первой порции (6-й) тянется в первый день второй (7-й)
    _busy(room, _aware(today + timedelta(days=6), 20), 10 * 60)
    found = availability.next_free_map([svc])
    _assert_same_as_slow(found)
    assert found[(svc.pk, room.pk)] == _aware(today + timedelta(days=7), 6)


def test_from_day_in_past_and_future():
    res, svc = _resource(type="staff"), _service(duration_minutes=60)
    _week(res)
    today = timezone.localdate()
    assert availability.next_free_slot(svc, from_day=today - timedelta(days=5)) == (
        availability.next_free_slot(svc)
    )
    later = today + timedelta(days=10)
    assert availability.next_free_slot(svc, from_day=later) == _aware(later, 9)


@pytest.mark.parametrize("month", [3, 10])
def test_days_when_the_clock_changes(month):
    """Последнее воскресенье марта и октября: ночь длиннее или короче на час."""
    today = timezone.localdate()
    year = today.year if today < date(today.year, month, 20) else today.year + 1
    sunday = date(year, month, 31)
    sunday -= timedelta(days=(sunday.weekday() + 1) % 7)
    room = _resource(type="room")
    _week(room, "00:00", "06:00")
    svc = _service(duration_minutes=60, max_days_ahead=400)
    _busy(room, _aware(sunday, 0), 4 * 60)
    want = availability.service_slots(svc, sunday, resource=room)[0]
    assert availability.next_free_slot(svc, from_day=sunday) == want


def test_services_with_the_same_terms_share_the_answer():
    _week(_resource(type="staff"))
    svcs = [_service(duration_minutes=60, min_lead_minutes=90) for _ in range(5)]
    with mock.patch.object(
        availability._Board, "_search", autospec=True, side_effect=availability._Board._search
    ) as search:
        found = availability.next_free_map(svcs)
    assert len(found) == 5
    # остальные начинают с уже найденного ответа — дни заново не перебирают
    assert {call.args[2] for call in search.call_args_list[1:]} == {
        next(iter(found.values())) - timedelta(microseconds=1)
    }


def test_longer_visits_continue_from_the_shorter_answer():
    """Занятый насквозь мастер: перебор дней — один раз, а не на каждую длительность."""
    res = _resource(type="staff")
    today = timezone.localdate()
    _week(res)
    for i in range(31):
        _busy(res, _aware(today + timedelta(days=i), 9), 8 * 60)
    svcs = [_service(name=f"S{m}", duration_minutes=m) for m in (90, 30, 45, 60)]
    with mock.patch.object(
        availability._Board, "_search", autospec=True, side_effect=availability._Board._search
    ) as search:
        assert availability.next_free_map(svcs) == {}
    assert search.call_count == 2  # по одному на порцию


def test_different_lengths_buffers_and_leads_equal_the_scan():
    res = _resource(type="staff")
    _week(res, "09:00", "13:00")
    today = timezone.localdate()
    for i in range(1, 6):
        _busy(res, _aware(today + timedelta(days=i), 9 + i % 3), 45)
    n = 0
    for length in (30, 75, 120):
        for buffer in (0, 45):
            for lead in (0, 26 * 60, 50 * 60):
                n += 1
                _service(
                    name=f"S{n}",
                    duration_minutes=length,
                    buffer_after_minutes=buffer,
                    min_lead_minutes=lead,
                    max_days_ahead=3 if n % 4 == 0 else 20,
                )
    _assert_same_as_slow(availability.next_free_map(list(Service.objects.all())))


def test_scope_map_equals_scope_ids():
    tables = [_resource(type="table", seats=2) for _ in range(4)]
    one, two = _resource(type="table"), _resource(type="table")
    occupancy.set_parts(one, [str(tables[0].pk), str(tables[1].pk)])
    occupancy.set_parts(two, [str(tables[1].pk), str(tables[2].pk)])
    everyone = [*tables, one, two]
    got = occupancy.scope_map(everyone)
    assert got == {r.pk: occupancy.scope_ids(r) for r in everyone}


def test_query_count_does_not_grow():
    def cost():
        svcs = list(Service.objects.filter(is_active=True))
        with CaptureQueriesContext(
            connection,
        ) as ctx:
            availability.next_free_map(svcs)
        return len(ctx)

    _week(_resource(type="staff"))
    _service()
    small = cost()
    for _ in range(5):
        _week(_resource(type="staff"))
        _service()
    svc = _service()
    svc.resources.set(list(Resource.objects.all()[:3]))
    assert cost() == small


def test_next_free_slot_does_not_query_per_day():
    svc = _service(duration_minutes=60, max_days_ahead=60)
    res = _resource(type="staff")
    _rule(res, _future_day(), "09:00", "09:30")  # час сюда не помещается ни в один день
    with CaptureQueriesContext(connection) as ctx:
        assert availability.next_free_slot(svc, max_days=60) is None
    assert len(ctx) < 15


def test_earliest_per_service_and_per_master():
    svcs, (anna, ben, course, _off) = _salon()
    found = availability.next_free_map(list(svcs.values()))
    by_service = availability.earliest_by_service(found)
    by_master = availability.earliest_by_resource(found)
    assert by_service[svcs["cut"].pk] == min(
        start for (svc, _res), start in found.items() if svc == svcs["cut"].pk
    )
    start, service_pk = by_master[ben.pk]
    assert start == min(s for (_svc, res), s in found.items() if res == ben.pk)
    assert found[(service_pk, ben.pk)] == start
    assert set(by_master) == {anna.pk, ben.pk, course.pk}


# --- кэш ---------------------------------------------------------------------------


@pytest.fixture
def _cached(settings):
    from apps.booking import next_free

    settings.NEXT_FREE_CACHE_TTL = 60
    keys = [next_free.cache_key(), next_free.cache_key() + ":lock"]
    cache.delete_many(keys)
    yield next_free
    cache.delete_many(keys)


def test_cache_is_off_in_tests_by_default(settings):
    assert settings.NEXT_FREE_CACHE_TTL == 0


def test_second_read_comes_from_cache(_cached):
    _week(_resource(type="staff"))
    _service()
    first = _cached.current()
    with CaptureQueriesContext(connection) as ctx:
        assert _cached.current() == first
    assert first and len(ctx) == 0


def test_cache_key_is_per_schema(_cached):
    with mock.patch.object(connections["default"], "schema_name", "andere"):
        other = _cached.cache_key()
    assert other != _cached.cache_key()


def test_past_time_from_cache_is_recomputed(_cached):
    res, svc = _resource(type="staff"), _service()
    _week(res)
    real = _cached.current()
    stale = {(svc.pk, res.pk): timezone.now() - timedelta(minutes=1)}
    cache.set(_cached.cache_key(), (timezone.now(), stale), 60)
    assert _cached.current() == real


def test_broken_cache_does_not_break_the_page(_cached):
    _week(_resource(type="staff"))
    _service()
    with (
        mock.patch.object(_cached.cache, "get", side_effect=ConnectionError),
        mock.patch.object(_cached.cache, "set", side_effect=ConnectionError),
    ):
        assert _cached.current()


def test_inactive_service_is_not_offered(_cached):
    _week(_resource(type="staff"))
    _service(is_active=False)
    assert _cached.current() == {}


def test_stale_cached_time_is_refused_when_booking(_cached):
    """Кэш — подсказка: пока он ещё показывает время, запись проверяет заново."""
    res, svc = _resource(type="staff"), _service(duration_minutes=60)
    _week(res)
    start = _cached.current()[(svc.pk, res.pk)]
    _busy(res, start)
    assert _cached.current()[(svc.pk, res.pk)] == start  # подсказка ещё старая
    assert availability.assign_resource(svc, start, resource=res) is None
    with pytest.raises(services.SlotTaken):
        services.book(
            resource=res, start=start, end=start + timedelta(hours=1), name="Neu", service=svc
        )


def test_only_one_request_recomputes_a_stale_copy(_cached):
    res, svc = _resource(type="staff"), _service(duration_minutes=60)
    _week(res)
    key = (svc.pk, res.pk)
    old = {key: _aware(_future_day(3), 9), (svc.pk, "x"): timezone.now() - timedelta(minutes=1)}
    cache.set(_cached.cache_key(), (timezone.now() - timedelta(minutes=2), old), 300)
    cache.add(_cached.cache_key() + ":lock", 1, 30)  # другой запрос уже считает
    with CaptureQueriesContext(connection) as ctx:
        assert _cached.current() == {key: old[key]}  # прошлая копия без прошедшего времени
    assert len(ctx) == 0
    cache.delete(_cached.cache_key() + ":lock")
    fresh = _cached.current()
    assert fresh[key] != old[key] and _cached.current() == fresh

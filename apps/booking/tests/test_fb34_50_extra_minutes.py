"""FB-34.50.33: доплата прибавляет и время. Показанная длина = занятая: на странице, в брони, при
правке в кабинете; столы, билеты и номера минут доплаты не замечают."""

from datetime import timedelta
from urllib.parse import quote

import pytest
from django.contrib.messages import get_messages
from django.utils import timezone

from apps.booking import public_views as views
from apps.booking import services
from apps.booking import views as cabinet
from apps.booking.models import Booking, ClosedDate
from apps.booking.tests.test_fb34_50_termin import _day, _env, _html, _request, salon  # noqa: F401
from apps.booking.tests.test_mx3_edit_extras import _req
from apps.booking.tests.test_services import _aware, _resource, _rule, _service
from apps.core import extras as extras_engine
from apps.core import extras_pages
from apps.core.models import Extra
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


def _care(minutes=15, **kwargs):
    return Extra.objects.create(
        **{"label": "Pflegekur", "price_cents": 1400, "scope": "booking", **kwargs},
        minutes=minutes,
    )


def _post(tenant, service, start, *extras):
    data = {"start": start, "name": "Vogel", "extra": [str(e.pk) for e in extras]}
    request = _request(tenant, "post", data)
    response = views.service_book(request, service.pk)
    return response, " ".join(str(m) for m in get_messages(request))


def _taken(resource, hour, minute=0, length=60):
    start = _aware(_day(1), hour, minute)
    return services.book(resource, start=start, end=start + timedelta(minutes=length), name="Alt")


def test_only_a_service_booking_carries_minutes():
    care = _care(scope="all")
    ids = [str(care.pk)]
    row = extras_engine.snapshot(ids, "booking", entity_kind="service", entity_id="1")
    assert extras_engine.total_minutes(row) == 15
    for scope in ("booking", "stays", "events"):  # стол, номер, билет
        assert extras_engine.total_minutes(extras_engine.snapshot(ids, scope)) == 0
    assert extras_engine.total_minutes([{"label": "alt", "price_cents": 5}, "x", None]) == 0


def test_salon_page_shows_and_books_the_longer_visit(salon):  # noqa: F811
    chair = _resource(capacity=1)
    _rule(chair, _day(1), "09:00", "12:00", 60)
    cut, care = _service(name="Schnitt", duration_minutes=60, price_cents=4200), _care()
    page = _html(views.service_detail, salon, cut.pk, extra=str(care.pk))
    assert "75 Minuten" in page and "+ 15 Min." in page and "Fertig um 10:15 Uhr" in page
    # 11:00 ещё доступно без доплаты, с ней визит не помещается до закрытия
    late = _aware(_day(1), 11)
    assert quote(late.isoformat()) in _html(
        views.service_slots, salon, cut.pk, tag=_day(1).isoformat()
    )
    assert quote(late.isoformat()) not in _html(
        views.service_slots, salon, cut.pk, tag=_day(1).isoformat(), extra=str(care.pk)
    )
    _post(salon, cut, _aware(_day(1), 9).isoformat(), care)
    booking = Booking.objects.get()
    assert booking.end - booking.start == timedelta(minutes=75)
    assert booking.total_cents == 5600
    done = views.termin_confirmation(_request(salon), booking.reference_code).content.decode()
    assert "60 Min." in done and "+ 15 Min." in done and "09:00 bis 10:15" in done


@pytest.mark.parametrize("own_design", [True, False])
def test_longer_visit_never_overlaps_the_next_one(salon, own_design):  # noqa: F811
    tenant = salon if own_design else TenantFactory(business_type="friseur")
    chair = _resource(capacity=1)
    _rule(chair, _day(1), "09:00", "12:00", 60)
    _taken(chair, 10)
    cut, care = _service(name="Schnitt", duration_minutes=60), _care()
    _response, said = _post(tenant, cut, _aware(_day(1), 9).isoformat(), care)
    assert Booking.objects.count() == 1 and "dauert der Termin länger" in said
    _post(tenant, cut, _aware(_day(1), 9).isoformat())
    assert Booking.objects.count() == 2


def test_group_of_times_gets_the_minutes_once():
    tenant = TenantFactory(business_type="friseur")
    chair = _resource(capacity=1)
    _rule(chair, _day(1), "09:00", "13:00", 60)
    cut, care = _service(name="Schnitt", duration_minutes=30), _care()
    starts = [_aware(_day(1), h).isoformat() for h in (9, 11)]
    _post(tenant, cut, starts, care)
    lengths = [b.end - b.start for b in Booking.objects.order_by("start")]
    assert lengths == [timedelta(minutes=45), timedelta(minutes=30)]


def test_usual_page_names_the_minutes():
    tenant = TenantFactory(business_type="friseur")
    _rule(_resource(capacity=1), _day(1), "09:00", "12:00", 60)
    cut, care = _service(name="Schnitt", duration_minutes=60), _care()
    when = {"tag": _day(1).isoformat(), "slot": _aware(_day(1), 9).isoformat()}
    page = _html(views.service_slots, tenant, cut.pk, **when)
    assert "+ 15 Min." in page
    Extra.objects.filter(pk=care.pk).update(minutes=0)
    page = _html(views.service_slots, tenant, cut.pk, **when)
    assert "Pflegekur" in page and "+ 15 Min." not in page


def _booked(care=None):
    chair = _resource(capacity=1)
    _rule(chair, _day(1), "09:00", "12:00", 60)
    cut = _service(name="Schnitt", duration_minutes=60, price_cents=4200, buffer_after_minutes=10)
    start = _aware(_day(1), 9)
    return services.book(
        chair, start=start, end=start + timedelta(minutes=60), name="Vogel", service=cut
    )


def _edit(booking, *extras):
    request = _req({"action": "extras", "extra": [str(e.pk) for e in extras]})
    cabinet.booking_action(request, pk=booking.pk)
    booking.refresh_from_db()
    return " ".join(str(m) for m in get_messages(request))


def test_cabinet_edit_moves_the_end_there_and_back():
    booking, care = _booked(), _care()
    _edit(booking, care)
    assert booking.end - booking.start == timedelta(minutes=75)
    assert booking.occupied_until - booking.end == timedelta(minutes=10)
    _edit(booking, care)  # сохранили ещё раз — длина не растёт
    assert booking.end - booking.start == timedelta(minutes=75)
    _edit(booking)
    assert booking.end - booking.start == timedelta(minutes=60) and booking.extras == []


def test_cabinet_edit_refuses_when_the_next_guest_is_there():
    booking, care = _booked(), _care(tracker="pool", pool_size=1)
    _taken(booking.resource, 10, 15)
    said = _edit(booking, care)
    assert booking.end - booking.start == timedelta(minutes=60) and booking.extras == []
    assert "danach ist nicht" in said


def test_minutes_changed_or_day_closed_later_do_not_touch_the_booking():
    """Ревью (HIGH): то же сохранение меняло длину, если доплате поправили минуты."""
    booking, care = _booked(), _care()
    assert "endet jetzt um 10:15" in _edit(booking, care)
    Extra.objects.filter(pk=care.pk).update(minutes=30)
    _edit(booking, care)
    assert booking.end - booking.start == timedelta(minutes=75)
    # снять доплату можно и в закрытый с тех пор день, и вплотную к соседу
    ClosedDate.objects.create(date=_day(1))
    _edit(booking)
    assert booking.end - booking.start == timedelta(minutes=60) and booking.extras == []


def test_started_visit_takes_the_extra_without_moving_its_end():
    """Ревью (HIGH): на расчёте доплату не давал внести следующий гость."""
    booking, care = _booked(), _care()
    now = timezone.now().replace(second=0, microsecond=0)
    times = {"start": now - timedelta(minutes=60), "end": now, "occupied_until": now}
    Booking.objects.filter(pk=booking.pk).update(**times)
    services.book(booking.resource, start=now, end=now + timedelta(minutes=60), name="Alt")
    _edit(booking, care)
    assert booking.end == now and booking.extras[0]["price_cents"] == 1400
    assert extras_engine.total_minutes(booking.extras) == 0
    _edit(booking)
    assert booking.end == now


def test_times_in_a_row_say_why_they_do_not_fit():
    tenant = TenantFactory(business_type="friseur")
    _rule(_resource(capacity=1), _day(1), "09:00", "13:00", 60)
    cut, care = _service(name="Schnitt", duration_minutes=60), _care()
    starts = [_aware(_day(1), h).isoformat() for h in (9, 10)]
    _response, said = _post(tenant, cut, starts, care)
    assert not Booking.objects.exists() and "dauert der Termin länger" in said


def test_owner_sets_the_minutes_and_an_old_form_keeps_them():
    data = {"label": "Pflegekur", "price": "14", "scope": "booking"}
    values, errors = extras_pages.parse({**data, "minutes": "15"}, full=True)
    assert values["minutes"] == 15 and not errors
    assert "minutes" in extras_pages.parse({**data, "minutes": "999"}, full=True)[1]
    # форма, открытая до выкладки, поля не знает — сохранённое не стирается
    assert "minutes" not in extras_pages.parse(data, full=True)[0]
    assert extras_pages._values_from_extra(_care())["minutes"] == "15"

"""FB-34.50.6: «Heute frei» — времена дня по всем услугам сразу.

Эталон — страница времени (`availability.service_slots`) и цена записи: предложенное здесь обязано
там быть, и за те же деньги."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.http import QueryDict
from django.test.utils import CaptureQueriesContext
from django.utils import timezone, translation

from apps.booking import availability, today_free
from apps.booking.models import ClosedDate, Resource, Service
from apps.booking.tests.test_e44b_variants_s2 import _variant
from apps.booking.tests.test_fb34_next_free import _busy, _salon
from apps.booking.tests.test_services import _aware, _rule, _service
from apps.promotions.tests.factories import PromotionFactory
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _env(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    with translation.override("de"):
        yield


def _day(n):
    return timezone.localdate() + timedelta(days=n)


def _master(name, **kw):
    return Resource.objects.create(name=name, type="staff", **kw)


def _board(query="", **kw):
    tenant = TenantFactory.build(schema_name="barber", business_type="friseur")
    return today_free.board(tenant, QueryDict(query), **kw)


def _times(data):
    return [t for p in data["parts"] for t in p["times"]]


@pytest.fixture
def barber():
    """Один мастер, завтра 9–12: борода 20 минут, стрижка 30, вместе 60."""
    konrad = _master("Konrad")
    _rule(konrad, _day(1), "09:00", "12:00", 10)
    return {
        "konrad": konrad,
        "bart": _service(name="Bart", duration_minutes=20, price_cents=1900),
        "schnitt": _service(name="Haarschnitt", duration_minutes=30, price_cents=2900),
        "beides": _service(name="Schnitt und Bart", duration_minutes=60, price_cents=4600),
    }


def test_every_start_is_one_the_time_page_offers():
    _salon()
    services = list(Service.objects.filter(is_active=True))
    grid = availability.day_starts(services, _day(0), _day(10))
    pairs = 0
    for service in services:
        for resource in availability.service_pool(service):
            for n in range(11):
                slow = availability.service_slots(service, _day(n), resource=resource)
                assert grid.get(_day(n), {}).get((service.pk, resource.pk), []) == slow
                pairs += bool(slow)
    assert pairs


def test_a_longer_service_than_the_gap_is_not_offered(barber):
    # свободно 9:00–9:30 и 11:00–12:00
    _busy(barber["konrad"], _aware(_day(1), 9, 30), 90)
    data = _board()
    short = next(t for t in _times(data) if timezone.localtime(t["start"]).hour == 9)
    assert short["minutes"] == 30 and barber["beides"].pk not in short["services"]
    assert [o["name"] for o in short["says"]["names"]] == ["Bart", "Haarschnitt"]
    wide = next(t for t in _times(data) if timezone.localtime(t["start"]).hour == 11)
    assert wide["says"] == {"all": True} and wide["width"] == 100 and short["width"] == 50
    picked = _board(_query(short["href"]))["pick"]
    assert [s["name"] for s in picked["services"]] == ["Bart", "Haarschnitt"]


def _query(href):
    return href.lstrip("?")


def test_time_then_service_then_booking_link(barber):
    data = _board()
    assert data["pick"] is None and data["day"] == _day(1) and not data["today"]
    first = _times(data)[0]
    pick = _board(_query(first["href"]))["pick"]
    assert pick["start"] == first["start"] and pick["master"] == "Konrad"
    assert pick["service"] is None
    cut = next(s for s in pick["services"] if s["name"] == "Haarschnitt")
    done = _board(_query(cut["href"]), tail="&embed=1")["pick"]["service"]
    assert done["price"] == 29 and done["name"] == "Haarschnitt"
    book = QueryDict(_query(done["book"]))
    assert book["tag"] == _day(1).isoformat() and book["embed"] == "1"
    assert book["slot"] == first["start"].isoformat()
    assert book["resource"] == str(barber["konrad"].pk)


def test_price_is_the_one_for_this_time_and_master(barber):
    first = _times(_board())[0]["start"]
    PromotionFactory(
        service=barber["bart"],
        price_override=Decimal("15.00"),
        status="active",
        target_rules={"weekdays": [first.weekday()], "hour_from": 9, "hour_to": 10},
    )

    def price(start):
        picked = _board(f"tag={_day(1)}&slot={start.isoformat().replace('+', '%2B')}")["pick"]
        row = next(s for s in picked["services"] if s["name"] == "Bart")
        return row["price"], row.get("old_price")

    assert price(first) == (15, 19)
    assert price(_aware(_day(1), 11)) == (19, None)


def test_plain_variant_travels_to_the_booking(barber):
    kurz = _variant(barber["bart"], "Kurz", price=0, minutes=0)
    _variant(barber["bart"], "Voll", price=500, minutes=10)
    start = _times(_board())[0]["start"].isoformat().replace("+", "%2B")
    row = _board(f"slot={start}&leistung={barber['bart'].pk}")["pick"]["service"]
    assert f"variante={kurz.pk}" in row["book"] and row["price"] == 19


def test_day_without_time_shows_the_next_one_and_other_days(barber):
    for n in (2, 3, 4, 5, 6):
        _rule(barber["konrad"], _day(n), "14:00", "16:00", 10)
    ClosedDate.objects.create(date=_day(1))
    data = _board()
    assert data["next_day"] and data["day"] == _day(2)
    assert [o["day"] for o in data["others"]] == [_day(3), _day(4), _day(5), _day(6)]
    assert timezone.localtime(data["others"][0]["start"]).hour == 14
    again = _board(_query(data["others"][1]["href"]))
    assert again["day"] == _day(4) and _day(2) in [o["day"] for o in again["others"]]
    # закрытый, прошлый и выдуманный день — ближайший свободный, а не ошибка
    for raw in (_day(1), _day(-3), "x", "9999-12-31"):
        assert _board(f"tag={raw}")["day"] == _day(2)


def test_far_free_day_is_found_and_nothing_free_is_said(barber):
    ClosedDate.objects.bulk_create(ClosedDate(date=_day(n)) for n in range(0, 21))
    assert _board()["day"] == _day(22)
    ClosedDate.objects.bulk_create(ClosedDate(date=_day(n)) for n in range(21, 100))
    assert _board() is None


def test_taken_time_is_said_not_replaced(barber):
    first = _times(_board())[0]["start"]
    query = f"slot={first.isoformat().replace('+', '%2B')}&leistung={barber['bart'].pk}"
    assert _board(query)["pick"]["service"]
    _busy(barber["konrad"], first, 20)
    data = _board(query)
    assert data["lost"] and data["pick"] is None


def test_only_what_can_be_booked_online(barber):
    barber["beides"].primary_action = "request"
    barber["beides"].save()
    inside = _master("Emil", bookable_online=False)
    _rule(inside, _day(1), "07:00", "08:00", 10)
    data = _board()
    names = {o for t in _times(data) for o in t["services"]}
    assert barber["beides"].pk not in names
    assert min(t["start"] for t in _times(data)) == _aware(_day(1), 9)
    # место без имени человека («Stuhl 1») не называем «bei …»
    barber["konrad"].type = "room"
    barber["konrad"].save()
    assert {t["master"] for t in _times(_board())} == {""}


def test_few_times_per_part_and_the_chosen_one_stays(barber):
    data = _board()
    assert [p["key"] for p in data["parts"]] == ["vm"] and data["more"]
    assert len(_times(data)) <= today_free.PER_PART
    odd = _aware(_day(1), 9, 10)
    assert odd not in [t["start"] for t in _times(data)]
    chosen = [t for t in _times(_board(f"slot={odd.isoformat().replace('+', '%2B')}"))]
    assert [t["start"] for t in chosen if t["selected"]] == [odd]


def test_queries_do_not_grow_with_services_and_masters(barber):
    start = _times(_board())[0]["start"].isoformat().replace("+", "%2B")

    def count():
        with CaptureQueriesContext(connection) as seen:
            _board(f"slot={start}")
        return len(seen)

    few = count()
    for i in range(6):
        _service(name=f"Mehr {i}", duration_minutes=20)
        _rule(_master(f"M{i}"), _day(1), "09:00", "12:00", 10)
    assert count() == few


def test_every_master_brings_their_services(barber):
    """Мастер подлиннее не закрывает собой чужую услугу: в 9:00 можно и к нему, и к другому."""
    anna = _master("Anna")
    _rule(anna, _day(1), "09:00", "12:00", 10)
    farbe = _service(name="Farbe", duration_minutes=120, price_cents=8000)
    farbe.resources.set([anna])
    for service in (barber["bart"], barber["schnitt"], barber["beides"]):
        service.resources.set([barber["konrad"]])
    first = _times(_board())[0]
    assert set(first["services"]) == {
        farbe.pk,
        *(barber[k].pk for k in ("bart", "schnitt", "beides")),
    }
    assert first["master"] == ""  # двое — одно имя было бы неправдой
    picked = _board(_query(first["href"]))["pick"]
    for name, who in (("Farbe", anna), ("Bart", barber["konrad"])):
        row = next(s for s in picked["services"] if s["name"] == name)
        chosen = _board(_query(row["href"]))["pick"]
        assert chosen["master"] == who.name
        assert QueryDict(_query(chosen["service"]["book"]))["resource"] == str(who.pk)


def test_same_length_is_counted_once(barber, monkeypatch):
    seen = []
    real = availability._Board.starts
    monkeypatch.setattr(
        availability._Board,
        "starts",
        lambda self, job, day: seen.append(job.key) or real(self, job, day),
    )
    _board()
    few = len(seen)
    for i in range(8):
        _service(name=f"Mehr {i}", duration_minutes=20)
    seen.clear()
    _board()
    assert few and len(seen) == few


def test_day_asked_by_address_is_not_called_the_next_free(barber):
    _rule(barber["konrad"], _day(3), "14:00", "16:00", 10)
    assert _board(f"tag={_day(3)}")["next_day"] is False
    assert _board("tag=x")["next_day"] is True
    # дальше ближайших дней — считаем именно его
    far = _board(f"tag={_day(29)}")
    assert far["day"] == _day(29) and far["others"]

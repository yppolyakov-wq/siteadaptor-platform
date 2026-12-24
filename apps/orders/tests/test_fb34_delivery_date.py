"""FB-34 D7: срок доставки датой — рабочие дни, праздники, час отсечки, снимок в заказе."""

import datetime as dt
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from django.utils import translation

from apps.core import closures
from apps.orders import delivery_choice, delivery_date, shipping, shipping_admin
from apps.orders.models import ShippingMethod

BERLIN = ZoneInfo("Europe/Berlin")
DE = SimpleNamespace(country="DE")


def _m(**kw):
    kw = {"kind": "carrier", "carrier": "dhl", "days_min": 1, "days_max": 2, **kw}
    return ShippingMethod(**{"cutoff": "14:00", "ship_region": "NW", **kw})


def _at(day, hour=10):
    return dt.datetime.combine(dt.date.fromisoformat(day), dt.time(hour), tzinfo=BERLIN)


def _iso(method, now, tenant=DE):
    return [d.isoformat() for d in delivery_date.window(method, tenant, now)]


@pytest.fixture(autouse=True)
def _open(monkeypatch):
    monkeypatch.setattr(closures, "closed_days", lambda *a, **k: {})


@pytest.mark.parametrize(
    "now,hour,want",
    [
        ("2027-03-09", 10, ["2027-03-10", "2027-03-11"]),  # вторник до 14:00
        ("2027-03-09", 14, ["2027-03-11", "2027-03-12"]),  # ровно в 14:00 — уже завтра
        ("2027-03-12", 15, ["2027-03-16", "2027-03-17"]),  # пятница после отсечки
        ("2027-03-13", 9, ["2027-03-16", "2027-03-17"]),  # суббота
        ("2027-03-25", 10, ["2027-03-30", "2027-03-31"]),  # Karfreitag и Ostermontag
        ("2026-12-23", 15, ["2026-12-28", "2026-12-29"]),  # 24.12 — рабочий, 25–26.12 — нет
        ("2026-12-31", 15, ["2027-01-05", "2027-01-07"]),  # год и 6.1 (праздник части земель)
    ],
)
def test_window(now, hour, want):
    assert _iso(_m(), _at(now, hour)) == want


def test_handling_days_and_missing_cutoff_make_it_later():
    now = _at("2027-03-09", 8)
    assert _iso(_m(handling_days=2), now) == ["2027-03-12", "2027-03-15"]
    assert _iso(_m(cutoff=""), now) == ["2027-03-11", "2027-03-12"]


def test_holiday_of_the_own_state_stops_packing_only_there():
    """Fronleichnam 27.05.2027 — в NW праздник, в Берлине рабочий; земля неизвестна — праздник."""
    now = _at("2027-05-27", 9)
    berlin = _iso(_m(ship_region="BE"), now)
    assert _iso(_m(ship_region="NW"), now) == _iso(_m(ship_region=""), now) != berlin
    assert berlin[0] == "2027-05-28"


def test_own_closing_days_delay_the_packing(monkeypatch):
    shut = {dt.date(2027, 3, d): "Ferien" for d in (9, 10, 11)}
    monkeypatch.setattr(closures, "closed_days", lambda *a, **k: shut)
    assert _iso(_m(), _at("2027-03-09")) == ["2027-03-15", "2027-03-16"]


def test_same_day_courier_and_broken_data():
    assert _iso(_m(kind="courier", days_min=0, days_max=0), _at("2027-03-09")) == ["2027-03-09"] * 2
    assert delivery_date.window(_m(days_max=None), DE) is None
    assert _iso(_m(cutoff="kaputt", ship_region="ZZ"), _at("2027-03-09"))[0] == "2027-03-11"


@pytest.mark.parametrize("country", ["AT", "CH", "FR", ""])
def test_other_countries_do_not_crash(country):
    assert _iso(_m(ship_region=""), _at("2027-03-09"), SimpleNamespace(country=country))


@pytest.mark.parametrize(
    "lang,text",
    [
        ("de", "Do, 13. – Fr, 14. März"),
        ("en", "Thu, 13 – Fri, 14 March"),
        ("ru", "Чт, 13 – Пт, 14 марта"),
    ],
)
def test_text(lang, text):
    with translation.override(lang):
        got = delivery_date.format_window(dt.date(2025, 3, 13), dt.date(2025, 3, 14))
    assert got.lower() == text.lower()


def test_text_over_a_month_and_one_day():
    with translation.override("de"):
        assert (
            delivery_date.format_window(dt.date(2025, 3, 31), dt.date(2025, 4, 1))
            == "Mo, 31. März – Di, 1. April"
        )
        assert (
            delivery_date.format_window(dt.date(2025, 4, 1), dt.date(2025, 4, 1)) == "Di, 1. April"
        )


def test_without_days_the_owner_text_stays():
    m = _m(days_min=None, days_max=None, delivery_time="2–4 Tage")
    assert delivery_date.time_text(m, DE) == "2–4 Tage"


def test_order_snapshot_has_the_date_but_not_for_prepayment(monkeypatch):
    monkeypatch.setattr(delivery_date.timezone, "localtime", lambda *a: _at("2025-03-12"))
    m = _m()
    with translation.override("de"):
        choice = delivery_choice.DeliveryChoice(method=m, snapshot=delivery_choice._snapshot(m, DE))
        dated = delivery_choice.snapshot_for(choice, "stripe")["shipping_label"]
        prepaid = delivery_choice.snapshot_for(choice, "vorkasse")["shipping_label"]
    assert dated.endswith("Do, 13. – Fr, 14. März")
    assert prepaid.endswith("1–3 Werktage nach Zahlungseingang") and "März" not in prepaid


def test_soonest_skips_pickup_and_methods_that_cannot_carry(monkeypatch):
    slow, fast = _m(days_min=5, days_max=6, bulky_ok=True), _m()
    monkeypatch.setattr(shipping, "methods", lambda t: [_m(kind="pickup"), slow, fast])
    now = _at("2025-03-12")
    with translation.override("de"):
        assert delivery_date.soonest(DE, now=now) == "Do, 13. – Fr, 14. März"
        bulky = SimpleNamespace(bulky=True, shipping_weight_g=100)
        assert "13." not in delivery_date.soonest(DE, product=bulky, now=now)


def _parse(kind="carrier", **post):
    from django.http import QueryDict

    q = QueryDict(mutable=True)
    q.update({"sec_days": "1", "carrier": "dhl", "fee": "4,99", "delivery_time": "x", **post})
    return shipping_admin.parse(q, kind)


def test_owner_form():
    ok = _parse(days_min="1", days_max="2", handling_days="1", cutoff="14:00", ship_region="NW")
    assert not ok.errors
    assert [ok.values[k] for k in ("days_min", "days_max", "handling_days", "cutoff")] == [
        1,
        2,
        1,
        "14:00",
    ]
    for bad in (
        {"days_min": "1"},
        {"days_min": "3", "days_max": "2"},
        {"days_min": "0", "days_max": "2"},
        {"days_min": "x", "days_max": "2"},
        {"days_min": "1", "days_max": "31"},
        {"cutoff": "25:00"},
    ):
        assert _parse(**bad).errors, bad
    assert not _parse("courier", days_min="0", days_max="0").errors


def test_form_without_the_fields_does_not_wipe_them():
    from django.http import QueryDict

    assert "days_min" not in shipping_admin.parse(QueryDict("carrier=dhl&fee=1"), "carrier").values


def test_soonest_does_not_promise_the_city_courier_to_everyone(monkeypatch):
    courier = _m(kind="courier", days_min=0, days_max=0)
    now = _at("2025-03-12")
    with translation.override("de"):
        monkeypatch.setattr(shipping, "methods", lambda t: [courier, _m()])
        assert delivery_date.soonest(DE, now=now) == "Do, 13. – Fr, 14. März"
        monkeypatch.setattr(shipping, "methods", lambda t: [courier])
        assert delivery_date.soonest(DE, now=now) == "Mi, 12. März"

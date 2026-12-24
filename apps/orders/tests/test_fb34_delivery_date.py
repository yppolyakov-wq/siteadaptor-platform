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
        dated = delivery_choice.snapshot_for(choice, "stripe", DE)["shipping_label"]
        prepaid = delivery_choice.snapshot_for(choice, "vorkasse", DE)["shipping_label"]
    assert dated.endswith("Do, 13. – Fr, 14. März")
    assert prepaid.endswith("1–3 Werktage (Mo–Fr) nach Zahlungseingang") and "März" not in prepaid


def _product(**kw):
    return SimpleNamespace(
        **{"bulky": False, "shipping_weight_g": 100, "in_stock": True, "primary_action": "", **kw}
    )


def test_soonest_skips_pickup_and_methods_that_cannot_carry(monkeypatch):
    slow, fast = _m(days_min=5, days_max=6, bulky_ok=True), _m()
    monkeypatch.setattr(shipping, "methods", lambda t: [_m(kind="pickup"), slow, fast])
    now = _at("2025-03-12")
    with translation.override("de"):
        assert delivery_date.soonest(DE, now=now) == "Do, 13. – Fr, 14. März"
        bulky = _product(bulky=True)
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
        {"days_min": "0", "days_max": "0000999999"},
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


def _shop(**kw):
    return SimpleNamespace(
        **{"country": "DE", "vorkasse_enabled": True, "bank_iban": "DE00", "site_config": {}, **kw}
    )


def _render(tenant, method, monkeypatch):
    from django.template.loader import render_to_string

    monkeypatch.setattr(shipping, "methods", lambda t: [method])
    monkeypatch.setattr(delivery_date.timezone, "localtime", lambda *a: _at("2025-03-12"))
    with translation.override("de"):
        ctx = delivery_choice.context(tenant, 1000)
        return render_to_string(
            "storefront/_fulfillment_choice.html",
            {**ctx, "request": SimpleNamespace(tenant=tenant, csp_nonce="")},
        )


def test_one_method_also_says_that_prepayment_starts_later(monkeypatch):
    html = _render(_shop(), _m(), monkeypatch)
    assert "Do, 13. – Fr, 14. März" in html and "data-ship-date-note" in html
    assert "data-ship-date-note" not in _render(_shop(bank_iban=""), _m(), monkeypatch)
    only = _render(_shop(), _m(payment_methods=["vorkasse"]), monkeypatch)
    assert "nach Zahlungseingang" in only and "März" not in only


def test_a_request_cart_promises_no_date(monkeypatch):
    shop = _shop(site_config={"quote_cart": True})
    html = _render(shop, _m(), monkeypatch)
    assert "März" not in html and "1–3 Werktage" in html
    assert delivery_date.soonest(shop, now=_at("2025-03-12")) == ""


def test_no_date_for_a_product_that_cannot_be_bought(monkeypatch):
    monkeypatch.setattr(shipping, "methods", lambda t: [_m()])
    now = _at("2025-03-12")
    assert delivery_date.soonest(DE, product=_product(), now=now)
    assert not delivery_date.soonest(DE, product=_product(in_stock=False), now=now)
    assert not delivery_date.soonest(DE, product=_product(primary_action="request"), now=now)
    monkeypatch.setattr(shipping, "methods", lambda t: [_m(payment_methods=["vorkasse"])])
    assert not delivery_date.soonest(_shop(), product=_product(), now=now)


def test_days_win_over_the_old_text_everywhere():
    m = _m(delivery_time="2–4 Tage")
    with translation.override("de"):
        assert delivery_date.general_text(m) == "1–3 Werktage (Mo–Fr)"


def test_closed_beyond_the_horizon_promises_nothing(monkeypatch):
    day = dt.date(2027, 3, 9)
    ever = {day + dt.timedelta(days=i): "" for i in range(400)}
    monkeypatch.setattr(closures, "closed_days", lambda *a, **k: ever)
    monkeypatch.setattr(delivery_date.timezone, "localtime", lambda *a: _at("2027-03-09"))
    m = _m(delivery_time="2–4 Tage")
    assert delivery_date.time_text(m, DE) == ""
    assert delivery_date.after_payment_text(m, DE) == ""


def test_prepayment_names_the_closure(monkeypatch):
    closed = {dt.date(2025, 3, 12) + dt.timedelta(days=i): "" for i in range(9)}
    monkeypatch.setattr(closures, "closed_days", lambda *a, **k: closed)
    monkeypatch.setattr(delivery_date.timezone, "localtime", lambda *a: _at("2025-03-12"))
    with translation.override("de"):
        assert delivery_date.after_payment_text(_m(), DE) == (
            "nach Zahlungseingang, nicht vor Mo, 24. März"
        )


@pytest.mark.parametrize(
    "country,region,day",
    [("DE", "BY", "2028-08-15"), ("DE", "SN", "2027-05-27")],
)
def test_holidays_of_a_part_of_the_region_count(country, region, day):
    day = dt.date.fromisoformat(day)
    assert day in delivery_date.public_holidays(country, region, day.year)


def test_one_closure_query_for_all_methods(monkeypatch):
    calls = []
    monkeypatch.setattr(closures, "closed_days", lambda *a, **k: calls.append(1) or {})
    monkeypatch.setattr(shipping, "methods", lambda t: [_m(), _m(), _m()])
    delivery_choice.context(_shop(), 1000)
    assert len(calls) == 1
    delivery_date.soonest(_shop())
    assert len(calls) == 2


def test_own_courier_does_not_drive_during_the_closure(monkeypatch):
    closed = {dt.date(2027, 3, 6) + dt.timedelta(days=i): "" for i in range(16)}
    monkeypatch.setattr(closures, "closed_days", lambda *a, **k: closed)
    now = _at("2027-03-05")
    assert _iso(_m(kind="courier"), now) == ["2027-03-22", "2027-03-23"]
    assert _iso(_m(), now)[0] == "2027-03-09"  # посылку везёт компания


def test_unreadable_closures_mean_no_date(monkeypatch):
    def broken(*a, strict=False, **k):
        assert strict
        raise RuntimeError

    monkeypatch.setattr(closures, "closed_days", broken)
    assert delivery_date.window(_m(), DE) is None
    assert delivery_date.time_text(_m(delivery_time="2–4 Tage"), DE) == ""


def test_parcel_without_days_keeps_the_courier_date_out(monkeypatch):
    undated = _m(days_min=None, days_max=None)
    monkeypatch.setattr(shipping, "methods", lambda t: [undated, _m(kind="courier", days_min=0)])
    assert delivery_date.soonest(DE, now=_at("2025-03-12")) == ""

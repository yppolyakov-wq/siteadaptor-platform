"""FB-34.20: что есть в выбранный день и «wieder am …»."""

from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.catalog.day_range import DayRange
from apps.catalog.tests.factories import ProductFactory
from apps.core import closures

TUE = date(2027, 3, 9)
SAT = TUE + timedelta(days=4)
WED = TUE + timedelta(days=1)
WEEK = {str(d): ["06:00", "18:00"] for d in range(6)}  # воскресенье закрыто


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr("django.utils.timezone.localdate", lambda *a, **k: TUE)


def _range(monkeypatch, closed=(), hours=WEEK):
    monkeypatch.setattr(closures, "closed_days", lambda *a, **k: dict.fromkeys(closed, ""))
    return DayRange(SimpleNamespace(opening_hours_structured=hours), TUE)


def test_only_on_its_weekday_and_named_next_day(monkeypatch):
    r = _range(monkeypatch)
    rosinen = ProductFactory.build(available_weekdays=[2])
    assert not r.has(rosinen, SAT)
    assert r.next_day(rosinen, SAT) == WED + timedelta(days=7)
    assert r.has(rosinen, WED)


def test_next_day_skips_closed_days(monkeypatch):
    r = _range(monkeypatch, closed=[WED])
    rosinen = ProductFactory.build(available_weekdays=[2])
    assert not r.has(rosinen, WED)
    assert r.next_day(rosinen, TUE) == WED + timedelta(days=7)
    assert r.next_day(ProductFactory.build(available_weekdays=[6]), TUE) is None  # всегда закрыто


def test_past_and_sunday_are_not_offered(monkeypatch):
    r = _range(monkeypatch)
    daily = ProductFactory.build()
    assert r.has(daily, TUE)
    assert not r.has(daily, TUE - timedelta(days=1))
    assert not r.has(daily, SAT + timedelta(days=1))
    assert _range(monkeypatch, hours=None).has(daily, SAT + timedelta(days=1))


def test_sold_out_today_promises_no_day(monkeypatch):
    """Сервер такой товар не продаёт ни на какой день — показ говорит то же."""
    r = _range(monkeypatch)
    gone = ProductFactory.build(sold_out_until=TUE)
    assert not r.has(gone, SAT) and r.next_day(gone, TUE) is None
    assert r.has(ProductFactory.build(sold_out_until=TUE - timedelta(days=1)), SAT)


def test_lead_and_limit_are_respected(monkeypatch):
    r = _range(monkeypatch)
    torte = ProductFactory.build(order_lead_days=4)
    assert not r.has(torte, SAT - timedelta(days=1)) and r.has(torte, SAT)
    assert r.next_day(torte, TUE) == SAT
    near = ProductFactory.build(order_ahead_days=2)
    assert r.has(near, TUE + timedelta(days=2)) and not r.has(near, TUE + timedelta(days=3))


@pytest.mark.django_db
def test_products_cost_no_queries():
    r = DayRange(SimpleNamespace(opening_hours_structured=WEEK), TUE)
    goods = [ProductFactory.build(available_weekdays=[2]) for _ in range(40)]
    with CaptureQueriesContext(
        connection,
    ) as seen:
        for p in goods:
            r.has(p, SAT)
            r.next_day(p, SAT)
    assert len(seen) == 0


def test_reads_closures_as_far_as_an_order_may_go(monkeypatch):
    asked = {}
    monkeypatch.setattr(
        closures, "closed_days", lambda start, end, tenant=None: asked.update(end=end) or {}
    )
    DayRange(SimpleNamespace(opening_hours_structured=WEEK), TUE)
    assert asked["end"] >= TUE + timedelta(days=180)


def test_next_day_is_after_the_asked_one_and_looks_four_weeks(monkeypatch):
    r = _range(monkeypatch)
    assert r.next_day(ProductFactory.build(), TUE) == WED
    shut = [TUE + timedelta(days=i) for i in range(20)]
    far = _range(monkeypatch, closed=shut)
    assert far.next_day(ProductFactory.build(), TUE) == TUE + timedelta(days=20)


def test_limit_shorter_than_the_lead_is_ignored_like_in_the_grid(monkeypatch):
    odd = ProductFactory.build(order_lead_days=4, order_ahead_days=2)
    assert _range(monkeypatch).has(odd, SAT)


def test_today_is_one_for_the_whole_page(monkeypatch):
    r = _range(monkeypatch)
    monkeypatch.setattr("django.utils.timezone.localdate", lambda *a, **k: SAT)
    assert not r.has(ProductFactory.build(sold_out_until=TUE), SAT)
    assert r.has(ProductFactory.build(order_lead_days=1), WED)

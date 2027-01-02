"""FB-33 26c (roadmap `21i-one-rule`, план стопки 26 §1.1, вопрос 1 — по рекомендации).

Одно правило «событие началось / прошло» — `apps/events/services.py`: `is_over` (конец, без
`ends_at` — начало, раньше «сейчас»), `has_started` (`starts_at <= now`) и выражения выборок
`not_started_q`, `not_over_q` (с `prefix` для выборок по связи). Места зовут их, а не сравнивают
`starts_at`/`ends_at` с «сейчас» сами; законные окна — белым списком ниже, с причиной.
"""

from __future__ import annotations

import ast
import re
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from django.utils import timezone

from apps.events import listing
from apps.events.models import Event

pytestmark = pytest.mark.django_db
ROOT = Path(__file__).resolve().parents[3]
_KW = re.compile(r"(^|__)(starts_at|ends_at)__(gt|gte|lt|lte)$")

#: (файл, функция) → почему своё сравнение с «сейчас» законно
WINDOWS = {
    ("apps/events/services.py", "has_started"): "само правило",
    ("apps/events/tasks.py", "send_due_event_reminders"): "окно напоминания «за N часов до»",
    ("apps/events/tasks.py", "check_due_min_participants"): "окно проверки минимума до начала",
    ("apps/events/listing.py", "upcoming_events"): "блок «ближайшие» витрины — от начала",
    ("apps/events/models.py", "upcoming_prefetch"): "заезды тура: стартовавший недоступен (1g)",
    ("apps/events/models.py", "upcoming_departures"): "заезды тура: стартовавший недоступен (1g)",
    ("apps/events/models.py", "upcoming_events"): "менеджер «опубликованные будущие» (1g)",
    ("apps/events/public_views.py", "veranstaltung_calendar"): "окно месяца календаря",
    ("apps/events/schedule.py", "_on_sale"): "афиша: вечера, которые ещё не начались",
    ("apps/events/schedule.py", "week"): "афиша: граница семи дней",
    ("apps/events/schedule.py", "month"): "афиша: границы листа месяца",
    ("apps/events/public_views.py", "veranstaltung_ical_feed"): "окно iCal-фида",
}


def _files():
    events = ROOT / "apps" / "events"
    out = [p for p in events.rglob("*.py") if not {"tests", "migrations"} & set(p.parts)]
    return [*out, ROOT / "apps" / "core" / "balance_pay.py"]


def _own_comparisons():
    found = set()
    for path in _files():
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(fn):
                hit = isinstance(node, ast.keyword) and node.arg and _KW.search(node.arg)
                if isinstance(node, ast.Compare):
                    parts = [node.left, *node.comparators]
                    hit = any(
                        isinstance(x, ast.Attribute) and x.attr in ("starts_at", "ends_at")
                        for x in parts
                    ) and any(isinstance(o, ast.Lt | ast.LtE | ast.Gt | ast.GtE) for o in node.ops)
                if hit:
                    found.add((rel, fn.name))
    return found


def test_no_own_started_or_over_comparisons_outside_windows():
    extra = _own_comparisons() - set(WINDOWS)
    assert not extra, f"сравнение с «сейчас» мимо services.has_started/not_*_q: {sorted(extra)}"


def test_windows_whitelist_is_not_stale():
    assert set(WINDOWS) <= _own_comparisons()


def test_has_started_boundary():
    from apps.events.services import has_started

    now = timezone.now()
    assert has_started(Event(starts_at=now), now) is True
    assert has_started(Event(starts_at=now + timedelta(seconds=1)), now) is False


def _ev(start_h, end_h=None, sid=None):
    now = timezone.now()
    return Event.objects.create(
        title=f"T {uuid.uuid4().hex[:6]}",
        starts_at=now + timedelta(hours=start_h),
        ends_at=None if end_h is None else now + timedelta(hours=end_h),
        status=Event.STATUS_PUBLISHED,
        series_id=sid,
    )


def test_q_expressions_match_python_rule():
    from apps.events.services import has_started, is_over, not_over_q, not_started_q

    rows = [_ev(-5, -3), _ev(-1, 2), _ev(3, 5), _ev(-2), _ev(4)]
    now = timezone.now()
    ids = [e.pk for e in rows]
    not_over = set(Event.objects.filter(not_over_q(now), pk__in=ids).values_list("pk", flat=True))
    assert not_over == {e.pk for e in rows if not is_over(e, now)}
    not_started = set(
        Event.objects.filter(not_started_q(now), pk__in=ids).values_list("pk", flat=True)
    )
    assert not_started == {e.pk for e in rows if not has_started(e, now)}


def test_series_running_date_is_among_future_not_past():
    sid = uuid.uuid4()
    head = _ev(48, 50, sid)
    past, running, future = _ev(-5, -3, sid), _ev(-1, 2, sid), _ev(24, 26, sid)
    no_end_past = _ev(-2, None, sid)
    data = listing.event_dates(head, "")
    assert [r["event"].pk for r in data["rows"]] == [running.pk, future.pk]
    assert {r["event"].pk for r in data["past"]} == {past.pk, no_end_past.pk}


def test_transfer_targets_skip_running_event():
    from apps.events.services import transfer_targets

    sid = uuid.uuid4()
    head = _ev(48, 50, sid)
    running, future = _ev(-1, 2, sid), _ev(24, 26, sid)
    ticket = type("T", (), {"event": head})()
    pks = set(transfer_targets(ticket).values_list("pk", flat=True))
    assert future.pk in pks and running.pk not in pks

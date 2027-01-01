"""FB-34.70.0 (б): повтор события сохраняет местное время через перевод часов.

`_shift` прибавлял недели к UTC: курс «19:00» после последнего воскресенья октября становился
«18:00», а весной — «20:00»."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from apps.events import services
from apps.events.models import Event

pytestmark = pytest.mark.django_db
BERLIN = ZoneInfo("Europe/Berlin")


def _series(start, end=None, *, interval="weekly", count=1):
    event = Event.objects.create(
        title="Kurs", starts_at=start, ends_at=end, status=Event.STATUS_PUBLISHED
    )
    event.refresh_from_db()  # из базы время приходит в UTC — как во вьюхе
    made = services.create_series(event, interval=interval, count=count)
    return event, [Event.objects.get(pk=e.pk) for e in made]


def _local(dt):
    return timezone.localtime(dt, BERLIN).strftime("%d.%m.%Y %H:%M")


@pytest.mark.parametrize(
    ("start", "interval", "expected"),
    [
        (datetime(2027, 10, 27, 19, 0), "weekly", ["03.11.2027 19:00", "10.11.2027 19:00"]),
        (datetime(2027, 3, 24, 19, 0), "weekly", ["31.03.2027 19:00", "07.04.2027 19:00"]),
        (datetime(2027, 10, 20, 9, 30), "biweekly", ["03.11.2027 09:30", "17.11.2027 09:30"]),
        (datetime(2027, 1, 31, 19, 0), "monthly", ["28.02.2027 19:00", "31.03.2027 19:00"]),
        # полночь по Берлину — это вчера по UTC: месяц и день считаются по местной дате
        (datetime(2027, 6, 1, 0, 30), "monthly", ["01.07.2027 00:30", "01.08.2027 00:30"]),
    ],
)
def test_local_time_survives_clock_change(start, interval, expected):
    _source, made = _series(start.replace(tzinfo=BERLIN), interval=interval, count=2)
    assert [_local(e.starts_at) for e in made] == expected


def test_end_keeps_its_local_time_too():
    start = datetime(2027, 10, 27, 19, 0, tzinfo=BERLIN)
    _source, made = _series(start, start.replace(hour=21), count=1)
    assert _local(made[0].ends_at) == "03.11.2027 21:00"


def test_hour_that_does_not_exist_moves_forward():
    """28.03.2027 02:30 не бывает: часы прыгают с 02:00 на 03:00 — запись существует."""
    start = datetime(2027, 3, 21, 2, 30, tzinfo=BERLIN)
    _source, made = _series(start, count=2)
    assert [_local(e.starts_at) for e in made] == ["28.03.2027 03:30", "04.04.2027 02:30"]


def test_source_event_is_not_moved():
    start = datetime(2027, 10, 27, 19, 0, tzinfo=BERLIN)
    source, _made = _series(start, count=1)
    source.refresh_from_db()
    assert source.starts_at == start


def test_end_never_precedes_start_in_the_night_of_change():
    start = datetime(2027, 3, 21, 2, 30, tzinfo=BERLIN)
    _source, made = _series(start, start.replace(hour=3, minute=15), count=1)
    assert made[0].ends_at - made[0].starts_at == timedelta(minutes=45)


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        # три дня остаются тремя днями и в коротком месяце
        ((2027, 1, 29, 10, 0), (2027, 1, 31, 16, 0), ("28.02.2027 10:00", "02.03.2027 16:00")),
        # вечер через полночь в конце месяца: конец не раньше начала
        ((2027, 3, 30, 22, 0), (2027, 3, 31, 0, 30), ("30.04.2027 22:00", "01.05.2027 00:30")),
    ],
)
def test_monthly_copy_keeps_its_length(start, end, expected):
    _source, made = _series(
        datetime(*start, tzinfo=BERLIN), datetime(*end, tzinfo=BERLIN), interval="monthly"
    )
    assert (_local(made[0].starts_at), _local(made[0].ends_at)) == expected

"""FB-34.70.0: повтор акции сохраняет местное время через перевод часов (как серия событий).

`_next_window` прибавлял сутки и недели к UTC: «Happy Hour» 17:00 осенью начинался в 16:00, и
сдвиг оставался у всех следующих наследников."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from apps.promotions.models import Promotion
from apps.promotions.tasks import _next_window

pytestmark = pytest.mark.django_db
BERLIN = ZoneInfo("Europe/Berlin")


def _next(start, hours, recurrence, *, now=None, rules=None):
    starts = datetime(*start, tzinfo=BERLIN).astimezone(UTC)
    ends = starts + timedelta(hours=hours)
    got = _next_window(starts, ends, recurrence, now or ends, rules)
    return tuple(dt.astimezone(BERLIN).strftime("%d.%m. %H:%M") for dt in got)


@pytest.mark.parametrize(
    ("start", "recurrence", "expected"),
    [
        ((2027, 10, 30, 17, 0), Promotion.DAILY, ("31.10. 17:00", "31.10. 19:00")),
        ((2027, 10, 30, 17, 0), Promotion.WEEKLY, ("06.11. 17:00", "06.11. 19:00")),
        ((2027, 3, 27, 17, 0), Promotion.DAILY, ("28.03. 17:00", "28.03. 19:00")),
        ((2027, 3, 27, 17, 0), Promotion.WEEKLY, ("03.04. 17:00", "03.04. 19:00")),
        ((2027, 6, 1, 17, 0), Promotion.DAILY, ("02.06. 17:00", "02.06. 19:00")),
    ],
)
def test_local_time_survives_clock_change(start, recurrence, expected):
    assert _next(start, 2, recurrence) == expected


def test_missed_cycles_keep_the_hour():
    now = datetime(2027, 11, 9, 20, 0, tzinfo=BERLIN)
    got = _next((2027, 10, 27, 17, 0), 2, Promotion.DAILY, now=now)
    assert got == ("10.11. 17:00", "10.11. 19:00")


def test_weekday_rule_across_the_change():
    """Пятница 29.10. → понедельник 01.11.: выходные пропущены, обед всё так же в 11:30."""
    got = _next((2027, 10, 29, 11, 30), 3, Promotion.DAILY, rules={"weekdays": [0, 1, 2, 3, 4]})
    assert got == ("01.11. 11:30", "01.11. 14:30")


def test_missing_hour_does_not_drift_further():
    """02:30 в ночь перевода нет (03:30) — но на следующий день снова 02:30, конец после начала."""
    first = _next((2027, 3, 27, 2, 30), 0.75, Promotion.DAILY)
    assert first == ("28.03. 03:30", "28.03. 04:15")

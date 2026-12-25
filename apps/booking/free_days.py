"""FB-34.50.3: «Wann passt es?» — ближайшие дни и времена одной услуги для «Ihr Besuch».

Расклад — `availability.service_days` (то же правило, что на странице времени); здесь только
что показать: сколько дней, какой выбран, какие времена. Запись всё равно проверяет заново."""

from datetime import date, datetime, timedelta

from django.utils import timezone

from . import availability

#: Столько дней помещается в строку; закрытые дни не занимают место.
SHOWN_DAYS = 5
#: Насколько вперёд смотрим за один раз.
SCAN_DAYS = 14
SHOWN_TIMES = 6


def _date(raw) -> date | None:
    try:
        return date.fromisoformat(str(raw or ""))
    except ValueError:
        return None


def _start(raw) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(raw or ""))
    except ValueError:
        return None
    return found if timezone.is_aware(found) else None


def choice(service, minutes: int, *, day="", slot="", tenant=None) -> dict | None:
    """Дни, выбранный день и время; None — свободного времени в горизонте нет.

    `day`/`slot` — из адреса: чужое, занятое или прошедшее заменяется ближайшим свободным, а не
    ошибкой. Дни идут пятёрками, чтобы строка не ехала под пальцем при выборе дня."""
    today = timezone.localdate()
    last_day = availability.booking_window(service)[1]
    want = _date(day)
    want = min(max(want, today), last_day) if want else today

    def scan(first):
        last = first + timedelta(days=SCAN_DAYS - 1)
        return availability.service_days(
            service, first, last, duration_minutes=minutes, tenant=tenant
        )

    grid = scan(today if want < today + timedelta(days=SCAN_DAYS) else want)
    if not any(info["starts"] for info in grid.values()):
        found = availability.next_free_slot(service, want, duration_minutes=minutes)
        found = found or availability.next_free_slot(service, duration_minutes=minutes)
        if found is None:
            return None
        want = timezone.localtime(found).date()
        grid = scan(want)
    open_days = [d for d, info in grid.items() if info["state"] not in ("closed", "over")]
    free = [d for d in open_days if grid[d]["starts"]]
    picked = next((d for d in free if d >= want), free[0])
    page = open_days.index(picked) // SHOWN_DAYS * SHOWN_DAYS
    shown = open_days[page : page + SHOWN_DAYS]
    starts = grid[picked]["starts"]
    asked = _start(slot)
    chosen = asked if asked in starts else starts[0]
    place = starts.index(chosen) // SHOWN_TIMES * SHOWN_TIMES
    later = shown[-1] + timedelta(days=1)
    return {
        "days": [
            {
                "day": d,
                "free": len(grid[d]["starts"]),
                "state": grid[d]["state"],
                "selected": d == picked,
            }
            for d in shown
        ],
        "day": picked,
        "times": starts[place : place + SHOWN_TIMES],
        "slot": chosen,
        "end": chosen + timedelta(minutes=minutes),
        "count": len(starts),
        "later": later if later <= last_day else None,
        "from_start": page == 0 and today in grid,
    }

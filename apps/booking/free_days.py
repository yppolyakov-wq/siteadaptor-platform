"""FB-34.50.3: «Wann passt es?» — ближайшие дни и времена одной услуги для «Ihr Besuch».

Расклад — `availability.service_days` (то же правило, что на странице времени); здесь только
что показать: сколько дней, какой выбран, какие времена. Запись всё равно проверяет заново."""

from datetime import date, datetime, timedelta

from django.utils import timezone

from . import availability

#: Столько дней помещается в строку; закрытые дни не занимают место.
SHOWN_DAYS = 5
#: Обычно хватает двух недель; нет свободного — смотрим дальше, как «frei ab».
SCAN_DAYS = 14
FAR_DAYS = availability.NEXT_FREE_SCAN_DAYS
SHOWN_TIMES = 6


def _date(raw) -> date | None:
    try:
        return date.fromisoformat(str(raw or ""))
    except ValueError:
        return None


def _start(raw) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(raw or ""))
        # в местный пояс — здесь: у края календаря дата в него не помещается
        return timezone.localtime(found) if timezone.is_aware(found) else None
    except (ValueError, OverflowError):
        return None


def choice(
    service,
    minutes: int,
    *,
    day="",
    slot="",
    tenant=None,
    resource=None,
    shown_days=SHOWN_DAYS,
    shown_times=SHOWN_TIMES,
    strict=False,
) -> dict | None:
    """Дни, выбранный день и время; None — свободного времени в горизонте нет.

    `day`/`slot` — из адреса: чужое, занятое или прошедшее заменяется ближайшим свободным, а не
    ошибкой. Дни идут порциями, чтобы строка не ехала под пальцем при выборе дня.
    `strict` — страница записи: занятое время не подменяем другим, `slot` тогда None."""
    today = timezone.localdate()
    last_day = availability.booking_window(service)[1]
    want = _date(day)
    want = min(max(want, today), last_day) if want else today

    def scan(first, days):
        last = max(first, min(last_day, first + timedelta(days=days - 1)))
        return availability.service_days(
            service, first, last, duration_minutes=minutes, tenant=tenant, resource=resource
        )

    near = today if want < today + timedelta(days=SCAN_DAYS) else want
    free = []
    for first, days in ((near, SCAN_DAYS), (near, FAR_DAYS), (today, FAR_DAYS)):
        grid = scan(first, days)
        free = [d for d, info in grid.items() if info["starts"]]
        if any(d >= want for d in free):
            break
    if not free:
        return None
    # позже ничего нет — последний свободный день, а не прыжок к началу
    picked = next((d for d in free if d >= want), free[-1])
    open_days = [d for d, info in grid.items() if info["state"] not in ("closed", "over")]
    page = open_days.index(picked) // shown_days * shown_days
    shown = open_days[page : page + shown_days]
    starts = grid[picked]["starts"]
    asked = _start(slot)
    # берём запись из расклада: то же мгновение в чужом поясе страница времени не узнает
    lost = strict and bool(slot)
    chosen = next((s for s in starts if s == asked), None if lost else starts[0])
    place = starts.index(chosen) // shown_times * shown_times if chosen and shown_times else 0
    later = shown[-1] + timedelta(days=1)
    ahead = any(d >= later for d in free) or max(grid) < min(last_day, today + timedelta(FAR_DAYS))
    return {
        "days": [
            {
                "day": d,
                "free": len(grid[d]["starts"]),
                "starts": grid[d]["starts"],
                "state": grid[d]["state"],
                "selected": d == picked,
            }
            for d in shown
        ],
        "day": picked,
        "times": starts[place : place + shown_times] if shown_times else starts,
        "slot": chosen,
        "end": chosen + timedelta(minutes=minutes) if chosen else None,
        "count": len(starts),
        "later": later if ahead else None,
        "from_start": page == 0 and today in grid,
    }

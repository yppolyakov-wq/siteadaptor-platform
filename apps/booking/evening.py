"""FB-34.60.10: выбор стола «Abend» — дни, времена с занятыми и полоса «Ihr Tisch bis …».

Считает тем же правилом, что бронь (`table_rules`, `availability.slots_many`), и ничего не
держит: место занимает только отправка формы. Два чтения — неделя столов и закрытия бизнеса."""

from datetime import timedelta

from django.utils import timezone

from . import availability, table_rules
from .models import Resource

#: Дней в полосе; с какого часа предлагаем время сами, пока гость не выбрал.
STRIP_DAYS = 7
SUGGEST_HOUR = 19

FREE, FULL, REST, SHUT, NONE = "free", "full", "rest", "shut", "none"


def _times(by_table: dict, fitting) -> list[dict]:
    """Времена дня по порядку, каждое один раз. Свободно — если свободен хоть один годный стол
    (конец — у того, что достанется первым). `full` — все годные столы в это время заняты
    бронями; стол свободен, но начинает в другое время — такого времени просто нет в списке."""
    found: dict = {}
    for table in fitting:
        if not table.capacity:  # стол без мест под брони занят не гостями
            continue
        for start, end, left in by_table.get(table.pk, ()):
            row = found.setdefault(
                start, {"start": start, "end": end, "full": True, "sure": False, "table": None}
            )
            if left > 0 and row["full"]:
                # стол без своих правил живёт сеткой по полчаса: её конец — не конец ужина
                row.update(end=end, full=False, sure=bool(table.rules.all()), table=table)
    return [found[s] for s in sorted(found) if not (found[s]["full"] and _idle(s, by_table))]


def _idle(start, by_table) -> bool:
    """Есть ли стол, который в `start` открыт и свободен, хотя сам начинает в другое время."""
    return any(
        left > 0 and begin < start < end
        for slots in by_table.values()
        if all(begin != start for begin, _end, _left in slots)
        for begin, end, left in slots
    )


def _state(day, times, hours, closed) -> str:
    if any(not t["full"] for t in times):
        return FREE
    if times:
        return FULL
    if day in closed:
        return SHUT
    return REST if hours and str(day.weekday()) not in hours else NONE


def _suggest(times, hour=SUGGEST_HOUR):
    """Время, с которого начинаем: первое не раньше `hour`, иначе последнее свободное."""
    free = [t for t in times if not t["full"]]
    evening = (t for t in free if timezone.localtime(t["start"]).hour >= hour)
    return next(evening, free[-1] if free else None)


def _band(times, chosen) -> dict | None:
    """Полоса вечера: от первого времени до конца последнего стола, в процентах от длины."""
    if not times or chosen is None or not chosen["sure"]:
        return None
    begin, finish = times[0]["start"], max(t["end"] for t in times)
    whole = (finish - begin).total_seconds()
    left = round((chosen["start"] - begin).total_seconds() * 100 / whole, 1)
    width = round((chosen["end"] - chosen["start"]).total_seconds() * 100 / whole, 1)
    return {"from": begin, "to": finish, "left": left, "width": min(width, 100 - left)}


def _request_only(tenant, party, table) -> bool:
    """Бронь подтверждает хозяин: кнопка обещает «anfragen», а не «reservieren». Правила нет (None) — тоже
    ждёт хозяина. `table` — стол, который достанется на выбранное время: условия те же, что у записи
    (`auto_confirm`); задаток без приёма оплаты тоже подтверждает хозяин."""
    outcome = table_rules.decide(tenant, Resource(type=Resource.TYPE_TABLE), party)
    if outcome != table_rules.INSTANT or table is None:
        return outcome != table_rules.INSTANT
    unpaid = table.deposit_cents > 0 and not getattr(tenant, "payments_enabled", False)
    return unpaid or table_rules.resource_requires_confirm(table)


def choice(
    tenant, party: int, tables, *, day=None, slot="", suggest=True, hour=SUGGEST_HOUR
) -> dict:
    """Всё для выбора стола. `day` None — первый день недели со свободным столом; `slot` — время
    из ссылки; `lost` — его больше нет. `suggest` — отметить время самим, если гость не выбрал."""
    from apps.core import closures

    today = timezone.localdate()
    horizon = today + timedelta(days=availability.DEFAULT_HORIZON_DAYS)
    shown = min(max(day or today, today), horizon)
    first = today + timedelta(days=(shown - today).days // STRIP_DAYS * STRIP_DAYS)
    last = min(first + timedelta(days=STRIP_DAYS - 1), horizon)
    fitting = table_rules.fitting_tables(party, tables)
    grid = availability.slots_many(fitting, first, last)
    hours = availability._business_hours(tenant)
    closed = closures.closed_days(first, last, tenant)
    by_day = {d: _times(by_table, fitting) for d, by_table in grid.items()}
    strip = [{"day": d, "state": _state(d, times, hours, closed)} for d, times in by_day.items()]
    if day is None:
        shown = next((c["day"] for c in strip if c["state"] == FREE), today)
    times = by_day[shown]
    chosen = next((t for t in times if slot and t["start"].isoformat() == slot), None)
    lost = bool(slot) and (chosen is None or chosen["full"])
    asked = bool(slot) and not lost
    if lost:
        chosen = None
    elif chosen is None and suggest:
        chosen = _suggest(times, hour)
    after = last + timedelta(days=1)
    return {
        "day": shown,
        "party": party,
        "strip": strip,
        "times": [{**t, "chosen": t is chosen} for t in times],
        "free": any(not t["full"] for t in times),
        "chosen": chosen,
        "lost": lost,
        "suggested": chosen is not None and not asked,
        "any_full": any(t["full"] for t in times) or any(c["state"] == FULL for c in strip),
        "request_only": _request_only(
            tenant, party, chosen["table"] if chosen else next(iter(fitting), None)
        ),
        "near": (shown - today).days < STRIP_DAYS,  # хватает дня недели, дату не повторяем
        "band": _band(times, chosen),
        "strip_prev": first - timedelta(days=STRIP_DAYS) if first > today else None,
        "strip_next": after if after <= horizon else None,
        "today": today,
    }

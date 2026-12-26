"""FB-34.60.9: рабочая неделя «Mittagstisch» — что варят в какой день и на какое время ещё можно заказать.

Только собирает готовое: дни блюда и выходные — `day_range.DayRange`, время выдачи —
`orders/pickup_slots`, цена и пометки — `menu_card`. Своих правил заказа здесь нет."""

from __future__ import annotations

from datetime import timedelta

from django.db.models import F
from django.utils import timezone

#: меньше рабочих дней — это не неделя, главная остаётся с обычным первым экраном
MIN_DAYS = 2
#: блюд недели читаем не больше: дальше план уже не помещается на экран
MAX_DISHES = 60
#: кроме главного блюда дня — столько строк «oder»
MAX_ALSO = 2
#: через сколько недель каникул ещё ищем рабочий день
WEEKS_AHEAD = 6


def is_daily(product, weekdays) -> bool:
    """Есть во все рабочие дни — это «Immer da», а не блюдо дня."""
    return all(product.available_on(day) for day in weekdays)


def _first(product, day, days) -> tuple:
    """Что показать главным: не распродано → «Tagesgericht» → с фото → Hauptgang → дороже."""
    return (
        days.has(product, day),
        product.badge == "tagesgericht",
        bool(product.primary_image),
        product.course == "hauptgang",
        product.base_price or 0,
    )


def _shown_week(range_, weekdays, today, over_today):
    """Дни недели, где ещё есть рабочий день: в пятницу вечером и в каникулы — следующей."""
    monday = today - timedelta(days=today.weekday())
    first = None
    for week in range(WEEKS_AHEAD):
        days = [monday + timedelta(days=7 * week + d) for d in weekdays]
        first = first or days
        if any(d >= today and range_.is_open(d) and not (d == today and over_today) for d in days):
            return days
    return first


def week(tenant, *, chosen=None, now=None) -> dict | None:
    """→ {"days": [{date, state, closed, sold_out, order, dish, also, times, later}], "open": день, "until"} | None.

    `state` — past | today | ahead; `order` — блюдо этого дня можно заказать сейчас. `open` —
    раскрытый день: ближайший, на который ещё можно заказать, иначе ближайший рабочий.
    `chosen` — время, которое гость уже выбрал. None — нет часов работы или блюд по дням.
    Число запросов от числа блюд не зависит."""
    from apps.orders import pickup_slots
    from apps.tenants import openinghours

    from . import menu_card, theke_page
    from .day_range import DayRange
    from .prefetch import prefetch_cards
    from .week_plan import limited

    hours = openinghours.normalize(getattr(tenant, "opening_hours_structured", None))
    weekdays = sorted(int(d) for d in hours)
    if len(weekdays) < MIN_DAYS:
        return None
    now = timezone.localtime(now or timezone.now())
    today = now.date()
    range_ = DayRange(tenant, today)
    closes = hours.get(str(today.weekday()))
    over_today = closes is not None and now.time() >= openinghours._parse_hhmm(closes[1])
    dates = _shown_week(range_, weekdays, today, over_today)
    found = limited().select_related("category")
    found = found.order_by(F("category__sort_order").asc(nulls_first=True), "created_at", "pk")
    dishes = [p for p in found[:MAX_DISHES] if not all(p.available_on(d) for d in dates)]
    if not dishes:
        return None
    dishes = menu_card._with_prices(prefetch_cards(dishes))

    cfg = pickup_slots.config(tenant)
    grid = dict(pickup_slots.slots_for(tenant, now=now, cfg=cfg, with_full=True)) if cfg else {}
    days = []
    for date in dates:
        plan = [p for p in dishes if p.available_on(date)]
        plan.sort(key=lambda p: _first(p, date, range_), reverse=True)
        closed = not range_.is_open(date)
        gone = date < today or date == today and over_today
        # без окон выдачи заказ всегда на сейчас: другой день не выбрать (`_check_menu_days`)
        free = any(left != 0 for _at, left in grid.get(date, ())) if cfg else date == today
        lead = plan[0] if plan else None
        there = lead is not None and range_.has(lead, date) and lead.in_stock
        days.append(
            {
                "date": date,
                "state": "past" if gone else "today" if date == today else "ahead",
                "closed": closed,
                "sold_out": lead is not None and not gone and not closed and not there,
                "order": there and free and not gone and not closed,
                "dish": menu_card._row(lead) if lead else None,
                "also": [menu_card._row(p) for p in plan[1 : 1 + MAX_ALSO]],
                "times": [],
                "later": [],
            }
        )
    left = [d for d in days if d["state"] != "past" and not d["closed"]]
    picked = timezone.localtime(chosen).date() if chosen else None
    shown = (
        next((d for d in left if d["order"] and d["date"] == picked), None)
        or next((d for d in left if d["order"]), None)
        or next((d for d in left if d["dish"]), None)
    )
    if shown is None:
        return None
    if shown["order"] and shown["date"] in grid:
        row = grid[shown["date"]]
        slot = chosen if theke_page._is_free([(picked, row)], chosen) else None
        slot = slot or next(at for at, free in row if free != 0)
        tiles = theke_page._days([(shown["date"], row)], slot)[0]
        shown["times"], shown["later"] = tiles["times"], tiles["later"]
    return {
        "days": days,
        "open": shown,
        "today": shown["date"] == today,
        "until": hours[str(shown["date"].weekday())][1],
    }

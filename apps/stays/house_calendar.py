"""FB-34.90.3: календарь всего дома — по дням «ab … за ночь», занято или онлайн не продаётся.

Цена дня — самая низкая цена НОЧИ среди номеров, которые на эту ночь действительно можно купить:
есть разрешённый заезд, включающий её (`restrictions.violation`), ночи подряд свободны, гости
помещаются. Сумма поездки — не сложение дней, а `offers.offers_for`.

Чтение пачкой: число запросов не зависит ни от числа номеров, ни от числа дней."""

from __future__ import annotations

from datetime import timedelta

from django.db.models import prefetch_related_objects
from django.utils import timezone

#: Заезд ищем не раньше, чем за столько ночей, и проживание не длиннее этого.
MAX_STAY = 30
#: Насколько удлиняем проживание, если в день выезда выезжать нельзя.
MAX_STRETCH = 7

FULL = "full"
CLOSED = "closed"


def unit_nights(units, start, count, *, guests=1, rooms=1, plans=None, today=None) -> dict:
    """{pk номера: {день: цена ночи в центах | FULL | CLOSED}}; номера, куда гости не
    помещаются, не попадают вовсе."""
    from .models import StaySettings

    units = [u for u in units if guests <= u.max_guests * rooms]
    if not units or count < 1:
        return {}
    with StaySettings.memo():
        return _unit_nights(units, start, count, rooms, plans, today or timezone.localdate())


def _unit_nights(units, start, count, rooms, plans, today):
    from . import availability, pricing
    from . import rate_plans as rate_plans_mod

    plans = rate_plans_mod.active_plans() if plans is None else plans
    low = max(today, start - timedelta(days=MAX_STAY))
    high = start + timedelta(days=count + MAX_STAY + MAX_STRETCH)
    ids = [u.pk for u in units]
    prefetch_related_objects(units, "season_rates")
    windows = pricing.night_rates_window(ids, low, high)
    taken = availability.occupancy_rows(ids, low, high)
    out = {}
    for unit in units:
        window = windows[unit.pk]
        free = availability.free_by_night(unit, low, high, taken[unit.pk])
        occ = pricing.occupancy_kwargs(unit, low, high, occ_rows=taken[unit.pk])
        seasons = list(unit.season_rates.all())
        unit_plans = rate_plans_mod.plans_for(unit, plans) or [None]
        buyable = _Buyable(unit, free, window, rooms, today)
        days = {}
        for offset in range(count):
            day = start + timedelta(days=offset)
            if free.get(day, 0) < rooms:
                days[day] = FULL if day >= today else CLOSED
            elif not buyable(day):
                days[day] = CLOSED
            else:
                days[day] = min(
                    pricing.night_cents(unit, day, seasons, window, plan, **occ)
                    for plan in unit_plans
                )
        out[unit.pk] = days
    return out


class _Buyable:
    """Можно ли купить проживание, в которое входит эта ночь."""

    def __init__(self, unit, free, window, rooms, today):
        self.unit, self.free, self.window = unit, free, window
        self.rooms, self.today = rooms, today
        self.verdicts = {}

    def __call__(self, day) -> bool:
        for back in range(MAX_STAY):
            arrival = day - timedelta(days=back)
            if self.free.get(arrival, 0) < self.rooms:
                return False  # раньше этой ночи подряд уже не свободно
            if self._from(arrival, back + 1):
                return True
        return False

    def _from(self, arrival, nights) -> bool:
        nights = max(nights, self.unit.min_nights)
        stretched = 0
        while nights <= MAX_STAY and stretched <= MAX_STRETCH:
            if any(
                self.free.get(arrival + timedelta(days=k), 0) < self.rooms for k in range(nights)
            ):
                return False
            hit = self._violation(arrival, arrival + timedelta(days=nights))
            if hit is None:
                return True
            code, needed = hit
            if code == "rule_min_nights" and needed > nights:
                nights = needed
            elif code == "no_checkout":
                nights += 1
                stretched += 1
            else:
                return False
        return False

    def _violation(self, arrival, departure):
        from . import pricing, restrictions

        key = (arrival, departure)
        if key not in self.verdicts:
            pricing.prime_night_rates(self.unit, arrival, departure, self.window)
            self.verdicts[key] = restrictions.violation(
                self.unit, arrival, departure, today=self.today
            )
        return self.verdicts[key]


def house_days(units, start, count, **kwargs) -> list[dict]:
    """По дню: самая низкая цена ночи в доме (``cents``) или почему её нет (``state``)."""
    per_unit = unit_nights(units, start, count, **kwargs).values()
    out = []
    for offset in range(count):
        day = start + timedelta(days=offset)
        seen = [days[day] for days in per_unit]
        prices = [value for value in seen if isinstance(value, int)]
        full = bool(seen) and all(value == FULL for value in seen)
        out.append(
            {
                "day": day,
                "cents": min(prices) if prices else None,
                "state": "" if prices else FULL if full else CLOSED,
            }
        )
    return out

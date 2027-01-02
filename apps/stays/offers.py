"""FB-34.90.1: «предложение» — номер + даты + гости + тариф = сумма, которую запишет бронь.

Одна функция на список номеров, страницу номера, портал и календарь дома. Порядок действий —
`services.book_stay`: ночи → тариф → спрос → × номера → одна лучшая скидка → Kurtaxe; замок
`test_fb34_90_offers.py` сверяет сумму с записанной бронью. Доплаты и промокод — выбор гостя,
сюда не входят.

Всё чтение — пачкой: число запросов одно при одном и при семидесяти номерах. Решение о продаже
остаётся за `book_stay`: он проверяет и считает заново под блокировкой.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from django.db.models import prefetch_related_objects
from django.utils import timezone

#: Длиннее не считаем: адрес `?bis=9999-12-31` перебирал бы миллионы ночей.
MAX_NIGHTS = 730


@dataclass(frozen=True)
class Option:
    """Сумма по одному тарифу (``rate`` None — у номера нет тарифов)."""

    rate: object
    lodging_cents: int  # ночи × номера, до скидки
    discount_cents: int
    discount_label: str
    kurtaxe_cents: int
    prepay_cents: int  # онлайн-предоплата тарифа

    @property
    def total_cents(self) -> int:
        return self.lodging_cents - self.discount_cents + self.kurtaxe_cents


@dataclass(frozen=True)
class Offer:
    """Номер на даты: можно ли купить и за сколько. ``reason``/``reason_n`` — код отказа."""

    unit: object
    nights: int
    rooms: int
    reason: str | None = None
    reason_n: int | None = None
    base: Option | None = None  # цена без тарифа
    options: tuple[Option, ...] = field(default=())  # по тарифам, порядок владельца
    free: int = 0  # сколько номеров категории свободно все эти ночи

    @property
    def available(self) -> bool:
        return self.reason is None

    @property
    def choices(self) -> tuple[Option, ...]:
        """Что гость может купить: есть тарифы — только они (бронь возьмёт первый)."""
        return self.options or ((self.base,) if self.base else ())

    @property
    def from_cents(self) -> int:
        """«ab …» — самое дешёвое из доступного, с Kurtaxe; недоступен — 0."""
        return min((o.total_cents for o in self.choices), default=0)


def _reason(unit, von, bis, guests, rooms, taken, today):
    from . import availability, restrictions

    if (bis - von).days < unit.min_nights:
        return "min_nights", None
    hit = restrictions.violation(unit, von, bis, today=today)
    if hit:
        return hit
    if guests > unit.max_guests * rooms:
        return "guests", None
    if not availability.range_available(unit, von, bis, needed=rooms, rows=taken):
        return "unavailable", None
    return None


def offers_for(
    units, von, bis, *, adults, children=0, rooms=1, plans=None, today=None
) -> list[Offer]:
    """Предложения по каждому номеру из ``units`` (порядок сохранён).

    ``plans`` — `rate_plans.active_plans()`, если уже прочитаны."""
    from .models import StaySettings

    units = list(units)
    if not units:
        return []
    nights = (bis - von).days
    if nights > MAX_NIGHTS:
        return [Offer(unit, nights, rooms, "unavailable") for unit in units]
    with StaySettings.memo():
        return _offers(units, von, bis, adults, children, rooms, plans, today)


def _offers(units, von, bis, adults, children, rooms, plans, today):
    from apps.promotions.price_layer import stay_promos

    from . import availability, pricing
    from . import rate_plans as rate_plans_mod
    from .models import StaySettings

    settings = StaySettings.load()
    today = today or timezone.localdate()
    plans = rate_plans_mod.active_plans() if plans is None else plans
    ids = [u.pk for u in units]
    prefetch_related_objects(units, "season_rates")
    window = pricing.night_rates_window(ids, von, bis)
    # запас по краям: промежуток между бронями ищут до `gap_max_nights` ночей в обе стороны
    gap = max([settings.gap_max_nights or 0, *(u.gap_max_nights or 0 for u in units)])
    margin = timedelta(days=gap + 1)
    end = bis + margin if date.max - bis > margin else date.max
    taken = availability.occupancy_rows(ids, von - margin, end)
    promos = stay_promos(ids)
    nights = (bis - von).days
    kurtaxe = pricing.kurtaxe_total_cents(adults, nights, settings, children=children)

    out = []
    for unit in units:
        pricing.prime_night_rates(unit, von, bis, window[unit.pk])
        refusal = _reason(unit, von, bis, adults + children, rooms, taken[unit.pk], today)
        if refusal:
            out.append(Offer(unit, nights, rooms, *refusal))
            continue
        price = _pricer(unit, von, bis, rooms, kurtaxe, taken[unit.pk], promos[unit.pk], today)
        out.append(
            Offer(
                unit,
                nights,
                rooms,
                base=price(None),
                options=tuple(price(rp) for rp in rate_plans_mod.plans_for(unit, plans)),
                free=availability.free_rooms(unit, von, bis, taken[unit.pk]),
            )
        )
    return out


def _pricer(unit, von, bis, rooms, kurtaxe, taken, promos, today):
    """Функция «тариф → Option» для одного номера."""
    from apps.promotions.price_layer import stay_promo

    from . import pricing

    occ = pricing.occupancy_kwargs(unit, von, bis, occ_rows=taken)
    hit = stay_promo(unit, von, promos=promos)
    extra = [(hit[1], hit[2])] if hit else None

    def price(rate) -> Option:
        lodging = pricing.quote_total_cents(unit, von, bis, rate_plan=rate, **occ) * rooms
        discount, label = pricing.auto_discount(
            lodging,
            (bis - von).days,
            von,
            today=today,
            unit=unit,
            departure=bis,
            extra=extra,
            occ_rows=taken,
        )
        prepay = pricing.prepayment_cents(lodging - discount + kurtaxe, rate)
        return Option(rate, lodging, discount, label, kurtaxe, prepay)

    return price

"""FB-34 D7: срок доставки датой — «Do, 13. – Fr, 14. März».

Считается из способа доставки: до какого часа заказ уходит в тот же день (`cutoff`), сколько
рабочих дней его собирают (`handling_days`) и сколько он в пути (`days_min`–`days_max`).
Рабочие дни — понедельник–пятница без праздников. Дата — обещание (Art. 246a § 1 Nr. 7 EGBGB),
поэтому сомнение всегда толкуется в сторону позже: земля отправки не указана или земля
покупателя неизвестна — днём не считается праздник ЛЮБОЙ земли; нет часа отсечки — отсчёт со
следующего рабочего дня. Закрытия бизнеса («Betriebsferien») задерживают сборку, не путь.
Дни не заданы — даты нет, остаётся текст владельца (`delivery_time`)."""

from __future__ import annotations

import datetime as dt
from functools import lru_cache

import holidays
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import get_language, ngettext
from django.utils.translation import gettext as _

COUNTRIES = ("DE", "AT", "CH")
MAX_DAYS = 30
#: Дальше не считаем: столько дней подряд закрыт — даты не обещаем.
HORIZON = 120
_FORMATS = {
    "de": ("D, j.", "D, j. F"),
    "en": ("D, j", "D, j F"),
    "tr": ("j", "j F, D"),
    "ru": ("D, j", "D, j E"),
    "uk": ("D, j", "D, j E"),
}


def country_of(tenant) -> str:
    code = (getattr(tenant, "country", "") or "DE").upper()
    return code if code in COUNTRIES else "DE"


@lru_cache(maxsize=8)
def region_options(country: str) -> tuple:
    """[(код, название)] земель/кантонов; у кода с несколькими именами — первое."""
    aliases = holidays.country_holidays(country).subdivisions_aliases
    seen: dict = {}
    for name, code in aliases.items():
        if len(code) <= 2:  # города внутри земли (Augsburg, Stadt Zürich) — не земля
            seen.setdefault(code, name)
    return tuple(sorted(seen.items(), key=lambda kv: kv[1]))


@lru_cache(maxsize=256)
def public_holidays(country: str, region: str, year: int) -> frozenset:
    """Праздники земли; `region=""` — любой земли страны."""
    codes = [region] if region else [code for code, _name in region_options(country)]
    days: set = set()
    for code in codes:
        days.update(holidays.country_holidays(country, subdiv=code, years=year).keys())
    return frozenset(days)


def _workday(day: dt.date, country: str, region: str) -> bool:
    return day.weekday() < 5 and day not in public_holidays(country, region, day.year)


def _after(day: dt.date, count: int, ok) -> dt.date | None:
    """`count` подходящих дней после `day`; None — в горизонте их нет."""
    for _step in range(HORIZON):
        if count <= 0:
            return day
        day += dt.timedelta(days=1)
        if ok(day):
            count -= 1
    return None


def _cutoff(method) -> dt.time | None:
    try:
        return dt.time.fromisoformat(method.cutoff) if method.cutoff else None
    except ValueError:
        return None


def has_days(method) -> bool:
    return method.days_min is not None and method.days_max is not None


def window(
    method, tenant, now=None, *, not_before: dt.date | None = None
) -> tuple[dt.date, dt.date] | None:
    """(самый ранний, самый поздний день доставки) или None — дни не заданы.

    FB-34.12: `not_before` — день, когда готов товар со сроком заказа (`preorder.ready_day`):
    сборка кончается не раньше его, путь считается после."""
    if not has_days(method):
        return None
    from apps.core import closures

    country = country_of(tenant)
    known = {code for code, _name in region_options(country)}
    region = method.ship_region if method.ship_region in known else ""
    now = timezone.localtime(now)
    today = now.date()
    closed = closures.closed_days(today, today + dt.timedelta(days=HORIZON), tenant)

    def shop(day):
        return _workday(day, country, region) and day not in closed

    def transit(day):
        return _workday(day, country, "")

    cutoff = _cutoff(method)
    start = today
    if not (cutoff and now.time() < cutoff and shop(today)):
        start = _after(today, 1, shop)
    ready = _after(start, method.handling_days or 0, shop) if start else None
    if ready and not_before and not_before > ready:
        # первый рабочий день магазина, начиная с дня готовности
        ready = _after(not_before - dt.timedelta(days=1), 1, shop)
    first = _after(ready, method.days_min, transit) if ready else None
    last = _after(ready, method.days_max, transit) if ready else None
    return (first, last) if first and last else None


def format_window(first: dt.date, last: dt.date) -> str:
    short, full = _FORMATS.get((get_language() or "de")[:2], _FORMATS["de"])
    if first == last:
        return date_format(last, full)
    same_month = (first.year, first.month) == (last.year, last.month)
    return f"{date_format(first, short if same_month else full)} – {date_format(last, full)}"


def duration(method) -> str:
    """«2–4 Werktage» — сборка и путь вместе; для Vorkasse и страницы «Versand»."""
    if not has_days(method):
        return ""
    # заказ после часа отсечки уходит на день позже — верхняя граница его включает
    low = max(1, method.days_min + (method.handling_days or 0))
    high = method.days_max + (method.handling_days or 0) + 1
    return ngettext("%(d)s Werktag", "%(d)s Werktage", high) % {
        "d": f"{low}–{high}" if low != high else high
    }


def time_text(method, tenant, now=None, *, not_before=None) -> str:
    """Срок способа для покупателя: дата, иначе текст владельца, иначе число дней."""
    found = window(method, tenant, now, not_before=not_before)
    if found:
        return format_window(*found)
    return method.delivery_time_localized() if method.delivery_time else duration(method)


def after_payment_text(method) -> str:
    """Срок при Vorkasse: дата зависит от поступления денег — обещаем дни, а не число."""
    if not has_days(method):
        return method.delivery_time_localized() if method.delivery_time else ""
    return _("%(days)s nach Zahlungseingang") % {"days": duration(method)}


def soonest(tenant, *, product=None, now=None) -> str:
    """Ближайшая доставка для полосы у товара; "" — ни у одного способа дней нет.

    Курьер ездит не ко всем, адреса здесь ещё нет — его срок берём, только если посылок нет."""
    from . import preorder, shipping
    from .models import ShippingMethod

    not_before = preorder.ready_day([product]) if product is not None else None

    parcel = shipping.parcel_for([(product, None, 1)]) if product is not None else None
    found: dict = {}
    for method in shipping.methods(tenant):
        if method.kind == ShippingMethod.KIND_PICKUP or not has_days(method):
            continue
        if method.kind == ShippingMethod.KIND_CARRIER and parcel is not None:
            if not shipping.quote(method, 0, parcel=parcel)["deliverable"]:
                continue
        days = window(method, tenant, now, not_before=not_before)
        if days:
            found.setdefault(method.kind, []).append(days)
    dates = found.get(ShippingMethod.KIND_CARRIER) or found.get(ShippingMethod.KIND_COURIER)
    return format_window(*min(dates, key=lambda d: (d[1], d[0]))) if dates else ""

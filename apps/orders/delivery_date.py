"""FB-34 D7: срок доставки датой — «Do, 13. – Fr, 14. März».

Считается из способа доставки: до какого часа заказ уходит в тот же день (`cutoff`), сколько
рабочих дней его собирают (`handling_days`) и сколько он в пути (`days_min`–`days_max`).
Рабочие дни — понедельник–пятница без праздников. Дата — обещание (Art. 246a § 1 Nr. 7 EGBGB),
поэтому сомнение всегда толкуется в сторону позже: земля отправки не указана или земля
покупателя неизвестна — днём не считается праздник ЛЮБОЙ земли; нет часа отсечки — отсчёт со
следующего рабочего дня. Закрытия бизнеса («Betriebsferien») задерживают сборку, а у своего
курьера — и путь; закрытия не прочитались — даты нет.
Дни не заданы — даты нет, остаётся текст владельца (`delivery_time`). Закрыто дальше горизонта —
не обещаем ничего; корзина-запрос (`quote_cart`) даты не называет: согласия бизнеса ещё нет."""

from __future__ import annotations

import datetime as dt
import logging
from functools import lru_cache

import holidays
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import get_language, ngettext
from django.utils.translation import gettext as _

logger = logging.getLogger(__name__)

COUNTRIES = ("DE", "AT", "CH")
MAX_DAYS = 30
#: Дальше не считаем: столько дней подряд закрыт — даты не обещаем.
HORIZON = 120
#: Обязательные выходные вида «праздник только в части земли» (Mariä Himmelfahrt в Баварии,
#: Fronleichnam в Саксонии, Berchtoldstag в Цюрихе) библиотека держит отдельными категориями.
_CATEGORIES = {"DE": ("public", "catholic"), "CH": ("public", "optional")}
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
        found = holidays.country_holidays(
            country, subdiv=code, years=year, categories=_CATEGORIES.get(country, ("public",))
        )
        days.update(found.keys())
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


def binding(tenant) -> bool:
    """Обещает ли витрина дату: в корзине-запросе («Unverbindlich anfragen») — нет."""
    return not (getattr(tenant, "site_config", None) or {}).get("quote_cart")


def closed_ahead(tenant, now=None) -> dict | None:
    """Закрытия бизнеса на весь просчёт — один запрос на все способы страницы; None — не
    прочитались (обещать дату вслепую нельзя)."""
    from apps.core import closures

    today = timezone.localtime(now).date()
    # сборка идёт от дня после отсечки ещё до HORIZON дней — читаем с тем же запасом
    try:
        end = today + dt.timedelta(days=2 * HORIZON)
        return closures.closed_days(today, end, tenant, strict=True)
    except Exception:  # noqa: BLE001 — витрина важнее даты
        logger.exception("delivery_date: closures unreadable")
        return None


def window(
    method, tenant, now=None, *, closed=None, not_before=None
) -> tuple[dt.date, dt.date] | None:
    """(самый ранний, самый поздний день доставки); None — дни не заданы или закрыто дольше
    горизонта. ``closed`` — закрытия из `closed_ahead`, если способов несколько.

    FB-34.12: ``not_before`` — день, когда готов товар со сроком заказа (`preorder.ready_day`):
    сборка кончается не раньше его, путь считается после."""
    if not has_days(method):
        return None
    if closed is None:
        closed = closed_ahead(tenant, now)
    if closed is None:
        return None
    own = method.kind == method.KIND_COURIER
    country = country_of(tenant)
    known = {code for code, _name in region_options(country)}
    region = method.ship_region if method.ship_region in known else ""
    now = timezone.localtime(now)
    today = now.date()

    def shop(day):
        return _workday(day, country, region) and day not in closed

    def transit(day):
        # посылку везёт компания, а курьер — сам бизнес: в отпуск он не ездит
        return _workday(day, country, "") and not (own and day in closed)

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
    return ngettext("%(d)s Werktag (Mo–Fr)", "%(d)s Werktage (Mo–Fr)", high) % {
        "d": f"{low}–{high}" if low != high else high
    }


def general_text(method) -> str:
    """Срок без даты: рабочие дни, если заданы, иначе текст владельца. Дни сильнее — та же
    старшинство, что у даты, иначе «Versand» и корзина обещали бы разное."""
    return duration(method) or (method.delivery_time_localized() if method.delivery_time else "")


def time_text(method, tenant, now=None, *, closed=None, not_before=None) -> str:
    """Срок способа для покупателя: дата, иначе срок без даты; "" — закрыто дольше горизонта."""
    if not has_days(method) or not binding(tenant):
        return general_text(method)
    found = window(method, tenant, now, closed=closed, not_before=not_before)
    return format_window(*found) if found else ""


def after_payment_text(method, tenant, now=None, *, closed=None, not_before=None) -> str:
    """Срок при Vorkasse: дата зависит от поступления денег — обещаем дни, а не число. Закрытие
    бизнеса или срок товара, которые сдвигают доставку, называем днём, раньше которого она не придёт."""
    if not has_days(method):
        return general_text(method)
    closed = closed_ahead(tenant, now) if closed is None else closed
    found = window(method, tenant, now, closed=closed, not_before=not_before)
    if not found:
        return ""
    if found != window(method, tenant, now, closed={}):
        return _("nach Zahlungseingang, nicht vor %(day)s") % {"day": format_window(*found[:1] * 2)}
    return _("%(days)s nach Zahlungseingang") % {"days": duration(method)}


def text_for(method, tenant, methods, *, closed=None, not_before=None) -> str:
    """Срок при доступных способах оплаты: осталась только Vorkasse — дату не обещаем."""
    from apps.core import payment_methods as pm

    if binding(tenant) and list(methods) == [pm.VORKASSE]:
        return after_payment_text(method, tenant, closed=closed, not_before=not_before)
    return time_text(method, tenant, closed=closed, not_before=not_before)


def soonest(tenant, *, product=None, now=None) -> str:
    """Ближайшая доставка для полосы у товара; "" — обещать нечего: дней нет ни у одного
    способа, товар распродан или только на запрос.

    Курьер ездит не ко всем, адреса здесь ещё нет — его срок берём, только если посылок нет."""
    from apps.core import payment_methods as pm

    from . import preorder, shipping
    from .models import ShippingMethod

    if product is not None and (not product.in_stock or product.primary_action == "request"):
        return ""
    if not binding(tenant):
        return ""
    not_before = preorder.ready_day([product]) if product is not None else None
    closed = None
    by_parcel = False
    parcel = shipping.parcel_for([(product, None, 1)]) if product is not None else None
    found: dict = {}
    for method in shipping.methods(tenant):
        if method.kind == ShippingMethod.KIND_PICKUP:
            continue
        if method.kind == ShippingMethod.KIND_CARRIER and parcel is not None:
            if not shipping.quote(method, 0, parcel=parcel)["deliverable"]:
                continue
        by_parcel = by_parcel or method.kind == ShippingMethod.KIND_CARRIER
        if not has_days(method):
            continue
        if pm.available(tenant, "order", shipping=method) == [pm.VORKASSE]:
            continue  # дата зависит от поступления денег
        if closed is None:
            closed = closed_ahead(tenant, now)
        days = window(method, tenant, now, closed=closed, not_before=not_before)
        if days:
            found.setdefault(method.kind, []).append(days)
    dates = found.get(ShippingMethod.KIND_CARRIER if by_parcel else ShippingMethod.KIND_COURIER)
    return format_window(*min(dates, key=lambda d: (d[1], d[0]))) if dates else ""


def owner_words(tenant, product) -> str:
    """FB-34.G: срок, как его написал владелец («Freitag, 16–20 Uhr»), — когда дней он не задавал.
    "" — там же, где молчит `soonest`: срок не обещаем, способ товар не везёт, платят вперёд,
    товар готов не сразу. Дни заданы, а даты нет — тоже молчим: причина у этого есть."""
    from apps.core import payment_methods as pm

    from . import preorder, shipping
    from .models import ShippingMethod

    if not product.in_stock or product.primary_action == "request" or not binding(tenant):
        return ""
    if preorder.ready_day([product]) is not None:
        return ""
    methods = [m for m in shipping.methods(tenant) if m.kind != ShippingMethod.KIND_PICKUP]
    if any(has_days(m) for m in methods):
        return ""
    parcel = shipping.parcel_for([(product, None, 1)])
    for method in methods:
        if method.kind == ShippingMethod.KIND_CARRIER and parcel is not None:
            if not shipping.quote(method, 0, parcel=parcel)["deliverable"]:
                continue
        if pm.available(tenant, "order", shipping=method) != [pm.VORKASSE]:
            return general_text(method)
    return ""

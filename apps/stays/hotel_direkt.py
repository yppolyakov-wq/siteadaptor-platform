"""FB-34.90: устройство «Direkt buchen» отеля — данные страниц (`templates/storefront/hotel_direkt/`).

Суммы и отказы — только из `offers` (их же пишет бронь); здесь лишь слова, фото и ссылки."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlencode

from django.urls import reverse
from django.utils.formats import date_format, number_format
from django.utils.translation import gettext as _

from . import house_calendar, offers, pricing, restrictions
from . import rate_plans as rate_plans_mod

LAYOUT = "hotel_direkt"
#: Больше категорий — остальные без большой пары фото: иначе список не пролистать.
LARGE_ROWS = 12
#: Дней в строке и сколько из них стоит до выбранного заезда.
STRIP_DAYS = 14
DAYS_BEFORE = 5
#: Пока гость не выбрал даты: сколько ночей предлагаем и за сколько дней ищем цену «ab».
SUGGESTED_NIGHTS = 2
PRICE_DAYS = 60
#: Соседние даты для сравнения, в днях от выбранного заезда.
NEARBY_SHIFTS = (-7, -4, -2, 3, 7)


def is_on(request, raw) -> bool:
    """Показывать ли страницы номеров этим устройством (с учётом предпросмотра дизайна)."""
    from apps.tenants import sitetemplates

    return sitetemplates.layout_of(sitetemplates.layout_config(request, raw)) == LAYOUT


def photos(unit) -> list[str]:
    """Обложка и следующее за ней фото."""
    cover = unit.image_url
    rest = [i.get("url", "") for i in unit.images or [] if i.get("url") and i["url"] != cover]
    return [url for url in (cover, *rest[:1]) if url]


def cancel_text(rate, arrival, today) -> str:
    """Отмена словами и датой — то же правило, что `services.cancellation_state`."""
    if rate is None:
        return ""
    if rate.cancellation == rate.CANCEL_NONREF:
        return _("Nicht erstattbar")
    last = arrival - timedelta(days=rate.free_cancel_days)
    if today > last:
        return _("nicht mehr kostenlos stornierbar")
    return _("bis %(day)s kostenlos stornierbar") % {"day": date_format(last, "j. F")}


def pay_text(unit, option, payments_on: bool) -> str:
    """Что гость платит сразу. Онлайн-оплаты нет — ничего не обещаем и не пугаем."""
    if not payments_on:
        return ""
    percent = option.rate.prepayment_percent if option.rate else 0
    if percent >= 100:
        return _("jetzt online zahlen")
    cents = option.prepay_cents if percent else unit.deposit_cents
    if not cents:
        return ""
    amount = number_format(Decimal(cents) / 100, decimal_pos=2)
    return _("%(amount)s € jetzt online anzahlen") % {"amount": amount}


def _name(rate) -> str:
    return rate.name_localized() if rate else _("Zimmerpreis")


def _meal(rate) -> str:
    """Питание — если его ещё нет в названии тарифа."""
    if rate is None or not rate.meal_included:
        return ""
    label = str(rate.get_meal_plan_display())
    return "" if label.lower() in _name(rate).lower() else label


def rooms_list(found, *, von, bis, today, params: dict, payments_on: bool) -> dict:
    """Список на выбранные даты: свободные с тарифами, ниже — что не подошло и почему."""
    free, refused = [], []
    for offer in found:
        unit = offer.unit
        url = reverse("storefront-unterkunft-unit", args=[unit.pk])
        if not offer.available:
            refused.append({"unit": unit, "why": refusal(offer), "href": _href(url, params)})
            continue
        free.append(
            {
                "unit": unit,
                "photos": photos(unit),
                "large": len(free) < LARGE_ROWS,
                "free": offer.free,
                "href": _href(url, params),
                "cheapest": offer.from_cents / 100,
                "tariffs": [
                    {
                        "name": _name(option.rate),
                        "meal": _meal(option.rate),
                        "about": option.rate.description_localized() if option.rate else "",
                        "cancel": cancel_text(option.rate, von, today),
                        "pay": pay_text(unit, option, payments_on),
                        "discount": option.discount_label,
                        "total": option.total_cents / 100,
                        "href": _href(
                            url, {**params, "tarif": option.rate.pk if option.rate else ""}
                        ),
                    }
                    for option in offer.choices
                ],
            }
        )
    first = next((o for o in found if o.available), None)
    return {
        "free": free,
        "refused": refused,
        "free_total": sum(row["free"] for row in free),
        "kurtaxe": first.base.kurtaxe_cents / 100 if first else 0,
        "nights": (bis - von).days,
    }


def refusal(offer) -> str:
    unit = offer.unit
    if offer.reason == "min_nights":
        return restrictions.message("rule_min_nights", unit.min_nights)
    if offer.reason == "guests":
        return _("Zu klein für Ihre Gruppe: bis zu %(n)s Gäste je Zimmer.") % {"n": unit.max_guests}
    if offer.reason == "unavailable":
        return _("An diesen Tagen belegt.")
    return restrictions.message(offer.reason, offer.reason_n)


def overview(units, plans, params: dict, today) -> list[dict]:
    """Без дат: номера и «ab» — самая низкая ночь, которую можно купить в ближайшее время."""
    nights = house_calendar.unit_nights(units, today, PRICE_DAYS, plans=plans, today=today)
    out = []
    for unit in units:
        prices = [c for c in nights.get(unit.pk, {}).values() if isinstance(c, int)]
        out.append(
            {
                "unit": unit,
                "photos": photos(unit),
                "night": min(prices) / 100 if prices else None,
                "href": _href(reverse("storefront-unterkunft-unit", args=[unit.pk]), params),
            }
        )
    # как и на даты: дешевле — выше; без цены — в конец
    out.sort(key=lambda row: (row["night"] is None, row["night"] or 0))
    for place, row in enumerate(out):
        row["large"] = place < LARGE_ROWS
    return out


def strip(units, *, von, bis, ab, guests, rooms, plans, today, last, params: dict) -> dict:
    """Строка дней всего дома. День — ссылка на те же ночи с заездом в этот день; ``von`` None —
    даты ещё не выбраны, в ссылках две ночи."""
    nights = (bis - von).days if von else SUGGESTED_NIGHTS
    start = ab or max(today, (von or today) - timedelta(days=DAYS_BEFORE))
    start = min(max(start, today), max(today, last - timedelta(days=STRIP_DAYS - 1)))
    base = {k: v for k, v in params.items() if k not in ("von", "bis", "ab")}

    def go(day, **extra):
        dates = {"von": day.isoformat(), "bis": (day + timedelta(days=nights)).isoformat()}
        return "?" + urlencode({k: v for k, v in {**dates, **base, **extra}.items() if v})

    def window(first):
        kept = {"von": von.isoformat(), "bis": bis.isoformat()} if von else {}
        return "?" + urlencode({**kept, **{k: v for k, v in base.items() if v}, "ab": first})

    days = house_calendar.house_days(
        units, start, STRIP_DAYS, guests=guests, rooms=rooms, plans=plans, today=today
    )
    for row in days:
        day = row["day"]
        # целые евро — вверх: показанное не бывает ниже настоящей цены ночи
        row["price"] = -(-row["cents"] // 100) if row["cents"] is not None else None
        row["href"] = go(day) if row["price"] is not None and day <= last else ""
        row["picked"] = bool(von and von <= day < bis)
        row["first"], row["final"] = day == von, bool(bis and day == bis - timedelta(days=1))
        # телефон начинает за два дня до заезда: раньше — только листанием
        row["far"] = bool(von and not ab and day < von - timedelta(days=2))
    week = timedelta(days=7)
    return {
        "days": days,
        "back": window(max(today, start - week).isoformat()) if start > today else "",
        "forth": window((start + week).isoformat()) if start + week <= last else "",
    }


def nearby(units, *, von, bis, adults, children, rooms, plans, today, last, now, params) -> list:
    """Те же ночи в другие дни: настоящие суммы и разница. ``now`` — сумма выбранных дней (0 —
    ничего не свободно). Меньше двух строк сравнивать не с чем — пусто."""
    nights = bis - von
    out = []
    for shift in (*NEARBY_SHIFTS, 0):
        start = von + timedelta(days=shift)
        if not today <= start <= last:
            continue
        cents = now
        if shift:
            found = offers.offers_for(
                units,
                start,
                start + nights,
                adults=adults,
                children=children,
                rooms=rooms,
                plans=plans,
                today=today,
            )
            cents = min((o.from_cents for o in found if o.available), default=0)
        if not cents:
            continue
        dates = {"von": start.isoformat(), "bis": (start + nights).isoformat()}
        out.append(
            {
                "von": start,
                "bis": start + nights,
                "total": cents / 100,
                "own": not shift,
                "less": (now - cents) / 100 if now > cents else 0,
                "more": (cents - now) / 100 if now and cents > now else 0,
                "href": _href("", {**params, **dates}),
            }
        )
    out.sort(key=lambda row: row["von"])
    return out if len(out) > 1 else []


def room_choices(units) -> range:
    return range(1, max((u.quantity for u in units), default=1) + 1)


def start() -> dict | None:
    """Главная без сумм за поездку (она лежит в кэше страниц): номера с ценой ночи и форма дат."""
    from django.utils import timezone

    from .models import StayUnit
    from .public_views import _horizon_days

    units = list(StayUnit.objects.filter(is_active=True))
    if not units:
        return None
    today = timezone.localdate()
    rows = overview(units, rate_plans_mod.active_plans(), {}, today)
    return {
        "overview": rows,
        "photos": list(dict.fromkeys(row["photos"][0] for row in rows if row["photos"])),
        "city_tax": bool(pricing.kurtaxe_total_cents(1, 1)),
        "today": today,
        "max_date": today + timedelta(days=_horizon_days()),
        "room_choices": room_choices(units),
        "adults": 2,
        "children": 0,
        "rooms": 1,
    }


def home_days(
    units, *, von, bis, ab, adults, children, rooms, today, last, params: dict, payments_on
) -> dict:
    """Главная: строка дней, сумма за выбранные, свободные номера и соседние даты."""
    plans = rate_plans_mod.active_plans()
    found = offers.offers_for(
        units, von, bis, adults=adults, children=children, rooms=rooms, plans=plans, today=today
    )
    found.sort(key=lambda o: (not o.available, o.from_cents))
    dates = {"von": von.isoformat(), "bis": bis.isoformat()}
    listing = rooms_list(
        found,
        von=von,
        bis=bis,
        today=today,
        params={**dates, **params},
        payments_on=payments_on,
    )
    best = next((o for o in found if o.available), None)
    choice = min(best.choices, key=lambda c: c.total_cents) if best else None
    target = reverse("storefront-unterkunft")
    if len(units) == 1:
        target = reverse("storefront-unterkunft-unit", args=[units[0].pk])
    return {
        "von": von,
        "bis": bis,
        "guests": adults + children,
        "adults": adults,
        "children": children,
        "rooms": rooms,
        "room_choices": room_choices(units),
        "today": today,
        "max_date": last,
        "direkt": listing,
        "single": len(units) == 1,
        "total": choice.total_cents / 100 if choice else None,
        "cancel": cancel_text(choice.rate, von, today) if choice else "",
        "list_href": _href(target, {**dates, **params}),
        "city_tax": bool(pricing.kurtaxe_total_cents(1, 1)),
        "strip": strip(
            units,
            von=von,
            bis=bis,
            ab=ab,
            guests=adults + children,
            rooms=rooms,
            plans=plans,
            today=today,
            last=last,
            params=params,
        ),
        "nearby": nearby(
            units,
            von=von,
            bis=bis,
            adults=adults,
            children=children,
            rooms=rooms,
            plans=plans,
            today=today,
            last=last,
            now=choice.total_cents if choice else 0,
            params=params,
        ),
    }


def _href(url: str, params: dict) -> str:
    query = urlencode({k: v for k, v in params.items() if v not in ("", None)})
    return f"{url}?{query}" if query else url

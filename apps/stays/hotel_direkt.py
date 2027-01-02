"""FB-34.90: устройство «Direkt buchen» отеля — данные страниц (`templates/storefront/hotel_direkt/`).

Суммы и отказы — только из `offers` (их же пишет бронь); здесь лишь слова, фото и ссылки."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlencode

from django.urls import reverse
from django.utils.formats import date_format, number_format
from django.utils.translation import gettext as _

from . import pricing, restrictions
from . import rate_plans as rate_plans_mod

LAYOUT = "hotel_direkt"
#: Больше категорий — остальные без большой пары фото: иначе список не пролистать.
LARGE_ROWS = 12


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


def overview(units, plans, params: dict) -> list[dict]:
    """Без дат: номера и цена ночи «ab» — самый дешёвый тариф на обычную ночь."""
    out = []
    for unit in units:
        base = min(unit.price_cents, unit.weekend_price_cents or unit.price_cents)
        cents = min(
            pricing.apply_rate_plan(base, rate)
            for rate in rate_plans_mod.plans_for(unit, plans) or [None]
        )
        out.append(
            {
                "unit": unit,
                "photos": photos(unit),
                "large": len(out) < LARGE_ROWS,
                "night": cents / 100,
                "href": _href(reverse("storefront-unterkunft-unit", args=[unit.pk]), params),
            }
        )
    return out


def _href(url: str, params: dict) -> str:
    query = urlencode({k: v for k, v in params.items() if v not in ("", None)})
    return f"{url}?{query}" if query else url

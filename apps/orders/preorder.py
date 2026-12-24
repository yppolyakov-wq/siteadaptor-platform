"""FB-34.12: срок заказа у товара («торт — за 3 дня») и выдача дальше обычных дней магазина.

`Product.order_lead_days` — сколько календарных дней нужно до выдачи, `order_ahead_days` — на сколько
дней вперёд можно заказать этот товар. Решает самый строгий товар корзины. Здесь — расчёт; окна
выдачи строит `pickup_slots`, отказ до любых списаний — `services.create_order`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from django.utils import timezone

#: пределы полей товара
MAX_LEAD_DAYS = 60
MAX_AHEAD_DAYS = 180
#: до стольких дней хватает одного списка времени; дальше — день и время двумя полями
ONE_LIST_DAYS = 14
#: окна выдачи товару со сроком нужны, даже если магазин их не включал
DEFAULT_SLOTS = {"step": 30, "capacity": 0, "lead": 60, "days": 7}


@dataclass(frozen=True)
class Need:
    """Самое строгое требование корзины: срок, горизонт и товар, который требует срок."""

    lead: int = 0
    ahead: int = 0
    title: str = ""

    def first_day(self, today: date | None = None) -> date:
        return (today or timezone.localdate()) + timedelta(days=self.lead)


def need(products) -> Need | None:
    """Требование корзины или None — тогда всё считается как у магазина без сроков."""
    lead, ahead, title = 0, 0, ""
    for product in products:
        days = int(getattr(product, "order_lead_days", 0) or 0)
        if days > lead:
            lead, title = days, product
        ahead = max(ahead, int(getattr(product, "order_ahead_days", None) or 0))
    return Need(lead, ahead, str(title)) if lead or ahead else None


def first_day_text(title: str, day: date) -> str:
    """«„Torte“ ist frühestens am Sa., 27.12. fertig.» — корзина, отказ, акция."""
    from django.utils.formats import date_format
    from django.utils.translation import gettext as _

    shown = date_format(day, "D, d.m.")
    if not title:  # содержимое акции-сюрприза не раскрываем
        return _("Frühestens am %(day)s fertig.") % {"day": shown}
    return _("„%(item)s“ ist frühestens am %(day)s fertig.") % {"item": title, "day": shown}


def cart_products(items=(), combos=(), pools=()) -> list:
    """Товары корзины вместе с составом наборов: торт внутри набора тоже надо успеть испечь.

    `items` — [(product, …)], `combos` — [(combo, [option], …)], `pools` — [(combo, [product], …)]."""
    out = [row[0] for row in items]
    out += [o.product for row in combos for o in row[1] if o.product_id]
    out += [p for row in pools for p in row[1]]
    return out


def slot_config(cfg: dict | None, wanted: Need | None) -> dict | None:
    """Настройка окон с учётом требования: первый день и горизонт. Без требования — та же."""
    if wanted is None or (not cfg and not wanted.lead):
        return cfg
    cfg = dict(cfg or DEFAULT_SLOTS)
    cfg["first_day"] = wanted.first_day()
    cfg["days"] = max(cfg["days"], wanted.ahead, wanted.lead + cfg["days"])
    return cfg

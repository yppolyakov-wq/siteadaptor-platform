"""FB-34.12: срок заказа у товара («торт — за 3 дня») и выдача дальше обычных дней магазина.

`Product.order_lead_days` — сколько календарных дней нужно до выдачи, `order_ahead_days` — на сколько
дней вперёд можно заказать этот товар (предел). Решает самый строгий товар корзины: самый большой
срок и самый близкий предел. Здесь — расчёт; окна
выдачи строит `pickup_slots`, отказ до любых списаний — `services.create_order`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from django.utils import timezone

#: пределы полей товара
MAX_LEAD_DAYS = 60
MAX_AHEAD_DAYS = 180
#: до стольких дней хватает одного списка времени; дальше — день и время двумя полями
ONE_LIST_DAYS = 14
#: сколько дней сверх горизонта искать первый рабочий день, если к сроку закрыто
CLOSED_REACH_DAYS = 28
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


def day_is_chosen(tenant=None) -> bool:
    """FB-34.27: у магазина есть окна выдачи — покупатель называет день, и «Heute ausverkauft»
    закрывает только сегодня. Без окон заказ всегда на сейчас: отметка закрывает товар."""
    from . import pickup_slots

    if tenant is None:
        from django.db import connection

        tenant = getattr(connection, "tenant", None)
        if tenant is not None and not hasattr(tenant, "site_config"):
            # `schema_context` (портал, задачи) даёт только имя схемы — настройки читаем один раз
            if not hasattr(tenant, "_day_tenant"):
                from apps.tenants.models import Tenant

                tenant._day_tenant = Tenant.objects.filter(schema_name=tenant.schema_name).first()
            tenant = tenant._day_tenant
    return pickup_slots.config(tenant) is not None


def sold_out_days(product, today: date | None = None) -> int:
    """Сколько дней ждать товара, отмеченного «ausverkauft» (0 — не отмечен или дня не выбирают)."""
    until = getattr(product, "sold_out_until", None)
    left = (until - (today or timezone.localdate())).days + 1 if until else 0
    return left if left > 0 and day_is_chosen() else 0


def need(products, *, sold_out=True) -> Need | None:
    """Требование корзины или None — тогда всё считается как у магазина без сроков.

    `sold_out=False` — только срок заказа: «ausverkauft» сегодня не значит «заказать накануне»."""
    lead, ahead, title = 0, 0, ""
    for product in products:
        # пределы — и здесь: число в базе мог записать не только `ProductForm`
        days = min(int(getattr(product, "order_lead_days", 0) or 0), MAX_LEAD_DAYS)
        if sold_out:
            days = max(days, sold_out_days(product))
        if days > lead:
            lead, title = days, product
        limit = min(int(getattr(product, "order_ahead_days", None) or 0), MAX_AHEAD_DAYS)
        if limit:
            ahead = min(ahead or limit, limit)
    return Need(lead, ahead, str(title)) if lead or ahead else None


def ready_day(products) -> date | None:
    """Раньше этого дня заказ не отправить — для даты доставки; None — срока ни у кого нет.

    Только срок заказа: доставка дня не выбирает, и «ausverkauft» закрывает ей товар целиком —
    иначе ужин с одним распроданным блюдом молча приехал бы завтра."""
    wanted = need(products, sold_out=False)
    return wanted.first_day() if wanted is not None and wanted.lead else None


def order_until(slot, products, cfg: dict | None):
    """До какого момента заказ на окно `slot` ещё примут: окно минус срок магазина и конец дня
    за столько дней, сколько просит самый долгий товар. None — окон нет. `cfg` — из `slot_config`."""
    if not cfg or slot is None:
        return None
    until = timezone.localtime(slot.astimezone(UTC) - timedelta(minutes=cfg["lead"]))
    wanted = need(products, sold_out=False)
    if wanted is None or not wanted.lead:
        return until
    last = timezone.localtime(slot).date() - timedelta(days=wanted.lead)
    return min(until, timezone.make_aware(datetime.combine(last, time(23, 59))))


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
    for row in combos:
        out += [o.product for o in row[1] if o.product_id]
        # «Im Set enthalten»: гость эти блюда не выбирает, но печь их всё равно надо
        out += [o.product for g in row[0].groups_active if g.included for o in g.options_active]
    out += [p for row in pools for p in row[1]]
    return out


def slot_config(cfg: dict | None, wanted: Need | None) -> dict | None:
    """Настройка окон с учётом требования: первый день и горизонт. Без требования — та же.

    Предел «bis zu N Tagen» — включительно. Предел одного товара раньше срока другого не
    оставляет ни дня — тогда действует срок и обычные дни магазина."""
    if wanted is None:
        return cfg
    cfg = dict(cfg or DEFAULT_SLOTS)
    cfg["first_day"] = wanted.first_day()
    if wanted.ahead and wanted.ahead >= wanted.lead:
        cfg["days"] = wanted.ahead + 1
    else:
        cfg["days"] += wanted.lead
    return cfg


def _days(product) -> int:
    return max(int(product.order_lead_days or 0), sold_out_days(product))


def combo_products(combo) -> list:
    """Товары набора, состав которого не спрашивают (покупка по акции): входящие в набор — все,
    из группы на выбор — блюдо с самым коротким сроком. Раньше этого набор не собрать никак."""
    out = []
    for group in combo.groups_active:
        dishes = [o.product for o in group.options_active]
        if group.included:
            out += dishes
        elif dishes and group.min_select:
            out.append(min(dishes, key=lambda p: (p.is_sold_out, _days(p))))
    return out


def promo_products(promo) -> list:
    """Что продаёт акция: товар или состав набора — у них может быть срок."""
    if promo is None:
        return []
    if promo.product_id:
        return [promo.product]
    return combo_products(promo.combo) if promo.combo_id else []

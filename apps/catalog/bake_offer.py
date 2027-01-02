"""FB-34.40: на какой день отложить товар и какой день обещает корзина — общее для «Backplan» и
«Tortenvitrine» (перенесено из `backplan_page`, правила те же).

Дни — `day_range` и окна выдачи, пакет и форма — `bakery_day`. Товару пишет `bp_*`: первый день,
названный гостем день, можно ли вообще. Посчитанное за запрос лежит на нём (`request._bp_promised`)."""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone
from django.utils.dates import WEEKDAYS
from django.utils.text import get_text_list
from django.utils.translation import get_language
from django.utils.translation import gettext as _

from .bakery_day import base_of, cart, checkout_of, slot_grid

#: дней в выборе дня
DAYS = 7
#: за столько дней ищем общий день выпечки: неделя повторяется, вторая — на срок и каникулы
APART_DAYS = 14


def weekday_words(product) -> str:
    """«Dienstag und Freitag»; "" — хлеб есть каждый день."""
    days = sorted(product._menu_days())
    if not days or len(days) == DAYS:
        return ""
    names = [str(WEEKDAYS[d]) for d in days]
    if get_language() in ("ru", "uk"):  # там день недели пишут со строчной
        names = [name.lower() for name in names]
    return get_text_list(names, _("und"))


def prepare(products) -> list:
    from apps.promotions.price_layer import attach_promos

    from .prefetch import prefetch_cards

    products = prefetch_cards(products)  # раньше цены акции: она читает варианты каждого товара
    attach_promos(products)
    return products


def free_days(request) -> tuple[list, list]:
    """(дни корзины, дни магазина) со свободным окном выдачи. Корзина сужает дни (срок торта,
    предел); хлеб, которому подходит только день магазина, не закрываем — о споре скажет корзина.
    Пусто — дня не выбирают: окон нет, всё занято или гость за столиком."""
    from apps.orders import pickup_slots, preorder

    summed = cart(request)
    free = [day for day, _row in slot_grid(request, summed)]
    if request.session.get("table"):
        return [], []
    goods = preorder.cart_products(summed["items"], summed["combo_items"], summed["pool_items"])
    if preorder.need(goods) is None:
        return free, free
    return free, [day for day, _row in pickup_slots.slots_for(request.tenant)]


def offer(products, base, free) -> list:
    """Хлебу: первый день, на который его можно отложить (`bp_day`), можно ли вообще (`bp_on`), дни
    словами. День — только тот, где есть и хлеб, и свободное время: сначала названный гостем
    (`bp_picked`), потом ближайший (`bp_next`)."""
    from apps.orders import preorder

    rng, today = base["tk_range"], timezone.localdate()
    for p in products:
        p.bp_weekdays = weekday_words(p)
        p.bp_simple = not (p.has_variants or p.has_modifiers or p.inscription_max)
        p.bp_day, p.bp_next, p.bp_on = None, None, False
        if not p.in_stock or not base["tk_order"]:
            continue
        if base.get("tk_table"):  # за столиком — только то, что есть сейчас
            p.bp_on = rng.has(p, today) and not p.is_sold_out_today
        elif not base["bp_by_day"]:
            # окон нет или все заняты: продаём как сайт без них, день и срок назовёт корзина
            p.bp_on = bool(preorder.ready_day([p])) or p.available_on(today) and not p.is_sold_out
        else:
            days = [*free, *(d for d in base["bp_shop_days"] if d not in free)]
            able = [d for d in days if rng.has(p, d)]
            p.bp_next = next(iter(able), None)
            if p.bp_next is None and p.order_lead_days:
                # торту нужно дольше обычного: с ним в корзине откроются и дальние дни
                p.bp_next = next((d for d in base["bp_own_days"](p) if rng.has(p, d)), None)
            p.bp_day = base["bp_picked"] if base["bp_picked"] in able else p.bp_next
            p.bp_on = p.bp_day is not None
    return products


def base_with_days(request) -> tuple[dict, list]:
    from apps.core.storefront_state import orders_active
    from apps.orders import pickup_choice

    base = base_of(request)
    active = orders_active(request.tenant)
    free, base["bp_shop_days"] = free_days(request) if active else ([], [])
    base["bp_by_day"] = bool(free or base["bp_shop_days"])
    base["bp_picked"] = pickup_choice.current_day(request) if active else None
    base["bp_own_days"] = lambda p: last_slots(request, p)
    base["bp_promised"] = promised_day(request) if active else None
    return base, free


def promised_day(request):
    """День, который этой корзине ещё можно обещать: назван гостем, в нём есть свободное время, всё
    из корзины пекут и всего хватает. Один ответ для шапки, кнопки телефона и ответа скрипту."""
    from apps.orders import pickup_choice, preorder

    from .day_range import DayRange

    if not hasattr(request, "_bp_promised"):
        day = pickup_choice.current_day(request)
        if day:
            summed, rng = cart(request), DayRange(request.tenant)
            goods = preorder.cart_products(
                summed["items"], summed["combo_items"], summed["pool_items"]
            )
            kept = (
                day in [d for d, _row in slot_grid(request, summed)]
                and all(rng.has(p, day) for p in goods)
                and not short_of(summed)
            )
            day = day if kept else None
        request._bp_promised = day
    return request._bp_promised


def day_words(request, templates="storefront/backplan") -> dict:
    """Слова о дне для скрипта пакета — те же шаблоны дизайна (`templates`), что рисуют страницу."""
    from django.template.loader import render_to_string

    from apps.tenants.templatetags.siteui import day_near

    day = promised_day(request)
    return {
        "head": render_to_string(f"{templates}/_say_head.html", {"day": day}),
        "bar": render_to_string(f"{templates}/_say_bar.html", {"day": day}),
        "short": f"{day_near(day, 'D')} ·" if day else "",
    }


def short_of(summed) -> list:
    """Товары корзины, которых уже не хватает: заказ сервер отклонит, пока их столько."""
    wanted, units, out = {}, {}, []
    for row in summed["rows"]:
        unit = row["variant"] or row["product"]
        wanted[unit.pk] = wanted.get(unit.pk, 0) + row["qty"]
        units[unit.pk] = (row["product"], unit)
    for pk, (product, unit) in units.items():
        left = unit.stock_quantity
        gone = product.is_sold_out or (left is not None and left < wanted[pk])
        if gone and product not in out:
            out.append(product)
    return out


def last_slots(request, product) -> dict:
    """{день: последнее свободное окно} — с учётом срока самого товара. Окна считаем по разу на
    срок: товаров на странице много, разных сроков два-три."""
    from apps.orders import pickup_slots, preorder

    cfg = pickup_slots.config(request.tenant)
    if not cfg or request.session.get("table"):
        return {}
    known = request.__dict__.setdefault("_bp_windows", {})
    need = preorder.need([product])
    key = (need.lead, need.ahead) if need else None  # старая отметка «ausverkauft» — не новый срок
    if key not in known:
        cfg = preorder.slot_config(cfg, need)
        rows = pickup_slots.slots_for(request.tenant, cfg=cfg)
        known[key] = {d: row[-1][0] for d, row in rows if row}
    return known[key]


def until(request, product, day, slots=None):
    """До какого времени ещё примут заказ на этот день (на последнее свободное окно)."""
    from apps.orders import pickup_slots, preorder

    slots = last_slots(request, product) if slots is None else slots
    cfg = preorder.slot_config(pickup_slots.config(request.tenant), preorder.need([product]))
    return preorder.order_until(slots.get(day), [product], cfg) if day else None


def together(request, summed, days) -> dict:
    """Сетка корзины: хлеб × день, и дни, когда есть всё сразу. `days` — дни со свободными окнами."""
    from apps.orders import preorder

    from .day_range import DayRange

    breads = []
    for p in preorder.cart_products(summed["items"], summed["combo_items"], summed["pool_items"]):
        if p not in breads:
            breads.append(p)
    rng = DayRange(request.tenant)
    sold = short_of(summed)
    full = [] if sold else [d for d in days if all(rng.has(p, d) for p in breads)]
    # «не пекут в один день» и «пекут, но времени уже нет» — разные ответы гостю
    span = max(APART_DAYS, (days[-1] - rng.today).days + 1)
    shared = any(
        all(rng.has(p, rng.today + timedelta(days=i)) for p in breads) for i in range(span)
    )
    shown = days[:DAYS]
    if full and full[0] not in shown:
        shown = [*shown[: DAYS - 1], full[0]]
    return {
        "days": shown,
        "full": full,
        "sold": sold,
        "apart": len(breads) > 1 and not shared,
        "rows": [
            {"product": p, "cells": [{"date": d, "on": rng.has(p, d)} for d in shown]}
            for p in breads
        ],
    }


def checkout_days(request, summed, *, two_fields=False, table=False, kept=None) -> dict:
    """Корзина: в какой день есть всё. Часы — только этих дней; общего дня нет — говорим прямо."""
    from apps.orders import pickup_choice

    out = checkout_of(request, summed, two_fields=two_fields, table=table, kept=kept)
    if table or not summed["rows"] and not summed["combo_rows"]:
        return out
    days = [day for day, _row in slot_grid(request, summed)]
    if not days:
        return out
    plan = out["bp_cart"] = together(request, summed, days)
    groups = [g for g in out.get("tk_slots") or [] if g["date"] in plan["full"]]
    wanted = pickup_choice.current_day(request)
    timed = next((g for g in groups if any(t["chosen"] for t in g["times"])), None)
    opened = timed or next(
        (g for g in groups if g["date"] == wanted), groups[0] if groups else None
    )
    for group in groups:
        group["chosen"] = group is opened
    sent = pickup_choice.parse_day(kept.get("pickup_day")) if kept is not None else None
    wanted = sent or wanted
    if opened:
        plan["day"] = opened["date"]
    else:
        plan["day"] = wanted if wanted in plan["full"] else next(iter(plan["full"]), None)
    # день назван, а всего вместе в него нет — говорим, а не переставляем молча
    if wanted and plan["full"] and wanted not in plan["full"]:
        plan["lost"] = wanted
    if "tk_slots" in out:
        out["tk_slots"] = groups
        if out.get("bag_slot") and timezone.localdate(out["bag_slot"]) not in plan["full"]:
            out["bag_slot"] = request._tk_slot = None  # часа этого дня в форме больше нет
    if two_fields:
        out["pickup_dates"] = plan["full"]
        if kept is None and plan["day"]:
            out["checkout_input"] = {
                **out.get("checkout_input", {}),
                "pickup_day": plan["day"].isoformat(),
            }
    return out

"""FB-34.31: дизайн «Backplan» — сетка «хлеб × день»: у каждого хлеба свои дни выпечки.

Дни и сетку даёт `week_plan`, «можно ли забрать» — `day_range` и окна выдачи, пакет и форму заказа —
`bakery_day` (общие с «Theke»). Своих правил и цен здесь нет. Чужое устройство страниц — пустой
словарь, страница прежняя."""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone
from django.utils.dates import WEEKDAYS
from django.utils.text import get_text_list
from django.utils.translation import get_language
from django.utils.translation import gettext as _

from .bakery_day import base_of, cart, checkout_of, confirmation_of, found_in, mark, slot_grid
from .bakery_day import head as bag_head

LAYOUT = "backplan"
#: дней в сетке и в выборе дня
DAYS = 7
#: хлебов в «Morgen aus dem Ofen»
NEXT_TILES = 3
#: товаров без своих дней под сеткой; остальные — в обычном списке
DAILY_TILES = 24
#: за столько дней ищем общий день выпечки: неделя повторяется, вторая — на срок и каникулы
APART_DAYS = 14
#: хлебов в панели меню
MENU_ROWS = 10


def is_on(cfg, request=None) -> bool:
    """Это ли устройство страниц: сохранённое, а при примерке дизайна — то, что примеряют."""
    from apps.tenants import sitetemplates

    if request is not None:
        cfg = sitetemplates.layout_config(request, cfg or {})
    return sitetemplates.layout_of(cfg) == LAYOUT


def _weekdays(product) -> str:
    """«Dienstag und Freitag»; "" — хлеб есть каждый день."""
    days = sorted(product._menu_days())
    if not days or len(days) == DAYS:
        return ""
    names = [str(WEEKDAYS[d]) for d in days]
    if get_language() in ("ru", "uk"):  # там день недели пишут со строчной
        names = [name.lower() for name in names]
    return get_text_list(names, _("und"))


def _prepare(products) -> list:
    from apps.promotions.price_layer import attach_promos

    from .prefetch import prefetch_cards

    products = prefetch_cards(products)  # раньше цены акции: она читает варианты каждого товара
    attach_promos(products)
    return products


def _free_days(request) -> tuple[list, list]:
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


def _offer(products, base, free) -> list:
    """Хлебу: первый день, на который его можно отложить (`bp_day`), можно ли вообще (`bp_on`), дни
    словами. День — только тот, где есть и хлеб, и свободное время: сначала названный гостем
    (`bp_picked`), потом ближайший (`bp_next`)."""
    from apps.orders import preorder

    rng, today = base["tk_range"], timezone.localdate()
    for p in products:
        p.bp_weekdays = _weekdays(p)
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


def _plan(request, base, free, category=None) -> dict:
    """Сетка `week_plan` с сегодняшнего дня: строкам — цена и день, столбцам — можно ли выбрать."""
    from . import week_plan

    data = {"category": category.slug} if category is not None else {}
    plan = week_plan.grid(request.tenant, data, start="today")
    if plan:
        _offer(_prepare([row["product"] for row in plan["rows"]]), base, free)
    return plan


def _base(request) -> tuple[dict, list]:
    from apps.core.storefront_state import orders_active
    from apps.orders import pickup_choice

    base = base_of(request)
    active = orders_active(request.tenant)
    free, base["bp_shop_days"] = _free_days(request) if active else ([], [])
    base["bp_by_day"] = bool(free or base["bp_shop_days"])
    base["bp_picked"] = pickup_choice.current_day(request) if active else None
    base["bp_own_days"] = lambda p: _last_slots(request, p)
    base["bp_promised"] = promised_day(request) if active else None
    return base, free


def _star(plan) -> tuple:
    """(номер дня, строка) — хлеб дня: ближайший рабочий день, у которого есть свой хлеб, и тот из
    них, кого пекут реже всех; при равенстве — порядок каталога. Нет такого — (None, None)."""
    for i, day in enumerate(plan["days"]):
        on = [] if day["closed"] else [r for r in plan["rows"] if r["cells"][i]["on"]]
        rows = [r for r in on if r["product"].in_stock]  # распроданный не обещаем
        if rows:
            return i, min(rows, key=lambda r: len(r["product"]._menu_days()))
    return None, None


def home(request, site, products) -> dict:
    """Главная: «Dienstag gibt es Roggenlaib», неделя сеткой, хлеб дня, что пекут следующим."""
    if not is_on(site, request):
        return {}
    base, free = _base(request)
    plan = _plan(request, base, free)
    if not plan:  # хлебов со своими днями ещё нет — главная обычная
        return {}
    at, star = _star(plan)
    hero = any(s.get("key") == "hero" and s.get("enabled") for s in site.get("sections") or [])
    # приветственный экран выключен — неделя стоит в секции «Produkte»
    out = {**base, "backplan": True, "bp_hero": hero, "bp_plan": plan, "bp_star": star}
    if star is None:
        return out
    days = plan["days"]
    out["bp_star_day"] = days[at]
    later = (
        (day, [r["product"] for r in plan["rows"] if r["cells"][i]["on"] and r is not star])
        for i, day in enumerate(days)
        if i > 0 and not day["closed"]
    )
    day, breads = next(((d, rows) for d, rows in later if rows), (None, []))
    if day:
        out["bp_next"] = {
            "day": day["date"],
            "tomorrow": day["date"] == timezone.localdate() + timedelta(days=1),
            "breads": breads[:NEXT_TILES],
        }
    return out


def head(request, count: int) -> dict:
    """Фишка шапки «Freitag zurückgelegt: 5,20 €»."""
    return {**bag_head(request, count), "day": promised_day(request) if count else None}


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
                and not _short(summed)
            )
            day = day if kept else None
        request._bp_promised = day
    return request._bp_promised


def day_words(request) -> dict:
    """Слова о дне для скрипта пакета — те же шаблоны, что рисуют страницу."""
    from django.template.loader import render_to_string

    from apps.tenants.templatetags.siteui import day_near

    day = promised_day(request)
    return {
        "head": render_to_string("storefront/backplan/_say_head.html", {"day": day}),
        "bar": render_to_string("storefront/backplan/_say_bar.html", {"day": day}),
        "short": f"{day_near(day, 'D')} ·" if day else "",
    }


def _short(summed) -> list:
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


def _sections() -> list:
    """Разделы, в которых есть хлеб со своими днями, — кнопки над сеткой."""
    from .models import Category, Product

    breads = Product.objects.filter(is_active=True).exclude(available_weekdays=[])
    return list(
        Category.objects.filter(is_active=True, pk__in=breads.values("category_id")).order_by(
            "sort_order", "slug"
        )
    )


def listing(request, cfg, category, *, narrowed: bool) -> dict:
    """«Wann gibt es was?» — сетка раздела или всего каталога, под ней то, что есть каждый день.
    Поиск, фильтр и сортировка — обычный листинг."""
    from . import week_plan

    if narrowed or not is_on(cfg, request):
        return {}
    daily = [p for p in found_in(category, week_plan.MAX_ROWS * 4) if not p._menu_days()]
    base, free = _base(request)
    plan = _plan(request, base, free, category)
    if not plan and not daily:
        return {}
    shown = _offer(_prepare(daily[:DAILY_TILES]), base, free)
    wanted = request.GET.get("brot", "")
    picked = next(
        (r for r in plan.get("rows", ()) if wanted and str(r["product"].pk) == wanted), None
    )
    if picked:
        picked["until"] = _until(request, picked["product"], picked["product"].bp_day)
    return {
        **base,
        "backplan": True,
        "bp_plan": plan,
        "bp_row": picked,
        "bp_sections": _sections() if plan else [],
        "bp_daily": shown,
        "bp_more": len(daily) > DAILY_TILES,
    }


def _last_slots(request, product) -> dict:
    """{день: последнее свободное окно} — с учётом срока самого товара."""
    from apps.orders import pickup_slots, preorder

    cfg = pickup_slots.config(request.tenant)
    if not cfg or request.session.get("table"):
        return {}
    cfg = preorder.slot_config(cfg, preorder.need([product]))
    return {d: row[-1][0] for d, row in pickup_slots.slots_for(request.tenant, cfg=cfg) if row}


def _until(request, product, day, slots=None):
    """До какого времени ещё примут заказ на этот день (на последнее свободное окно)."""
    from apps.orders import pickup_slots, preorder

    slots = _last_slots(request, product) if slots is None else slots
    cfg = preorder.slot_config(pickup_slots.config(request.tenant), preorder.need([product]))
    return preorder.order_until(slots.get(day), [product], cfg) if day else None


def _strip(request, product, base) -> list[dict]:
    """Семь дней выбора: сегодня и дальше, а у торта со сроком — с первого возможного. `on` — можно
    отложить на этот день, `baked` — пекут, но уже поздно или всё занято."""
    rng, today = base["tk_range"], timezone.localdate()
    slots = _last_slots(request, product)
    able = [d for d in slots if product.in_stock and rng.has(product, d)]
    start = today
    if able and able[0] >= today + timedelta(days=DAYS):
        start = able[0]
    from apps.orders import pickup_choice

    asked = (pickup_choice.parse_day(request.GET.get("tag")), base["bp_picked"])
    days = [start + timedelta(days=i) for i in range(DAYS)]
    if asked[0] in able and asked[0] not in days:
        days[-1] = asked[0]  # кнопка вела на дальний день — он в полосе, а не молча другой
    offered = [d for d in days if d in able]
    chosen = next((d for d in asked if d in offered), offered[0] if offered else None)
    return [
        {
            "date": d,
            "today": d == today,
            "closed": not rng.is_open(d),
            "on": d in offered,
            "baked": product.available_on(d),
            "chosen": d == chosen,
            "until": _until(request, product, d, slots) if d in offered else None,
        }
        for d in days
    ]


def product(request, cfg, item, related) -> dict:
    """Страница хлеба: первым — день, потом размер и нарезка."""
    if not is_on(cfg, request):
        return {}
    from .prefetch import prefetch_cards

    base, free = _base(request)
    _offer(prefetch_cards([item]), base, free)
    days = _strip(request, item, base)
    chosen = next((d["date"] for d in days if d["chosen"]), None)
    # окна есть — решает полоса дней самого хлеба; нет (или столик) — как сайт без них
    item.tk_on = chosen is not None if base["bp_by_day"] else item.bp_on
    variants = list(item.active_variants) if item.has_variants else []
    near = _offer(mark(list(related), {**base, "tk_day": chosen or base["tk_day"]}), base, free)
    beside = [p for p in near if p.tk_on] if chosen else []  # «Freitag liegt daneben» — только это
    return {
        **base,
        "theke": True,
        "backplan": True,
        "bp_days": days if base["bp_by_day"] and item.tk_on else [],
        "bp_chosen": chosen,
        "tk_buy_label": _("Zurücklegen"),
        "tk_variants": variants,
        "tk_first": next((v for v in variants if v.in_stock), None),
        # «Freitag liegt daneben»: сначала то, что пекут в выбранный день
        "bp_beside": bool(beside),
        "tk_related": beside or near,
    }


def _together(request, summed, days) -> dict:
    """Сетка корзины: хлеб × день, и дни, когда есть всё сразу. `days` — дни со свободными окнами."""
    from apps.orders import preorder

    from .day_range import DayRange

    breads = []
    for p in preorder.cart_products(summed["items"], summed["combo_items"], summed["pool_items"]):
        if p not in breads:
            breads.append(p)
    rng = DayRange(request.tenant)
    sold = _short(summed)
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


def checkout(request, cfg, summed, *, two_fields=False, table=False, kept=None) -> dict:
    """Корзина: в какой день есть всё. Часы — только этих дней; общего дня нет — говорим прямо."""
    if not is_on(cfg, request):
        return {}
    from apps.orders import pickup_choice

    out = checkout_of(request, summed, two_fields=two_fields, table=table, kept=kept)
    out["backplan"] = True
    if table or not summed["rows"] and not summed["combo_rows"]:
        return out
    days = [day for day, _row in slot_grid(request, summed)]
    if not days:
        return out
    plan = out["bp_cart"] = _together(request, summed, days)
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


def confirmation(request, order, cfg) -> dict:
    """Подтверждение этого дизайна; что говорить — `bakery_day.confirmation_of`."""
    if not is_on(cfg, request):
        return {}
    return {**confirmation_of(request, order), "backplan": True}


def menu(request, category) -> dict:
    """«Wann gibt es …?» в панели меню: хлеба раздела с буквами дней."""
    base, free = _base(request)
    plan = _plan(request, base, free, category)
    rows = plan.get("rows", [])
    return {
        **base,
        "category": category,
        "bp_plan": plan,
        "bp_rows": rows[:MENU_ROWS],
        "bp_more": len(rows) > MENU_ROWS,
        "bp_daily": [] if rows else _offer(_prepare(found_in(category, 6)), base, free),
    }

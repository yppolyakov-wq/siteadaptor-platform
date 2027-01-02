"""FB-34.31: дизайн «Backplan» — сетка «хлеб × день»: у каждого хлеба свои дни выпечки.

Дни и сетку даёт `week_plan`, «можно ли забрать» — `day_range` и окна выдачи, пакет и форму заказа —
`bakery_day` (общие с «Theke»). Своих правил и цен здесь нет. Чужое устройство страниц — пустой
словарь, страница прежняя."""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone
from django.utils.translation import gettext as _

from .bake_offer import (
    DAYS,
    base_with_days,
    checkout_days,
    day_words,
    last_slots,
    offer,
    prepare,
    promised_day,
    until,
)
from .bakery_day import confirmation_of, found_in, mark
from .bakery_day import head as bag_head

__all__ = ["day_words"]

LAYOUT = "backplan"
#: хлебов в «Morgen aus dem Ofen»
NEXT_TILES = 3
#: товаров без своих дней под сеткой; остальные — в обычном списке
DAILY_TILES = 24
#: хлебов в панели меню
MENU_ROWS = 10


def is_on(cfg, request=None) -> bool:
    """Это ли устройство страниц: сохранённое, а при примерке дизайна — то, что примеряют."""
    from apps.tenants import sitetemplates

    if request is not None:
        cfg = sitetemplates.layout_config(request, cfg or {})
    return sitetemplates.layout_of(cfg) == LAYOUT


def _plan(request, base, free, category=None) -> dict:
    """Сетка `week_plan` с сегодняшнего дня: строкам — цена и день, столбцам — можно ли выбрать."""
    from . import week_plan

    data = {"category": category.slug} if category is not None else {}
    plan = week_plan.grid(request.tenant, data, start="today")
    if plan:
        offer(prepare([row["product"] for row in plan["rows"]]), base, free)
    return plan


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
    base, free = base_with_days(request)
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
    base, free = base_with_days(request)
    plan = _plan(request, base, free, category)
    if not plan and not daily:
        return {}
    shown = offer(prepare(daily[:DAILY_TILES]), base, free)
    wanted = request.GET.get("brot", "")
    picked = next(
        (r for r in plan.get("rows", ()) if wanted and str(r["product"].pk) == wanted), None
    )
    if picked:
        picked["until"] = until(request, picked["product"], picked["product"].bp_day)
    return {
        **base,
        "backplan": True,
        "bp_plan": plan,
        "bp_row": picked,
        "bp_sections": _sections() if plan else [],
        "bp_daily": shown,
        "bp_more": len(daily) > DAILY_TILES,
    }


def _strip(request, product, base) -> list[dict]:
    """Семь дней выбора: сегодня и дальше, а у торта со сроком — с первого возможного. `on` — можно
    отложить на этот день, `baked` — пекут, но уже поздно или всё занято."""
    rng, today = base["tk_range"], timezone.localdate()
    slots = last_slots(request, product)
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
            "until": until(request, product, d, slots) if d in offered else None,
        }
        for d in days
    ]


def product(request, cfg, item, related) -> dict:
    """Страница хлеба: первым — день, потом размер и нарезка."""
    if not is_on(cfg, request):
        return {}
    from .prefetch import prefetch_cards

    base, free = base_with_days(request)
    offer(prefetch_cards([item]), base, free)
    days = _strip(request, item, base)
    chosen = next((d["date"] for d in days if d["chosen"]), None)
    # окна есть — решает полоса дней самого хлеба; нет (или столик) — как сайт без них
    item.tk_on = chosen is not None if base["bp_by_day"] else item.bp_on
    variants = list(item.active_variants) if item.has_variants else []
    near = offer(mark(list(related), {**base, "tk_day": chosen or base["tk_day"]}), base, free)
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


def checkout(request, cfg, summed, *, two_fields=False, table=False, kept=None) -> dict:
    """Корзина этого дизайна; общий день — `bake_offer.checkout_days`."""
    if not is_on(cfg, request):
        return {}
    out = checkout_days(request, summed, two_fields=two_fields, table=table, kept=kept)
    return {**out, "backplan": True}


def confirmation(request, order, cfg) -> dict:
    """Подтверждение этого дизайна; что говорить — `bakery_day.confirmation_of`."""
    if not is_on(cfg, request):
        return {}
    return {**confirmation_of(request, order), "backplan": True}


def menu(request, category) -> dict:
    """«Wann gibt es …?» в панели меню: хлеба раздела с буквами дней."""
    base, free = base_with_days(request)
    plan = _plan(request, base, free, category)
    rows = plan.get("rows", [])
    return {
        **base,
        "category": category,
        "bp_plan": plan,
        "bp_rows": rows[:MENU_ROWS],
        "bp_more": len(rows) > MENU_ROWS,
        "bp_daily": [] if rows else offer(prepare(found_in(category, 6)), base, free),
    }

"""FB-34.60.9: рабочая неделя «Mittagstisch» — что варят в какой день и на какое время ещё можно заказать.

Только собирает готовое: дни блюда и выходные — `day_range.DayRange`, время выдачи —
`orders/pickup_slots`, цена и пометки — `menu_card`. Своих правил заказа здесь нет."""

from __future__ import annotations

import logging
from datetime import timedelta

from django.db.models import F
from django.utils import timezone

from .prefetch import prefetch_cards

logger = logging.getLogger(__name__)

#: меньше рабочих дней — это не неделя, главная остаётся с обычным первым экраном
MIN_DAYS = 2
#: блюд недели читаем не больше: дальше план уже не помещается на экран
MAX_DISHES = 60
#: кроме главного блюда дня — столько строк «oder»
MAX_ALSO = 2
#: через сколько недель каникул ещё ищем рабочий день
WEEKS_AHEAD = 6


def is_daily(product, weekdays) -> bool:
    """Есть во все рабочие дни — это «Immer da», а не блюдо дня."""
    return all(product.available_on(day) for day in weekdays)


def _first(product, day, days) -> tuple:
    """Что показать главным: не распродано → «Tagesgericht» → с фото → Hauptgang → дороже."""
    return (
        days.has(product, day) and product.in_stock,
        product.badge == "tagesgericht",
        bool(product.primary_image),
        product.course == "hauptgang",
        product.base_price or 0,
    )


def _shown_week(range_, weekdays, today, over_today):
    """Дни недели, где ещё есть рабочий день: в пятницу вечером и в каникулы — следующей."""
    monday = today - timedelta(days=today.weekday())
    first = None
    for week in range(WEEKS_AHEAD):
        days = [monday + timedelta(days=7 * week + d) for d in weekdays]
        first = first or days
        if any(d >= today and range_.is_open(d) and not (d == today and over_today) for d in days):
            return days
    return first


def _refusal(product, day, today) -> str:
    """Почему блюдо, которое в этот день варят, сейчас не заказать: «sold_out» — кончилось или
    отмечено, «lead» — для этого дня уже поздно (срок заказа), «ahead» — так рано не принимают."""
    from apps.orders import preorder

    until = product.sold_out_until
    if not product.in_stock or until and until >= day:
        return "sold_out"
    wanted = preorder.need([product])
    return "lead" if wanted is not None and day < wanted.first_day(today) else "ahead"


def _no_slot(day, today, grid) -> str:
    """Блюдо есть, а времени нет: окна заняты или на сегодня кончились, иначе день за горизонтом."""
    return "full" if day == today or day in grid else "ahead"


def _simple(product) -> bool:
    """В корзину одной кнопкой: без размера, обязательного выбора, надписи и «auf Anfrage»."""
    from .modifiers import validate_selection

    if product.has_variants or product.inscription_max or product.price_on_request:
        return False
    if product.primary_action == "request":
        return False
    return not (product.has_modifiers and validate_selection(product, [])[1])


def daily(tenant, limit: int) -> list[dict]:
    """«Immer da» на главной: блюда, которые есть во все рабочие дни; напитки — на «Wochenkarte»."""
    from django.db.models import Q

    from apps.tenants import openinghours

    from . import menu_card
    from .models import Product

    weekdays = sorted(int(d) for d in openinghours.normalize(tenant.opening_hours_structured))
    always = Q(available_weekdays=[])
    if weekdays:
        always |= Q(available_weekdays__contains=weekdays)
    found = Product.objects.filter(always, is_active=True).exclude(unit__in=("l", "ml"))
    found = found.select_related("category").order_by(
        "-is_featured", F("category__sort_order").asc(nulls_first=True), "created_at", "pk"
    )
    return menu_card.dishes(prefetch_cards(found[:limit]))


def daily_of(tenant, products) -> list[dict]:
    """То же из выборки, которую владелец задал секции сам."""
    from apps.tenants import openinghours

    from . import menu_card

    weekdays = {int(d) for d in openinghours.normalize(tenant.opening_hours_structured)}
    shown = [p for p in products if not (days := p._menu_days()) or weekdays and weekdays <= days]
    return menu_card.dishes(shown)


def week(tenant, *, chosen=None, table=False, now=None) -> dict | None:
    """→ {"days": [{date, state, closed, refusal, order, quick, dish, also, times, later}], "open": день, "until"} | None.

    `state` — past | today | ahead; `order` — блюдо этого дня можно заказать сейчас. `open` —
    `refusal` — почему нельзя
    (`_refusal`); `open` — раскрытый день: ближайший, на который ещё можно заказать, иначе ближайший рабочий.
    `quick` — кнопка сразу кладёт в корзину, иначе ведёт на блюдо (выбор). `chosen` — время,
    которое гость уже выбрал; `table` — гость за столиком: заказ на сейчас, время не нужно. None — нет часов работы или блюд по дням.
    Число запросов от числа блюд не зависит."""
    from apps.orders import pickup_slots
    from apps.tenants import openinghours

    from . import menu_card, theke_page
    from .day_range import DayRange
    from .week_plan import limited

    hours = openinghours.normalize(getattr(tenant, "opening_hours_structured", None))
    weekdays = sorted(int(d) for d in hours)
    if len(weekdays) < MIN_DAYS:
        return None
    now = timezone.localtime(now or timezone.now())
    today = now.date()
    range_ = DayRange(tenant, today)
    closes = hours.get(str(today.weekday()))
    over_today = closes is not None and now.time() >= openinghours._parse_hhmm(closes[1])
    dates = _shown_week(range_, weekdays, today, over_today)
    # окна на сегодня кончились раньше кухни: раскрыть нечего, если впереди есть свободный день
    cfg = None if table else pickup_slots.config(tenant)
    grid = dict(pickup_slots.slots_for(tenant, now=now, cfg=cfg, with_full=True)) if cfg else {}
    open_days = [date for date, row in grid.items() if any(left != 0 for _at, left in row)]
    if open_days and min(open_days) > max(dates):
        dates = _shown_week(range_, weekdays, today, True)
    # ежедневное — не план: отсеиваем до потолка, иначе оно вытеснит блюда последних разделов
    found = limited().exclude(available_weekdays__contains=weekdays).select_related("category")
    found = found.order_by(F("category__sort_order").asc(nulls_first=True), "created_at", "pk")
    found = list(found[: MAX_DISHES + 1])
    if len(found) > MAX_DISHES:
        logger.warning("lunch week: more than %s dishes with own days, the rest is cut", MAX_DISHES)
    dishes = [p for p in found[:MAX_DISHES] if not all(p.available_on(d) for d in dates)]
    if not dishes:
        return None
    dishes = menu_card._with_prices(prefetch_cards(dishes))

    days = []
    for date in dates:
        plan = [p for p in dishes if p.available_on(date)]
        plan.sort(key=lambda p: _first(p, date, range_), reverse=True)
        closed = not range_.is_open(date)
        gone = date < today or date == today and over_today
        # без окон выдачи заказ всегда на сейчас: другой день не выбрать (`_check_menu_days`)
        free = any(left != 0 for _at, left in grid.get(date, ())) if cfg else date == today
        lead = plan[0] if plan else None
        there = lead is not None and range_.has(lead, date) and lead.in_stock
        days.append(
            {
                "date": date,
                "state": "past" if gone else "today" if date == today else "ahead",
                "closed": closed,
                "refusal": ""
                if lead is None or gone or closed
                else _no_slot(date, today, grid)
                if there and cfg and not free
                else ""
                if there
                else _refusal(lead, date, today),
                "order": there and free and not gone and not closed,
                "quick": lead is not None and _simple(lead),
                "dish": menu_card._row(lead) if lead else None,
                "also": [menu_card._row(p) for p in plan[1 : 1 + MAX_ALSO]],
                "times": [],
                "later": [],
            }
        )
    left = [d for d in days if d["state"] != "past" and not d["closed"]]
    picked = timezone.localtime(chosen).date() if chosen else None
    shown = (
        next((d for d in left if d["order"] and d["date"] == picked), None)
        or next((d for d in left if d["order"]), None)
        or next((d for d in left if d["dish"]), None)
    )
    if shown is None:
        return None
    if shown["order"] and shown["date"] in grid:
        row = grid[shown["date"]]
        slot = chosen if theke_page._is_free([(picked, row)], chosen) else None
        slot = slot or next(at for at, free in row if free != 0)
        tiles = theke_page._days([(shown["date"], row)], slot)[0]
        shown["times"], shown["later"] = tiles["times"], tiles["later"]
    return {
        "days": days,
        "open": shown,
        "lost": _lost(chosen, shown["date"] == picked, shown["times"] + shown["later"]),
        "today": shown["date"] == today,
        "until": hours[str(shown["date"].weekday())][1],
    }


def _lost(chosen, same_day, tiles):
    """Время, которое гость выбрал раньше, а страница показать выбранным уже не может."""
    if chosen is None or not same_day or any(t["chosen"] and t["at"] == chosen for t in tiles):
        return None
    return timezone.localtime(chosen)


def parse_day(raw):
    """День из адреса `?tag=2027-01-14`; мусор читается как «не выбран»."""
    from datetime import date

    try:
        return date.fromisoformat(str(raw or "")[:10])
    except ValueError:
        return None


def times_for(tenant, product, *, day=None, chosen=None, table=False, now=None) -> dict | None:
    """Когда это блюдо можно забрать: {"days": [{date, on}], "day", "times", "later", "asked"}.

    `day` — день из ссылки («Vorbestellen» на четверг); его уже нет — ближайший, и тогда `asked`
    несёт просимый день: страница говорит об этом, а не молча меняет дату. Пустые `days` —
    забрать некогда. None — время не выбирают: окон нет или гость за столиком."""
    from apps.orders import pickup_slots, preorder

    from . import theke_page
    from .day_range import DayRange

    cfg = None if table else pickup_slots.config(tenant)
    if cfg is None:
        return None
    now = timezone.localtime(now or timezone.now())
    range_ = DayRange(tenant, now.date())
    cfg = preorder.slot_config(cfg, preorder.need([product]))
    grid = [
        (date, row)
        for date, row in pickup_slots.slots_for(tenant, now=now, cfg=cfg, with_full=True)
        if any(left != 0 for _at, left in row) and range_.has(product, date)
    ]
    if not grid:
        return {"days": [], "day": None, "times": [], "later": [], "asked": day}
    dates = [date for date, _row in grid]
    picked = timezone.localtime(chosen).date() if chosen else None
    if day and day not in dates:
        shown = next((d for d in dates if d > day), dates[0])  # «nächster» — от просимого дня
    else:
        shown = day or (picked if picked in dates else dates[0])
    row = dict(grid)[shown]
    slot = chosen if theke_page._is_free([(shown, row)], chosen) else None
    slot = slot or next(at for at, left in row if left != 0)
    tiles = theke_page._days([(shown, row)], slot)[0]
    links = dates[: theke_page.MAX_DAYS]
    if shown not in links:
        links[-1] = shown  # выбранный день виден и на дальнем горизонте
    return {
        "days": [{"date": d, "on": d == shown} for d in links],
        "day": shown,
        "times": tiles["times"],
        "later": tiles["later"],
        "asked": day if day and day != shown else None,
        # день из ссылки гость выбрал сам — о прежнем времени говорить нечего
        "lost": None if day else _lost(chosen, True, tiles["times"] + tiles["later"]),
    }


def without_week(week, sections) -> list[dict]:
    """Разделы «Wochenkarte» под неделей: блюда, которые уже стоят в днях, второй раз не пишем."""
    seen = set()
    for day in (week or {}).get("days", ()):
        if day["closed"]:
            continue  # у закрытого дня блюд не показываем — в разделах они остаются
        rows = [*([day["dish"]] if day["dish"] else []), *day["also"]]
        seen |= {row["product"].pk for row in rows}
    out = []
    for section in sections:
        rows = [row for row in section["rows"] if row["product"].pk not in seen]
        if rows:
            out.append({**section, "rows": rows})
    return out


def other_days(week, product, day, limit: int = 2) -> list[dict]:
    """«Heute nicht?» на странице блюда: другие дни недели, на которые ещё можно заказать."""
    return [
        d
        for d in (week or {}).get("days", ())
        if d["order"] and d["date"] != day and d["dish"]["product"].pk != product.pk
    ][:limit]


def without(raw, path: str) -> dict | None:
    """«Was sollen wir ausblenden?» на главной: {options: [{letter, label, on, url}], codes}.

    Варианты — аллергены, которые в меню есть; `raw` — `?ohne=soja,senf`, коды не из реестра
    отбрасываются. Это показ, а не обещание: блюдо приглушено, заказать его можно, а блюдо без
    отметок подписано «keine Angabe» — отсутствие отметки ничего не значит. None — меню
    не целиком веганское (у остальных отбор стоит на «Wochenkarte») или аллергены не отмечены."""
    from . import food
    from .models import Combo, Product

    menu = Product.objects.filter(is_active=True)
    if Combo.objects.filter(is_active=True).exists() or (
        menu.exclude(diets__contains=["vegan"]).exists()
    ):
        return None
    listed = {code for codes in menu.values_list("allergens", flat=True) for code in codes or ()}
    letters = food.allergen_letters()
    present = [(code, label) for code, label in food.ALLERGENS if code in listed]
    if not present:
        return None
    asked = set(str(raw or "")[:200].split(","))
    codes = [code for code, _label in present if code in asked]
    options = []
    for code, label in present:
        rest = [c for c, _l in present if (c in codes) != (c == code)]
        query = f"?ohne={','.join(rest)}" if rest else ""
        options.append(
            {
                "letter": letters[code],
                "label": label,
                "on": code in codes,
                "url": f"{path}{query}#ohne",
            }
        )
    return {"options": options, "codes": codes}


def hidden_by(product, codes) -> list[str]:
    """Какие из убранных гостем аллергенов отмечены у блюда."""
    from . import food

    return food.allergen_labels([c for c in codes if c in (product.allergens or ())])


def cart_days(tenant, products, ctx: dict, chosen=None) -> dict:
    """Касса «Mittagstisch»: оставить дни, в которые есть КАЖДОЕ блюдо корзины, — остальные заказ
    всё равно отклонит (`orders/services.py`). Общего дня нет или выбранное раньше время (`chosen`)
    больше не подходит — сказать об этом до формы.
    → что заменить в контексте `pickup_slots.context`."""
    from django.utils.formats import date_format
    from django.utils.translation import gettext as _

    from apps.orders import pickup_slots

    from .day_range import DayRange

    offered = ctx.get("pickup_slot_days") or []
    range_ = DayRange(tenant)
    kept = [(day, row) for day, row in offered if all(range_.has(p, day) for p in products)]
    out = {}
    if len(kept) != len(offered):
        out["pickup_slot_days"] = kept
        if ctx.get("pickup_dates"):
            out["pickup_dates"] = [day for day, _row in kept]
            out["pickup_times"] = pickup_slots._clock_times(kept)
    if offered and not kept:
        said = _(
            "Diese Gerichte gibt es nicht am selben Tag. Eine Bestellung gilt für einen Tag – "
            "bitte nehmen Sie eines heraus und bestellen Sie es getrennt."
        )
    elif chosen and kept and not any(at == chosen for _day, row in kept for at, _left in row):
        when = date_format(timezone.localtime(chosen), "D, d.m., H:i")
        said = _("Ihre Zeit %(when)s ist nicht mehr möglich. Bitte wählen Sie eine andere.")
        said %= {"when": when}
    else:
        return out
    # о сроке товара форма говорит той же строкой — не теряем и его
    out["preorder_text"] = " ".join(filter(None, [ctx.get("preorder_text"), said]))
    return out

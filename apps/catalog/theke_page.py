"""FB-34.22: дизайн «Theke» — главная и витрина на выбранный день.

Собирает данные страниц из готовых точек: день и час — `orders/pickup_choice`, окна —
`orders/pickup_slots`, «есть в этот день» — `day_range`, пакет — `orders/bag`. Своих правил и
цен здесь нет. Чужой дизайн — пустой словарь, страница прежняя."""

from __future__ import annotations

from django.db.models import F
from django.utils import timezone
from django.utils.translation import gettext as _

LOOK = "theke"
#: дней в полосе выбора — столько помещается в ряд телефона
MAX_DAYS = 6
#: времён дня на виду, остальные — под «später»
TIMES_SHOWN = 8
#: строк в разделе и всего на странице; дальше — ссылка на раздел
SECTION_ROWS = 24
PAGE_ROWS = 240
#: столько товаров раздела видно в панели меню
MENU_ROWS = 6


def is_on(cfg) -> bool:
    return ((cfg or {}).get("design") or {}).get("look") == LOOK


def _cart(request) -> dict:
    """Корзина запроса — один раз: её читают и страница, и фишки шапки."""
    from apps.orders import public_views

    if not hasattr(request, "_tk_cart"):
        request._tk_cart = public_views.cart_sum(request)
    return request._tk_cart


def _days(request, summed, chosen, *, every=False) -> list[dict]:
    """[{date, chosen, times: [{at, iso, full, chosen}], later: […]}] — дни с окнами выдачи.
    Полные окна видны со словом «voll»: гость понимает, что время есть, но занято.
    `every` — все дни и часы (форма заказа), без полосы и «später»."""
    from apps.orders import pickup_slots, preorder

    cfg = pickup_slots.config(request.tenant)
    if not cfg:
        return []
    wanted = preorder.need(
        preorder.cart_products(summed["items"], summed["combo_items"], summed["pool_items"])
    )
    cfg = preorder.slot_config(cfg, wanted)
    out = []
    grid = pickup_slots.slots_for(request.tenant, cfg=cfg, with_full=True)
    grid = [(d, row) for d, row in grid if any(left != 0 for _s, left in row)]
    chosen_day = timezone.localtime(chosen).date() if chosen else None
    shown = grid if every else grid[:MAX_DAYS]
    row_len = None if every else TIMES_SHOWN
    if chosen_day and chosen_day not in [d for d, _r in shown]:
        # выбран день дальше полосы (торт за неделю) — он заменяет последний
        far = [pair for pair in grid if pair[0] == chosen_day]
        shown = shown[: MAX_DAYS - 1] + far if far else shown
    for day, row in shown:
        times = [
            {
                "at": timezone.localtime(slot),
                "iso": slot.isoformat(),
                "full": left == 0,
                "chosen": slot == chosen,
            }
            for slot, left in row
        ]
        out.append(
            {
                "date": day,
                "chosen": day == chosen_day,
                "times": times[:row_len],
                "later": times[row_len:] if row_len else [],
            }
        )
    if out and not any(d["chosen"] for d in out):
        out[0]["chosen"] = True
    return out


def _free(days) -> bool:
    """Стоит ли выбранное время в сетке и есть ли в нём место."""
    return any(t["chosen"] and not t["full"] for d in days for t in (*d["times"], *d["later"]))


def _base(request) -> dict:
    """Общее для страниц: выбор дня, пакет, день показа."""
    from apps.core.storefront_state import orders_active
    from apps.orders import bag

    from .day_range import DayRange

    today = timezone.localdate()
    if not orders_active(request.tenant):
        return {"tk_day": today, "tk_range": DayRange(request.tenant, today), "tk_order": False}
    summed = _cart(request)
    ctx = bag.context(request, summed)
    slot = ctx["bag_slot"]
    days = _days(request, summed, slot)
    # время заняли, оно прошло или торту нужно дольше — не выдаём его за выбранное
    lost = slot if slot and not _free(days) else None
    if lost:
        slot = ctx["bag_slot"] = None
    request._tk_slot = slot
    first = next((d["date"] for d in days if d["chosen"]), today)
    return {
        **ctx,
        "tk_order": True,
        "tk_lost": lost,
        "tk_days": days,
        "tk_today": today,
        "tk_day": slot.date() if slot else first,
        "tk_range": DayRange(request.tenant, today),
    }


def _mark(products, base) -> list:
    """Строкам: есть ли товар в этот день, когда снова, сколько в пакете."""
    from .prefetch import prefetch_cards

    products = prefetch_cards(products)
    rng, day, steps = base["tk_range"], base["tk_day"], base.get("bag_steps") or {}
    for p in products:
        p.tk_on = p.in_stock and rng.has(p, day)
        p.tk_next = None if p.tk_on or not p.in_stock else rng.next_day(p, day)
        p.tk_step = steps.get(str(p.pk))
    return products


def home(request, site, products) -> dict:
    """Главная: выбор дня и строки секции «Produkte»."""
    if not is_on(site):
        return {}
    base = _base(request)
    hero = any(s.get("key") == "hero" and s.get("enabled") for s in site.get("sections") or [])
    # приветственный экран выключен — день и час выбирают над списком
    return {**base, "theke": True, "tk_when": not hero, "tk_rows": _mark(list(products), base)}


def head(request, count: int) -> dict:
    """Фишки шапки: выбранное время и сумма пакета. Пустая корзина — без единого запроса."""
    from apps.orders import bag, pickup_choice

    # страница уже сверила время с сеткой — в шапке то же, что на ней
    slot = request._tk_slot if hasattr(request, "_tk_slot") else pickup_choice.current(request)
    out = {"slot": slot, "count": 0, "total": ""}
    if count:
        ctx = bag.context(request, _cart(request))
        out.update(count=ctx["bag_count"], total=ctx["bag_total_text"])
    return out


def menu(request, category) -> dict:
    """Раздел в панели меню: первые товары раздела на выбранный день."""
    from apps.promotions.price_layer import attach_promos

    found = _found(category, MENU_ROWS + 1)
    base = _base(request)
    attach_promos(found)
    return {
        **base,
        "category": category,
        "tk_rows": _mark(found[:MENU_ROWS], base),
        "tk_more": len(found) > MENU_ROWS,
    }


def product(request, cfg, item, related) -> dict:
    """Страница хлеба: есть ли он в выбранный день, до когда заказать, «Passt dazu» плитками."""
    if not is_on(cfg):
        return {}
    from apps.orders import pickup_slots, preorder

    base = _base(request)
    _mark([item], base)
    slot = base.get("bag_slot")
    grid = preorder.slot_config(pickup_slots.config(request.tenant), preorder.need([item]))
    until = preorder.order_until(slot, [item], grid) if slot and grid and item.tk_on else None
    variants = list(item.active_variants) if item.has_variants else []
    return {
        **base,
        "theke": True,
        "tk_until": until,
        "tk_buy_label": _("In die Tüte"),
        "tk_variants": variants,
        "tk_first": next((v for v in variants if v.in_stock), None),
        "tk_related": _mark(list(related), base),
    }


def checkout(request, cfg, summed, *, two_fields=False, table=False, kept=None) -> dict:
    """Корзина: дни и часы плитками, выбранное раньше — уже отмечено; после отказа — то, что гость
    отправил. Дальние дни (`two_fields`) остаются двумя списками с тем же выбором."""
    if not is_on(cfg):
        return {}
    from apps.orders import pickup_choice, pickup_slots

    out = {"theke": True, "tk_today": timezone.localdate()}
    if table:
        return out
    # после отказа решает форма: выбор из сессии вернул бы день, от которого гость ушёл
    sent = pickup_slots.parse(kept.get("pickup_slot")) if kept is not None else None
    slot = sent if kept is not None else pickup_choice.current(request)
    slot = timezone.localtime(slot) if slot else None
    if not two_fields:
        out["tk_slots"] = _days(request, summed, slot, every=True)
        out["tk_lost"] = slot if slot and not _free(out["tk_slots"]) else None
        slot = request._tk_slot = None if out["tk_lost"] else slot
        out["bag_slot"] = slot
    elif slot and kept is None:
        out["checkout_input"] = {
            "pickup_day": slot.date().isoformat(),
            "pickup_time": slot.strftime("%H:%M"),
        }
    return out


def confirmation(order, cfg, tenant) -> dict:
    """Подтверждение: ждём ли гостя и что говорить об оплате. Стадия — из реестра статусов: после
    выдачи и после отмены «Bis Samstag!» и просьба заплатить были бы неправдой."""
    if not is_on(cfg):
        return {}
    from apps.core.status_registry import stage_of

    stage = stage_of("order", order.status, tenant)
    is_open = stage in ("intake", "in_progress")
    by_transfer = order.payment_method in ("invoice", "vorkasse", "stripe")
    return {
        "theke": True,
        "tk_open": is_open,
        "tk_done": stage == "done",
        "tk_pay": is_open or order.payment_state == "paid" or (stage == "done" and by_transfer),
    }


def _found(category, limit) -> list:
    """Товары раздела с подразделами (None — всего каталога) в порядке разделов."""
    from .facets import branch_ids
    from .models import Product

    items = Product.objects.filter(is_active=True).select_related("category")
    if category is not None:
        items = items.filter(category_id__in=branch_ids(category.slug))
    return list(
        items.order_by(
            F("category__sort_order").asc(nulls_last=True), "category__slug", "name__de", "pk"
        )[:limit]
    )


def listing(request, cfg, category, *, narrowed: bool) -> dict:
    """Каталог или раздел целиком, строками по разделам. Поиск, фильтр, сортировка и вторая
    страница — обычный листинг: гость ищет, а не наполняет пакет."""
    if narrowed or not is_on(cfg):
        return {}
    from apps.promotions.price_layer import attach_promos

    found = _found(category, PAGE_ROWS + 1)
    if not found:
        return {}
    base = _base(request)
    attach_promos(found)
    groups: dict = {}
    for p in _mark(found[:PAGE_ROWS], base):
        if p.category_id not in groups:
            note = p.category.get_i18n("description") if p.category else ""
            groups[p.category_id] = {"category": p.category, "note": note, "rows": [], "more": 0}
        group = groups[p.category_id]
        if len(group["rows"]) < SECTION_ROWS:
            group["rows"].append(p)
        else:
            group["more"] += 1
    return {
        **base,
        "theke": True,
        "tk_groups": list(groups.values()),
        "tk_cut": len(found) > PAGE_ROWS,
    }

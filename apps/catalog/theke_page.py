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


def is_on(cfg, request=None) -> bool:
    """Рисуется ли «Theke»: настройка сайта, а при примерке дизайна — то, что примеряют."""
    look = ((cfg or {}).get("design") or {}).get("look")
    if request is not None:
        from apps.core.demo_switch import overlay_look

        look = overlay_look(request) or look
    return look == LOOK


def _cart(request) -> dict:
    """Корзина запроса — один раз: её читают и страница, и фишки шапки."""
    from apps.orders import public_views

    if not hasattr(request, "_tk_cart"):
        request._tk_cart = public_views.cart_sum(request)
    return request._tk_cart


def _grid(request, summed) -> list:
    """[(день, [(окно, мест|None)])] — окна выдачи с учётом корзины; пусто — день не выбирают:
    окон у магазина нет или гость за столиком."""
    from apps.orders import pickup_slots, preorder

    if not hasattr(request, "_tk_grid"):
        cfg = pickup_slots.config(request.tenant)
        if not cfg or request.session.get("table"):
            request._tk_grid = []
        else:
            cart = preorder.cart_products(
                summed["items"], summed["combo_items"], summed["pool_items"]
            )
            cfg = preorder.slot_config(cfg, preorder.need(cart))
            grid = pickup_slots.slots_for(request.tenant, cfg=cfg, with_full=True)
            request._tk_grid = [(d, row) for d, row in grid if any(left != 0 for _s, left in row)]
    return request._tk_grid


def _is_free(grid, slot) -> bool:
    """Стоит ли время в сетке и есть ли в нём место."""
    return any(at == slot and left != 0 for _day, row in grid for at, left in row)


def slot_for(request, summed):
    """Выбранное гостем время, если его ещё можно выбрать, иначе None: заняли, прошло или торту
    в пакете нужно дольше. Причина для показа — `request._tk_lost`."""
    from apps.orders import pickup_choice

    if not hasattr(request, "_tk_slot"):
        slot = None if request.session.get("table") else pickup_choice.current(request)
        free = slot is not None and _is_free(_grid(request, summed), slot)
        request._tk_slot = slot if free else None
        request._tk_lost = None if free else slot
    return request._tk_slot


def _days(grid, chosen, *, every=False) -> list[dict]:
    """[{date, chosen, times: [{at, iso, full, chosen}], later: […]}] — дни с окнами выдачи.
    Полные окна видны со словом «voll»: гость понимает, что время есть, но занято.
    `every` — все дни и часы (форма заказа), без полосы и «später»."""
    out = []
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


def _bag(request) -> dict:
    """Пакет запроса — один раз: страница и фишки шапки."""
    from apps.orders import bag

    if not hasattr(request, "_tk_bag"):
        summed = _cart(request)
        request._tk_bag = bag.context(request, summed, slot=slot_for(request, summed))
    return request._tk_bag


def _base(request) -> dict:
    """Общее для страниц: выбор дня, пакет, день показа."""
    from apps.core.storefront_state import orders_active

    from .day_range import DayRange

    today = timezone.localdate()
    base = {"tk_day": today, "tk_range": DayRange(request.tenant, today), "tk_order": False}
    if not orders_active(request.tenant):
        return base
    ctx = _bag(request)
    slot, grid = ctx["bag_slot"], _grid(request, _cart(request))
    days = _days(grid, slot)
    first = next((d["date"] for d in days if d["chosen"]), today)
    return {
        **base,
        **ctx,
        "tk_order": True,
        "tk_lost": request._tk_lost,
        "tk_days": days,
        "tk_last": grid[-1][0] if grid else None,
        "tk_table": bool(request.session.get("table")),
        "tk_today": today,
        "tk_day": slot.date() if slot else first,
    }


def _mark(products, base, *, ready=False) -> list:
    """Строкам: можно ли взять в этот день (`tk_on`), когда снова (`tk_next`), с какого дня вообще
    (`tk_from`), сколько в пакете. `ready` — предзагрузка карточек уже сделана."""
    from apps.orders import preorder

    from .prefetch import prefetch_cards

    products = products if ready else prefetch_cards(products)
    rng, day, steps = base["tk_range"], base["tk_day"], base.get("bag_steps") or {}
    last = base.get("tk_last")
    for p in products:
        p.tk_on, p.tk_next, p.tk_from = False, None, ""
        p.tk_step = steps.get(str(p.pk))
        if not p.in_stock or (base.get("tk_table") and p.is_sold_out_today):
            continue
        if last is None:
            # окон нет: продаём как сайт без них, день и срок назовёт корзина
            ready_on = preorder.ready_day([p])
            p.tk_on = bool(ready_on) or p.available_on(day)
            p.tk_next = None if p.tk_on else rng.next_day(p, day)
        else:
            p.tk_on = rng.has(p, day)
            p.tk_next = ready_on = None if p.tk_on else rng.next_day(p, day)
            if ready_on and ready_on > last:
                # этого дня нет в выборе, пока товар не в пакете: берём, время спросит корзина
                p.tk_on, p.tk_next = True, None
        if ready_on and p.tk_on:
            p.tk_from = preorder.first_day_text("", ready_on)
    return products


def home(request, site, products) -> dict:
    """Главная: выбор дня и строки секции «Produkte»."""
    if not is_on(site, request):
        return {}
    base = _base(request)
    hero = any(s.get("key") == "hero" and s.get("enabled") for s in site.get("sections") or [])
    # приветственный экран выключен — день и час выбирают над списком
    return {**base, "theke": True, "tk_when": not hero, "tk_rows": _mark(list(products), base)}


def head(request, count: int) -> dict:
    """Фишки шапки: выбранное время и сумма пакета. Пустая корзина без выбора — без запросов."""
    from apps.orders import pickup_choice

    out = {"slot": None, "count": 0, "total": ""}
    # страница уже сверила время с сеткой — в шапке то же, что на ней
    if hasattr(request, "_tk_slot") or pickup_choice.current(request):
        out["slot"] = slot_for(request, _cart(request))
    if count:
        ctx = _bag(request)
        out.update(count=ctx["bag_count"], total=ctx["bag_total_text"])
    return out


def menu(request, category) -> dict:
    """Раздел в панели меню: первые товары раздела на выбранный день."""
    from apps.promotions.price_layer import attach_promos

    from .prefetch import prefetch_cards

    found = prefetch_cards(_found(category, MENU_ROWS + 1))
    base = _base(request)
    attach_promos(found)
    return {
        **base,
        "category": category,
        "tk_rows": _mark(found[:MENU_ROWS], base, ready=True),
        "tk_more": len(found) > MENU_ROWS,
    }


def product(request, cfg, item, related) -> dict:
    """Страница хлеба: есть ли он в выбранный день, до когда заказать, «Passt dazu» плитками."""
    if not is_on(cfg, request):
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
    if not is_on(cfg, request):
        return {}
    from apps.orders import pickup_choice, pickup_slots

    out = {"theke": True, "tk_today": timezone.localdate()}
    request._tk_cart = summed  # фишки шапки корзину заново не считают
    if table:
        return out
    # после отказа решает форма: выбор из сессии вернул бы день, от которого гость ушёл
    sent = pickup_slots.parse(kept.get("pickup_slot")) if kept is not None else None
    slot = sent if kept is not None else pickup_choice.current(request)
    slot = timezone.localtime(slot) if slot else None
    if not two_fields:
        grid = _grid(request, summed)
        free = slot is not None and _is_free(grid, slot)
        request._tk_slot = out["bag_slot"] = slot if free else None
        request._tk_lost = out["tk_lost"] = None if free else slot
        out["tk_slots"] = _days(grid, slot, every=True)
    elif slot and kept is None:
        out["checkout_input"] = {
            "pickup_day": slot.date().isoformat(),
            "pickup_time": slot.strftime("%H:%M"),
        }
    return out


def confirmation(request, order, cfg) -> dict:
    """Подтверждение: ждём ли гостя и что говорить об оплате. Стадия — из реестра статусов: после
    выдачи и после отмены «Bis Samstag!» и просьба заплатить были бы неправдой."""
    if not is_on(cfg, request):
        return {}
    from apps.core.status_registry import resolve

    found = resolve("order", order.status, request.tenant)
    stage = found.stage if found else "intake"
    is_open = stage in ("intake", "in_progress")
    slot = None if order.is_delivery else order.pickup_slot
    by_transfer = order.payment_method in ("invoice", "vorkasse", "stripe")
    return {
        "theke": True,
        "tk_open": is_open,
        "tk_wait": is_open and slot is not None and slot >= timezone.now(),
        "tk_soon": is_open
        and slot is not None
        and slot >= timezone.now()
        and timezone.localdate(slot) == timezone.localdate(),
        "tk_cancelled": order.status == "cancelled"
        or bool(found and found.role == "cancelled" and not found.builtin),
        "tk_status": (found.label if found else "") or order.get_status_display(),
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
    if narrowed or not is_on(cfg, request):
        return {}
    from apps.promotions.price_layer import attach_promos

    from .prefetch import prefetch_cards

    found = _found(category, PAGE_ROWS + 1)
    if not found:
        return {}
    base = _base(request)
    found = prefetch_cards(found)  # раньше цены акции: она читает варианты каждого товара
    attach_promos(found)
    groups: dict = {}
    for p in _mark(found[:PAGE_ROWS], base, ready=True):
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

"""FB-34.22: дизайн «Theke» — главная и витрина на выбранный день.

День, окна и пакет — общие с «Backplan» (`bakery_day`), здесь — страницы этого дизайна.
Чужой дизайн — пустой словарь, страница прежняя."""

from __future__ import annotations

from django.utils.translation import gettext as _

from .bakery_day import (
    MAX_DAYS,
    base_of,
    checkout_of,
    confirmation_of,
    found_in,
    head,
    mark,
    slot_for,
)

__all__ = ["MAX_DAYS", "head", "slot_for"]

LOOK = "theke"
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


def home(request, site, products) -> dict:
    """Главная: выбор дня и строки секции «Produkte»."""
    if not is_on(site, request):
        return {}
    base = base_of(request)
    hero = any(s.get("key") == "hero" and s.get("enabled") for s in site.get("sections") or [])
    # приветственный экран выключен — день и час выбирают над списком
    return {**base, "theke": True, "tk_when": not hero, "tk_rows": mark(list(products), base)}


def menu(request, category) -> dict:
    """Раздел в панели меню: первые товары раздела на выбранный день."""
    from apps.promotions.price_layer import attach_promos

    from .prefetch import prefetch_cards

    found = prefetch_cards(found_in(category, MENU_ROWS + 1))
    base = base_of(request)
    attach_promos(found)
    return {
        **base,
        "category": category,
        "tk_rows": mark(found[:MENU_ROWS], base, ready=True),
        "tk_more": len(found) > MENU_ROWS,
    }


def product(request, cfg, item, related) -> dict:
    """Страница хлеба: есть ли он в выбранный день, до когда заказать, «Passt dazu» плитками."""
    if not is_on(cfg, request):
        return {}
    from apps.orders import pickup_slots, preorder

    base = base_of(request)
    mark([item], base)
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
        "tk_related": mark(list(related), base),
    }


def checkout(request, cfg, summed, *, two_fields=False, table=False, kept=None) -> dict:
    """Корзина этого дизайна; дни и часы — `bakery_day.checkout_of`."""
    if not is_on(cfg, request):
        return {}
    return checkout_of(request, summed, two_fields=two_fields, table=table, kept=kept)


def confirmation(request, order, cfg) -> dict:
    """Подтверждение этого дизайна; что говорить — `bakery_day.confirmation_of`."""
    return confirmation_of(request, order) if is_on(cfg, request) else {}


def listing(request, cfg, category, *, narrowed: bool) -> dict:
    """Каталог или раздел целиком, строками по разделам. Поиск, фильтр, сортировка и вторая
    страница — обычный листинг: гость ищет, а не наполняет пакет."""
    if narrowed or not is_on(cfg, request):
        return {}
    from apps.promotions.price_layer import attach_promos

    from .prefetch import prefetch_cards

    found = found_in(category, PAGE_ROWS + 1)
    if not found:
        return {}
    base = base_of(request)
    found = prefetch_cards(found)  # раньше цены акции: она читает варианты каждого товара
    attach_promos(found)
    groups: dict = {}
    for p in mark(found[:PAGE_ROWS], base, ready=True):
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

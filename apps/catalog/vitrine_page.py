"""FB-34.41: дизайн кондитерской «Tortenvitrine» — число гостей выбирают до торта.

Деления ленты — `guest_marks`, день — `bake_offer` и окна выдачи, пакет и форма заказа —
`bakery_day` (общие с «Theke» и «Backplan»). Своих правил и цен здесь нет. Число гостей, повод и
день до корзины живут в адресе: чистая главная остаётся в общем кэше. Чужое устройство — пустой
словарь, страница прежняя."""

from __future__ import annotations

from datetime import timedelta

from django.utils.translation import get_language
from django.utils.translation import gettext as _

from . import guest_marks
from .bake_offer import (
    DAYS,
    base_with_days,
    checkout_days,
    last_slots,
    offer,
    prepare,
    promised_day,
    until,
)
from .bake_offer import day_words as _day_words
from .bakery_day import confirmation_of, found_in, mark
from .bakery_day import head as bag_head

LAYOUT = "vitrine"
FOLDER = "storefront/vitrine"
#: тортов «In der Vitrine» на главной
HOME_TILES = 4
#: столько товаров каталога смотрим в поисках тортов с лентой; дальше — обычный список
SCAN = 120
#: прочих товаров под тортами
REST_TILES = 24
#: тортов в панели меню
MENU_TILES = 6
#: дней за полосой («Spätere Tage»)
LATER_DAYS = 21
#: «Zwölf Gäste, eine Torte»: числа словами — только по-немецки, дальше и в других языках цифрой
WORDS = (
    " einen zwei drei vier fünf sechs sieben acht neun zehn elf zwölf dreizehn vierzehn fünfzehn "
    "sechzehn siebzehn achtzehn neunzehn zwanzig"
).split(" ")


def is_on(cfg, request=None) -> bool:
    """Это ли устройство страниц: сохранённое, а при примерке дизайна — то, что примеряют."""
    from apps.tenants import sitetemplates

    if request is not None:
        cfg = sitetemplates.layout_config(request, cfg or {})
    return sitetemplates.layout_of(cfg) == LAYOUT


def words(n: int) -> str:
    """«zwölf» или «12»."""
    if (get_language() or "de").startswith("de") and 2 <= n < len(WORDS):
        return WORDS[n]
    return str(n)


def _cakes(products) -> list:
    """Товары с лентой; у каждого `vt_marks`. Остальным — пустой список."""
    for p in guest_marks.load(products):
        p.vt_marks = guest_marks.marks_of(p)
    return [p for p in products if p.vt_marks]


def _tape(marks, chosen) -> list[dict]:
    """Деления для показа: номер (его знает CSS), слово числа, выбранное."""
    return [
        {**m, "words": words(m["n"]), "chosen": chosen is not None and m["n"] == chosen["n"]}
        for m in marks
    ]


def _asked(request) -> dict:
    """Что гость назвал до торта: число, день, повод — из адреса."""
    from apps.orders import pickup_choice

    return {
        "vt_guests": guest_marks.parse(request.GET.get("gaeste")),
        "vt_day": pickup_choice.parse_day(request.GET.get("tag")),
        "vt_occasion": (request.GET.get("kollektion") or "").strip(),
    }


def _query(guests=None, day=None, occasion="") -> str:
    """«gaeste=12&tag=2027-03-20» — выбор едет дальше ссылкой."""
    from urllib.parse import urlencode

    parts = {
        "gaeste": guests or "",
        "tag": day.isoformat() if day else "",
        "kollektion": occasion,
    }
    return urlencode({k: v for k, v in parts.items() if v})


def _occasions(products) -> list:
    """Поводы — подборки магазина, в которых есть эти торты."""
    from apps.core.facets import collection_chips

    return collection_chips("products", [p.pk for p in products]) if products else []


def _free_for(request, product, base) -> list:
    """Дни, на которые торт ещё можно заказать."""
    return [d for d in last_slots(request, product) if base["tk_range"].has(product, d)]


def home(request, site, products) -> dict:
    """Главная: повод, день и лента «Gäste» у одного торта, под ними — «In der Vitrine»."""
    if not is_on(site, request):
        return {}
    shown = prepare(list(products))
    cakes = _cakes(shown) or _cakes(prepare(found_in(None, SCAN)))
    star = next((c for c in cakes if c.in_stock and guest_marks.pick(c.vt_marks, None)[0]), None)
    if star is None:  # размеров «на сколько гостей» ещё нет — главная обычная
        return {}
    base, _free = base_with_days(request)
    chosen, _fit = guest_marks.pick(star.vt_marks, None)
    hero = any(s.get("key") == "hero" and s.get("enabled") for s in site.get("sections") or [])
    rest = [p for p in shown if p != star] or [c for c in cakes if c != star]
    return {
        **base,
        "vitrine": True,
        "vt_hero": hero,
        "vt_star": star,
        "vt_tape": _tape(star.vt_marks, chosen),
        "vt_mark": chosen,
        "vt_words": words(chosen["n"]),
        "vt_days": _free_for(request, star, base) if base["tk_order"] else [],
        "vt_occasions": _occasions(cakes),
        "vt_tiles": rest[:HOME_TILES],
    }


def _place(request, products, guests, day, base) -> None:
    """Торту в списке: размер на названное число, цена, успевает ли к дню, ссылка с выбором.
    Дни окон считаем по разу на срок: тортов много, сроков два-три."""
    known = {}
    for p in products:
        p.vt_mark, p.vt_fit = guest_marks.pick(p.vt_marks, guests) if guests else (None, "")
        p.vt_from, p.vt_off, on_day = None, False, day
        if day:
            key = (p.order_lead_days, p.order_ahead_days, p.sold_out_until)
            if key not in known:
                known[key] = list(last_slots(request, p))
            able = [d for d in known[key] if base["tk_range"].has(p, d)]
            if day not in able:
                on_day, p.vt_off = None, True
                p.vt_from = able[0] if able and able[0] > day else None
        p.vt_query = _query(p.vt_mark["n"] if p.vt_mark else guests, on_day)


def listing(request, cfg, category, *, narrowed: bool) -> dict:
    """«Für zwölf, am 20. März» — торты с ценой на столько гостей, прочее ниже. Повод
    (`?kollektion=`) — часть этой страницы; поиск, фильтр и сортировка — обычный листинг."""
    if narrowed or not is_on(cfg, request):
        return {}
    asked = _asked(request)
    found = found_in(category, SCAN + 1)
    if len(found) > SCAN:
        return {}
    found = prepare(found)
    cakes = _cakes(found)
    if not cakes:
        return {}
    base, free = base_with_days(request)
    occasions = _occasions(cakes)
    picked = next((c for c in occasions if c["slug"] == asked["vt_occasion"]), None)
    if asked["vt_occasion"] and picked is None:  # такой подборки нет — о ней скажет каталог
        return {}
    rest = offer([p for p in found if not p.vt_marks], base, free)
    if picked:
        inside = set(
            type(cakes[0])
            .objects.filter(pk__in=[p.pk for p in found], collections__slug=picked["slug"])
            .values_list("pk", flat=True)
        )
        cakes, rest = ([p for p in row if p.pk in inside] for row in (cakes, rest))
    day, guests = asked["vt_day"], asked["vt_guests"]
    days = _days_ahead(request, cakes, base) if base["tk_order"] else []
    day = day if day in days else None
    _place(request, cakes, guests, day, base)
    leads = [p.order_lead_days for p in cakes]
    return {
        **base,
        "vitrine": True,
        "vt_guests": guests,
        "vt_guest_words": words(guests) if guests else "",
        "vt_day": day,
        "vt_days": days,
        "vt_numbers": sorted({m["n"] for p in cakes for m in p.vt_marks}),
        "vt_occasions": [
            {**c, "on": c is picked, "query": _query(guests, day, c["slug"])} for c in occasions
        ],
        "vt_occasion": picked,
        "vt_all_query": _query(guests, day),
        "vt_cakes": cakes,
        "vt_rest": rest[:REST_TILES],
        "vt_more": len(rest) > REST_TILES,
        "vt_idea": idea(request, cfg),
        "vt_lead": min(leads) if leads else 0,
    }


def _days_ahead(request, cakes, base) -> list:
    """Дни, в которые есть хоть один из тортов: окна самого быстрого и самого долгого."""
    if not cakes:
        return []
    by_lead = sorted(cakes, key=lambda p: p.order_lead_days)
    days = {d for p in (by_lead[0], by_lead[-1]) for d in last_slots(request, p)}
    return [d for d in sorted(days) if any(base["tk_range"].has(p, d) for p in cakes)]


def idea(request, cfg) -> dict:
    """«Ihre eigene Idee» — форма заявки магазина; {} — заявок нет. Про фото — только если поле есть."""
    from apps.core import form_spec
    from apps.core.modules import is_module_active

    if not is_module_active(request.tenant, "jobs"):
        return {}
    return {"photos": form_spec.mode_of(cfg, "anfrage", "photos") != "off"}


def _strip(request, product, base) -> tuple[list, list]:
    """(неделя с первого возможного дня, дальние дни). Полный день — «voll»: гость видит, что он
    занят, а не что магазин закрыт."""
    from apps.orders import pickup_choice, pickup_slots, preorder

    cfg = pickup_slots.config(request.tenant)
    if not cfg or base.get("tk_table") or not product.in_stock:
        return [], []
    cfg = preorder.slot_config(cfg, preorder.need([product]))
    grid = pickup_slots.slots_for(request.tenant, cfg=cfg, with_full=True)
    rng = base["tk_range"]
    slots = {
        d: max(at for at, left in row if left != 0)
        for d, row in grid
        if any(left != 0 for _at, left in row)
    }
    full = {d for d, row in grid if row and d not in slots}
    able = [d for d in slots if rng.has(product, d)]
    if not able:
        return [], []
    asked = (pickup_choice.parse_day(request.GET.get("tag")), base["bp_picked"])
    chosen = next((d for d in asked if d in able), able[0])

    def cell(d):
        return {
            "date": d,
            "on": d in able,
            "closed": not rng.is_open(d),
            "full": d in full and rng.has(product, d),
            "chosen": d == chosen,
            "until": until(request, product, d, slots) if d in able else None,
        }

    week = [able[0] + timedelta(days=i) for i in range(DAYS)]
    later = [d for d in able if d > week[-1]]
    later = [d for i, d in enumerate(later) if i < LATER_DAYS or d == chosen]
    return [cell(d) for d in week], [cell(d) for d in later]


def product(request, cfg, item, related) -> dict:
    """Страница торта: начинка, надпись, на сколько гостей, к какому дню."""
    if not is_on(cfg, request):
        return {}
    base, free = base_with_days(request)
    _cakes(prepare([item]))
    offer([item], base, free)
    week, later = _strip(request, item, base) if base["tk_order"] else ([], [])
    item.tk_on = bool(week) if base["bp_by_day"] else item.bp_on
    asked = guest_marks.parse(request.GET.get("gaeste"))
    chosen, fit = guest_marks.pick(item.vt_marks, asked)
    near = mark(list(related), base)
    return {
        **base,
        "theke": True,
        "vitrine": True,
        "vt_days": week if item.tk_on else [],
        "vt_later": later if item.tk_on else [],
        "vt_tape": _tape(item.vt_marks, chosen),
        "vt_mark": chosen,
        "vt_fit": fit if asked else "",
        "vt_guests": asked,
        "tk_variants": [] if item.vt_marks else list(item.active_variants),
        "tk_first": next((v for v in item.active_variants if v.in_stock), None),
        "tk_buy_label": _("Diese Torte bestellen") if item.vt_marks else _("In den Warenkorb"),
        "tk_related": near,
    }


def checkout(request, cfg, summed, *, two_fields=False, table=False, kept=None) -> dict:
    """«Wann ist das Fest?» — корзина; общий день — `bake_offer.checkout_days`."""
    if not is_on(cfg, request):
        return {}
    out = checkout_days(request, summed, two_fields=two_fields, table=table, kept=kept)
    return {**out, "vitrine": True}


def confirmation(request, order, cfg) -> dict:
    """Подтверждение этого дизайна; что говорить — `bakery_day.confirmation_of`."""
    if not is_on(cfg, request):
        return {}
    return {**confirmation_of(request, order), "vitrine": True}


def head(request, count: int) -> dict:
    """Фишка шапки: день и сумма выбранного."""
    return {**bag_head(request, count), "day": promised_day(request) if count else None}


def day_words(request) -> dict:
    return _day_words(request, FOLDER)


def menu(request, category) -> dict:
    """«Welche Torte?» в панели меню: первые торты раздела арками; раздел без них — товары."""
    found = prepare(found_in(category, SCAN))
    cakes = _cakes(found)
    rows = cakes or found
    return {
        "category": category,
        "vt_cakes": bool(cakes),
        "vt_rows": rows[:MENU_TILES],
        "vt_more": len(rows) > MENU_TILES,
    }

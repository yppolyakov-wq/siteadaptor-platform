"""FB-34.20.2: печатная карта блюд («Speisekarte») — листы, разделы, напитки колонками по объёму.

Только раскладка уже выбранной выдачи каталога: товары, цены и акции приходят готовыми
(`prefetch_cards` + `attach_promos`), своих запросов модуль не делает."""

import re
from decimal import Decimal

from django.utils.formats import number_format

from apps.core.money import parse_amount

from . import food
from .pricing import grundpreis
from .week_plan import text_lang

#: Напиток колонками: больше объёмов в ряд не помещается на телефоне — раздел останется строками.
MAX_VOLUMES = 3
#: Высота листа в «строках»: длинная карта делится на листы, раздел целиком.
SHEET_ROWS = 30
_HEAD, _PHOTO, _DRINK = 1.5, 3.0, 0.7
_LITRE = {"l": Decimal(1), "ml": Decimal("0.001")}


def _price(product, variant=None):
    """Цена, которую возьмёт корзина: акция действует и на вариант без своей цены."""
    from apps.promotions.price_layer import promo_line_price

    promo = promo_line_price(getattr(product, "promo", None), product, variant)
    if promo is not None:
        return promo
    return product.base_price if variant is None else variant.price_value


def _volumes(product) -> dict | None:
    """{литры: вариант | None} напитка; None — это не напиток по объёмам."""
    factor = _LITRE.get(product.unit)
    if factor is None or product.price_on_request:
        return None
    out = {}
    for variant in list(product.active_variants) or [None]:
        amount = getattr(variant, "content_amount", None)
        if amount is None:
            # у нескольких вариантов общий объём товара — это не разные объёмы (тёплое/холодное)
            amount = product.content_amount
        if not amount or amount <= 0 or amount * factor in out:
            return None
        out[amount * factor] = variant
    return out


def _cell(product, litres, variant) -> dict:
    price = _price(product, variant)
    per = grundpreis(price, "l", litres)
    out = variant is not None and not variant.in_stock or not product.in_stock
    return {"price": price, "per_litre": per[0] if per else None, "sold_out": out}


def _marks(product) -> str:
    """«G, J · 2, 3» — буквы аллергенов и номера добавок, как в легенде."""
    letters = food.allergen_letter_str(product.allergens)
    numbers = food.additive_number_str(product.additives).replace(",", ", ")
    return " · ".join(part for part in (letters, numbers) if part)


def _words(product) -> dict:
    return {
        "product": product,
        "lang": text_lang(product.name),
        "desc_lang": text_lang(product.description),
        "marks": _marks(product),
    }


def _row(product) -> dict:
    prices = {_price(product, v) for v in list(product.active_variants) or [None]}
    return {
        **_words(product),
        "price": min(prices),
        "varies": len(prices) > 1,  # «ab»: с акцией цены вариантов расходятся и у равных цен
    }


def _section(group: dict) -> dict:
    products = group["items"]
    category = getattr(products[0], "category", None)
    images = (category.images or []) if category is not None else []
    photo = next((i.get("url") for i in images if isinstance(i, dict) and i.get("url")), "")
    section = {
        "name": group["name"],
        "lang": text_lang(category.name) if category is not None else "",
        "anchor": f"karte-{category.slug if category is not None else 'weitere'}",
        "photo": photo,
        "count": len(products),
        "volumes": [],
    }
    maps = [_volumes(p) for p in products]
    litres = sorted({v for m in maps for v in m or ()})
    if None not in maps and any(len(m) > 1 for m in maps) and len(litres) <= MAX_VOLUMES:
        section["volumes"] = [f"{number_format(v.normalize())} l" for v in litres]
    section["rows"] = [
        {
            **_row(p),
            "cells": [_cell(p, v, m[v]) if v in m else None for v in litres]
            if section["volumes"]
            else [],
        }
        for p, m in zip(products, maps, strict=True)
    ]
    section["items"] = products
    return section


def _weight(section: dict) -> float:
    row = _DRINK if section["volumes"] else 1
    return _HEAD + (_PHOTO if section["photo"] else 0) + row * section["count"]


def sheets(groups) -> list[list[dict]]:
    """Листы карты: разделы по порядку, напитки по объёмам — на своём листе."""
    out, used = [], 0.0
    for group in groups or []:
        if not group.get("items"):
            continue
        section = _section(group)
        weight = _weight(section)
        new_kind = out and bool(out[-1][-1]["volumes"]) != bool(section["volumes"])
        if not out or new_kind or used + weight > SHEET_ROWS:
            out.append([])
            used = 0.0
        out[-1].append(section)
        used += weight
    return out


#: С фото меньше половины блюд раздела или в нём всего пара блюд — строки вместо плиток.
TILES_MIN = 3


def prefetch_sizes(products) -> None:
    """Подписи вариантов («für 4», «S · Blau») одним разом: иначе по запросу на каждую порцию."""
    from django.db.models import prefetch_related_objects

    variants = [v for p in products for v in p.active_variants]
    if variants:
        prefetch_related_objects(variants, "option_links__option_type", "option_links__value")


def tiles(groups) -> list[dict]:
    """«Bestellen» («Lieferung»): те же разделы, но вид — плитки или строки (напитки, пара блюд,
    раздел без фото). Первый раздел плитками — крупнее."""
    out, big = [], True
    for group in groups or []:
        if not group.get("items"):
            continue
        section = _section(group)
        items = section["items"]
        photos = sum(1 for p in items if p.primary_image)
        drinks = all(_volumes(p) for p in items)
        section["rows_only"] = drinks or len(items) < TILES_MIN or photos * 2 < len(items)
        for row in section["rows"]:
            row["sizes"] = _priced_by_amount(row["product"])
        section["big"] = big and not section["rows_only"]
        big = big and section["rows_only"]
        out.append(section)
    return out


# --- вечерняя карта «Abend» (FB-34.60.10.5) --------------------------------------------------

#: Кусок × вес: больше столбцов на телефоне не прочесть; с пяти блюд раздел идёт мелкими фото.
GRID_COLUMNS = 4
SMALL_FROM = 5
PAIR_MAX = 2


def _by_size(product) -> dict:
    """{подпись на языке бизнеса: выбор} — варианты блюда; {} — сеткой его не показать."""
    if product.price_on_request or not product.has_variants:
        return {}
    choices = size_choices(product)
    sizes = {c["variant"].label.strip(): c for c in choices}
    return sizes if len(sizes) == len(choices) >= 2 else {}


def grid(products) -> dict | None:
    """Таблица «кусок × вес»: блюда с одинаковыми подписями вариантов. {columns, rows}; None —
    таких меньше двух. Цена ячейки — та же, что возьмёт корзина (`size_choices`)."""
    sized = [(p, _by_size(p)) for p in products]
    # колонки задаёт набор весов, который подходит большему числу блюд (при равенстве — первый)
    leads = [sizes for _p, sizes in sized if 2 <= len(sizes) <= GRID_COLUMNS]
    if not leads:
        return None
    lead = max(leads, key=lambda a: sum(bool(b) and set(b) <= set(a) for _p, b in sized))
    fits = [(p, sizes) for p, sizes in sized if sizes and set(sizes) <= set(lead)]
    if len(fits) < 2:
        return None
    return {
        "columns": [choice["variant"].label_localized for choice in lead.values()],
        "rows": [{**_row(p), "cells": [sizes.get(label) for label in lead]} for p, sizes in fits],
    }


def evening(groups) -> list[dict]:
    """Разделы вечерней карты. Вид выбирают сами данные: `grid` — куски по весу, `volumes` —
    напитки по объёмам, `cards` — остальные блюда с фото. Каждое блюдо стоит ровно один раз.
    Короткий раздел перед напитками (десерты) делит с ними ряд: `beside`."""
    out: list = []
    for group in groups or []:
        if not group.get("items"):
            continue
        section = _section(group)
        section["grid"] = None if section["volumes"] else grid(section["items"])
        in_grid = {r["product"].pk for r in section["grid"]["rows"]} if section["grid"] else set()
        section["cards"] = [
            r for r in section["rows"] if not section["volumes"] and r["product"].pk not in in_grid
        ]
        section["small"] = len(section["cards"]) >= SMALL_FROM
        before = out[-1] if out else None
        short = before and not (before["volumes"] or before["grid"] or "beside" in before)
        if section["volumes"] and short and len(before["cards"]) <= PAIR_MAX:
            before["beside"] = section
            continue
        out.append(section)
    return out


#: Шагов у «Abend in Gängen»: меньше трёх — это не вечернее меню; сколько наборов смотрим.
COURSES_MIN, COURSES_MAX = 3, 5
COMBOS_SEEN = 5


def courses() -> dict | None:
    """Первый действующий набор не меньше чем из трёх шагов: блюдо шага и замены к нему."""
    from .combos import active_combos, combo_price_from, price_varies

    for combo in active_combos()[:COMBOS_SEEN]:
        steps = []
        for group in combo.groups_active:
            dishes = [option.product for option in group.options_active]
            if dishes:
                steps.append({"dish": _words(dishes[0]), "or": dishes[1:3]})
        if COURSES_MIN <= len(steps) <= COURSES_MAX:
            price = combo_price_from(combo)
            return {
                "combo": combo,
                "courses": steps,
                "price": price,
                "varies": price_varies(combo),
            }
    return None


def siblings(product) -> list[dict]:
    """«Welches Stück?»: блюда той же сетки раздела, само блюдо — среди них. [] — сетки нет."""
    from .models import Product
    from .prefetch import prefetch_cards

    if not product.category_id or not product.has_variants:
        return []
    found = Product.objects.filter(is_active=True, category=product.category_id)
    found = found.select_related("category")  # адрес блюда читает раздел
    table = grid(_with_prices(prefetch_cards(found.order_by("created_at", "pk")[:SHEET_ROWS])))
    rows = table["rows"] if table else []
    return rows if any(r["product"].pk == product.pk for r in rows) else []


#: Кольца размеров: «26 cm» в подписи варианта; больше четырёх колец на фото не прочесть.
_CM = re.compile(r"(\d{1,3}(?:[.,]\d)?)\s*(?:cm|см)\b", re.IGNORECASE)
RINGS_MAX = 4


def _cm(label: str):
    found = _CM.search(label or "")
    return (parse_amount(found[1]), found[0]) if found else None


def rings(product) -> list[dict]:
    """Размеры пиццы кольцами вокруг фото: [{pk, label, pct, chosen}] от меньшего к большему.
    Пусто — фото нет, размер один или хотя бы у одного варианта он не в сантиметрах."""
    variants = list(product.active_variants) if product.has_variants else []
    sizes = [(_cm(v.label_localized) or _cm(v.label), v) for v in variants]
    if not product.primary_image or not 2 <= len(sizes) <= RINGS_MAX:
        return []
    if any(size is None or not size[0] for size, _v in sizes):
        return []
    if len({size[0] for size, _v in sizes}) != len(sizes):
        return []
    big = max(size[0] for size, _v in sizes)
    first = first_variant(product) or min(sizes, key=lambda pair: pair[0][0])[1]
    return [
        {
            "pk": str(v.pk),
            "label": size[1],
            "pct": int(size[0] * 100 / big),
            "chosen": v.pk == first.pk,
        }
        for size, v in sorted(sizes, key=lambda pair: pair[0][0])
    ]


def first_variant(product):
    """Что отмечено, пока гость не выбрал: первый вариант, который есть."""
    return next((v for v in product.active_variants if v.in_stock), None)


#: «für 4» — порция на число гостей: «Familie» рисует её кругом с одной цифрой.
_PEOPLE = re.compile(r"^f\u00fcr\s+(\d{1,2})(?:\s+personen)?$", re.IGNORECASE)


def _people(variant) -> str:
    found = _PEOPLE.match((variant.label or "").strip())
    return found[1] if found else ""


def size_choices(product) -> list[dict]:
    """Варианты для выбора плитками: цена — та, что возьмёт корзина (акция действует и на размер)."""
    _with_prices([product])
    first = first_variant(product)
    out = []
    for v in product.active_variants:
        price = _price(product, v)
        own = price == v.price_value
        amount = v.content_amount or product.content_amount
        out.append(
            {
                "variant": v,
                "price": price,
                "per": v.grundpreis if own else grundpreis(price, product.unit, amount),
                "chosen": first is not None and v.pk == first.pk,
                "people": _people(v),
            }
        )
    return out


def _priced_by_amount(product) -> list[dict]:
    """Объёмы с ценой за литр или кило (PAngV): «ab 4,90 €» без них не показывает цену за единицу."""
    if product.price_on_request or not product.unit or not product.has_variants:
        return []
    choices = size_choices(product)
    return choices if any(c["per"] for c in choices) else []


def goes_with(product, limit: int) -> list:
    """«Passt dazu» у доставки: к пицце — напиток и десерт, а не ещё пиццы. По блюду из каждого
    другого раздела по кругу, порядок разделов — как в меню."""
    from itertools import chain, zip_longest

    from django.db.models import F, Window
    from django.db.models.functions import RowNumber

    from .models import Product
    from .prefetch import prefetch_cards

    first = ("-is_featured", "created_at", "pk")
    place = Window(RowNumber(), partition_by=F("category_id"), order_by=first)
    found = (
        Product.objects.filter(is_active=True, category__is_active=True)
        .exclude(category=product.category_id)
        .select_related("category")
        .annotate(place=place)
        .filter(place__lte=limit * 2)  # запас на распроданные и «не сегодня»
        .order_by("category__sort_order", "category_id", *first)
    )
    by_section: dict = {}
    for dish in prefetch_cards(found):
        if dish.in_stock and dish.is_on_menu_today and not dish.price_on_request:
            by_section.setdefault(dish.category_id, []).append(dish)
    row = [d for d in chain.from_iterable(zip_longest(*by_section.values())) if d is not None]
    return row[:limit]


def dishes(products) -> list[dict]:
    """Строки плиток вне меню («Passt dazu»)."""
    return [{**_row(p), "sizes": _priced_by_amount(p)} for p in _with_prices(products)]


# --- главная и панель меню (FB-34.20.3) -------------------------------------------------------

#: Строк на листе «Tageskarte» и в разделе выдержки; разделов в выдержке.
TODAY_ROWS = 6
EXCERPT_ROWS = 4
EXCERPT_SECTIONS = 3


def _with_prices(products) -> list:
    from apps.promotions.price_layer import attach_promos

    products = list(products)
    attach_promos([p for p in products if "promo" not in p.__dict__])  # главная уже могла
    return products


def today(day=None) -> dict | None:
    """«Tageskarte»: блюда, назначенные на этот день, и «Tagesgericht»; `dish` — блюдо для
    заголовка. None — на сегодня ничего своего нет, главная остаётся с обычным заголовком.
    Блюдо со всеми семью днями — обычное: оно есть всегда. Отбор — в запросе, до среза."""
    from django.db.models import Case, IntegerField, Q, Value, When
    from django.utils import timezone

    from .models import Product

    day = day or timezone.localdate()
    named = Q(badge="tagesgericht")
    planned = Q(available_weekdays__contains=[day.weekday()])
    found = (
        Product.objects.filter(is_active=True)
        .filter(
            named & (planned | Q(available_weekdays=[]))
            | planned & ~Q(available_weekdays__contains=list(range(7)))
        )
        .exclude(sold_out_until__gte=day)
        .select_related("category")
        .annotate(
            first=Case(When(named, then=Value(0)), default=1, output_field=IntegerField()),
        )
        .order_by("first", "category__sort_order", "-is_featured", "created_at")[: TODAY_ROWS * 3]
    )
    dishes = sorted(found, key=lambda p: getattr(p.category, "sort_order", 0))
    if not dishes:
        return None
    lead = max(
        dishes,
        key=lambda p: (
            p.badge == "tagesgericht",
            bool(p.primary_image),
            p.course == "hauptgang",
            p.base_price or 0,
        ),
    )
    shown = dishes[:TODAY_ROWS]
    if lead not in shown:
        shown[-1] = lead
    shown = _with_prices(shown)
    return {
        "day": day,
        "rows": [_row(p) for p in shown],
        "groups": [{"items": shown}],
        "dish": _row(lead),
        "count": len(shown),
    }


def excerpt(groups) -> list[dict]:
    """Выдержка карты для главной: первые разделы блюд, по нескольку строк; напитки не берём."""
    cut = [{**g, "items": list(g["items"])[:EXCERPT_ROWS]} for g in groups or [] if g.get("items")]
    _with_prices(p for g in cut for p in g["items"])
    return [s for s in map(_section, cut) if not s["volumes"]][:EXCERPT_SECTIONS]


def lowest_prices() -> dict:
    """{слаг раздела: самая низкая цена} — «ab 7,90 €» в указателе меню. Два запроса на карту."""
    from django.db.models import Exists, F, Min, OuterRef
    from django.db.models.functions import Coalesce

    from .models import Product, ProductVariant

    active = ProductVariant.objects.filter(is_active=True)
    plain = (
        Product.objects.filter(is_active=True, category__isnull=False, base_price__gt=0)
        .exclude(Exists(active.filter(product=OuterRef("pk"))))
        .order_by()
        .values_list("category__slug", "category__parent__slug")
        .annotate(low=Min("base_price"))
    )
    varied = (
        active.filter(
            product__is_active=True,
            product__deleted_at__isnull=True,
            product__category__isnull=False,
        )
        .annotate(shown=Coalesce(F("price"), F("product__base_price")))
        .filter(shown__gt=0)
        .order_by()
        .values_list("product__category__slug", "product__category__parent__slug")
        .annotate(low=Min("shown"))
    )
    out: dict = {}
    for *slugs, low in [*plain, *varied]:
        for slug in filter(None, slugs):  # подраздел входит и в «ab» своего раздела
            out[slug] = min(low, out.get(slug, low))
    return out


# --- страница блюда (FB-34.20.4) --------------------------------------------------------------


#: порядок блюд внутри раздела карты по настройке «Sortierung»; обычный — как завели
_ORDERS = {"price_asc": ("base_price", "pk"), "price_desc": ("-base_price", "-pk")}


def neighbours(product, sort: str = "") -> tuple:
    """(до, после) — соседние блюда в порядке карты: разделы по `sort_order`, а равные — в том
    порядке, в каком на карте встретились их блюда (`siteui._price_group_rows`)."""
    from .models import Product

    groups: dict = {}
    for pk, category, order in (
        Product.objects.filter(is_active=True)
        .order_by(*_ORDERS.get(sort, ("created_at", "pk")))
        .values_list("pk", "category_id", "category__sort_order")
    ):
        # блюда без раздела — последним листом «Weitere», как у `_price_group_rows`
        groups.setdefault(category, (order if category else 10**6, []))[1].append(pk)
    ids = [pk for _order, dishes in sorted(groups.values(), key=lambda g: g[0]) for pk in dishes]
    if product.pk not in ids:
        return None, None
    at = ids.index(product.pk)
    wanted = [ids[at - 1] if at else None, ids[at + 1] if at + 1 < len(ids) else None]
    found = {
        p.pk: p
        for p in Product.objects.filter(pk__in=[pk for pk in wanted if pk]).select_related(
            "category"
        )
    }
    return found.get(wanted[0]), found.get(wanted[1])


def lead_dish(lead: dict, products) -> dict | None:
    """FB-34.60.6b: блюдо рядом с фото первого экрана. У фото владельца — только то, на которое
    ведёт его баннер (иначе подпись назвала бы не то, что на снимке); своего фото нет — первое
    блюдо главной с фотографией, которое сегодня можно заказать; нет такого — подписи нет."""
    if lead.get("image"):
        product = _product_by_path(lead.get("href") or "")
    else:
        product = next(
            (p for p in products or () if getattr(p, "primary_image", None) and p.in_stock), None
        )
    if product is None or not product.in_stock or not product.is_on_menu_today:
        return None
    return _row(_with_prices([product])[0])


def _product_by_path(href: str):
    """Товар по адресу его страницы на этом сайте (uuid или слаг); иначе None."""
    from urllib.parse import urlsplit

    from django.urls import Resolver404, resolve

    from .models import Product

    if not href.startswith("/") or href.startswith("//"):
        return None
    try:
        found = resolve(urlsplit(href).path)
    except Resolver404:
        return None
    if found.url_name == "storefront-product":
        where = {"pk": found.kwargs["pk"]}
    elif found.url_name == "storefront-product-slug":
        where = {"slug": found.kwargs["pslug"], "category__isnull": True}
    elif found.url_name == "storefront-product-seo":
        where = {"slug": found.kwargs["pslug"], "category__slug": found.kwargs["cslug"]}
    else:
        return None
    return Product.objects.filter(is_active=True, **where).first()

"""FB-34.20.2: печатная карта блюд («Speisekarte») — листы, разделы, напитки колонками по объёму.

Только раскладка уже выбранной выдачи каталога: товары, цены и акции приходят готовыми
(`prefetch_cards` + `attach_promos`), своих запросов модуль не делает."""

from decimal import Decimal

from django.utils.formats import number_format

from . import food
from .pricing import grundpreis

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
    return {"price": price, "per_litre": per[0] if per else None}


def _marks(product) -> str:
    """«G, J · 2, 3» — буквы аллергенов и номера добавок, как в легенде."""
    letters = food.allergen_letter_str(product.allergens)
    numbers = food.additive_number_str(product.additives).replace(",", ", ")
    return " · ".join(part for part in (letters, numbers) if part)


def _section(group: dict) -> dict:
    products = group["items"]
    category = getattr(products[0], "category", None)
    images = (category.images or []) if category is not None else []
    photo = next((i.get("url") for i in images if isinstance(i, dict) and i.get("url")), "")
    section = {
        "name": group["name"],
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
            "product": p,
            "marks": _marks(p),
            "price": _price(p) if not p.has_variants else p.price_from,
            "cells": [_cell(p, v, m[v]) if v in m else None for v in litres]
            if section["volumes"]
            else [],
        }
        for p, m in zip(products, maps, strict=True)
    ]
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


# --- главная и панель меню (FB-34.20.3) -------------------------------------------------------

#: Строк на листе «Tageskarte» и в разделе выдержки; разделов в выдержке.
TODAY_ROWS = 6
EXCERPT_ROWS = 4
EXCERPT_SECTIONS = 3


def _with_prices(products) -> list:
    from apps.promotions.price_layer import attach_promos

    products = list(products)
    attach_promos(products)
    return products


def _row(product) -> dict:
    return {
        "product": product,
        "marks": _marks(product),
        "price": product.price_from if product.has_variants else _price(product),
    }


def today(day=None) -> dict | None:
    """«Tageskarte»: блюда, назначенные на этот день, и «Tagesgericht»; `dish` — блюдо для
    заголовка. None — на сегодня ничего своего нет, главная остаётся с обычным заголовком."""
    from django.db.models import Q
    from django.utils import timezone

    from .models import Product

    day = day or timezone.localdate()
    found = (
        Product.objects.filter(is_active=True)
        .filter(Q(badge="tagesgericht") | Q(available_weekdays__contains=[day.weekday()]))
        .select_related("category")
        .order_by("category__sort_order", "-is_featured", "created_at")[: TODAY_ROWS * 3]
    )
    dishes = [p for p in found if p.available_on(day) and not p.is_sold_out_today]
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
    return {
        "day": day,
        "rows": [_row(p) for p in _with_prices(shown)],
        "dish": _row(lead),
        "count": len(dishes),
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
        .values_list("category__slug")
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
        .values_list("product__category__slug")
        .annotate(low=Min("shown"))
    )
    out: dict = {}
    for slug, low in [*plain, *varied]:
        out[slug] = min(low, out.get(slug, low))
    return out

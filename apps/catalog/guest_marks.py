"""FB-34.40: на сколько гостей торт — размеры товара как деления портновской ленты.

Число называет сам магазин: своя опция «Gäste» или «Personen» (FB-24), а без неё — слово в размере
или названии варианта («12 Personen»). «24 cm», «12 Stück», «M» — не гости: лучше обычный выбор
размера, чем выдуманное число."""

from __future__ import annotations

import re

from django.db.models import prefetch_related_objects

#: имена своей опции магазина (базовый язык), значения которой — гости
AXIS_NAMES = frozenset({"gäste", "gaeste", "personen"})
#: делений на ленте: больше не помещается в ряд — тогда обычный выбор
MAX_MARKS = 8
MAX_GUESTS = 999
_WORD = r"(?:gäste|gaeste|personen|pers\.)"
_PLAIN = re.compile(rf"(\d{{1,3}})(?:\s*{_WORD})?", re.I)
_NAMED = re.compile(rf"(\d{{1,3}})\s*{_WORD}(?![\w-])[\s,·(].*|(\d{{1,3}})\s*{_WORD}", re.I)


def _number(match) -> int | None:
    found = next((int(g) for g in match.groups() if g), 0) if match else 0
    return found or None


def guests_of(variant) -> int | None:
    """Сколько гостей у варианта; None — магазин этого не сказал."""
    for link in variant.option_links.all():
        kind = link.option_type
        if not kind.standard and kind.name.strip().lower() in AXIS_NAMES:
            return _number(_PLAIN.fullmatch(link.value.value.strip()))
    for text in (variant.size, variant.label):
        found = _number(_NAMED.fullmatch((text or "").strip()))
        if found:
            return found
    return None


def load(products) -> list:
    """Опции вариантов списка — одним заходом (после `prefetch_cards`)."""
    products = list(products)
    variants = [v for p in products if p.has_variants for v in p.active_variants]
    if variants:
        prefetch_related_objects(variants, "option_links__option_type", "option_links__value")
    return products


def marks_of(product) -> list[dict]:
    """[{n, variant, price, size, on}] по возрастанию; [] — ленты у товара нет: вариантов меньше
    двух или больше восьми, у кого-то нет числа, два варианта на одно число (вторая ось)."""
    if product.price_on_request or not product.has_variants:
        return []
    out = [
        {
            "n": guests_of(v),
            "variant": v,
            "price": v.shown_price,
            "size": v.size_localized if v.size and not _NAMED.fullmatch(v.size.strip()) else "",
            "on": v.in_stock,
        }
        for v in product.active_variants
    ]
    numbers = [m["n"] for m in out]
    if not 2 <= len(out) <= MAX_MARKS or None in numbers or len(set(numbers)) != len(numbers):
        return []
    return sorted(out, key=lambda m: m["n"])


def parse(raw) -> int | None:
    """«12» из адреса; остальное — None."""
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,3}", raw):
        return None
    return int(raw) or None


def pick(marks, guests) -> tuple[dict | None, str]:
    """(деление, "" | "more" | "less") — точное число, иначе ближайшее большее, иначе самый большой
    торт: его гостям не хватит, и это говорим. Распроданный размер не предлагаем."""
    able = [m for m in marks if m["on"]]
    if not able:
        return None, ""
    if guests is None:
        return able[(len(able) - 1) // 2], ""
    for mark in able:
        if mark["n"] >= guests:
            return mark, "" if mark["n"] == guests else "more"
    return able[-1], "less"

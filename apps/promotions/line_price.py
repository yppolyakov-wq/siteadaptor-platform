"""FB-34 D6: цена строки заказа — ОДНА функция для корзины, оформления и `create_order`.

Кандидаты: обычная цена, цена акции (`price_layer`), акция с условием (`quantity_deals`) и
скидка товара от количества (`apps/catalog/quantity_price`). Скидки не складываются: действует
выгоднейшая для покупателя (решение владельца 2026-12-24). При равенстве — акция. Прежнее
правило «обычная акция сильнее условной» не изменено."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

from apps.catalog import quantity_price

from .price_layer import promo_line_price
from .quantity_deals import best_split, savings


@dataclass
class LinePrice:
    """`parts` — [(штук, цена базы за штуку, со скидкой?)], без надбавок опций."""

    base: Decimal
    parts: list
    promo: object = None
    conditional: bool = False  # акция с условием: цена штуки обычная, выгода — на строке
    tier: dict | None = None

    @property
    def total(self) -> Decimal:
        return sum((price * units for units, price, _d in self.parts), Decimal("0"))

    @property
    def saved(self) -> Decimal:
        return savings(self.parts, self.base)

    def discounted(self, delta=Decimal("0")) -> Decimal:
        """Сумма только скидочных штук — её промокод без `combinable` не трогает."""
        return sum(((p + delta) * u for u, p, disc in self.parts if disc), Decimal("0"))


def product_units(pairs) -> Counter:
    """{pk товара: штук} — все варианты и наборы опций вместе. `pairs` — [(товар, штук)]."""
    out: Counter = Counter()
    for product, qty in pairs:
        out[product.pk] += qty
    return out


def line_price(product, variant, qty, *, units=None, promo=None, deals=None) -> LinePrice:
    """Цена строки. `units` — штук этого товара во всём заказе (по умолчанию `qty`),
    `promo` — акция товара, `deals` — его акции с условием."""
    base = Decimal(str(variant.price_value if variant is not None else product.base_price))
    best = LinePrice(base, [(qty, base, False)])
    promo_base = promo_line_price(promo, product, variant)
    if promo_base is not None:
        best = LinePrice(base, [(qty, Decimal(str(promo_base)), True)], promo=promo)
    else:
        found = best_split(deals, product, variant, qty)
        if found is not None:
            best = LinePrice(base, found[1], promo=found[0], conditional=True)
    tier = quantity_price.tier_for(product, units or qty)
    if tier is not None:
        own = LinePrice(base, [(qty, quantity_price.reduced(base, tier), True)], tier=tier)
        if own.total < best.total:
            return own
    return best

"""FB-34, дизайн «Hofladen»: вес и количество на карточке товара.

Цен не считает: цена — у товара и `price_layer`, цена за килограмм — `pricing.grundpreis`;
число в корзине — `orders/bag.py::steps`. Запросов на карточку нет: варианты — из предзагрузки."""

from __future__ import annotations

from django.utils.formats import number_format

from .pricing import grundpreis

_UNITS = {"g": "g", "kg": "kg", "ml": "ml", "l": "l", "m": "m", "m2": "m²", "m3": "m³"}


def amount_text(unit: str, content) -> str:
    """«500 g», «1 kg», «0,7 l»; пусто — товар поштучный."""
    if unit not in _UNITS or not content or content <= 0:
        return ""
    big = {"g": "kg", "ml": "l"}.get(unit)
    small = {"kg": "g", "l": "ml"}.get(unit)
    if big and content >= 1000:  # «1,5 kg», а не «1500 g»
        unit, content = big, content / 1000
    elif small and content < 1:
        unit, content = small, content * 1000
    places = max(-content.normalize().as_tuple().exponent, 0)
    return f"{number_format(content, places)} {_UNITS[unit]}"


def weight(product) -> dict:
    """{"size", "base"} для строки цены: содержимое и (цена, единица).

    У товара с вариантами цена, вес и цена за кг — одного варианта, того, чью цену печатает
    карточка («ab …» — `price_from`, при общей акции — `promo_price`); у равных цен — с меньшим
    весом. Ровно 1 kg / 1 l второй раз не пишем."""
    promo = getattr(product, "promo_price", None)
    price, content = promo, product.content_amount
    if product.has_variants:
        rows = [
            (
                v.price_value,
                product.content_amount if v.content_amount is None else v.content_amount,
            )
            for v in product.active_variants
            if v.price_value is not None
        ]
        if not rows:
            return {"size": "", "base": None}
        low, content = min(rows, key=lambda r: (r[0], r[1] or 0))
        price = low if promo is None else promo
    elif promo is None:
        price = product.base_price
    base = grundpreis(price, product.unit, content) if price is not None else None
    size = amount_text(product.unit, content)
    if base and size == f"1 {base[1]}":
        base = None
    return {"size": size, "base": base}


def row_weight(row) -> dict:
    """То же для строки корзины: содержимое и цена за кг/л от цены к оплате — без доплат за опции."""
    from .modifiers import options_delta

    product, variant = row["product"], row["variant"]
    content = variant.content_amount if variant is not None else None
    if content is None:
        content = product.content_amount
    base = grundpreis(row["unit_price"] - options_delta(row["options"]), product.unit, content)
    size = amount_text(product.unit, content)
    return {"size": size, "base": None if base and size == f"1 {base[1]}" else base}


def steps(request) -> dict:
    """{pk: {qty, key, less, more}} корзины покупателя — один раз на запрос. Пустая корзина —
    ни запросов, ни обращения к сессии сверх чтения: страница остаётся в общем кэше."""
    from apps.orders import bag

    memo = getattr(request, "_hl_steps", None)
    if memo is None:
        memo = {}
        if getattr(request, "session", None) is not None and request.session.get("cart"):
            from apps.catalog import theke_page

            memo = bag.steps(theke_page._cart(request)["rows"])
        request._hl_steps = memo
    return memo

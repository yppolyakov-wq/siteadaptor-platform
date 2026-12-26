"""FB-34.60.6b: «liefern oder abholen» до корзины — первый экран и зоны устройства «Lieferung».

Способы и цены — те же, что в корзине (`delivery_choice.context`, `shipping.zone_prices`): своих
правил здесь нет. Индекс гостя сервер не видит — цену по нему выбирает скрипт страницы."""

from __future__ import annotations

import json

from . import delivery_choice, shipping
from .models import ShippingMethod


def for_home(tenant) -> dict | None:
    """{"couriers": [...], "couriers_json", "pickup": {...} | None}; None — показать нечего.

    Paketdienst сюда не входит: у него нет ни зоны, ни времени прибытия, его цена — в корзине."""
    options = delivery_choice.context(tenant)["shipping_options"]
    methods = {delivery_choice.key_of(m): m for m in shipping.methods(tenant)}
    couriers, pickup = [], None
    for option in options:
        method = methods[option["key"]]
        if option["kind"] == ShippingMethod.KIND_PICKUP:
            pickup = pickup or option
        elif option["kind"] == ShippingMethod.KIND_COURIER:
            courier = _courier(option, method)
            if courier:
                couriers.append(courier)
    if not couriers and not pickup:
        return None
    return {
        "couriers": couriers,
        "couriers_json": json.dumps(
            [{"key": c["key"], "time": c["time"], "prices": c["prices"]} for c in couriers]
        ),
        "first": _summary(couriers),
        "pickup": pickup,
    }


def _courier(option: dict, method) -> dict | None:
    prices = shipping.zone_prices(method) or shipping.flat_prices(method)
    rows = delivery_choice.zone_rows(prices)
    if not rows:  # «только в зонах», а годных зон нет — туда не возим никуда
        return None
    return {
        "key": option["key"],
        "label": option["label"],
        "time": option["time"],
        "area": option["area"],
        "zoned": bool(prices["zones"]),
        "closed": prices["rest"] is None,
        "prices": prices,
        "rows": rows,
    }


def _summary(couriers: list[dict]) -> dict | None:
    """Что сказать, пока индекса нет: самая низкая цена и минимум; «ab» — если они разные."""
    rows = [
        row
        for c in couriers
        for row in (*c["prices"]["zones"], *filter(None, [c["prices"]["rest"]]))
    ]
    if not rows:
        return None

    def low(key):
        values = {row[key] for row in rows}
        cents = min(values)
        return {
            "text": delivery_choice.eur_text(cents) if cents else "",
            "varies": len(values) > 1,
        }

    times = {c["time"] for c in couriers}
    return {"fee": low("fee"), "min": low("min"), "time": times.pop() if len(times) == 1 else ""}

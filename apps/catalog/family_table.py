"""FB-34.60.11: накрытый стол «Familie» — наборы, из которых собран первый экран.

Своей цены здесь нет: `combo_price_from` — та же функция, что у страницы набора. Без выбора (`choose`)
она равна цене корзины (`combo_price`), сумма за гостей — та же цена × персоны; с выбором это «ab»."""

from __future__ import annotations

from .combos import active_combos, combo_price_from

#: Сколько наборов смотрим, сколько готовых столов и тарелок показываем.
COMBOS_SEEN = 20
SETS_MAX = 3
PLATES_MAX = 8
#: С этого минимума набор за человека — праздник, а не обычный стол.
PARTY_FROM = 10
#: С какого числа гостей начинает счётчик, если владелец не задал больше.
START = 2


def _complete(combo) -> bool:
    """Набор можно собрать: в каждом шаге с выбором осталось достаточно блюд (`validate_selection`
    иначе откажет всегда), а твёрдая цена — за один набор, а не за нескольких человек."""
    if not combo.price_per_person and combo.min_persons > 1:
        return False
    return all(g.included or len(g.options_active) >= g.min_select for g in combo.groups_active)


def _dishes(combo) -> list:
    """Блюда набора по порядку, каждое один раз: у шага с выбором — первое."""
    seen: dict = {}
    for group in combo.groups_active:
        options = group.options_active if group.included else group.options_active[:1]
        for option in options:
            seen.setdefault(option.product_id, option.product)
    return list(seen.values())


def _set(combo) -> dict:
    dishes = _dishes(combo)
    price = combo_price_from(combo)
    return {
        "combo": combo,
        "price": price,
        "varies": any(
            option.price_delta
            for group in combo.groups_active
            if not group.included
            for option in group.options_active
        ),
        # есть что выбрать — кнопка ведёт на страницу набора, а не в корзину
        "choose": any(not g.included and g.options_active for g in combo.groups_active),
        # касса откажет набору с блюдом, которого сегодня нет, — кнопку заказа не обещаем
        "ready": not any(d.is_sold_out for d in dishes),
        "dishes": dishes,
        "photos": [d for d in dishes if d.primary_image],
    }


def table() -> dict | None:
    """{lead, sets, party}: набор за человека, готовые столы с твёрдой ценой и праздник. None —
    показать нечего. «Свободная сборка» цены до выбора не имеет — её здесь нет."""
    combos = [
        c for c in active_combos()[:COMBOS_SEEN] if not c.free_pool and c.price > 0 and _complete(c)
    ]
    heads = [c for c in combos if c.price_per_person]
    lead = next((c for c in heads if c.min_persons < PARTY_FROM), None)
    party = next((c for c in heads if c.min_persons >= PARTY_FROM), None)
    sets = [_set(c) for c in combos if not c.price_per_person][:SETS_MAX]
    if lead is None and not sets and party is None:
        return None
    found = {"lead": None, "sets": sets, "party": _set(party) if party else None}
    if lead:
        row = _set(lead)
        row["min"] = max(lead.min_persons, 1)
        row["start"] = max(lead.min_persons, START)
        row["total"] = row["price"] * row["start"]
        row["cents"] = int(row["price"] * 100)
        row["plates"] = row["photos"][:PLATES_MAX]
        found["lead"] = row
    return found

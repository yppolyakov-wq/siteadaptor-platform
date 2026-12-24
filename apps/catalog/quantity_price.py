"""FB-34 D6: скидка от количества у товара — «ab 4 Stück −10 %».

Правило лежит у товара (`Product.quantity_discounts = [{"n": 4, "pct": 10}, …]`) и действует
всегда, в отличие от акции с условием (`apps/promotions/quantity_deals.py`): без срока, лимита
и названия. Штуки считаются по товару целиком — все варианты вместе (решение владельца
2026-12-24). Что действует при идущей акции, решает `apps/promotions/line_price.py`."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from django.utils.translation import gettext

MAX_TIERS = 3
N_RANGE = (2, 50)  # потолок строки корзины — 50 штук
PCT_RANGE = (1, 90)


def clean(raw) -> list[dict]:
    """Проверенные ступени по возрастанию; мусор отбрасывается, скидка только растёт."""
    found = {}
    for row in raw if isinstance(raw, list) else []:
        n, pct = (row.get("n"), row.get("pct")) if isinstance(row, dict) else (None, None)
        if type(n) is not int or type(pct) is not int:
            continue
        if N_RANGE[0] <= n <= N_RANGE[1] and PCT_RANGE[0] <= pct <= PCT_RANGE[1]:
            found[n] = pct
    out: list[dict] = []
    for n in sorted(found):
        if not out or found[n] > out[-1]["pct"]:
            out.append({"n": n, "pct": found[n]})
    return out[:MAX_TIERS]


def parse(text: str) -> list[dict] | None:
    """Ступени из поля владельца, строка — «4 | 10»; None — ввод неверен или что-то пропало бы."""
    rows = []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        parts = [p.strip().removesuffix("%").strip() for p in line.split("|")]
        if len(parts) != 2 or not all(p.isascii() and p.isdigit() and len(p) < 4 for p in parts):
            return None
        rows.append({"n": int(parts[0]), "pct": int(parts[1])})
    return rows if clean(rows) == sorted(rows, key=lambda r: r["n"]) else None


def to_text(raw) -> str:
    return "\n".join(f"{t['n']} | {t['pct']}" for t in clean(raw))


def tiers(product) -> list[dict]:
    """Ступени товара; у «nur auf Anfrage» корзинной цены нет — и ступеней тоже."""
    if product is None or getattr(product, "primary_action", "") == "request":
        return []
    return clean(getattr(product, "quantity_discounts", None))


def tier_for(product, qty: int) -> dict | None:
    """Ступень, действующая при `qty` штуках товара в заказе."""
    return next((t for t in reversed(tiers(product)) if qty >= t["n"]), None)


def reduced(price, tier) -> Decimal:
    """Цена штуки по ступени, до цента."""
    price = Decimal(str(price))
    return (price * (100 - tier["pct"]) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def label(tier) -> str:
    return gettext("ab %(n)s Stück −%(p)s %%") % {"n": tier["n"], "p": tier["pct"]}

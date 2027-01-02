"""FB-34.21: пакет «Ihre Tüte» — корзина глазами витрины.

Денег не считает: суммы берёт из `public_views.cart_sum`, как и страница корзины. Здесь — что
показать у пакета и какое число поставить у строки товара."""

from __future__ import annotations

from django.utils.formats import number_format
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

#: столько строк видно в пакете, остальное — «und N weitere»
MAX_LINES = 12

#: оформления пакета: шаблон, нужно ли окно выдачи. Ключ приходит заголовком `X-Tk-Bag`.
LOOKS = {
    "theke": {"template": "storefront/theke/_bag.html", "slot": True},
    "lieferung": {"template": "storefront/lieferung/_bag.html", "slot": False},
    "vitrine": {"template": "storefront/theke/_bag.html", "slot": True},
    "backplan": {"template": "storefront/theke/_bag.html", "slot": True},
    # пакета на странице нет: числа — на карточках и в шапке
    "hofladen": {"template": "storefront/hofladen/_bag.html", "slot": False},
}


def look_of(request) -> str:
    """Чей пакет просит страница; пусто и чужое — «Theke» (её скрипт шлёт «1»)."""
    asked = request.headers.get("X-Tk-Bag", "")
    return asked if asked in LOOKS else "theke"


def _detail(row) -> str:
    """«ganz, geschnitten» — вариант, опции и надпись одной строкой."""
    parts = [row["variant"].label_localized] if row["variant"] else []
    parts += [o.label_localized for o in row["options"]]
    if row["inscription"]:
        parts.append(f"„{row['inscription']}“")
    return ", ".join(p for p in parts if p)


def steps(rows) -> dict:
    """{pk товара: {qty, key, less, more}} для «− n +» у строк витрины.

    Уменьшать можно, только когда строка одна: у двух видов хлеба «−» не знает, какой убрать —
    тогда `key` пуст, и строка ведёт в пакет. `more` — False, когда больше не положить."""
    out: dict = {}
    for row in rows:
        pk = str(row["product"].pk)
        seen = out.get(pk)
        if seen:
            out[pk] = {"qty": seen["qty"] + row["qty"], "key": "", "less": 0, "more": True}
            continue
        out[pk] = {
            "qty": row["qty"],
            "key": row["key"],
            "less": row["qty_less"],
            "more": row["qty_more"] > row["qty"],
        }
    return out


def context(request, summed: dict, *, slot=None, look="theke") -> dict:
    """Данные партиалов `storefront/theke/_bag.html`, `_stepper.html`, `_phone_bar.html`."""
    from apps.tenants.templatetags.siteui import cursym

    lines = [
        {
            "title": str(r["product"]),
            "detail": _detail(r),
            "qty": r["qty"],
            "sum": r["line_total"],
            "key": r["key"],
            "less": r["qty_less"],
            "more": r["qty_more"] if r["qty_more"] > r["qty"] else 0,
        }
        for r in summed["rows"]
    ]
    lines += [
        {
            "title": str(r["combo"]),
            "detail": ", ".join(r["labels"]),
            "qty": r["qty"],
            "sum": r["line_total"],
        }
        for r in summed["combo_rows"]
    ]
    count = sum(line["qty"] for line in lines)
    total = summed["total"] - summed["discount"]
    text = f"{number_format(total, 2)} {cursym(summed['currency'])}"
    said = ngettext("%(n)s Teil", "%(n)s Teile", count) % {"n": count}
    name, empty = _("Ihre Tüte"), _("Ihre Tüte ist leer.")
    if look == "lieferung":
        name, empty = _("Ihre Bestellung"), _("Ihre Bestellung ist noch leer.")
    elif look == "hofladen":
        name, empty = _("Ihr Korb"), _("Ihr Korb ist leer.")
    return {
        "bag_lines": lines[:MAX_LINES],
        "bag_more": max(len(lines) - MAX_LINES, 0),
        "bag_count": count,
        "bag_count_text": said,
        "bag_discount": summed["discount"],
        "bag_currency": summed["currency"],
        "bag_total_text": text,
        "bag_steps": steps(summed["rows"]),
        "bag_slot": slot,
        "bag_say": f"{name}: {said}, {text}" if count else empty,
        # до промокода: от этой суммы корзина считает «бесплатно от» и минимум
        "bag_goods_cents": int(summed["total"] * 100),
    }

"""FB-34.21: пакет «Ihre Tüte» — корзина глазами витрины.

Денег не считает: суммы берёт из `public_views.cart_sum`, как и страница корзины. Здесь — что
показать у пакета и какое число поставить у строки товара."""

from __future__ import annotations

from django.utils.formats import number_format
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from . import pickup_choice

#: столько строк видно в пакете, остальное — «und N weitere»
MAX_LINES = 12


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


def context(request, summed: dict) -> dict:
    """Данные партиалов `storefront/theke/_bag.html`, `_stepper.html`, `_phone_bar.html`."""
    from apps.tenants.templatetags.siteui import cursym

    lines = [
        {"title": str(r["product"]), "detail": _detail(r), "qty": r["qty"], "sum": r["line_total"]}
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
    return {
        "bag_lines": lines[:MAX_LINES],
        "bag_more": max(len(lines) - MAX_LINES, 0),
        "bag_count": count,
        "bag_count_text": said,
        "bag_discount": summed["discount"],
        "bag_currency": summed["currency"],
        "bag_total_text": text,
        "bag_steps": steps(summed["rows"]),
        "bag_slot": pickup_choice.current(request),
        "bag_say": f"{_('Ihre Tüte')}: {said}, {text}" if count else _("Ihre Tüte ist leer."),
    }

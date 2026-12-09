"""FB-33 стопка 21 (21d2): данные полосы страницы акций для C-блоков «+ Block» других страниц.

Те же данные и тот же партиал `storefront/promo_page/_strip.html`, что у строк страницы
`/aktionen/` — одна функция `promo_parts.strip_data` (Л18), второй выборки нет."""

from django import template

from apps.core import modules
from apps.promotions import promo_parts

register = template.Library()


@register.simple_tag(takes_context=True)
def promo_strip(context, kind):
    """`{% promo_strip "featured" as strip %}` — `{kind, items, columns}`; пусто (`items` нет) —
    блок ничего не рисует: пустой «Empfohlen» на странице не нужен, модуль акций выключен —
    тоже. Якорей Sprungleiste у блока нет (`strip_jump` пуст): чипы есть только на `/aktionen/`."""
    request = context.get("request")
    tenant = getattr(request, "tenant", None)
    if kind not in promo_parts.STRIP_KIND.values() or tenant is None:
        return {"kind": kind, "items": [], "columns": 0}
    if not modules.is_module_active(tenant, "promotions"):
        return {"kind": kind, "items": [], "columns": 0}
    items = promo_parts.strip_data(kind)
    columns = promo_parts.upcoming_columns(items) if kind == "upcoming" else 0
    return {"kind": kind, "items": items, "columns": columns}

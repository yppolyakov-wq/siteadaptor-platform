"""FB-34.13: «что печём по дням» — сетка «товар × день недели» из `Product.available_weekdays`.

Блок витрины `week_plan`: строки — товары категории (или все), столбцы — Пн–Вс. Дни товара
считает сам товар (`Product.available_on`), второго правила нет."""

from __future__ import annotations

from datetime import timedelta

from django.db.models import F
from django.utils import timezone
from django.utils.translation import get_language

#: строк в сетке: дальше таблица перестаёт быть обозримой, остальное — в каталоге
MAX_ROWS = 40
#: значение настройки «показать и то, что есть каждый день»
WITH_DAILY = "all"


def limited():
    """Товары витрины с собственными днями — без них сетке нечего показать."""
    from .models import Product

    return Product.objects.filter(is_active=True).exclude(available_weekdays=[])


def clean(data: dict) -> dict:
    """Данные блока: слаг категории и «показать и ежедневные» (только непустое)."""
    out = {}
    category = data.get("category")
    if isinstance(category, str) and category.strip():
        out["category"] = category.replace("\x00", "").strip()[:100]
    if data.get("daily") == WITH_DAILY:
        out["daily"] = WITH_DAILY
    return out


def text_lang(names) -> str:
    """Язык текста {язык: строка}, когда перевода нет и показан исходник, — для голоса и
    переносов; "" — текст на языке страницы."""
    names = names if isinstance(names, dict) else {}
    if names.get((get_language() or "de")[:2]):
        return ""
    return next((code for code in ("de", "en") if names.get(code)), "")


def _order(product):
    """Порядок показа — тот же, что в выборке, но имя на языке гостя."""
    category = product.category
    where = (category.sort_order, category.slug) if category else (-1, "")
    return (*where, str(product).casefold())


def _baked(product, day) -> bool:
    """День товара; «ausverkauft» до даты — точки нет."""
    until = product.sold_out_until
    return product.available_on(day) and not (until and day <= until)


def grid(tenant, data: dict, *, start: str = "monday") -> dict:
    """→ {"days": [{date, today, closed}], "rows": [{product, lang, cells: [{day, on}]}], "more", "closed"} или {}.

    Столбцы — Пн–Вс, за каждым ближайшая такая дата: закрытые дни и каникулы помечены
    (`start="today"` — те же даты подряд, с сегодняшней: дизайн «Backplan»). Товар,
    у которого в открытые дни нет ничего, остаётся: дни задал владелец. Это план выпечки:
    срок заказа товара (`order_lead_days`) точку не гасит. Запросы — товары, закрытия и по
    одному на уровень ветки категории; от числа товаров не зависят."""
    from apps.core import closures
    from apps.tenants import openinghours

    from .facets import branch_ids
    from .models import Product

    data = clean(data or {})
    items = Product.objects.filter(is_active=True) if data.get("daily") else limited()
    if data.get("category"):
        branch = branch_ids(data["category"])
        if not branch:  # категорию удалили или скрыли — чужие товары вместо неё не показываем
            return {}
        items = items.filter(category_id__in=branch)
    found = list(
        items.select_related("category").order_by(
            F("category__sort_order").asc(nulls_first=True), "category__slug", "name__de", "pk"
        )[: MAX_ROWS + 1]
    )
    if not found:
        return {}
    today = timezone.localdate()
    # каждый день недели — ближайший: закрытия прошлого понедельника гостю уже ни к чему
    shift = 0 if start == "today" else today.weekday()
    week = [today + timedelta(days=(i - shift) % 7) for i in range(7)]
    hours = openinghours.normalize(getattr(tenant, "opening_hours_structured", None))
    holidays = closures.closed_days(today, today + timedelta(days=6), tenant)
    days = [
        {
            "date": day,
            "today": day == today,
            "closed": bool(hours and str(day.weekday()) not in hours) or day in holidays,
        }
        for day in week
    ]
    shown = found[:MAX_ROWS]
    shown.sort(key=_order)
    rows = [
        {
            "product": product,
            "lang": text_lang(product.name),
            "cells": [{"day": d, "on": _baked(product, d["date"])} for d in days],
        }
        for product in shown
    ]
    return {
        "days": days,
        "rows": rows,
        "more": len(found) > MAX_ROWS,
        "category": data.get("category", ""),
        "closed": any(d["closed"] for d in days),
    }

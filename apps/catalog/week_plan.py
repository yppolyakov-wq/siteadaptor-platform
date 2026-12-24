"""FB-34.13: «что печём по дням» — сетка «товар × день недели» из `Product.available_weekdays`.

Блок витрины `week_plan`: строки — товары категории (или все), столбцы — Пн–Вс. Дни товара
считает сам товар (`Product.available_on`), второго правила нет."""

from __future__ import annotations

from datetime import timedelta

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
        out["category"] = category.strip()[:100]
    if data.get("daily") == WITH_DAILY:
        out["daily"] = WITH_DAILY
    return out


def _name_lang(product) -> str:
    """Язык названия, когда перевода нет и показан исходник, — для голоса и переносов."""
    names = product.name if isinstance(product.name, dict) else {}
    if names.get((get_language() or "de")[:2]):
        return ""
    return next((code for code in ("de", "en") if names.get(code)), "")


def grid(tenant, data: dict) -> dict:
    """→ {"days": [{date, today, closed}], "rows": [{product, lang, cells: [{day, on}]}], "more", "closed"} или {}.

    Столбцы — текущая неделя с понедельника: дни закрытия по часам работы помечены. Товар,
    у которого в открытые дни нет ничего, остаётся: дни задал владелец. Два запроса плюс
    ветка категории; от числа товаров не зависит."""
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
        items.select_related("category").order_by("category__sort_order", "category__slug", "pk")[
            : MAX_ROWS + 1
        ]
    )
    if not found:
        return {}
    today = timezone.localdate()
    monday = today - timedelta(days=today.weekday())
    week = [monday + timedelta(days=i) for i in range(7)]
    hours = openinghours.normalize(getattr(tenant, "opening_hours_structured", None))
    holidays = closures.closed_days(week[0], week[-1], tenant)
    days = [
        {
            "date": day,
            "today": day == today,
            "closed": bool(hours and str(day.weekday()) not in hours) or day in holidays,
        }
        for day in week
    ]
    shown = found[:MAX_ROWS]
    shown.sort(key=lambda p: (p.category.sort_order if p.category else -1, str(p).casefold()))
    rows = [
        {
            "product": product,
            "lang": _name_lang(product),
            "cells": [{"day": d, "on": product.available_on(d["date"])} for d in days],
        }
        for product in shown
    ]
    return {
        "days": days,
        "rows": rows,
        "more": len(found) > MAX_ROWS,
        "closed": any(d["closed"] for d in days),
    }

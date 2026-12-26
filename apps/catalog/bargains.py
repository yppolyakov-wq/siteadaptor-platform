"""FB-34, дизайн «Outlet»: вход по цене, «мало осталось» и товар недели. Правило цены — одно:
цена, которую возьмёт корзина (`facets.sale_prices`, `price_layer`); остаток — только настоящий."""

from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)

#: ступени «Alles bis N €»: показываем до четырёх, под которыми есть товары
STEPS = (5, 10, 20, 50, 100, 200, 500, 1000)
MAX_STEPS = 4
#: «мало осталось»: столько штук и меньше; меньше трёх таких товаров — ряда нет
FEW_STOCK = 12
FEW_ITEMS = 3
#: сколько ближайших по сроку акций смотрим в поисках товара недели
FIND_POOL = 24


def quietly(build, empty, *args):
    """Украшение страницы не роняет страницу: сбой базы — в журнал, на витрине — `empty`."""
    try:
        with transaction.atomic():
            return build(*args)
    except DatabaseError:
        logger.warning("outlet: %s не собралось", build.__name__, exc_info=True)
        return empty


def _overview() -> dict:
    """{steps: [(ступень, товаров)], cats: {slug: {low_price, image}}} — по товарам в продаже.

    Нужно шторке меню на каждой странице, а считается по всему каталогу, поэтому живёт в кэше
    столько же, сколько страница главной (0 в тестах — без кэша)."""
    from apps.core import pagecache

    schema = connection.schema_name
    key = f"outlet-prices:{schema}:v{pagecache._sf_version(schema)}"
    ttl = getattr(settings, "PUBLIC_PAGE_CACHE_TTL", 0)
    found = pagecache._cache_get(key) if ttl else None
    if found is None:
        found = _build_overview()
        if ttl:
            pagecache._cache_set(key, found, ttl)
    return found


def _build_overview() -> dict:
    from .facets import CatalogFacets, _on_request_q, lowest_paid
    from .models import Category, Product

    items = CatalogFacets._only_available(
        Product.objects.filter(is_active=True).exclude(_on_request_q())
    )
    prices = lowest_paid(items)
    steps, before = [], 0
    for limit in STEPS:
        count = sum(1 for price in prices.values() if price <= limit)
        if count > before:
            steps.append((limit, count))
            before = count
        if count == len(prices):
            break
    cats = {c.pk: c for c in Category.objects.filter(is_active=True)}
    rows = {pk: {"low_price": None, "image": c.tile_image_url} for pk, c in cats.items()}
    for pk, category_id in items.values_list("pk", "category_id"):
        price, at, seen = prices.get(pk), category_id, set()
        while price is not None and at in cats and at not in seen:
            seen.add(at)
            if rows[at]["low_price"] is None or price < rows[at]["low_price"]:
                rows[at]["low_price"] = price
            at = cats[at].parent_id
    return {"steps": steps[:MAX_STEPS], "cats": {cats[pk].slug: row for pk, row in rows.items()}}


def price_steps(section: str = "") -> list[dict]:
    """[{limit, count, url}] — «Alles bis 20 €» с числом товаров за ссылкой (только в продаже).

    Ступень, которая не добавляет ни одного товара к предыдущей, лишняя; самая верхняя — та,
    где уже весь магазин, дальше не идём. `section` — внутри раздела: без ступеней ниже самого
    дешёвого его товара, за ними пусто."""
    found = _overview()
    low = (found["cats"].get(section) or {}).get("low_price") or 0
    page = reverse("storefront-products")
    return [
        {"limit": n, "count": count, "url": f"{page}?preis_bis={n}&nur_verfuegbar=1"}
        for n, count in found["steps"]
        if n >= low
    ]


def few_left(limit: int = FEW_ITEMS) -> list:
    """Товары с самым малым остатком (без вариантов: у размеров остаток свой у каждого)."""
    from apps.promotions.price_layer import attach_promos

    from .models import Product

    rows = (
        Product.objects.filter(is_active=True, stock_quantity__gt=0, stock_quantity__lte=FEW_STOCK)
        .exclude(primary_action="request")
        .exclude(variants__is_active=True)
        .exclude(sold_out_until__gte=timezone.localdate())
        .select_related("category")
        .order_by("stock_quantity", "-created_at")[: limit * 3]
    )
    shown = [p for p in rows if p.in_stock][:limit]
    if len(shown) < limit:
        return []
    for p in attach_promos(shown):
        # цена акции — только на её остаток: «Nur noch 10» при трёх штуках по акции было бы неправдой
        left = p.promo.available_quantity if p.promo_price is not None else None
        p.few_left = p.stock_quantity if left is None else min(p.stock_quantity, left)
    return shown


def last_day(promo):
    """Последний день акции: конец «1.1. 00:00» — это «bis 31. Dezember»."""
    return promo.ends_at and timezone.localtime(promo.ends_at - timedelta(seconds=1)).date()


def find_of_the_week() -> dict | None:
    """Товар первого экрана: акция на товар, он на складе и с законной ценой сравнения, или None.

    Процент и «statt» — только когда акция ниже минимума 30 дней (§ 11 PAngV): это решает
    `attach_promos`, здесь ничего не считаем. Акция с окном дней или часов не подходит: «bis
    31. Dezember» обещало бы цену, которой вечером уже нет. Акции на раздел и на весь магазин —
    не «товар недели»."""
    from django.db.models import Exists, F, OuterRef

    from apps.promotions.models import Promotion
    from apps.promotions.price_layer import attach_promos

    from .models import ProductVariant

    sizes = ProductVariant.objects.filter(product=OuterRef("product"), is_active=True)
    rows = (
        Promotion.objects.filter(
            Promotion.on_sale_q(), product__is_active=True, product__deleted_at__isnull=True
        )
        .exclude(discount_style="mystery")
        .exclude(product__images=[])
        .exclude(~Exists(sizes), product__stock_quantity__lte=0)
        .select_related("product__category")
        .order_by(F("ends_at").asc(nulls_last=True), "-created_at")[:FIND_POOL]
    )
    for p in attach_promos(list({r.product_id: r.product for r in rows}.values())):
        if not (p.promo_badge and p.promo_old and p.in_stock and p.primary_image):
            continue
        if not p.promo.target_rules:
            sized = any(v.size for v in p.active_variants)
            return {"product": p, "last_day": last_day(p.promo), "sized": sized}
    return None


def menu_extras() -> dict[str, dict]:
    """{slug раздела: {low_price, image}} — «ab 5,90 €» (вместе с подразделами) и фото раздела."""
    return _overview()["cats"]


def savings(rows) -> Decimal:
    """«Sie sparen»: на сколько меньше прежней цены платят строки корзины, идущие по акции.

    Складываем только цену сравнения, которую витрина вправе показать; UVP производителя — нет."""
    total = Decimal("0")
    for row in rows:
        promo = row.get("promo")
        if promo is None or not row.get("is_promo") or not promo.has_discount:
            continue
        total += max(Decimal("0"), Decimal(str(promo.old_price)) - promo.new_price) * row["qty"]
    return total

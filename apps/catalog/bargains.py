"""FB-34, дизайн «Outlet»: вход по цене, «мало осталось» и товар недели. Правило цены — одно:
цена, которую возьмёт корзина (`facets.sale_prices`, `price_layer`); остаток — только настоящий."""

from __future__ import annotations

from decimal import Decimal

from django.urls import reverse

#: ступени «Alles bis N €»: показываем до четырёх, под которыми есть товары
STEPS = (5, 10, 20, 50, 100, 200, 500, 1000)
MAX_STEPS = 4
#: «мало осталось»: столько штук и меньше; меньше трёх таких товаров — ряда нет
FEW_STOCK = 12
FEW_ITEMS = 3


def price_steps() -> list[dict]:
    """[{limit, count, url}] — «Alles bis 20 €» с числом товаров за ссылкой.

    Ступень, которая не добавляет ни одного товара к предыдущей, лишняя; самая верхняя — та,
    где уже весь магазин, дальше не идём."""
    from .facets import _on_request_q, sale_prices
    from .models import Product

    items = Product.objects.filter(is_active=True).exclude(_on_request_q())
    prices = dict(items.values_list("pk", "base_price"))
    prices.update(sale_prices(items))
    out, before = [], 0
    for limit in STEPS:
        count = sum(1 for price in prices.values() if price <= limit)
        if count > before:
            out.append(
                {
                    "limit": limit,
                    "count": count,
                    "url": f"{reverse('storefront-products')}?preis_bis={limit}",
                }
            )
            before = count
        if count == len(prices):
            break
    return out[:MAX_STEPS]


def few_left(limit: int = FEW_ITEMS) -> list:
    """Товары с самым малым остатком (без вариантов: у размеров остаток свой у каждого)."""
    from apps.promotions.price_layer import attach_promos

    from .models import Product

    rows = (
        Product.objects.filter(is_active=True, stock_quantity__gt=0, stock_quantity__lte=FEW_STOCK)
        .exclude(primary_action="request")
        .exclude(variants__is_active=True)
        .select_related("category")
        .order_by("stock_quantity", "-created_at")[: limit * 3]
    )
    shown = [p for p in rows if p.in_stock][:limit]
    return attach_promos(shown) if len(shown) >= limit else []


def find_of_the_week() -> dict | None:
    """Товар первого экрана: акция дня с товаром на складе и законной ценой сравнения, или None.

    Процент и «statt» — только когда акция ниже минимума 30 дней (§ 11 PAngV): это решает
    `attach_promos`, здесь ничего не считаем."""
    from django.db.models import F

    from apps.promotions.models import Promotion
    from apps.promotions.price_layer import attach_promos

    rows = (
        Promotion.objects.filter(Promotion.on_sale_q(), product__isnull=False)
        .exclude(discount_style="mystery")
        .select_related("product__category")
        .order_by(F("ends_at").asc(nulls_last=True), "-created_at")[:12]
    )
    products = list({r.product_id: r.product for r in rows if r.product.is_active}.values())
    for product in attach_promos(products):
        if product.promo_badge and product.promo_old and product.in_stock and product.primary_image:
            return {"product": product, "ends_at": product.promo.ends_at}
    return None


def menu_extras(slugs) -> dict[str, dict]:
    """{slug раздела: {low_price, image}} — «ab 5,90 €» (вместе с подразделами) и фото раздела."""
    from .facets import _on_request_q, sale_prices
    from .models import Category, Product

    cats = {c.pk: c for c in Category.objects.filter(is_active=True)}
    items = Product.objects.filter(is_active=True, category_id__in=cats).exclude(_on_request_q())
    paid = sale_prices(items)
    out = {
        c.slug: {"low_price": None, "image": c.tile_image_url}
        for c in cats.values()
        if c.slug in slugs
    }
    for pk, category_id, base in items.values_list("pk", "category_id", "base_price"):
        price, at, seen = paid.get(pk, base), category_id, set()
        while at in cats and at not in seen:
            seen.add(at)
            row = out.get(cats[at].slug)
            if row is not None and (row["low_price"] is None or price < row["low_price"]):
                row["low_price"] = price
            at = cats[at].parent_id
    return out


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

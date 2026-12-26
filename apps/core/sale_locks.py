"""FB-33 34d1: один порядок блокировок при продаже — акции → товары → варианты (→ партии).

Покупка, отмена, правка позиции и возврат двигают одни и те же строки: лимит акции и остаток. Брали
их каждый в своём порядке, и встречные транзакции ждали друг друга — Postgres обрывал одну из них
(`deadlock detected`), покупатель или владелец получал 500. Путь, который двигает больше одной
такой строки, сначала берёт ВСЕ свои строки здесь, одним вызовом, и только потом пишет.

Правила:
- вызывать внутри транзакции и до первого списания; второй вызов в той же транзакции — только за уже
  взятыми строками, новые нарушили бы порядок;
- строка сделки (заказ, резерв) — раньше: её берёт FSM, и берёт только сама сделка;
- вокруг товаров порядок такой (34d2): номер (`StayUnit`) → акции → складские опции (`Extra`) →
  товары → варианты → партии → промокод; для опций — `option_trackers.lock_options`;
- партии отдельно не запираем: их двигают, держа строку их товара или варианта;
- `FOR NO KEY UPDATE`: вставка со ссылкой на товар (позиция заказа, движение склада) такую строку не
  ждёт. Обычный `select_for_update()` по той же строке усилил бы её до `FOR UPDATE` — на этих путях
  везде `no_key=True`.
"""

from __future__ import annotations


def _pk(obj):
    return getattr(obj, "pk", obj)


def lock_for_sale(promo_ids=(), targets=()) -> None:
    """Взять строки продажи под блокировку в общем порядке.

    promo_ids — акции, чей лимит двигаем. Без лимита акция не списывается и не запирается: иначе
    все заказы магазина с общей скидкой ждали бы друг друга.
    targets — пары (товар, вариант), объекты или ключи; остаток ведёт вариант, если он есть. Пустые
    (свободная строка, набор) пропускаются. Мягко удалённые запираются тоже: старый заказ и движение
    склада на них ссылаются.
    """
    from apps.catalog.models import Product, ProductVariant
    from apps.promotions.models import Promotion

    products, variants = set(), set()
    for product, variant in targets:
        if variant is not None:
            variants.add(_pk(variant))
        elif product is not None:
            products.add(_pk(product))
    limited = Promotion.all_objects.filter(available_quantity__isnull=False)
    for rows, pks in (
        (limited, set(promo_ids)),
        (Product.all_objects.all(), products),
        (ProductVariant.objects.all(), variants),
    ):
        if pks:
            # Порядок — по ключу и одним запросом: сортировка идёт до взятия строк
            list(
                rows.filter(pk__in=pks)
                .order_by("pk")
                .select_for_update(no_key=True)
                .values_list("pk", flat=True)
            )


def update_in_order(rows, **values) -> int:
    """Массовый `UPDATE` товаров — в том же порядке, что продажа (34-CR).

    Сам `UPDATE` берёт строки в порядке таблицы и встречался с корзиной. → сколько строк записано."""
    from django.db import transaction

    with transaction.atomic():
        pks = rows.order_by("pk").select_for_update(no_key=True).values_list("pk", flat=True)
        return rows.model._base_manager.filter(pk__in=list(pks)).update(**values)

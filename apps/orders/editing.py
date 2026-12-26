"""SH группа B (фидбэк владельца 2026-08-20): правка ЗАКАЗА из кабинета.

План — `docs/sh-order-wave-plan-2026-08-20.md §3`. Решение владельца: править
можно ЛЮБОЙ незакрытый заказ, а склад и леджер пересчитываются ТЕМ ЖЕ движком,
что создание и отмена, — иначе счётчик разойдётся с леджером (класс дефекта T1).

Инварианты модуля:

* Остаток и леджер двигаются в ОДНОЙ atomic (правило UD3-2): либо и то и другое,
  либо ничего. Нехватка остатка → `OutOfStock`, правка не применяется.
* Движения правки пишутся БЕЗ `source_ref` (ручные): дедуп по (source, ref, kind)
  съел бы второе одинаковое изменение количества, а оно законно.
* Терминальный заказ (отменён/возвращён) НЕ правится: его остаток уже возвращён
  FSM, и повторное движение задвоило бы склад.
* Итог заказа всегда пересчитывается одним хелпером `recalc_total` — той же
  формулой, что `create_order` (позиции − скидка + доставка).
"""

from decimal import Decimal

from django.db import transaction
from django.utils.translation import gettext as _

from apps.core import status_registry
from apps.core.sale_locks import lock_for_sale

from . import preorder
from .models import Order, OrderItem
from .services import OutOfStock


class OrderLocked(Exception):
    """Заказ закрыт (терминальный статус) — правка запрещена."""


def is_editable(order, tenant=None) -> bool:
    """Правим всё, что не в терминальной стадии (реестр статусов — с учётом
    кастомных статусов владельца SM-3)."""
    d = status_registry.resolve("order", order.status, tenant)
    return not (d is not None and d.stage == "terminal")


def _require_editable(order, tenant=None):
    # SEC-D4 (ревью волны 1, M4): заказ блокируется ПЕРВЫМ и статус читается из БД —
    # тот же порядок, что у OrderSM.apply (заказ → товар). Иначе правка количества и
    # одновременная отмена брали замки в разном порядке; заодно правка не проходит по
    # заказу, который только что закрыли в другой вкладке.
    if order.pk is not None and transaction.get_connection().in_atomic_block:
        from .models import Order

        if Order.objects.select_for_update().filter(pk=order.pk).exists():
            order.refresh_from_db(fields=["status"])
    if not is_editable(order, tenant):
        raise OrderLocked(_("Ein abgeschlossener Auftrag kann nicht mehr geändert werden."))


def _tracked_row(product, variant):
    """Строка учёта под блокировкой: вариант важнее товара; None — без учёта."""
    from apps.catalog.models import Product, ProductVariant

    if variant is not None:
        row = ProductVariant.objects.select_for_update(no_key=True).get(pk=variant.pk)
    elif product is not None:
        row = Product.objects.select_for_update(no_key=True).get(pk=product.pk)
    else:
        return None
    return row if row.stock_quantity is not None else None


def _move_stock(*, product, variant, delta, order, title):
    """Сдвинуть остаток на `delta` (+вернуть / −списать) и записать в леджер.

    Вызывать ВНУТРИ atomic. delta<0 при нехватке → OutOfStock (правка откатится).
    """
    if not delta or product is None:
        return
    from apps.inventory.services import consume_fefo, has_lots, record_movement, restore_fefo

    row = _tracked_row(product, variant)
    if row is None:
        return  # товар без учёта остатка
    if delta < 0 and row.stock_quantity < -delta:
        raise OutOfStock(title=title, available=row.stock_quantity)
    row.stock_quantity += delta
    row.save(update_fields=["stock_quantity", "updated_at"])
    record_movement(
        product=product,
        variant=variant,
        kind="return" if delta > 0 else "sale",
        delta=delta,
        source="order_edit",
        source_ref="",  # ручная правка: дедуп по ref съел бы законный повтор
        note=order.reference_code,
    )
    # Склад-2 E1.5: партии следуют за остатком (no-op у товаров без партий).
    if has_lots(product, variant):
        if delta > 0:
            restore_fefo(product, variant, qty=delta)
        else:
            consume_fefo(product, variant, qty=-delta)


def recalc_total(order) -> Decimal:
    """Итог = позиции − скидка + доставка (формула create_order, один источник)."""
    items = sum((i.line_total for i in order.items.all()), Decimal("0"))
    shipping = Decimal(order.shipping_cents) / 100 if order.is_delivery else Decimal("0")
    total = items - Decimal(order.discount_cents) / 100 + shipping
    order.total = max(total, Decimal("0"))
    order.save(update_fields=["total", "updated_at"])
    return order.total


def _item_promo_id(item) -> str:
    """SF-4b: id акции из промо-маркера позиции ({"promo": id} в modifiers)."""
    for mod in item.modifiers or []:
        if isinstance(mod, dict) and mod.get("promo"):
            return str(mod["promo"])
    return ""


def _move_promo_limit(item, delta: int) -> None:
    """SF-4b: зеркало склада для лимита кампании — правка промо-строки двигает
    и его (раньше уменьшение/удаление НЕ возвращало лимит, а последующая
    отмена уже не находила строку — двойная потеря; увеличение раздавало
    промо-цену сверх лимита). delta > 0 = вернуть, delta < 0 = дозабрать
    (conditional UPDATE; исчерпан → промо-OutOfStock, вьюха покажет ошибку)."""
    promo_id = _item_promo_id(item)
    if not promo_id or delta == 0:
        return
    from apps.promotions.models import Promotion
    from apps.promotions.price_layer import claim_units, return_units

    if delta > 0:
        return_units(promo_id, delta)
        return
    promo = Promotion.objects.filter(pk=promo_id).first()
    if promo is not None:
        claim_units(promo, -delta)


@transaction.atomic
def set_item_qty(order, item_pk, qty: int, tenant=None):
    """Изменить количество позиции (0 = удалить). Склад двигается на разницу;
    промо-строка двигает и лимит кампании (SF-4b, та же atomic)."""
    _require_editable(order, tenant)
    item = order.items.select_related("product", "variant", "promotion").get(pk=item_pk)
    qty = max(int(qty), 0)
    # KA-12 PR-3: строка количественной акции («3 für 2» и т.п.) — часть разбивки; правка
    # её количества сломала бы соотношение (бесплатные штуки × N). Удалить можно.
    from apps.promotions import gifts

    if qty and item.promotion is not None and gifts.is_gift(item.promotion) and qty != item.qty:
        # KA-12 PR-4: подарок — ровно одна штука за 0 €; размножить его правкой нельзя.
        raise OrderLocked(_("Das Geschenk ist genau ein Stück — es kann nur entfernt werden."))
    if qty and item.promotion is not None and item.promotion.price_condition:
        raise OrderLocked(
            _("Diese Position gehört zu einer Mengenaktion – bitte entfernen und neu hinzufügen.")
        )
    delta = item.qty - qty  # положительная разница = возвращаем на склад
    if delta:  # 34d1: сначала акция, потом товар — как покупка
        promo_id = _item_promo_id(item)
        lock_for_sale([promo_id] if promo_id else [], [(item.product_id, item.variant_id)])
    _move_stock(
        product=item.product,
        variant=item.variant,
        delta=delta,
        order=order,
        title=item.title_snapshot,
    )
    _move_promo_limit(item, delta)
    if qty:
        item.qty = qty
        item.save(update_fields=["qty", "updated_at"])
    else:
        item.delete()
    return recalc_total(order)


def _vat_kwargs(product, vat_rate):
    """Ставка позиции: из товара, иначе переданная явно, иначе дефолт модели."""
    if product is not None:
        return {"vat_rate": product.vat_rate}
    if vat_rate is not None:
        return {"vat_rate": vat_rate}
    return {}


def tier_mismatch(order, changed) -> list[str]:
    """FB-34 D6: товары, чья скидка от количества не соответствует нынешнему числу штук.
    ``changed`` — pk товаров, у которых владелец изменил количество: остальные строки верны
    как проданы (ступень могли завести позже, подарок и предложение — без скидки).

    Цена стоящей строки — снимок, правка количества её не меняет; владелец должен узнать."""
    from apps.catalog import quantity_price
    from apps.orders.services import _tier_label

    items = [i for i in order.items.select_related("product") if i.product_id in changed]
    out = []
    for i in items:
        if i.promotion_id or (i.list_price is not None and not i.is_quantity_discount):
            continue
        tier = quantity_price.tier_for(i.product, _units_of(order, i.product))
        had = i.promo_label if i.is_quantity_discount else ""
        if had != (_tier_label(tier) if tier else "") and i.title_snapshot not in out:
            out.append(i.title_snapshot)
    return out


def _units_of(order, product) -> int:
    """Купленные штуки товара в заказе; подарок в пороге скидки не участвует, как и в корзине."""
    from apps.promotions.gifts import is_gift

    rows = order.items.filter(product=product).select_related("promotion")
    return sum(i.returnable_qty for i in rows if not (i.promotion and is_gift(i.promotion)))


def _active_price_for(order, product, variant, qty):
    """Р-8 (решение владельца): кабинетное «Position hinzufügen» продаёт по
    ДЕЙСТВУЮЩЕЙ акции и двигает её лимит — как корзина (SF-4b). FB-34 D6: и по скидке
    товара от количества — штуки, уже стоящие в заказе, считаются; цены прежних строк
    остаются снимком. Действует выгоднейшая из них; акции с условием («2. Stück −50 %»)
    кабинет, как и раньше, не применяет — их разбивка строки правкой не поддержана.

    Возвращает (цена, акция, подпись скидки) либо (None, None, ""): скидки нет, вариант со
    своей ценой, исчерпанный лимит — продаём по листовой, а не роняем форму владельца.
    """
    from apps.orders.services import _promo_title, _tier_label
    from apps.promotions.line_price import line_price
    from apps.promotions.price_layer import claim_units, product_promo_map
    from apps.promotions.services import OutOfStock

    units = qty + _units_of(order, product)
    promo = product_promo_map({product.pk}).get(product.pk)
    ln = line_price(product, variant, qty, units=units, promo=promo)
    if ln.promo is not None:
        try:
            claim_units(ln.promo, qty)
        except OutOfStock:
            ln = line_price(product, variant, qty, units=units)
    if ln.promo is None and ln.tier is None:
        return None, None, ""
    label = _tier_label(ln.tier) if ln.tier else _promo_title(ln.promo)
    return ln.parts[0][1], ln.promo, label


# ВНИМАНИЕ: декоратор относится к `add_item`. Хелпер, вставленный между
# декоратором и функцией, забирает его себе — ровно так `add_item` осталась без
# транзакции, и добавление товара с учётом остатка падало 500-й
# (`select_for_update` вне транзакции). Тем же способом однажды была потеряна
# авторизация вьюхи (build-log 2026-08-01) — новые хелперы ставим ВЫШЕ.
@transaction.atomic
def add_item(
    order,
    *,
    product=None,
    variant=None,
    qty=1,
    title="",
    unit_price=None,
    tenant=None,
    vat_rate=None,
):
    """Добавить позицию: товар/вариант из каталога или свободную строку.

    Свободная строка (product=None) склад не трогает — как `custom_lines`
    в `create_order` (LS-3). VAT-2: у свободной строки ставку можно передать
    явно (услуга из пикера несёт свою ставку), иначе остаётся дефолт модели."""
    _require_editable(order, tenant)
    qty = max(int(qty), 1)
    list_price = None
    promo, promo_label = None, ""
    if product is not None:
        base = variant.price_value if variant is not None else product.base_price
        price = Decimal(str(unit_price)) if unit_price is not None else Decimal(str(base))
        # Р-8: своя цена владельца сильнее акции (осознанный ввод); без неё —
        # действующая акция и её лимит (SH-22 снимок листовой цены).
        if unit_price is None:
            promo_price, promo, promo_label = _active_price_for(order, product, variant, qty)
            if promo_price is not None:
                list_price, price = price, promo_price
        label = variant.label if variant is not None else ""
        name = title or (f"{product} · {label}" if label else str(product))
        sku = (variant.sku if variant is not None and variant.sku else product.sku) or ""
    else:
        if not title or unit_price is None:
            raise ValueError("free line needs title and price")
        price, label, name, sku = Decimal(str(unit_price)), "", title, ""
    _move_stock(product=product, variant=variant, delta=-qty, order=order, title=name)
    OrderItem.objects.create(
        order=order,
        product=product,
        variant=variant,
        variant_label=label,
        sku=sku,
        qty=qty,
        unit_price=price,
        title_snapshot=str(name)[:200],
        # SH-4: снимок ставки НДС — как в create_order. VAT-2: ставка товара
        # выигрывает у переданной, свободная строка берёт переданную (услуга),
        # иначе остаётся дефолт модели.
        **_vat_kwargs(product, vat_rate),
        # ERP-1: EK-снимок добавленной строки — тот же, что при создании заказа.
        cost_price=(
            variant.cost_value
            if variant is not None
            else (product.cost_price if product is not None else None)
        ),
        # SH-22: снимок скидки акции + маркер {"promo": id} — по нему отмена
        # заказа и правка количества возвращают лимит кампании (SF-4b).
        list_price=list_price,
        promotion=promo,
        promo_label=promo_label,
        modifiers=([{"promo": str(promo.pk), "label": "Aktion"}] if promo is not None else []),
    )
    wanted = preorder.need([product], sold_out=False) if product is not None else None
    if wanted is not None and wanted.lead:  # FB-34.12: владельцу не запрещаем, день — называем
        order.ready_from = max(filter(None, [order.ready_from, wanted.first_day()]))
        order.save(update_fields=["ready_from", "updated_at"])
    return recalc_total(order)


@transaction.atomic
def set_discount(order, *, cents: int, note: str = "", tenant=None, allow_closed=False):
    """Скидка владельца на заказ (в центах). Промокод не трогаем: `voucher_code`
    остаётся снимком того, что применил клиент.

    KA-12 B2-4b: `allow_closed` — Minderung у выданного заказа меняет только цену
    (склад и позиции не трогаются), поэтому проверка «можно править» не нужна."""
    if not allow_closed:
        _require_editable(order, tenant)
    from apps.core.deal_discount import certificate_locked

    if certificate_locked(order, max(int(cents), 0)):
        # KA-12 E1.8: сертификат читается из discount_cents — правка сдвинула бы оплату
        raise OrderLocked(_("Mit Gutschein bezahlt: Der Rabatt kann nicht mehr geändert werden."))
    order.discount_cents = max(int(cents), 0)
    if note:
        order.voucher_code = note[:12]
    order.save(update_fields=["discount_cents", "voucher_code", "updated_at"])
    return recalc_total(order)


@transaction.atomic
def update_delivery(order, *, fulfillment=None, address=None, shipping_cents=None, tenant=None):
    """Правка доставки: способ получения, адрес, стоимость."""
    _require_editable(order, tenant)
    fields = ["updated_at"]
    if fulfillment in (Order.FULFILLMENT_PICKUP, Order.FULFILLMENT_DELIVERY):
        if fulfillment != order.fulfillment:
            # SHP-2 (ревью): снимок способа описывает ПРЕЖНИЙ способ — при смене
            # «доставка ⇄ самовывоз» он лгал бы («Versand mit DHL» и ссылка отслеживания).
            for name in (
                "shipping_method_id",
                "shipping_kind",
                "shipping_carrier",
                "shipping_service",
                "shipping_label",
                "pickup_point_type",
                "pickup_point_ref",
                "pickup_point_postnummer",
            ):
                setattr(order, name, "")
                fields.append(name)
        order.fulfillment = fulfillment
        fields.append("fulfillment")
    if address is not None:
        order.shipping_address = address.strip()[:1000]
        fields.append("shipping_address")
    if shipping_cents is not None:
        order.shipping_cents = max(int(shipping_cents), 0)
        fields.append("shipping_cents")
    order.save(update_fields=fields)
    return recalc_total(order)


def update_customer(order, *, name="", email="", phone=""):
    """Правка контакта клиента с карточки заказа (SH-5, паттерн QF-4 у заявки).

    Пишем в СУЩЕСТВУЮЩЕГО клиента: заказ и его история остаются связаны с тем же
    контактом (в CRM это тот же человек, а не дубль)."""
    customer = order.customer
    fields = []
    for attr, value in (("name", name), ("email", email), ("phone", phone)):
        value = (value or "").strip()
        if value and getattr(customer, attr, None) != value:
            setattr(customer, attr, value)
            fields.append(attr)
    if fields:
        customer.save(update_fields=fields + ["updated_at"])
    return customer

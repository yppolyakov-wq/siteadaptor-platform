"""KA-12 WR-7 (E3.10): производственный список дня — Σ штук по товару/варианту/набору."""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.db.models import Case, CharField, Count, F, Max, Q, Sum, Value, When
from django.utils import timezone

from .models import Order, OrderItem

OPEN_STATUSES = (Order.STATUS_NEW, Order.STATUS_CONFIRMED)
DONE_STATUSES = (Order.STATUS_READY,)
#: надписей заказов без времени на странице
MAX_TEXTS = 100


@dataclass
class Row:
    name: str
    variant_label: str
    sku: str
    todo: int
    done: int
    orders: int
    texts: list = field(default_factory=list)  # FB-34.14: надписи — под своим товаром

    @property
    def total(self) -> int:
        return self.todo + self.done


def _name(obj, snapshot: str = "") -> str:
    """Имя на языке кабинета: товар — `name_text` (JSON по локалям), набор — оверлей;
    удалённый совсем — снимок названия из позиции заказа."""
    if obj is None:
        return snapshot or "—"
    if hasattr(obj, "name_text"):
        return obj.name_text or "—"
    return obj.name_localized() or "—"


def production_list(day) -> list[Row]:
    """Позиции заказов с выдачей в `day` (локальная дата), по убыванию «zu produzieren»."""
    from apps.catalog.models import Combo, Product

    start, end = day_bounds(day)
    lines = OrderItem.objects.filter(
        # Полуоткрытый диапазон по локальным полуночам (ревью WR-7): без каста
        # колонки к дате — индексируемо, и сутки перехода на летнее время верной длины.
        order__pickup_slot__gte=start,
        order__pickup_slot__lt=end,
        order__status__in=OPEN_STATUSES + DONE_STATUSES,
    )
    texts: dict = {}
    for item in (
        lines.exclude(inscription="")
        .select_related("order")
        .order_by("order__pickup_slot", "order__created_at", "pk")
    ):
        key = (item.product_id, item.combo_id, item.variant_label)
        texts.setdefault(key, []).append(item)
    agg = (
        # Строка без товара и набора (упаковка, свободная сборка, позиция сметы) — по своему названию.
        lines.annotate(
            own_name=Case(
                When(product_id=None, combo_id=None, then=F("title_snapshot")),
                default=Value(""),
                output_field=CharField(),
            )
        )
        .values("product_id", "combo_id", "variant_label", "own_name")
        .annotate(
            sku=Max("sku"),
            snapshot=Max("title_snapshot"),
            todo=Sum("qty", filter=Q(order__status__in=OPEN_STATUSES), default=0),
            done=Sum("qty", filter=Q(order__status__in=DONE_STATUSES), default=0),
            orders=Count("order_id", distinct=True),
        )
        .order_by()
    )
    agg = list(agg)
    # all_objects: открытые заказы на товар, удалённый из каталога, остаются с именем.
    products = Product.all_objects.in_bulk({a["product_id"] for a in agg if a["product_id"]})
    combos = Combo.all_objects.in_bulk({a["combo_id"] for a in agg if a["combo_id"]})
    rows = [
        Row(
            name=_name(
                combos.get(a["combo_id"]) if a["combo_id"] else products.get(a["product_id"]),
                a["snapshot"] or "",
            ),
            variant_label=a["variant_label"],
            sku=a["sku"],
            todo=a["todo"],
            done=a["done"],
            orders=a["orders"],
            texts=texts.get((a["product_id"], a["combo_id"], a["variant_label"]), []),
        )
        for a in agg
    ]
    rows.sort(key=lambda r: (-r.todo, r.name.lower(), r.variant_label))
    return rows


def day_bounds(day: datetime.date):
    """Локальные полуночи `day` и следующего дня (aware)."""
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min), tz)
    end = timezone.make_aware(
        datetime.datetime.combine(day + datetime.timedelta(days=1), datetime.time.min), tz
    )
    return start, end


def unscheduled_texts() -> tuple[list, int]:
    """FB-34.14: (позиции с надписью в открытых заказах без времени выдачи, сколько не вошло).
    В список дня доставка не попадает, но торт без текста испечь нельзя. Запрос цены — не заказ."""
    items = (
        OrderItem.objects.filter(order__status__in=OPEN_STATUSES, order__pickup_slot__isnull=True)
        .exclude(inscription="")
        .exclude(order__source_channel="quote")
        .select_related("order")
        .order_by(F("order__ready_from").asc(nulls_first=True), "order__created_at", "pk")
    )
    shown = list(items[: MAX_TEXTS + 1])
    more = items.count() - MAX_TEXTS if len(shown) > MAX_TEXTS else 0
    return shown[:MAX_TEXTS], more


def unscheduled_open_orders() -> int:
    """Открытые заказы без времени выдачи — в список дня не попали (подсказка владельцу)."""
    return Order.objects.filter(status__in=OPEN_STATUSES, pickup_slot__isnull=True).count()

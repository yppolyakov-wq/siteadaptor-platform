"""FB-34.46.1: тарелки к брони стола — дизайн кафе «Frühstückstisch».

Гость накрывает стол: у каждого своя тарелка, в середине — общее. Это **пожелание**, не заказ: денег,
склада и НДС нет, владелец получает список текстом в примечании брони (`Booking.note`). Здесь — что
можно поставить, разбор полей формы, сумма и немецкий текст. Ничего не пишем и ничего не снимаем
молча: снятое и причина — в `Table.lost`."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from django.utils import translation
from django.utils.translation import gettext as _

from .table_wishes import NOTE_MAX

#: «Gang» товара: своя тарелка или общее в середину стола (поле товара «Gang»)
PLATE_COURSES = ("hauptgang",)
MIDDLE_COURSES = ("beilage", "getraenk")
MAX_SEATS = 12
NAME_MAX = 40
#: столько товаров предлагаем на странице стола (каждого вида)
OFFER_MAX = 40
#: до этого режем имя и название, если примечание не помещается; замены («glutenfrei») — никогда
SHORT_NAME, SHORT_DISH = 14, 34
MIDDLE_LINE_MAX = 200
#: первая строка списка: по ней подтверждение узнаёт, что тарелки ушли к владельцу
HEAD = "Frühstück: "


@dataclass
class Seat:
    n: int
    name: str = ""
    product: object = None
    options: list = field(default_factory=list)
    price: Decimal = Decimal("0")


@dataclass
class Table:
    seats: list  # места по числу гостей
    spare: list  # места сверх него: гостей стало меньше, тарелка ждёт
    middle: list
    lost: list  # [(номер места или 0, что снято, почему)]

    @property
    def filled(self) -> list:
        return [s for s in self.seats if s.product]

    @property
    def total(self) -> Decimal:
        return sum(
            (s.price for s in self.filled), sum((price_of(p) for p in self.middle), Decimal("0"))
        )

    @property
    def empty(self) -> bool:
        return not self.filled and not self.middle


def price_of(product) -> Decimal:
    """Цена, которую показывает карточка: акция (`attach_promos`) или обычная."""
    promo = getattr(product, "promo_price", None)
    return Decimal(str(promo if promo is not None else product.base_price or 0))


def why_not(product, day) -> str:
    """Почему товар нельзя поставить на стол в этот день; "" — можно. Сверяем с днём брони, а не с
    сегодняшним: «heute ausverkauft» воскресенью не мешает."""
    if not product.available_on(day):
        return _("an diesem Tag nicht auf der Karte")
    until = product.sold_out_until
    stock = product.stock_quantity
    if until and until >= day or stock is not None and stock <= 0:
        return _("ausverkauft")
    return ""


def offer(courses) -> list:
    """Товары для стола с ценой акции. С вариантами и «nur auf Anfrage» не берём: у них нет одной
    цены на тарелку."""
    from apps.catalog.prefetch import prefetch_cards
    from apps.promotions.price_layer import attach_promos

    products = prefetch_cards(_items(courses)[:OFFER_MAX])
    attach_promos(products)
    for p in products:
        p.fr_price = price_of(p)
    return products


def _items(courses):
    from django.db.models import F

    from apps.catalog.models import Product

    return (
        Product.objects.filter(is_active=True, course__in=courses)
        .exclude(primary_action="request")
        .exclude(pk__in=_with_variants())
        .select_related("category")
        .order_by(F("category__sort_order").asc(nulls_last=True), "-is_featured", "name__de", "pk")
    )


def offered(product) -> bool:
    """Стоит ли эта тарелка в списке страницы стола."""
    return product.pk in list(_items(PLATE_COURSES).values_list("pk", flat=True)[:OFFER_MAX])


def _with_variants():
    from apps.catalog.models import ProductVariant

    return ProductVariant.objects.filter(is_active=True).values("product_id")


def start_options(product) -> list:
    """Первые опции обязательных групп: тарелка готова сразу, замены гость видит и меняет."""
    picked = []
    for group in product.modifier_groups_active:
        picked += list(group.active_options)[: group.min_select]
    return picked


def clean_name(raw) -> str:
    """Имя у тарелки: одна строка без управляющих знаков, скобок и двоеточий — они наши."""
    return re.sub(r"[\s\x00-\x1f\x7f():]+", " ", str(raw or "")).strip()[:NAME_MAX].strip()


def sent(data) -> bool:
    """В форме есть стол с тарелками (поля `t1…`, `mitte`)."""
    return any(data.get(f"t{n}") for n in range(1, MAX_SEATS + 1)) or bool(data.getlist("mitte"))


def read(data, party: int, day, plates, middles) -> Table:
    """Стол из полей формы: `t<n>` — товар, `o<n>` — замены через запятую, `n<n>` — имя, `mitte`."""
    from apps.catalog.modifiers import options_delta, options_from_ids, validate_selection

    by_pk = {str(p.pk): p for p in plates}
    table = Table([], [], [], [])
    for n in range(1, MAX_SEATS + 1):
        seat = Seat(n, clean_name(data.get(f"n{n}")))
        here = n <= party
        raw = (data.get(f"t{n}") or "").strip()
        product = by_pk.get(raw)
        if raw and product is None and here:
            table.lost.append((n, "", _("gibt es nicht mehr")))
        if product is not None:
            reason = why_not(product, day)
            if reason and here:
                table.lost.append((n, str(product), reason))
            elif not reason:
                ids = [i for i in (data.get(f"o{n}") or "").split(",") if i]
                options, error = validate_selection(product, ids)
                if error or len(options) != len(set(ids)):
                    options = options_from_ids(product, ids)
                    if validate_selection(product, [o.pk for o in options])[1]:
                        options = start_options(product)
                    if ids and here:
                        table.lost.append((n, str(product), _("eine Auswahl gibt es nicht mehr")))
                seat.product, seat.options = product, options
                seat.price = price_of(product) + options_delta(options)
        (table.seats if here else table.spare).append(seat)
    known = {str(p.pk): p for p in middles}
    asked = list(dict.fromkeys(data.getlist("mitte")))
    if any(raw not in known for raw in asked):  # одной фразой, сколько бы их ни пришло
        table.lost.append((0, "", _("gibt es nicht mehr")))
    for product in (known[raw] for raw in asked if raw in known):
        reason = why_not(product, day)
        if reason:
            table.lost.append((0, str(product), reason))
        else:
            table.middle.append(product)
    return table


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def note_text(table: Table, wish_line: str, own: str) -> str:
    """Примечание владельцу, по-немецки: пожелания, сколько тарелок, текст гостя, затем сами
    тарелки — «Tagesplan» показывает только начало. Не помещается — короче имена и названия, но не
    замены: «glutenfrei» владелец обязан увидеть. Текст гостя — с подписью и отступом, чтобы его
    строки не сошли за наши."""
    with translation.override("de"):
        head = f"{HEAD}{len(table.filled)} Teller, {len(table.middle)} in die Mitte"
        own = "\n  ".join(line.strip() for line in own.strip().splitlines())
        top = [part for part in (wish_line, head, own and f"Nachricht: {own}") if part]
        full = "\n".join([*top, *_rows(table, NOTE_MAX, NOTE_MAX, NOTE_MAX)])
        if len(full) <= NOTE_MAX:
            return full
        return "\n".join([*top, *_rows(table, SHORT_NAME, SHORT_DISH, MIDDLE_LINE_MAX)])


def _rows(table: Table, name_max: int, dish_max: int, middle_max: int) -> list:
    """Строки тарелок и общего, по-немецки (язык ставит `note_text`)."""
    rows = []
    for seat in table.seats:
        who = f"Teller {seat.n}" + (f" ({_cut(seat.name, name_max)})" if seat.name else "")
        what = "noch offen"
        if seat.product:
            extra = ", ".join(o.label for o in seat.options)
            what = _cut(str(seat.product), dish_max) + (f" ({extra})" if extra else "")
        rows.append(f"{who}: {what}")
    if table.middle:
        rows.append(_cut("Mitte: " + ", ".join(str(p) for p in table.middle), middle_max))
    return [re.sub(r"\s+", " ", row) for row in rows]


def told(note: str) -> bool:
    """Ушёл ли владельцу список тарелок (для подтверждения гостю)."""
    return bool(re.search(rf"(?m)^{HEAD}\d+ Teller", note or ""))

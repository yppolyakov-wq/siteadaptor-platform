"""MX-2e: enforcement трекеров опций — пул и склад (план mx-followups-plan-2026-08-21.md).

§5b стратегии: опция = цена + трекер. MX-2 завёл виды трекеров информативно;
этот слайс делает их ЧЕСТНЫМИ:

- `pool` — у опции собственный пул (`Extra.pool_size`, «8 прокатных мотоциклов»):
  продажа проверяет занятость пула в окне ИСПОЛНЕНИЯ сделки и отказывает при
  переполнении (PoolFull). Сериализация — `select_for_update` строки Extra
  (тот же приём, что anti-oversell ресурса/юнита). Занятость считается сканом
  активных сделок ТРЁХ kind (stay/ticket/booking) со строкой этой опции в
  снимке — SME-объёмы, JSON-поля; отменённые отфильтрованы реестром статусов
  (кастом-cancel тоже).
- `stock` — опция расходует Вещь (`Extra.product`): движение
  `source="option", source_ref="<kind>:<deal_pk>:<extra_pk>"` пишется ПЕРВЫМ
  (идемпотентность (source, source_ref, kind) — даром), счётчик двигается
  только если движение реально создано; нехватка → OptionOutOfStock (общий
  принцип anti-oversell: продажа при нехватке отказывает). Возврат при отмене
  зеркален и переживает двойной вызов (builtin-хук FSM + зеркало кастом-статусов).

v2 (вторая отмашка «Делай»): qty = consume_qty × ночи (stay+per_night — как
деньги снимка); партии FEFO гасятся/доливаются при включённых партиях (зеркало
orders); возврат читает |delta| sale-движения — точный qty, переживает смену
конфига опции после продажи. Изменение ДАТ брони расход не пере-списывает
(продано — учтено; объявленное ограничение плана).
"""

from datetime import timedelta

from django.apps import apps as django_apps
from django.db import transaction
from django.db.models import F

from apps.core.sale_locks import lock_for_sale


class PoolFull(Exception):
    """Пул опции исчерпан в окне исполнения сделки."""

    def __init__(self, label, available=0):
        self.label = label
        self.available = max(0, available)
        super().__init__(label)


class OptionOutOfStock(Exception):
    """Складская Вещь опции закончилась."""

    def __init__(self, label):
        self.label = label
        super().__init__(label)


def _snap_option_ids(snap):
    return {str(e.get("id")) for e in (snap or []) if isinstance(e, dict) and e.get("id")}


def window_for(kind: str, deal) -> tuple:
    """Окно ИСПОЛНЕНИЯ сделки (date_from, date_to), обе даты включительно.

    stay — ночи (departure сам по себе не занимает: выезд утром);
    ticket — дни события; booking — день слота."""
    if kind == "stay":
        return deal.arrival, deal.departure - timedelta(days=1)
    if kind == "ticket":
        start = deal.event.starts_at.date()
        end = deal.event.ends_at.date() if deal.event.ends_at else start
        return start, end
    if kind == "booking":
        day = deal.start.date()
        return day, day
    raise ValueError(f"no execution window for kind {kind!r}")


def _cancelled(kind):
    from django.db import connection

    from apps.core import status_registry

    tenant = getattr(connection, "tenant", None)
    return status_registry.cancelled_statuses_for(kind, tenant)


def pool_usage(extra, date_from, date_to, *, exclude=None) -> int:
    """Сколько единиц пула опции занято активными сделками, чьё окно исполнения
    пересекает [date_from, date_to]. exclude=(kind, pk) — не считать саму сделку
    (правка состава). Одна сделка = одна единица пула (v1)."""
    eid = str(extra.pk)
    used = 0

    def _overlaps(a_from, a_to):
        return a_from <= date_to and a_to >= date_from

    StayBooking = django_apps.get_model("stays", "StayBooking")
    for b in (
        StayBooking.objects.filter(arrival__lte=date_to, departure__gt=date_from)
        .exclude(status__in=_cancelled("stay"))
        .exclude(extras=[])
        .only("id", "arrival", "departure", "extras")
    ):
        if exclude == ("stay", str(b.pk)):
            continue
        if eid in _snap_option_ids(b.extras):
            used += 1

    Ticket = django_apps.get_model("events", "Ticket")
    for t in (
        Ticket.objects.select_related("event")
        .exclude(status__in=_cancelled("ticket"))
        .exclude(extras=[])
        .filter(event__starts_at__date__lte=date_to)
        .only("id", "extras", "event__starts_at", "event__ends_at")
    ):
        if exclude == ("ticket", str(t.pk)):
            continue
        t_from, t_to = window_for("ticket", t)
        if _overlaps(t_from, t_to) and eid in _snap_option_ids(t.extras):
            used += 1

    Booking = django_apps.get_model("booking", "Booking")
    for b in (
        Booking.objects.filter(start__date__gte=date_from, start__date__lte=date_to)
        .exclude(status__in=_cancelled("booking"))
        .exclude(extras=[])
        .only("id", "start", "extras")
    ):
        if exclude == ("booking", str(b.pk)):
            continue
        if eid in _snap_option_ids(b.extras):
            used += 1

    return used


def _movement_ref(kind, deal, extra_id, turn=1) -> str:
    """Ключ идемпотентности движения опции. Составной "<kind>:<deal>:<extra>" из
    двух UUID не влезает в varchar(64) source_ref → детерминированный md5 (32).

    34-CR: `turn` — который раз опцию продают ЭТОЙ сделке. Убрали и добавили снова — это новое
    списание; под прежним ключом оно считалось повтором, и опция уходила без списания."""
    import hashlib

    ref = hashlib.md5(f"option:{kind}:{deal.pk}:{extra_id}".encode()).hexdigest()
    return ref if turn == 1 else f"{ref}:{turn}"


def _turns(kind, deal, option_ids) -> tuple[list, dict]:
    """Движения опций сделки по разам продажи → (непогашенные продажи, свободные ключи).

    Непогашенная — продажа без возврата под тем же ключом. Свободный ключ (опция → ключ) есть
    только у опции, которая сейчас не списана: им и пойдёт следующая продажа."""
    from apps.inventory.models import StockMovement

    unreturned, free = [], {}
    refs = {_movement_ref(kind, deal, pk): pk for pk in option_ids}
    turn = 1
    while refs:
        moves = {}
        for move in StockMovement.objects.filter(source="option", source_ref__in=refs):
            moves[move.source_ref, move.kind] = move
        returned = []
        for ref, pk in refs.items():
            if (ref, "sale") not in moves:
                free[pk] = ref
            elif (ref, "return") in moves:
                returned.append(pk)
            else:
                unreturned.append(moves[ref, "sale"])
        turn += 1
        refs = {_movement_ref(kind, deal, pk, turn): pk for pk in returned}
    return unreturned, free


def _stock_qty(extra, kind, deal) -> int:
    """v2-рецепт: расход = consume_qty × ночи (stay+per_night — ровно как
    множатся ДЕНЬГИ снимка), иначе × 1. Минимум 1."""
    per_unit = max(1, int(getattr(extra, "consume_qty", 1) or 1))
    if kind == "stay" and extra.per_night:
        nights = (deal.departure - deal.arrival).days
        return per_unit * max(1, nights)
    return per_unit


def _commit_stock_option(extra, kind, deal):
    """Списать Вещь stock-опции: движение ПЕРВЫМ (идемпотентно), счётчик — только
    если движение создано. Нехватка учитываемого остатка → OptionOutOfStock.
    v2: qty по рецепту (consume_qty × ночи); партии FEFO гасятся в той же atomic
    (зеркало orders._reserve_stock)."""
    from apps.catalog.models import Product
    from apps.inventory.services import consume_fefo, has_lots, record_movement

    if extra.product_id is None:
        return
    qty = _stock_qty(extra, kind, deal)
    product = Product.objects.select_for_update(no_key=True).filter(pk=extra.product_id).first()
    ref = _turns(kind, deal, [str(extra.pk)])[1].get(str(extra.pk))
    if ref is None:  # уже списана этой сделкой — повторный вызов
        return
    if product is None:  # товар в архиве
        raise OptionOutOfStock(extra.label)
    if product.stock_quantity is not None and product.stock_quantity < qty:
        raise OptionOutOfStock(extra.label)
    movement = record_movement(
        product=product,
        kind="sale",
        delta=-qty,
        source="option",
        source_ref=ref,
        note=getattr(deal, "reference_code", "") or "",
    )
    if movement is not None and product.stock_quantity is not None:
        Product.objects.filter(pk=product.pk, stock_quantity__isnull=False).update(
            stock_quantity=F("stock_quantity") - qty
        )
        if has_lots(product, None):
            consume_fefo(product, None, qty=qty)


def _sold_options(kind, deal, option_ids) -> list:
    """Что списали и ещё не вернули опции сделки: [(source_ref, product_id, qty)] — по SALE-движениям.

    v2: |delta| — точный qty, переживает смену consume_qty/дат после продажи.
    UX-D D6.1 (ревью): товар — из того же движения, а не из текущей настройки опции: доп
    правится и после продаж (смена Lagerartikel/учёта/удаление допа), и возврат уходил бы
    не в тот товар или терялся вовсе."""
    sales, _free = _turns(kind, deal, option_ids)
    return [
        (sale.source_ref, sale.product_id, abs(sale.delta))
        for sale in sorted(sales, key=lambda sale: sale.created_at)
    ]


def _release_stock_option(ref, product_id, qty, deal):
    """Вернуть Вещь stock-опции по её sale-движению (`_sold_options`). Идемпотентно:
    restore-движение по тому же source_ref; дубль (None) счётчик не двигает. Без
    sale-движения возврата нет — иначе смена трекера опции после продажи несправедливо
    доливала бы склад. Товар в архиве пополняется тоже (34-CR): его остаток вернут вместе с ним."""
    from apps.catalog.models import Product
    from apps.inventory.services import has_lots, record_movement, restore_fefo

    product = Product.all_objects.filter(pk=product_id).first()
    if product is None:
        return
    movement = record_movement(
        product=product,
        kind="return",
        delta=qty,
        source="option",
        source_ref=ref,
        note=getattr(deal, "reference_code", "") or "",
    )
    if movement is not None and product.stock_quantity is not None:
        Product.all_objects.filter(pk=product.pk, stock_quantity__isnull=False).update(
            stock_quantity=F("stock_quantity") + qty
        )
        if has_lots(product, None):
            restore_fefo(product, None, qty=qty)


def _tracked_extras(option_ids):
    """Живые Extra выбранных id с непустым трекером (pool/stock). Порядок по pk —
    стабильный порядок блокировок (меньше шанс дедлока)."""
    from apps.core.models import Extra

    if not option_ids:
        return []
    return list(
        Extra.objects.filter(pk__in=list(option_ids))
        .exclude(tracker="")
        .order_by("pk")
        .select_for_update(no_key=True)
    )


def lock_options(snap, *, promo_ids=(), goods=()):
    """34d2: взять строки складских опций в общем порядке — акции, опции, товары. → живые опции
    с трекером.

    Товары — все сразу и по своему ключу: по ключу опции они шли бы вразнобой с покупкой в магазине.
    `goods` — товары, которые вызывающий двинет сверх опций (возврат убранных). Отдельно зовут те,
    кто дальше берёт промокод (`booking.book`, `stays.book_stay`): он — после товаров."""
    lock_for_sale(promo_ids)
    tracked = _tracked_extras(_snap_option_ids(snap))
    stock = [(e.product_id, None) for e in tracked if e.tracker == "stock"]
    lock_for_sale(targets=[*stock, *((pk, None) for pk in goods)])
    return tracked


def commit_options(snap, *, kind, deal):
    """Обработать трекеры опций снимка ПРИ ПРОДАЖЕ. Вызывать в той же atomic,
    что создание сделки (откат исключения откатывает всё — паттерн OutOfStock).

    pool → проверка занятости окна исполнения (PoolFull); stock → списание
    (OptionOutOfStock). Опции-надбавки и легаси-строки без id — no-op.
    Сделка к этому моменту УЖЕ создана и исключается из подсчёта сама —
    иначе off-by-one: первая же продажа считала бы себя занятостью."""
    ids = _snap_option_ids(snap)
    if not ids:
        return
    with transaction.atomic():
        tracked = lock_options(snap)
        if not tracked:
            return
        date_from, date_to = window_for(kind, deal)
        exclude = (kind, str(deal.pk))
        for extra in tracked:
            if extra.tracker == "pool" and extra.pool_size:
                used = pool_usage(extra, date_from, date_to, exclude=exclude)
                if used >= extra.pool_size:
                    raise PoolFull(extra.label, available=extra.pool_size - used)
            elif extra.tracker == "stock":
                _commit_stock_option(extra, kind, deal)


def lock_sold(*deals):
    """Товары, которые вернёт отмена нескольких сделок сразу (билет и его номер), — одним
    захватом: по сделке за раз они шли бы мимо общего порядка. `deals` — пары (вид, сделка)."""
    lock_for_sale(
        targets=[
            (product_id, None)
            for kind, deal in deals
            for _ref, product_id, _qty in _sold_options(kind, deal, _snap_option_ids(deal.extras))
        ]
    )


def release_options(kind, deal, snap=None):
    """Вернуть stock-опции при отмене сделки. Идемпотентно (двойной вызов из
    builtin-хука и зеркала кастом-статусов безопасен). Пул отдельного возврата
    не требует — занятость считается по НЕотменённым сделкам."""
    rows = snap if snap is not None else getattr(deal, "extras", None)
    ids = _snap_option_ids(rows)
    if not ids:
        return
    # UX-D D6.1 (ревью): по снимку сделки, без фильтра по текущему трекеру —
    # возвращается ровно то, что списало sale-движение (его нет — no-op).
    sold = _sold_options(kind, deal, ids)
    if not sold:
        return
    with transaction.atomic():
        lock_for_sale(targets=[(product_id, None) for _ref, product_id, _qty in sold])
        for ref, product_id, qty in sold:
            _release_stock_option(ref, product_id, qty, deal)


def sync_options(old_snap, new_snap, *, kind, deal):
    """MX-3-правка состава: убранные опции вернуть, добавленные — провести
    (с enforcement'ом). Пересечение не трогаем. Одна транзакция (34d2): отказ добавленной
    опции оставляет убранную проданной — снимок сделки ведь не изменился."""
    old_ids = _snap_option_ids(old_snap)
    new_ids = _snap_option_ids(new_snap)
    removed = [e for e in (old_snap or []) if str(e.get("id")) in (old_ids - new_ids)]
    added = [e for e in (new_snap or []) if str(e.get("id")) in (new_ids - old_ids)]
    with transaction.atomic():
        if removed and added:
            sold = _sold_options(kind, deal, _snap_option_ids(removed))
            lock_options(added, goods=[product_id for _ref, product_id, _qty in sold])
        if removed:
            release_options(kind, deal, snap=removed)
        if added:
            commit_options(added, kind=kind, deal=deal)


def change_options(deal, new_snap, *, kind) -> bool:
    """Правка состава из кабинета: склад и снимок сделки — одной транзакцией, от строки в базе
    (34-CR). Страница могла открыться до отмены или до правки в другой вкладке. False — статус
    сделки с тех пор другой, ничего не изменено. Отказ трекера — исключением, как в `sync_options`."""
    with transaction.atomic():
        saved = type(deal).objects.select_for_update(no_key=True).get(pk=deal.pk)
        if saved.status != deal.status:
            return False
        sync_options(saved.extras, new_snap, kind=kind, deal=saved)
        deal.extras = new_snap
        deal.save(update_fields=["extras", "updated_at"])
    return True

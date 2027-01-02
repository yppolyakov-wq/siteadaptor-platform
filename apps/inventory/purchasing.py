"""Склад-2 E3 (Закупки/M12): сервисы закупочных заказов (Bestellwesen).

Инвариант D1: Bestellung — планирование, счётчик НЕ трогает до приёмки. Приёмка строки
(`receive_po_line`) книжит Wareneingang существующим складским путём (`receive_lot` при
`lots_enabled`, иначе `apply_manual_movement(receipt)`) → счётчик/леджер двигаются ТОЛЬКО
там. Движение тегируется `source="purchase"` (провенанс).
"""

import secrets

from django.db import transaction
from django.utils import timezone

from . import services
from .models import BestellPosition, Bestellung, Lieferant, StockMovement

_ALPHABET = "ACDEFGHJKLMNPQRSTUVWXYZ2345679"  # без похожих символов (как order-код)


def _unique_po_code() -> str:
    for _ in range(10):
        code = "BE-" + "".join(secrets.choice(_ALPHABET) for _ in range(6))
        if not Bestellung.objects.filter(reference=code).exists():
            return code
    raise RuntimeError("could not generate unique purchase-order reference code")


def create_po(*, supplier=None, actor="", note="") -> Bestellung:
    """Создать черновик закупочного заказа (Entwurf). supplier — Lieferant | None."""
    return Bestellung.objects.create(
        supplier=supplier,
        reference=_unique_po_code(),
        status=Bestellung.STATUS_DRAFT,
        actor=actor or "",
        note=(note or "")[:300],
    )


def add_po_line(bestellung, *, product, variant=None, qty=1, unit_cost=None, note=""):
    """Добавить строку в заказ. EK-снимок: `unit_cost` или `cost_price` сущности (T5)."""
    qty = max(1, int(qty))
    entity = variant if variant is not None else product
    if unit_cost is None:
        unit_cost = getattr(entity, "cost_price", None) or 0
    return BestellPosition.objects.create(
        bestellung=bestellung,
        product=product,
        variant=variant,
        qty=qty,
        unit_cost=unit_cost,
        note=(note or "")[:200],
    )


def set_po_status(bestellung, status, *, actor="") -> Bestellung:
    """Сменить статус заказа с проставлением ordered_at/received_at. Идемпотентно."""
    if status == bestellung.status:
        return bestellung
    fields = ["status", "updated_at"]
    bestellung.status = status
    if status == Bestellung.STATUS_ORDERED and bestellung.ordered_at is None:
        bestellung.ordered_at = timezone.now()
        fields.append("ordered_at")
    if status == Bestellung.STATUS_RECEIVED and bestellung.received_at is None:
        bestellung.received_at = timezone.now()
        fields.append("received_at")
    if actor:
        bestellung.actor = actor[:150]
        fields.append("actor")
    bestellung.save(update_fields=fields)
    return bestellung


class LineChanged(Exception):
    """ERP-9.0: строка уже не такая, какой её видел человек (двойной клик, вторая вкладка,
    отменённый заказ, удалённая строка) — ничего не проведено."""


def _lock_line(position) -> None:
    """ERP-9.0: взять заказ и строку под блокировку и перечитать строку в тот же объект.

    Иначе второй клик считал «открыто» по числам, прочитанным до первого, и приход
    проводился дважды. Порядок везде один: заказ → строка → товар."""
    Bestellung.objects.select_for_update(no_key=True).filter(pk=position.bestellung_id).first()
    try:
        position.refresh_from_db(
            from_queryset=BestellPosition.objects.select_for_update(no_key=True)
        )
    except BestellPosition.DoesNotExist as exc:
        raise LineChanged from exc


def receive_po_line(
    position,
    *,
    qty=None,
    tenant=None,
    mhd=None,
    lot_code="",
    actor="",
    update_cost=False,
    location=None,
    expected_received=None,
):
    """Принять `qty` штук по строке (частичная приёмка). Книжит Wareneingang складским
    путём (E1 `receive_lot` при включённых партиях, иначе `apply_manual_movement`),
    двигает счётчик один раз, помечает `qty_received += qty`. `qty=None` → принять всё
    оставшееся (`qty_open`). `tenant` — для тумблера партий (иначе connection.tenant).
    `update_cost=True` → обновить `cost_price` сущности из EK строки (форк владельца, по
    умолчанию выкл). `location` — Standort прихода (E2). Возвращает
    принятое кол-во. `expected_received` — сколько было принято на экране у человека: разошлось
    (двойной клик по «4 из 10») или заказ отменён → `LineChanged`."""
    tenant_lots = _tenant_lots_enabled(tenant)
    with transaction.atomic():
        _lock_line(position)
        open_qty = position.qty_open
        take = open_qty if qty is None else max(0, min(int(qty), open_qty))
        if position.bestellung.status == Bestellung.STATUS_CANCELLED or (
            expected_received is not None and expected_received != position.qty_received
        ):
            raise LineChanged
        if take <= 0:
            return 0
        product = position.product
        variant = position.variant
        if tenant_lots:
            services.receive_lot(
                product=product,
                variant=variant,
                qty=take,
                mhd=mhd,
                lot_code=lot_code,
                actor=actor,
                note=f"{position.bestellung.reference}",
                source="purchase",
                location=location,
            )
        else:
            services.apply_manual_movement(
                product=product,
                variant=variant,
                kind=StockMovement.KIND_RECEIPT,
                delta=take,
                actor=actor,
                note=f"{position.bestellung.reference}",
                source="purchase",
                location=location,
            )
        position.qty_received += take
        position.save(update_fields=["qty_received", "updated_at"])
        # MX-1: приёмка = расход (SOURCE_PURCHASE был объявлен и мёртв). Идемпотентно
        # по (source, source_ref): ключ = строка PO + накопленный qty_received —
        # каждая частичная приёмка даёт ровно одну запись, ретрай в той же atomic
        # упирается в unique-constraint.
        if position.unit_cost:
            from apps.finance.expenses import ExpenseEntry

            ExpenseEntry.objects.get_or_create(
                source=ExpenseEntry.SOURCE_PURCHASE,
                source_ref=f"{position.pk}:{position.qty_received}",
                defaults={
                    "amount": position.unit_cost * take,
                    "category": ExpenseEntry.CATEGORY_GOODS,
                    "note": f"{position.bestellung.reference}"[:200],
                },
            )
        if update_cost and position.unit_cost:
            entity = variant if variant is not None else product
            entity.cost_price = position.unit_cost
            entity.save(update_fields=["cost_price", "updated_at"])
        # Заказ полностью принят → статус received.
        bestellung = position.bestellung
        if bestellung.status == Bestellung.STATUS_ORDERED and bestellung.is_fully_received:
            set_po_status(bestellung, Bestellung.STATUS_RECEIVED, actor=actor)
    return take


def return_po_line(position, *, qty, tenant=None, actor="", location=None, expected_returned=None):
    """ERP-5: вернуть поставщику `qty` штук из ПРИНЯТОГО по строке (Rücksendung).

    Зеркало приёмки: движение `return_supplier` (−N) складским путём
    `apply_manual_movement` (счётчик один раз, кламп в ≥0 — при недостаче
    остатка честно вернётся меньше), партии гасятся FEFO в той же atomic,
    деньги — СТОРНО-запись расхода с отрицательной суммой (Gutschrift),
    идемпотентная по ключу `<строка>:ret:<накопленный qty_returned>` (зеркало
    ключа приёмки). Записи приёмки НЕ удаляются: частичные приёмки уже
    разнесены по своим строкам, сторно складывается с ними в Ergebnis.
    `expected_returned` — сколько было возвращено на экране; разошлось → `LineChanged`.
    Возвращает фактически возвращённое количество."""
    with transaction.atomic():
        _lock_line(position)
        if expected_returned is not None and expected_returned != position.qty_returned:
            raise LineChanged
        take = max(0, min(int(qty), position.qty_returnable))
        if take <= 0:
            return 0
        product = position.product
        variant = position.variant
        mv = services.apply_manual_movement(
            product=product,
            variant=variant,
            kind=StockMovement.KIND_RETURN_SUPPLIER,
            delta=-take,
            actor=actor,
            note=f"Rücksendung {position.bestellung.reference}",
            source="purchase",
            location=location,
        )
        # Кламп счётчика в 0: возвращаем ровно то, что реально списалось.
        actual = abs(mv.delta) if mv is not None else 0
        if actual <= 0:
            return 0
        if services.has_lots(product, variant):  # как продажа: тумблер партий не важен
            services.consume_fefo(product, variant, qty=actual)
        position.qty_returned += actual
        position.save(update_fields=["qty_returned", "updated_at"])
        if position.unit_cost:
            from apps.finance.expenses import ExpenseEntry

            ExpenseEntry.objects.get_or_create(
                source=ExpenseEntry.SOURCE_PURCHASE,
                source_ref=f"{position.pk}:ret:{position.qty_returned}",
                defaults={
                    "amount": -(position.unit_cost * actual),
                    "category": ExpenseEntry.CATEGORY_GOODS,
                    "supplier": position.bestellung.supplier,
                    "note": f"Rücksendung {position.bestellung.reference}"[:200],
                },
            )
    return actual


def _tenant_lots_enabled(tenant=None) -> bool:
    """Тумблер партий тенанта. Явный `tenant` (из request.tenant во вьюхе) приоритетен;
    иначе — connection.tenant (schema-local контекст django-tenants)."""
    if tenant is None:
        from django.db import connection

        tenant = getattr(connection, "tenant", None)
    return bool(tenant is not None and services.lots_enabled(tenant))


def draft_from_suggestions(suggestions, *, supplier=None, actor="") -> Bestellung:
    """E3.3-хелпер: собрать черновик заказа из Bestellvorschläge (T5). `suggestions` —
    список строк `reorder_suggestions()` (`{product, variant, suggest, ...}`); строки с
    `suggest` (Sollbestand задан) кладём в заказ на предложенное кол-во."""
    po = create_po(supplier=supplier, actor=actor)
    for s in suggestions:
        qty = s.get("suggest") or 0
        if qty > 0:
            add_po_line(po, product=s["product"], variant=s.get("variant"), qty=qty)
    return po


def suppliers(active_only=True):
    qs = Lieferant.objects.all()
    return qs.filter(is_active=True) if active_only else qs

"""U-D3: сервис склад-леджера — идемпотентная запись + реконсиляция со счётчиком.

Склад-2 E1 (Chargen/MHD): партии `Lot` — разбивка поверх счётчика; FEFO-расход
(`consume_fefo`) гасит партии по возрастанию MHD. Партии живут только при
`lots_enabled` тенанта и реальном приходе по партиям.
"""

import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q, Sum

from apps.core.sale_locks import lock_for_sale

from .models import Lot, StockMovement

logger = logging.getLogger(__name__)


def lots_enabled(tenant) -> bool:
    """Склад-2 E1: включён ли учёт партий/MHD у тенанта (тумблер site_config).
    По умолчанию выкл — не захламляем не-еду; товар без партий = чистый счётчик."""
    cfg = getattr(tenant, "site_config", None)
    return bool(isinstance(cfg, dict) and cfg.get("lots_enabled"))


def find_entity_by_code(code):
    """R1: найти сущность учёта по SKU или GTIN (штрихкод). Сначала вариант, затем
    товар. → (product, variant) или (None, None). Для scan-to-count в кабинете."""
    from apps.catalog.models import Product, ProductVariant

    code = (code or "").strip()
    if not code:
        return (None, None)
    v = ProductVariant.objects.filter(Q(sku=code) | Q(gtin=code)).select_related("product").first()
    if v is not None:
        return (v.product, v)
    p = Product.objects.filter(Q(sku=code) | Q(gtin=code)).first()
    return (p, None) if p is not None else (None, None)


def record_movement(
    *,
    product,
    kind,
    delta,
    variant=None,
    source="",
    source_ref="",
    note="",
    actor="",
    location=None,
):
    """Записать движение остатка (append-only; НЕ трогает счётчик — D1).

    Идемпотентно по (source, source_ref, kind) для событийных движений (дубль →
    no-op, вернёт None); ручные (source_ref="") пишутся всегда. delta=0 → no-op.
    Вызывать в ТОЙ ЖЕ atomic-транзакции, что и декремент счётчика (UD3-2), но
    движение его не заменяет. E2: `location` — локация движения (NULL = основной
    склад). Возвращает StockMovement или None (дубль/ноль).
    """
    if not delta:
        return None
    defaults = {
        "product": product,
        "variant": variant,
        "delta": int(delta),
        "note": (note or "")[:200],
        "actor": (actor or "")[:150],
        "location": location,
    }
    if not source_ref:  # ручное движение — без дедупа
        return StockMovement.objects.create(kind=kind, source=source, source_ref="", **defaults)
    obj, created = StockMovement.objects.get_or_create(
        source=source, source_ref=source_ref, kind=kind, defaults=defaults
    )
    return obj if created else None


def ledger_balance(product, variant=None) -> int:
    """Сумма дельт леджера по сущности учёта (0, если движений нет).

    T2: variant=None → движения уровня ТОВАРА (variant IS NULL); variant задан →
    движения именно этого варианта. Так товар и каждый вариант сверяются отдельно."""
    qs = StockMovement.objects.filter(product=product)
    qs = qs.filter(variant=variant) if variant is not None else qs.filter(variant__isnull=True)
    return qs.aggregate(s=Sum("delta"))["s"] or 0


def log_catalog_change(*, product, old, new, variant=None, actor=""):
    """T1: каталог правит счётчик НАПРЯМУЮ (форма товара/варианта) — залогировать
    разницу в леджер, НЕ трогая счётчик (его уже выставил каталог). Так каждое
    изменение остатка попадает в историю и реконсиляция остаётся сходящейся.

    new=None (товар стал неучитываемым) → пропуск (реконсилировать нечего).
    old=None трактуем как 0 (новый товар со стартовым остатком)."""
    if new is None:
        return None
    delta = int(new) - (int(old) if old is not None else 0)
    if delta == 0:
        return None
    with transaction.atomic():
        if delta < 0:
            _lower_lots(product, variant, counter=int(new), taken=-delta)
        return record_movement(
            product=product,
            variant=variant,
            kind=StockMovement.KIND_ADJUSTMENT,
            delta=delta,
            source="catalog",
            note="Katalog",
            actor=actor,
        )


def reconciliation(product, variant=None) -> dict:
    """Сверка счётчика и леджера сущности учёта: ``{tracked, counter, ledger,
    diff, ok}``. T2: variant задан → сверяем остаток варианта.

    `ok` — счётчик == сумма дельт леджера. Расхождение обычно значит «стартовый
    остаток до леджера не проведён» (см. record_opening_balance) или счётчик
    правили в обход леджера. Неучитываемый (stock_quantity None) — всегда ok."""
    entity = variant if variant is not None else product
    counter = entity.stock_quantity
    if counter is None:
        return {"tracked": False, "counter": None, "ledger": 0, "diff": 0, "ok": True}
    ledger = ledger_balance(product, variant)
    return {
        "tracked": True,
        "counter": counter,
        "ledger": ledger,
        "diff": counter - ledger,
        "ok": counter == ledger,
    }


def stock_entities():
    """T2: сущности учёта остатка для пикера/таблицы кабинета — варианты
    вариантных товаров + товары без вариантов. ``[{value, label, product, variant}]``.
    `value` — "v<pk>"/"p<pk>" (пикер кодирует тип сущности)."""
    from apps.catalog.models import Product

    out = []
    for p in Product.objects.prefetch_related("variants").order_by("name"):
        variants = list(p.variants.all())
        if variants:
            for v in variants:
                out.append(
                    {"value": f"v{v.pk}", "label": f"{p} · {v.label}", "product": p, "variant": v}
                )
        else:
            out.append({"value": f"p{p.pk}", "label": str(p), "product": p, "variant": None})
    return out


def reconciliation_rows():
    """Строки сверки только по учитываемым сущностям (товар/вариант со
    stock_quantity ≠ None): ``[{value, label, product, variant, counter, ledger,
    diff, ok}]``."""
    rows = []
    for e in stock_entities():
        rec = reconciliation(e["product"], e["variant"])
        if rec["tracked"]:
            rows.append({**e, **rec})
    return rows


def inventory_value():
    """T5: суммарный Warenwert (Bestandswert) по всем учитываемым сущностям +
    разбивка. ``{total: Decimal, rows: [{value,label,product,variant,qty,cost,value}]}``.

    Считается только по сущностям с заданным EK и учитываемым остатком (иначе Wert
    нельзя посчитать); ``total`` — сумма (Decimal, 0 если нечего считать)."""
    from decimal import Decimal

    total = Decimal("0")
    rows = []
    for e in stock_entities():
        entity = e["variant"] if e["variant"] is not None else e["product"]
        value = entity.stock_value
        if value is None:
            continue
        cost = getattr(entity, "cost_value", None)
        if cost is None:
            cost = entity.cost_price
        total += value
        rows.append({**e, "qty": entity.stock_quantity, "cost": cost, "value": value})
    return {"total": total, "rows": rows}


def reorder_suggestions(global_threshold):
    """T5: Bestellvorschläge — сущности учёта, где остаток ≤ Meldebestand (per-Artikel
    ``reorder_point`` или глобальный порог). ``[{value,label,product,variant,counter,
    point,target,suggest}]``.

    ``suggest`` = max(Sollbestand − остаток, 0), если задан ``reorder_target``, иначе
    None (просто «нужен дозаказ»). Сортировка: Ausverkauft (0) первыми, затем по
    возрастанию остатка (самое срочное сверху). Неучитываемые (None) — пропуск."""
    out = []
    for e in stock_entities():
        entity = e["variant"] if e["variant"] is not None else e["product"]
        counter = entity.stock_quantity
        if counter is None:
            continue
        point = entity.effective_reorder_point(global_threshold)
        if point is None or counter > point:
            continue
        target = entity.reorder_target
        suggest = max(target - counter, 0) if target is not None else None
        out.append({**e, "counter": counter, "point": point, "target": target, "suggest": suggest})
    out.sort(key=lambda r: (r["counter"] != 0, r["counter"]))
    return out


DEFAULT_THRESHOLD = 5


def low_stock_threshold(tenant) -> int:
    """Глобальный Meldebestand кабинета (`site_config["low_stock_threshold"]`)."""
    cfg = tenant.site_config if isinstance(getattr(tenant, "site_config", None), dict) else {}
    try:
        return max(0, int(cfg.get("low_stock_threshold", DEFAULT_THRESHOLD)))
    except (TypeError, ValueError):
        return DEFAULT_THRESHOLD


def reorder_count(global_threshold) -> int:
    """UX-D D8.1: число Bestellvorschläge одним агрегатом БД (для главной; та же
    граница, что у `reorder_suggestions`: остаток ≤ Meldebestand, неучитываемые —
    мимо). Товар с вариантами считается по вариантам, не сам."""
    from django.db.models import F, Value
    from django.db.models.functions import Coalesce

    from apps.catalog.models import Product, ProductVariant

    point = Coalesce("reorder_point", Value(int(global_threshold)))
    products = (
        Product.objects.filter(variants__isnull=True, stock_quantity__isnull=False)
        .annotate(_point=point)
        .filter(stock_quantity__lte=F("_point"))
        .count()
    )
    variants = (
        ProductVariant.objects.filter(stock_quantity__isnull=False)
        .annotate(_point=point)
        .filter(stock_quantity__lte=F("_point"))
        .count()
    )
    return products + variants


def apply_manual_movement(
    *,
    product,
    variant=None,
    kind,
    delta=0,
    set_absolute=None,
    actor="",
    note="",
    source="manual",
    source_ref="",
    location=None,
):
    """Ручное движение: двигает СЧЁТЧИК и пишет леджер в одной atomic.

    Единственный путь, где движение меняет счётчик (D1: событийные движки уже
    двигают его сами). T2: variant задан → двигаем остаток варианта. `set_absolute`
    (инвентаризация) → счётчик = значение, delta = разница; иначе счётчик += delta
    (клампим в ≥0, delta = факт). None stock_quantity трактуем как 0. Нулевая
    дельта → None. `source`/`source_ref` — провенанс (E3: приёмка по Bestellung
    тегируется source="purchase"). Возвращает StockMovement."""
    from apps.catalog.models import Product, ProductVariant

    with transaction.atomic():
        if variant is not None:
            locked = ProductVariant.objects.select_for_update(no_key=True).get(pk=variant.pk)
            prod = locked.product
        else:
            locked = Product.objects.select_for_update(no_key=True).get(pk=product.pk)
            prod = locked
        current = locked.stock_quantity or 0
        if set_absolute is not None:
            new = max(0, int(set_absolute))
        else:
            new = max(0, current + int(delta))
        change = new - current
        if change == 0:
            return None
        locked.stock_quantity = new
        locked.save(update_fields=["stock_quantity", "updated_at"])
        if change > 0:
            # M2 Boutique: приёмка → письма Warteliste товара/размера (после
            # коммита, fail-safe — письмо не должно ронять движение).
            from apps.catalog import waitlist as product_waitlist

            _wl_variant = locked if variant is not None else None
            transaction.on_commit(
                lambda p=prod, v=_wl_variant: product_waitlist.notify_available_safe(p, v)
            )
        return record_movement(
            product=prod,
            variant=locked if variant is not None else None,
            kind=kind,
            delta=change,
            source=source,
            source_ref=source_ref,
            actor=actor,
            note=note,
            location=location,
        )


def record_opening_balance(*, product, variant=None, actor=""):
    """Провести стартовый остаток: выровнять леджер под текущий счётчик БЕЗ его
    изменения (движение на разницу counter−ledger). T2: variant задан → по варианту.
    После — реконсиляция сходится."""
    entity = variant if variant is not None else product
    counter = entity.stock_quantity
    if counter is None:
        return None
    diff = counter - ledger_balance(product, variant)
    if diff == 0:
        return None
    return record_movement(
        product=product,
        variant=variant,
        kind=StockMovement.KIND_ADJUSTMENT,
        delta=diff,
        source="manual",
        actor=actor,
        note="Startbestand (Abgleich)",
    )


# --- Склад-2 E1: партии (Chargen) + FEFO ------------------------------------------


def _lot_qs(product, variant=None):
    """Партии сущности (товар-без-вариантов | вариант) — как ledger_balance."""
    qs = Lot.objects.filter(product=product)
    return qs.filter(variant=variant) if variant is not None else qs.filter(variant__isnull=True)


def lot_balance(product, variant=None) -> int:
    """Σ остатков партий сущности (для реконсиляции Σlot ↔ счётчик)."""
    return _lot_qs(product, variant).aggregate(s=Sum("qty_remaining"))["s"] or 0


def has_lots(product, variant=None) -> bool:
    """Есть ли у сущности хоть одна партия с остатком (иначе FEFO не применяется —
    расход идёт как раньше, только счётчик)."""
    return _lot_qs(product, variant).filter(qty_remaining__gt=0).exists()


def receive_lot(
    *,
    product,
    variant=None,
    qty,
    mhd=None,
    lot_code="",
    actor="",
    note="",
    source="manual",
    location=None,
    kind=None,
):
    """E1: оприходовать партию (Wareneingang по Charge). Двигает счётчик (+qty),
    пишет леджер (receipt) и создаёт `Lot(qty_remaining=qty)` — всё в одной atomic.
    Реюз `apply_manual_movement` для счётчика+леджера, поверх — запись партии.
    `source` — провенанс (E3: приёмка по Bestellung → "purchase"); `location` —
    локация прихода (E2, NULL = основной склад). `kind` — вид движения (ERP-7:
    выход акта производства = "production"; дефолт — receipt)."""
    qty = int(qty)
    if qty <= 0:
        return None
    with transaction.atomic():
        mv = apply_manual_movement(
            product=product,
            variant=variant,
            kind=kind or StockMovement.KIND_RECEIPT,
            delta=qty,
            actor=actor,
            note=note or (f"Charge {lot_code}" if lot_code else "Wareneingang"),
            source=source,
            location=location,
        )
        lot = Lot.objects.create(
            product=product,
            variant=variant,
            lot_code=lot_code.strip(),
            mhd=mhd,
            qty_received=qty,
            qty_remaining=qty,
            note=note,
        )
    return lot, mv


def consume_fefo(product, variant=None, *, qty):
    """E1 FEFO: погасить `qty` из партий сущности по возрастанию MHD (ближайший срок
    первым; партии без даты — последними). Возвращает списанное кол-во (может быть
    меньше qty, если партий не хватило — недостачу докрывает чистый счётчик). НЕ
    трогает счётчик и леджер — вызывается ВНУТРИ существующей atomic расхода рядом с
    декрементом счётчика. Партии блокируются select_for_update (без гонок FEFO)."""
    qty = int(qty)
    if qty <= 0:
        return 0
    remaining = qty
    lots = list(
        _lot_qs(product, variant)
        .filter(qty_remaining__gt=0)
        .select_for_update(no_key=True)
        .order_by(F("mhd").asc(nulls_last=True), "created_at")
    )
    for lot in lots:
        if remaining <= 0:
            break
        take = min(lot.qty_remaining, remaining)
        lot.qty_remaining -= take
        lot.save(update_fields=["qty_remaining", "updated_at"])
        remaining -= take
    return qty - remaining


def restore_fefo(product, variant=None, *, qty):
    """E1 (возврат/отмена): вернуть `qty` в партии сущности, обращая FEFO-расход —
    доливаем существующие партии по возрастанию MHD до их `qty_received` (то, что
    списали первым, восстанавливаем первым). Возвращает восстановленное кол-во (может
    быть меньше qty, если в партиях нет места — остаток докрывает чистый счётчик, как
    при consume_fefo). НЕ трогает счётчик/леджер — вызывается рядом с F()-инкрементом
    в atomic возврата. No-op для сущностей без партий (реюз на не-lot товарах безопасен)."""
    qty = int(qty)
    if qty <= 0:
        return 0
    remaining = qty
    lots = list(
        _lot_qs(product, variant)
        .select_for_update(no_key=True)
        .order_by(F("mhd").asc(nulls_last=True), "created_at")
    )
    for lot in lots:
        if remaining <= 0:
            break
        room = lot.qty_received - lot.qty_remaining
        if room <= 0:
            continue
        add = min(room, remaining)
        lot.qty_remaining += add
        lot.save(update_fields=["qty_remaining", "updated_at"])
        remaining -= add
    return qty - remaining


def _lower_lots(product, variant, *, counter, taken) -> int:
    """ERP-9.0: остаток уменьшили рукой — уменьшить и партии: `taken` штук по FEFO (как при
    продаже) и не меньше, чем нужно, чтобы партии не обещали больше, чем лежит на складе
    (`counter`). Второе заодно лечит расхождение прежних корректировок."""
    lock_for_sale(targets=[(product, variant)])  # сначала товар, потом партии — как продажа
    excess = lot_balance(product, variant) - max(0, counter)
    if excess > taken:
        logger.warning("lots exceed stock by %s: product=%s", excess - taken, product.pk)
    return consume_fefo(product, variant, qty=max(taken, excess))


def move_lots(product, variant, *, to_product, to_variant) -> int:
    """ERP-9.0: партии едут вместе с товаром (слияние в вариант) — срок годности не теряется."""
    return _lot_qs(product, variant).update(product=to_product, variant=to_variant)


def correct_stock(*, product, variant=None, kind, delta=0, set_absolute=None, actor="", note=""):
    """ERP-9.0: корректировка или инвентура рукой — счётчик, леджер И партии одной atomic.

    Раньше партии не двигались: после «Verderb −4» они обещали 10 штук при остатке 6.
    Найденный излишек в партии не доливаем: его срок неизвестен. Отмена заказа
    (`restore_fefo`) списанную партию долить ещё может — ERP-9.8. → StockMovement или None (остаток уже такой)."""
    with transaction.atomic():
        lock_for_sale(targets=[(product, variant)])
        mv = apply_manual_movement(
            product=product,
            variant=variant,
            kind=kind,
            delta=delta,
            set_absolute=set_absolute,
            actor=actor,
            note=note,
        )
        if has_lots(product, variant):
            entity = variant if variant is not None else product
            counter = (
                type(entity)
                ._base_manager.filter(pk=entity.pk)
                .values_list("stock_quantity", flat=True)
                .get()
            )
            taken = -mv.delta if mv is not None and mv.delta < 0 else 0
            _lower_lots(product, variant, counter=counter or 0, taken=taken)
    return mv


def writeoff_lot(lot_pk, *, actor="", note=""):
    """E1: списать остаток партии (Verderb/просрочка). Гасит `qty_remaining` партии +
    двигает счётчик и пишет леджер (adjustment −remaining) в одной atomic. Возвращает
    списанное кол-во (0 = партия уже пуста / не найдена)."""
    with transaction.atomic():
        try:
            target = Lot.objects.filter(pk=lot_pk).values_list("product_id", "variant_id").first()
        except (ValueError, ValidationError):  # некорректный UUID из POST
            return 0
        if target is None:
            return 0
        # 34d2: сначала товар, потом партия — как продажа (она гасит партии под строкой товара)
        lock_for_sale(targets=[target])
        lot = Lot.objects.select_for_update(no_key=True).filter(pk=lot_pk).first()
        if lot is None or lot.qty_remaining <= 0:
            return 0
        qty = lot.qty_remaining
        apply_manual_movement(
            product=lot.product,
            variant=lot.variant,
            kind=StockMovement.KIND_ADJUSTMENT,
            delta=-qty,
            actor=actor,
            note=(note or "Verderb")[:200],
        )
        lot.qty_remaining = 0
        lot.save(update_fields=["qty_remaining", "updated_at"])
        return qty


def expiring_lots(*, within_days=None, include_expired=True):
    """E1 MHD-обзор: партии с остатком и датой MHD — для алертов «скоро истекает» /
    «просрочено». within_days=N → только MHD ≤ сегодня+N (None = все с датой).
    Отсортированы FEFO (ближайший срок первым)."""
    from datetime import timedelta

    from django.utils import timezone

    qs = Lot.objects.filter(qty_remaining__gt=0, mhd__isnull=False)
    if within_days is not None:
        qs = qs.filter(mhd__lte=timezone.localdate() + timedelta(days=int(within_days)))
    if not include_expired:
        qs = qs.filter(mhd__gte=timezone.localdate())
    return qs.select_related("product", "variant").order_by("mhd", "created_at")


# --- ERP-7: акт производства (BOM v1) ---------------------------------------------


class ProductionError(Exception):
    """ERP-7: акт не исполним (нехватка сырья) — вся операция откатывается."""

    def __init__(self, label):
        self.label = label
        super().__init__(label)


def _production_code() -> str:
    """PR-код акта — общий провенанс движений (паттерн BE-кода закупок).
    Уникальность по БД не проверяем: код — только читаемая метка в note,
    коллизия в пространстве 30^6 космически редка и безвредна."""
    import secrets

    alphabet = "ACDEFGHJKLMNPQRSTUVWXYZ2345679"
    return "PR-" + "".join(secrets.choice(alphabet) for _ in range(6))


def produce(
    *,
    output_product,
    output_variant=None,
    qty,
    inputs,
    actor="",
    mhd=None,
    lot_code="",
    set_cost=True,
    tenant=None,
):
    """ERP-7: провести акт производства — сырьё −, готовое + одной atomic.

    `inputs` — [(product, variant|None, qty)]. Сырьё списывается
    `apply_manual_movement(kind=production, −qty)` + FEFO; нехватка остатка у
    ЛЮБОЙ строки → ProductionError и откат ВСЕГО акта (частичного производства
    нет). Готовое приходуется партией (`receive_lot`, MHD хлеба) при включённых
    партиях тенанта, иначе тем же ручным путём (+qty). Расход НЕ пишется —
    сырьё уже оплачено закупкой (двойной учёт).

    `set_cost=True` и EK ВСЕХ строк сырья известен → `cost_price` готового =
    Σ(qty_i × EK_i) / qty (иначе Warenwert молча терял бы готовое изделие);
    средневзвешенного с существующим остатком v1 нет — объявлено в плане.
    Локации v1 не участвуют (всё на основном складе).

    Возвращает {"code", "unit_cost"} (unit_cost=None, если EK не считался).
    """
    from decimal import Decimal

    qty = int(qty)
    if qty <= 0:
        raise ValueError("qty must be positive")
    rows = [(p, v, int(q)) for p, v, q in inputs if int(q) > 0]
    if not rows:
        raise ValueError("no inputs")
    out_key = (output_product.pk, output_variant.pk if output_variant else None)
    if any((p.pk, v.pk if v else None) == out_key for p, v, _ in rows):
        raise ValueError("output cannot be its own input")

    code = _production_code()
    total_cost = Decimal("0")
    cost_known = True
    with transaction.atomic():
        # 34d2: сырьё и готовое — все строки сразу, в общем порядке с продажей
        lock_for_sale(targets=[*((p, v) for p, v, _q in rows), (output_product, output_variant)])
        for p, v, q in rows:
            ek = v.cost_value if v is not None else p.cost_price
            if ek is None:
                cost_known = False
            else:
                total_cost += Decimal(q) * ek
            mv = apply_manual_movement(
                product=p,
                variant=v,
                kind=StockMovement.KIND_PRODUCTION,
                delta=-q,
                actor=actor,
                note=code,
                source="production",
            )
            # Кламп счётчика в 0 = нехватка сырья → акт целиком не исполним.
            if mv is None or abs(mv.delta) < q:
                label = f"{p} · {v.label}" if v is not None else str(p)
                raise ProductionError(label)
            if has_lots(p, v):
                consume_fefo(p, v, qty=q)
        if tenant is not None and lots_enabled(tenant):
            receive_lot(
                product=output_product,
                variant=output_variant,
                qty=qty,
                mhd=mhd,
                lot_code=lot_code,
                actor=actor,
                note=code,
                source="production",
                kind=StockMovement.KIND_PRODUCTION,
            )
        else:
            apply_manual_movement(
                product=output_product,
                variant=output_variant,
                kind=StockMovement.KIND_PRODUCTION,
                delta=qty,
                actor=actor,
                note=code,
                source="production",
            )
        unit_cost = None
        if set_cost and cost_known:
            unit_cost = (total_cost / qty).quantize(Decimal("0.01"))
            entity = output_variant if output_variant is not None else output_product
            entity.cost_price = unit_cost
            entity.save(update_fields=["cost_price", "updated_at"])
    return {"code": code, "unit_cost": unit_cost}

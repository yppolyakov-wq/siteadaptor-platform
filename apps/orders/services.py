"""Сервис создания заказа Click & Collect (Track D / D2a).

Зеркало promotions.services.reserve по работе с Customer (переиспользование по
email), но клиент из заказа помечается created_source="order". Остаток v1 не
списываем (решение ТЗ: предзаказ без жёсткого лимита; stock — отдельный
инкремент D2c).
"""

import logging
import re
import secrets
import string
from collections import Counter
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.core.sale_locks import lock_for_sale
from apps.inventory.services import record_movement
from apps.promotions.models import Customer

from . import inscription
from .models import Order, OrderItem

logger = logging.getLogger(__name__)

_ALPHABET = string.ascii_uppercase + string.digits


class EmptyOrder(Exception):
    """Оформление пустой корзины."""


class PriceChanged(Exception):
    """Заказ вышел бы дороже показанного. `voucher` — потому что промокод уже не действует."""

    def __init__(self, voucher=False):
        self.voucher = voucher
        super().__init__("voucher" if voucher else "price")


class OutOfStock(Exception):
    """Не хватает остатка на товар/вариант (R3)."""

    def __init__(self, title="", available=0):
        self.title = title
        self.available = available
        super().__init__(f"out of stock: {title} (available {available})")


class NotOnMenu(OutOfStock):
    """KA-12 GA-9: блюдо Tageskarte не подаётся в день выдачи. Подкласс OutOfStock —
    все существующие обработчики чекаутов ловят его без 500; корзина даёт своё сообщение."""

    def __init__(self, title="", days=""):
        super().__init__(title=title, available=0)
        self.days = days


class RequestOnly(OutOfStock):
    """W4-6b: товар «nur auf Anfrage» (MX-5) — не продаётся корзиной. Подкласс OutOfStock —
    любой чекаут ловит его без 500 (протухшая корзина, ручной POST)."""

    on_request = True

    def __init__(self, title="", pk=None):
        super().__init__(title=title, available=0)
        self.pk = pk


class TooEarly(OutOfStock):
    """FB-34.12: товар со сроком заказа к выбранному дню не успеть."""

    def __init__(self, title="", day=None):
        super().__init__(title=title, available=0)
        self.first_day = day


def _check_not_request_only(products):
    for product in products:
        if getattr(product, "primary_action", "") == "request":
            raise RequestOnly(title=str(product), pk=product.pk)


def _add_gift(order, subtotal, presents):
    """KA-12 PR-4: строка-подарок 0 € (лимит кампании + склад) — в savepoint: кончился
    подарок между корзиной и заказом — заказ уходит без него, а не падает."""
    from apps.inventory.services import record_movement
    from apps.promotions import gifts
    from apps.promotions.price_layer import claim_units
    from apps.promotions.services import OutOfStock as PromoSoldOut

    gift, _next, _missing = gifts.pick(subtotal, among=presents)
    if gift is None:
        return None
    product = gift.product
    try:
        with transaction.atomic():
            claim_units(gift, 1)
            _check_sold_out([product], timezone.localdate())
            _reserve_stock([(product, None, 1, [])])
            item = OrderItem.objects.create(
                order=order,
                product=product,
                qty=1,
                unit_price=Decimal("0.00"),
                title_snapshot=str(product)[:200],
                sku=product.sku,
                modifiers=[
                    {"promo": str(gift.pk), "label": "Aktion"}
                ],  # тот же маркер, что у акций
                vat_rate=product.vat_rate,
                cost_price=product.cost_price,
                list_price=Decimal(str(product.base_price)),
                promotion=gift,
                promo_label=_promo_title(gift),
            )
            if product.stock_quantity is not None:
                record_movement(
                    product=product,
                    kind="sale",
                    delta=-1,
                    source="order",
                    source_ref=str(item.pk),
                    note=order.reference_code,
                )
            return item
    except (PromoSoldOut, OutOfStock):
        # Корзина показывала подарок, а к заказу он кончился — заказ уходит без него;
        # след в логе, чтобы владелец мог разобраться (тихо не теряем).
        logger.warning("gift %s dropped from order %s: sold out", gift.pk, order.reference_code)
        return None


class BadInscription(OutOfStock):
    """FB-34.14: надпись не подходит товару (владелец убрал её или уменьшил длину)."""

    def __init__(self, title="", limit=0):
        super().__init__(title=title, available=0)
        self.text_limit = limit


class SoldOutToday(OutOfStock):
    """KA-12 E3.4: владелец отметил «Heute ausverkauft», а заказ — на этот день."""

    sold_out_today = True

    def __init__(self, title=""):
        super().__init__(title=title, available=0)


def _check_sold_out(products, day):
    """`day` — день выдачи. Склад здесь ни при чём: отметка действует и без учёта остатка."""
    for product in products:
        if product.sold_out_until and product.sold_out_until >= day:
            raise SoldOutToday(title=str(product))


def _check_menu_days(norm, pickup_slot):
    """KA-12 GA-9: каждое блюдо должно быть в меню в день выдачи (слот → его локальная
    дата; без слота — сегодня). Проверка ДО списания склада и ёмкости окна."""
    if pickup_slot is None:
        day = timezone.localdate()
    elif timezone.is_aware(pickup_slot):
        day = timezone.localtime(pickup_slot).date()
    else:  # наивный слот (не должен приходить) — не роняем чекаут
        day = pickup_slot.date()
    for product, _variant, _qty, _options in norm:
        if not product.available_on(day):
            if pickup_slot is None and product.order_lead_days:
                continue  # FB-34.12: сегодня его и не выдают — день доставки назовёт пекарня
            raise NotOnMenu(title=str(product), days=product.weekdays_label)


def _check_lead_days(products, pickup_slot, *, delivery):
    """FB-34.12: товар со сроком нельзя забрать раньше срока. → день, раньше которого заказ
    не готов (для показа), или None. Доставка дня не выбирает — ей этот день только называют."""
    from . import preorder

    wanted = preorder.need(products, sold_out=not delivery)
    if wanted is None or not wanted.lead:
        return None
    first = wanted.first_day()
    if not delivery:
        slot = pickup_slot or timezone.now()
        day = (timezone.localtime(slot) if timezone.is_aware(slot) else slot).date()
        if day < first:
            raise TooEarly(title=wanted.title, day=first)
    return first


def _slot_day(slot):
    return (timezone.localtime(slot) if timezone.is_aware(slot) else slot).date()


def _reserve_stock(norm):
    """Атомарно списать остаток по позициям (R3, паттерн anti-oversell).

    Строки уже взяты `lock_for_sale` (34d1); здесь — перечитать под блокировкой и списать.
    null = без учёта (не трогаем). Вызывается внутри транзакции create_order;
    при нехватке бросает OutOfStock → заказ не создаётся (откат).
    """
    from apps.catalog.models import Product, ProductVariant

    for product, variant, qty, _options in sorted(
        norm, key=lambda i: str(i[1].pk if i[1] else i[0].pk)
    ):
        if variant is not None:
            row = ProductVariant.objects.select_for_update(no_key=True).get(pk=variant.pk)
            title = f"{product} · {variant.label}"
        else:
            row = Product.objects.select_for_update(no_key=True).get(pk=product.pk)
            title = str(product)
        if row.stock_quantity is None:
            continue  # без учёта остатка
        if row.stock_quantity < qty:
            raise OutOfStock(title=title, available=row.stock_quantity)
        row.stock_quantity -= qty
        row.save(update_fields=["stock_quantity", "updated_at"])
        # Склад-2 E1.5: если сущность ведётся по партиям — гасим FEFO (ближайший MHD
        # первым) в той же atomic. No-op для товаров без партий → поведение прежнее.
        from apps.inventory.services import consume_fefo, has_lots

        if has_lots(product, variant):
            consume_fefo(product, variant, qty=qty)


def _plz_prefixes(raw) -> list[str]:
    """«40, 41 235» → ['40','41235'] (только цифры, по запятым/пробелам)."""
    parts = re.split(r"[,\s]+", str(raw or "").strip())
    return [d for d in (re.sub(r"\D", "", p) for p in parts) if d]


def _zone_for_plz(tenant, plz):
    """Зона доставки с самым длинным совпавшим PLZ-префиксом (или None)."""
    digits = re.sub(r"\D", "", str(plz or ""))
    best, best_len = None, -1
    for zone in getattr(tenant, "delivery_zones", None) or []:
        if not isinstance(zone, dict):
            continue
        for prefix in _plz_prefixes(zone.get("plz", "")):
            if digits and digits.startswith(prefix) and len(prefix) > best_len:
                best, best_len = zone, len(prefix)
    return best


def delivery_quote(tenant, subtotal_cents: int, plz: str = "") -> dict:
    """Доставка для (суммы, PLZ): {deliverable, fee_cents, min_cents, free_cents}.

    Зона с самым длинным совпавшим PLZ-префиксом переопределяет плоский тариф/
    порог/Mindestbestellwert. При delivery_restrict_to_zones и непустом списке
    зон без совпадения — не доставляем. Бесплатно при subtotal ≥ free.
    """
    none = {"deliverable": False, "fee_cents": 0, "min_cents": 0, "free_cents": 0}
    if not getattr(tenant, "delivery_enabled", False):
        return none
    zones = getattr(tenant, "delivery_zones", None) or []
    zone = _zone_for_plz(tenant, plz)
    if zone is None and zones and getattr(tenant, "delivery_restrict_to_zones", False):
        return none

    def _from(key, fallback):
        if zone is not None and zone.get(key) not in (None, ""):
            try:
                return max(0, int(zone[key]))
            except (TypeError, ValueError):
                return fallback
        return fallback

    fee = _from("fee_cents", getattr(tenant, "delivery_fee_cents", 0) or 0)
    free = _from("free_cents", getattr(tenant, "delivery_free_cents", 0) or 0)
    min_c = _from("min_cents", getattr(tenant, "delivery_min_cents", 0) or 0)
    if free and subtotal_cents >= free:
        fee = 0
    return {"deliverable": True, "fee_cents": fee, "min_cents": min_c, "free_cents": free}


_SNAPSHOT_FIELDS = {
    "shipping_method_id": 36,
    "shipping_kind": 10,
    "shipping_carrier": 20,
    "shipping_service": 16,
    "shipping_label": 160,
    "pickup_point_type": 16,
    "pickup_point_ref": 40,
    "pickup_point_postnummer": 20,
}


def _shipping_fields(snapshot) -> dict:
    """SHP-2: поля снимка способа для Order — белый список, обрезка по длине поля."""
    if not isinstance(snapshot, dict):
        return {}
    out = {k: str(snapshot.get(k) or "")[:n] for k, n in _SNAPSHOT_FIELDS.items()}
    weight = snapshot.get("shipping_weight_g")
    if isinstance(weight, int) and 0 < weight <= 10_000_000:
        out["shipping_weight_g"] = weight
    return out


def shipping_cost(tenant, subtotal_cents: int, plz: str = "") -> int:
    """Стоимость доставки в центах — обёртка над delivery_quote (0, если недоступна)."""
    return delivery_quote(tenant, subtotal_cents, plz)["fee_cents"]


def _unique_order_code() -> str:
    for _ in range(10):
        code = "O-" + "".join(secrets.choice(_ALPHABET) for _ in range(6))
        if not Order.objects.filter(reference_code=code).exists():
            return code
    raise RuntimeError("could not generate unique order reference code")


def _get_or_create_customer(*, name, email, phone) -> Customer:
    if email:
        customer = Customer.objects.filter(email__iexact=email).order_by("created_at").first()
        if customer is not None:
            if not customer.phone and phone:
                customer.phone = phone
                customer.save(update_fields=["phone", "updated_at"])
            return customer
    return Customer.objects.create(
        name=name, email=email, phone=phone, created_source=Customer.SOURCE_ORDER
    )


def _promo_title(promo) -> str:
    """SH-22: название акции снимком (немецкое → любое → пусто).

    Снимок, а не FK-чтение при показе: кампанию переименовывают и удаляют, а
    уже проданная строка обязана печатать то, что видел клиент.
    """
    if promo is None:
        return ""
    title = getattr(promo, "title", None) or {}
    if isinstance(title, dict):
        return (title.get("de") or next(iter(title.values()), ""))[:200]
    return str(title)[:200]


def _tier_label(tier) -> str:
    """FB-34 D6: причина скидки снимком — по-немецки, как название акции."""
    from django.conf import settings
    from django.utils import translation

    from apps.catalog import quantity_price

    with translation.override(settings.LANGUAGE_CODE):
        return quantity_price.label(tier)


@transaction.atomic
def create_order(
    *,
    items,
    name,
    email="",
    phone="",
    note="",
    table_number="",
    pickup_location="",
    pickup_slot=None,
    pickup_capacity=0,
    source_channel="",
    fulfillment=Order.FULFILLMENT_PICKUP,
    shipping_address="",
    shipping_cents=0,
    combos=(),
    voucher_code="",
    payment_method="",
    customer_type="private",
    billing_company="",
    billing_vat_id="",
    billing_address="",
    payment_due_at=None,
    custom_lines=(),
    reserve_expires_at=None,
    apply_promotions=True,
    expected_promos=None,
    max_goods_cents=None,
    max_total_cents=None,
    with_gift=False,
    channel="",
    shipping_snapshot=None,
    custom_answers=None,
    composed_of=(),
):
    """Создать заказ из позиций со снимками цены/названия.

    items — кортежи (product, qty) ИЛИ (product, variant, qty) ИЛИ
    (product, variant, qty, options[, надпись]); variant=None = товар без вариантов,
    options — список ModifierOption (A4b, надбавка к цене позиции). Для доставки
    (fulfillment=delivery) total включает shipping_cents. Бросает EmptyOrder без
    позиций и ValueError при qty < 1.

    custom_lines (LS-3 Sofort-Angebot) — кортежи (title, unit_price, qty[,
    product[, variant[, modifiers[, vat_rate]]]]): позиции с ЗАМОРОЖЕННОЙ
    ценой/названием (из строки, не из каталога). product/variant переданы → складской учёт как у обычных
    позиций (anti-oversell + леджер); None → свободная строка, склад не тронут.

    composed_of — товары, из которых собраны свободные строки (наборы): в цену и склад не
    идут, но их срок заказа действует (FB-34.12).
    """
    if channel == "storefront":
        # AIS W4-5d: касса витрины — гейт готовности (флаг READINESS_SELL_GATE) до любых
        # записей и списаний. Кабинет/сидер/предложения владельца channel не передают.
        from django.db import connection

        from apps.core import readiness

        tenant = getattr(connection, "tenant", None)
        readiness.require_sell(tenant, readiness.goods_direction(tenant))
    norm, texts = [], []  # надписи — рядом: `norm` расходится по проверкам четвёрками
    for item in items:
        texts.append(inscription.clean(item[4]) if len(item) == 5 else "")
        if len(item) >= 4:
            product, variant, qty, options = item[:4]
        elif len(item) == 3:
            product, variant, qty, options = item[0], item[1], item[2], []
        else:
            product, variant, qty, options = item[0], None, item[1], []
        norm.append((product, variant, int(qty), list(options)))
        if (limit := inscription.problem(product, texts[-1])) is not None:
            raise BadInscription(title=str(product), limit=limit)
    # Комбо-набор (A4): (combo, [options], qty). Снимок состава — в modifiers.
    combo_norm = [(c, list(opts), int(q)) for c, opts, q in combos]
    custom_norm = []
    for line in custom_lines:
        title, unit_price, qty = line[0], line[1], line[2]
        product = line[3] if len(line) > 3 else None
        variant = line[4] if len(line) > 4 else None
        # P2 «ценовой слой»: 6-й элемент — снимок modifiers (напр. маркер
        # {"promo": id} — по нему возврат лимита кампании при отмене).
        mods = list(line[5]) if len(line) > 5 else []
        # VAT-2: 7-й элемент — ставка НДС строки (услуга/блюдо из свободной сборки
        # несут свою). None → снимок берётся из товара, иначе дефолт модели.
        vat = line[6] if len(line) > 6 else None
        # SH-22: 8-й элемент — снимок скидки акции {"list_price", "promotion"}
        # (промо-чекаут /p/<uuid>/kaufen/ знает обе цены; свободная строка — None).
        promo_snap = line[7] if len(line) > 7 else None
        custom_norm.append(
            (
                str(title),
                Decimal(str(unit_price)),
                int(qty),
                product,
                variant,
                mods,
                vat,
                promo_snap,
            )
        )
    if not norm and not combo_norm and not custom_norm:
        raise EmptyOrder()
    # W4-6b: «nur auf Anfrage» корзиной не продаётся — до лимитов акций и склада. Запрос
    # (quote: корзина-смета) и предложение владельца (offer) — не продажа, пропускаем.
    if source_channel not in ("quote", "offer"):
        # Свободные строки с товаром (чекаут акции `promotions.purchase`) — тоже.
        _check_not_request_only(
            [p for p, _v, _q, _o in norm] + [ln[3] for ln in custom_norm if ln[3] is not None]
        )
    if (
        any(qty < 1 for _p, _v, qty, _o in norm)
        or any(q < 1 for _c, _o, q in combo_norm)
        or any(q < 1 for _t, _u, q, _p, _v, _m, _r, _ps in custom_norm)
    ):
        raise ValueError("qty must be >= 1")

    # SF-4b (вариант A владельца): корзина/любой items-путь продаёт товар с
    # активной акцией-целью по ПРОМО-ЦЕНЕ. Лимит кампании списывается ЗДЕСЬ,
    # в той же atomic (conditional UPDATE claim_units; исчерпан → промо-
    # OutOfStock, checkout показывает «Aktionslimit erreicht»). Маркер
    # {"promo": id} едет в OrderItem.modifiers — возврат лимита при отмене
    # (_restore_promo_limits) и аналитика (deal_counts) читают его без правок.
    # custom_lines не трогаем (promotions.purchase кладёт маркер сам).
    line_discounts: dict[int, tuple] = {}  # строка → (акция или None, ступень, цена базы)
    claim_totals: dict = {}
    if apply_promotions and norm:
        from apps.promotions.line_price import line_price, product_units
        from apps.promotions.price_layer import product_promo_map, promo_line_price
        from apps.promotions.quantity_deals import deal_map

        promo_by_product = product_promo_map({p.pk for p, _v, _q, _o in norm})
        # KA-12 PR-3: количественные акции («3 für 2», «2. Stück −50 %», «ab 3 Stück») делят
        # позицию на подстроки. Цену выбирает одна функция с корзиной — `line_price`
        # (FB-34 D6: выгоднейшая из акции и скидки товара от количества, не складываем).
        # Лимит кампании — скидочными штуками; склад — по сумме подстрок.
        deals = deal_map({p.pk for p, _v, _q, _o in norm})
        units = product_units((p, q) for p, _v, q, _o in norm)
        expanded, split_texts = [], []
        spent: Counter = Counter()
        for (product, variant, qty, options), text in zip(norm, texts, strict=True):
            ln = line_price(
                product,
                variant,
                qty,
                units=units[product.pk],
                promo=promo_by_product.get(product.pk),
                deals=deals.get(product.pk),
            )
            # SF-10: вызывающий показал цену акции `expected` (корзина), а к этой
            # транзакции акция ушла с витрины (последнюю штуку купили) — не продаём
            # молча дороже, а отдаём «лимит исчерпан», как claim_units.
            expected = (expected_promos or {}).get(product.pk)
            if expected is not None and (ln.promo is None or ln.promo.pk != expected.pk):
                shown = promo_line_price(expected, product, variant)
                if shown is not None and ln.total > Decimal(str(shown)) * qty:
                    from apps.promotions.services import OutOfStock as PromoSoldOut

                    raise PromoSoldOut()
            for count, price, discounted in ln.parts:
                if discounted:
                    line_discounts[len(expanded)] = (ln.promo, ln.tier, price)
                    if ln.promo is not None:
                        prev = claim_totals.get(ln.promo.pk)
                        claim_totals[ln.promo.pk] = (ln.promo, (prev[1] if prev else 0) + count)
                expanded.append((product, variant, count, options))
                split_texts.append(text)
            delta = sum((Decimal(str(o.price_delta)) for o in options), Decimal("0"))
            spent[str(product.pk)] += int((ln.total + delta * qty) * 100)
        # FB-34 D6: `max_goods_cents` — {pk: центы}, посчитанные оформлением: между его расчётом
        # и этой транзакцией акция или скидка могла уйти. Дороже — отказ, а не тихая продажа.
        if any(cents > (max_goods_cents or {}).get(pk, cents) for pk, cents in spent.items()):
            raise PriceChanged()
        norm, texts = expanded, split_texts
        # KA-12 PR-5: «nur Neukunden» / «einmal pro Kunde» — до списания лимита.
        if source_channel not in ("quote", "offer"):
            from apps.promotions import eligibility

            eligibility.check(
                [promo for promo, _qty in claim_totals.values()], email=email, phone=phone
            )
    # R3: атомарное списание; OutOfStock → откат, заказа нет. Custom-строки с
    # привязкой к товару резервируют сток тем же путём (цена всё равно из строки).
    custom_reserve = [
        (p, v, q, []) for _t, _u, q, p, v, _m, _r, _ps in custom_norm if p is not None
    ]
    # KA-12 PR-4 (ревью): подарок — только корзине витрины: покупка по акции, Anprobe и прочие
    # пути его не показывали — он не должен приходить к ним молча.
    with_gift = with_gift and apply_promotions and source_channel not in ("quote", "offer")
    # 34d1: все строки заказа — в общем порядке и до первого списания. Какой подарок выпадет,
    # решит сумма, поэтому берём все возможные.
    presents = []
    if with_gift:
        from apps.promotions import gifts

        presents = gifts.possible()
    lock_for_sale(
        [*claim_totals, *(g.pk for g in presents)],
        [(p, v) for p, v, _q, _o in norm + custom_reserve] + [(g.product, None) for g in presents],
    )
    if claim_totals:
        from apps.promotions.price_layer import claim_units

        for promo, total_qty in claim_totals.values():
            claim_units(promo, total_qty)
    delivery = fulfillment == Order.FULFILLMENT_DELIVERY
    if delivery:
        pickup_slot = None  # KA-W1: окно самовывоза у доставки не бывает
    # KA-W1: ёмкость окна — под advisory-блокировкой в этой же транзакции;
    # SlotFull откатывает и лимит акции, и (ниже не дошедшее) списание склада.
    from . import pickup_number, pickup_slots, preorder

    # KA-12 GA-9: Tageskarte по дню выдачи — и у строк акций с товаром. Не действует на
    # запрос (quote — не продажа) и на предложение владельца (offer — он сам собрал состав).
    if source_channel not in ("quote", "offer"):
        _check_menu_days(norm + custom_reserve, pickup_slot)
    all_products = preorder.cart_products(norm + custom_reserve, combo_norm) + list(composed_of)
    # FB-34.12: срок заказа — у продажи; запрос, предложение владельца и Anprobe его не ждут
    ready_from = None
    if source_channel not in ("quote", "offer") and reserve_expires_at is None:
        ready_from = _check_lead_days(all_products, pickup_slot, delivery=delivery)
    # «Heute ausverkauft» — на день выдачи; магазин без окон продаёт «на сейчас». Запросу без дня
    # отметка не мешает: день назовёт владелец.
    by_day = preorder.day_is_chosen()
    if source_channel != "quote" or pickup_slot or not by_day:
        day = _slot_day(pickup_slot) if pickup_slot else ready_from
        _check_sold_out(all_products, day if day and by_day else timezone.localdate())
    pickup_slots.claim(pickup_slot, pickup_capacity)
    _reserve_stock(norm + custom_reserve)
    customer = _get_or_create_customer(name=name, email=email, phone=phone)
    shipping = int(shipping_cents) if delivery else 0
    if norm:
        currency = norm[0][0].currency
    elif combo_norm:
        currency = combo_norm[0][0].currency or "EUR"
    else:
        currency = "EUR"
    order = Order.objects.create(
        customer=customer,
        reference_code=_unique_order_code(),
        # номер — тому, что забирают у прилавка: не доставке, не столику, не запросу (quote)
        pickup_number=pickup_number.take()
        if source_channel != "quote" and not delivery and not (table_number or "").strip()
        else None,
        note=note,
        table_number=(table_number or "").strip()[:20],
        pickup_location="" if delivery else (pickup_location or "").strip()[:200],
        pickup_slot=pickup_slot,
        ready_from=ready_from,
        source_channel=(source_channel or "")[:50],
        total=Decimal("0"),
        currency=currency,
        fulfillment=Order.FULFILLMENT_DELIVERY if delivery else Order.FULFILLMENT_PICKUP,
        shipping_address=(shipping_address or "").strip()[:1000] if delivery else "",
        shipping_cents=shipping,
        # SHP-2: снимок способа (компания, пункт выдачи, подпись) — только известные поля
        **_shipping_fields(shipping_snapshot),
        # E-7: способ оплаты известен ДО создания (пикер checkout) — письмо
        # `created` рендерится внутри этой функции и должно его видеть.
        payment_method=payment_method,
        # SH-23: тип покупателя и реквизиты фирмы — снимком на заказе (счёт
        # юрлицу требует их по § 14 UStG, и они не должны меняться задним числом).
        customer_type=customer_type,
        billing_company=(billing_company or "").strip()[:200],
        billing_vat_id=(billing_vat_id or "").strip()[:30],
        billing_address=(billing_address or "").strip()[:1000],
        # SH-23 (Р-4): срок оплаты — счёт до Zahlungsziel, Vorkasse 3 дня;
        # None = удержание не ограничено (оплата на месте / онлайн).
        payment_due_at=payment_due_at,
        # M3 Boutique: дедлайн Anprobe-резерва задаётся ДО письма `created` —
        # enqueue_order_email ремапит его на unverbindlich-текст.
        reserve_expires_at=reserve_expires_at,
        # FB-33 M2i-34: готовый снимок ответов на свои вопросы оформления (вьюха корзины) —
        # хранится как есть; на суммы не влияет
        custom_answers=custom_answers if isinstance(custom_answers, dict) else {},
    )
    from apps.crm.companies import link_deal

    link_deal(order)  # CO-2c: фирма → справочник по USt-IdNr
    total = Decimal("0")
    # Решение владельца 2026-10-30: часть суммы, уже уменьшенная акцией, — промокод
    # без флага `combinable` её не трогает (скидки не суммируются).
    promo_total = Decimal("0")
    for idx, (product, variant, qty, options) in enumerate(norm):
        # DecimalField не приводит атрибут у не перезагруженных из БД
        # инстансов — нормализуем явно. Цена варианта: своя или base_price.
        base = variant.price_value if variant is not None else product.base_price
        # A4b: надбавки модификаторов входят в unit_price; снимок — отдельно.
        deltas = sum((Decimal(str(o.price_delta)) for o in options), Decimal("0"))
        # SF-4b: применимая акция заменяет БАЗУ строки (дельты опций — поверх).
        line_promo, tier, line_base = line_discounts.get(idx, (None, None, None))
        list_price = None
        if line_base is not None:
            unit_price = line_base + deltas
            # SH-22: листовая цена той же строки (база каталога + те же опции) —
            # снимком, иначе показать выгоду позже нечем: цены акции живые.
            list_price = Decimal(str(base)) + deltas
        else:
            unit_price = Decimal(str(base)) + deltas
        # Фидбэк 2026-08-04: артикул опции — в снимок (печать в заказе/PDF).
        # MX-0: id опции в снимке — сводный учёт доп-продаж и агрегаты «сколько
        # продано опции X» (немецкая метка — не ключ: переименование рвало историю).
        modifiers = [
            {
                "id": str(o.pk),
                "label": o.label,
                "delta": str(o.price_delta),
                **({"sku": o.sku} if o.sku else {}),
            }
            for o in options
        ]
        if line_promo is not None:
            # тот же dict-элемент, что кладёт promotions.services.purchase —
            # modifiers__contains матчит частично, возврат/аналитика едины.
            modifiers.append({"promo": str(line_promo.pk), "label": "Aktion"})
        label = variant.label if variant is not None else ""
        title = f"{product} · {label}" if label else str(product)
        item = OrderItem.objects.create(
            order=order,
            product=product,
            variant=variant,
            variant_label=label,
            # «везде артикул»: снимок Art.-Nr. (вариантный приоритетнее товарного).
            sku=(variant.sku if variant is not None and variant.sku else product.sku),
            qty=qty,
            unit_price=unit_price,
            title_snapshot=title[:200],
            modifiers=modifiers,
            inscription=texts[idx],
            # SH-4: снимок ставки НДС товара (документ не переписывается, если
            # ставку в каталоге потом поменяли).
            vat_rate=product.vat_rate,
            # ERP-1: снимок EK — маржа истории больше не дрейфует с ценой закупки.
            cost_price=(variant.cost_value if variant is not None else product.cost_price),
            # SH-22: снимок скидки акции (листовая цена + кампания + её название).
            list_price=list_price,
            promotion=line_promo,
            promo_label=_tier_label(tier) if tier else _promo_title(line_promo),
        )
        if line_base is not None:
            promo_total += unit_price * qty
        # U-D3: залогировать списание в склад-леджер (append-only, в той же atomic
        # create_order, что и декремент _reserve_stock). Только учитываемый остаток
        # (stock_quantity != None); идемпотентно по позиции (source_ref=item.pk).
        tracked = variant if variant is not None else product
        if tracked.stock_quantity is not None:
            record_movement(
                product=product,
                variant=variant,
                kind="sale",
                delta=-qty,
                source="order",
                source_ref=str(item.pk),
                note=order.reference_code,
            )
        total += unit_price * qty
    # Комбо-позиции (A4): одна OrderItem на набор, product=None, состав в modifiers.
    if combo_norm:
        from apps.catalog.combos import combo_price, combo_snapshot

        for combo, options, qty in combo_norm:
            unit_price = combo_price(combo, options)
            OrderItem.objects.create(
                order=order,
                product=None,
                combo=combo,
                qty=qty,
                unit_price=unit_price,
                title_snapshot=str(combo.name)[:200],
                modifiers=combo_snapshot(combo, options),
                # VAT-2: ставка набора снимком — меню-сет гастро уходил в документ
                # по 19 %, потому что у комбо ставки не было вовсе.
                vat_rate=combo.vat_rate,
            )
            total += unit_price * qty
    # LS-3: custom-строки — цена/название заморожены (персональное предложение);
    # позиции с товаром логируют списание в леджер (как обычные), свободные — нет.
    for title, unit_price, qty, product, variant, mods, line_vat, promo_snap in custom_norm:
        label = variant.label if variant is not None else ""
        _sku = ""
        if variant is not None and variant.sku:
            _sku = variant.sku
        elif product is not None:
            _sku = product.sku
        item = OrderItem.objects.create(
            order=order,
            product=product,
            variant=variant,
            variant_label=label,
            sku=_sku,
            qty=qty,
            unit_price=unit_price,
            title_snapshot=title[:200],
            modifiers=mods,
            # SH-4/VAT-2: у строки с товаром — его ставка; у свободной строки —
            # переданная явно (блюдо, услуга), иначе дефолт модели.
            **(
                {"vat_rate": product.vat_rate}
                if product is not None
                else ({"vat_rate": line_vat} if line_vat is not None else {})
            ),
            # ERP-1: EK-снимок у складских custom-строк (свободные — без).
            cost_price=(
                variant.cost_value
                if variant is not None
                else (product.cost_price if product is not None else None)
            ),
            # SH-22: снимок скидки акции для промо-чекаута (см. 8-й слот).
            list_price=(promo_snap or {}).get("list_price"),
            promotion=(promo_snap or {}).get("promotion"),
            promo_label=_promo_title((promo_snap or {}).get("promotion")),
        )
        if (promo_snap or {}).get("promotion") is not None:
            promo_total += unit_price * qty
        tracked = variant if variant is not None else product
        if tracked is not None and tracked.stock_quantity is not None:
            record_movement(
                product=product,
                variant=variant,
                kind="sale",
                delta=-qty,
                source="order",
                source_ref=str(item.pk),
                note=order.reference_code,
            )
        total += unit_price * qty
    # KA-12 PR-4: «Gratis-Artikel ab Bestellwert» — та же функция, что корзина (`gifts.pick`).
    if with_gift:
        _add_gift(order, total, presents)
    # Промокод (A4): скидка на сумму товаров+комбо (до доставки). Гашение под
    # блокировкой (redeem_voucher) — анти-двойное-списание; сбой → без скидки.
    discount = Decimal("0")
    voucher_lost = False
    if voucher_code:
        from apps.promotions.services import VoucherError, spend_voucher

        # B1.5: расчёт+списание атомарно (единая точка; balance — частично).
        try:
            disc_cents, voucher = spend_voucher(
                voucher_code, int(total * 100), int(promo_total * 100)
            )
            discount = Decimal(disc_cents) / 100
            order.voucher_code = voucher_code[:12]
            order.discount_cents = disc_cents
            # KA-12 B2-1: сертификат с остатком — оплата, промокод — Rabatt.
            if getattr(voucher, "balance_cents", None) is not None:
                order.voucher_paid_cents = disc_cents
        except VoucherError as exc:
            voucher_lost = True
            logger.info("orders: voucher not applied (%s)", exc)
    # Товары с наборами минус код — не больше, чем показала корзина: код мог истечь, и молча
    # продать дороже нельзя. Заказа нет (откат), покупатель видит новую сумму.
    if max_total_cents is not None and int((total - discount) * 100) > max_total_cents:
        raise PriceChanged(voucher=voucher_lost)
    order.total = total - discount + Decimal(shipping) / 100  # G4: доставка в итог
    order.save(
        update_fields=[
            "total",
            "voucher_code",
            "discount_cents",
            "voucher_paid_cents",
            "updated_at",
        ]
    )
    # письма клиенту/владельцу — Notification в этой же транзакции,
    # доставка после коммита (D2b)
    from .notifications import enqueue_order_email

    enqueue_order_email(order, "created")
    # C2: «спросил с сайта → купил» остаётся ОДНОЙ беседой (fail-soft, только при
    # ровно одном открытом треде клиента без привязки).
    from apps.inbox.deal_threads import adopt_open_thread, deal_ref_label

    adopt_open_thread(
        order.customer,
        ref_kind="order",
        ref_id=order.reference_code,
        ref_label=deal_ref_label("order", order.reference_code),
    )
    return order

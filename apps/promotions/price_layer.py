"""P3 «ценовой слой»: акции на УСЛУГИ — правила применения и чекаут (2026-08-03).

План promo-price-layer-plan-2026-08-03 §3. Акция с целью-услугой действует
только в рамках `target_rules` (дни недели / окно часов / конкретный мастер —
«счастливые часы»); чекаут — штатный `booking.services.book` с промо-ценой
снаружи (anti-double-book цел), лимит кампании списывается в ТОЙ ЖЕ транзакции
(conditional UPDATE — тот же приём, что у reserve/purchase). Занятый слот
откатывает и лимит — фантомного списания нет.
"""

from django.db import models, transaction
from django.db.models import F
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from apps.aggregator.stock_sync import touch_promotion

from .models import Promotion
from .services import OutOfStock


def claim_units(promotion, quantity: int) -> None:
    """Списать лимит кампании (None = без лимита, но акция обязана быть active).

    Единственная гарантия «не в минус» без блокировки строки — conditional
    UPDATE с F() (замок конкуренции: test_concurrency). Бросает OutOfStock."""
    if promotion.available_quantity is not None:
        rows = Promotion.objects.filter(
            id=promotion.id,
            status="active",
            available_quantity__gte=quantity,
        ).update(available_quantity=F("available_quantity") - quantity)
        if rows == 0:
            raise OutOfStock()
        touch_promotion(promotion.id)  # T-8.26 п.3: «Ausverkauft» в каталоге города
    elif promotion.status != "active":
        raise OutOfStock()


def return_units(promotion_id, quantity: int) -> None:
    """Вернуть лимит кампании (отмена сделки). Идемпотентность — на вызывающем
    FSM (терминальный статус не перезаходится); waitlist — как у резервов."""
    from .services import notify_waitlist_available

    Promotion.objects.filter(id=promotion_id, available_quantity__isnull=False).update(
        available_quantity=F("available_quantity") + quantity
    )
    touch_promotion(promotion_id)  # T-8.26 п.3
    promo = Promotion.objects.filter(id=promotion_id).first()
    if promo is not None:
        notify_waitlist_available(promo)


def rules_match(rules, start, resource_id=None) -> bool:
    """Проверка `target_rules` для момента `start` (aware local) и мастера.

    Ключи (все опциональны; пустые правила = всегда действует):
    weekdays: [0..6] (Mo=0) · hour_from/hour_to: int (окно [from, to),
    to может быть меньше from — «через полночь») · resource_id: str.
    Мусор в правилах трактуем консервативно: непонятное ограничение = НЕ
    совпало (fail-closed — промо-цену нельзя раздать по ошибке разметки)."""
    if not isinstance(rules, dict) or not rules:
        return True
    from django.utils import timezone

    local = timezone.localtime(start)
    weekdays = rules.get("weekdays")
    if weekdays is not None:
        if not isinstance(weekdays, list) or local.weekday() not in weekdays:
            return False
    hour_from, hour_to = rules.get("hour_from"), rules.get("hour_to")
    if hour_from is not None or hour_to is not None:
        try:
            lo = int(hour_from) if hour_from is not None else 0
            hi = int(hour_to) if hour_to is not None else 24
        except (TypeError, ValueError):
            return False
        h = local.hour
        inside = lo <= h < hi if lo <= hi else (h >= lo or h < hi)
        if not inside:
            return False
    want_resource = rules.get("resource_id")
    if want_resource:
        if resource_id is None or str(resource_id) != str(want_resource):
            return False
    return True


def deal_counts(promotion) -> dict:
    """P7: сделки акции на новых рельсах — заказы (маркер {"promo": id} в
    OrderItem.modifiers), брони услуг и номеров (FK). Отменённые не считаем
    (им возвращён лимит кампании) — конверсия честная."""
    from apps.booking.models import Booking
    from apps.orders.models import OrderItem
    from apps.stays.models import StayBooking

    orders = (
        OrderItem.objects.filter(modifiers__contains=[{"promo": str(promotion.pk)}])
        .exclude(order__status="cancelled")
        .values("order_id")
        .distinct()
        .count()
    )
    bookings = (
        Booking.objects.filter(promotion=promotion).exclude(status=Booking.STATUS_CANCELLED).count()
    )
    stays = (
        StayBooking.objects.filter(promotion=promotion)
        .exclude(status=StayBooking.STATUS_CANCELLED)
        .count()
    )
    return {
        "orders": orders,
        "bookings": bookings,
        "stays": stays,
        "total": orders + bookings + stays,
    }


def promo_line_price(promo, product, variant=None):
    """SF-4b (вариант A владельца): промо-цена СТРОКИ корзины/заказа или None.

    Применимость: промо действует только на строку, чья база = base_price
    товара (без варианта или вариант без своей цены) — `new_price` выводится
    из базовой цены, вариант с собственной ценой едет по полной. Дельты
    модификаторов добавляются ПОВЕРХ снаружи."""
    if promo is None or product is None or promo.product_id != product.pk:
        return None
    if getattr(product, "primary_action", "") == "request":
        return None  # W4-6b: «nur auf Anfrage» корзиной не продаётся — промо-цены нет
    if variant is not None and getattr(variant, "price", None) is not None:
        return None
    return promo.new_price


def one_price(product) -> bool:
    """Цена акции одна при любом выборе: варианта со своей ценой нет (его корзина не снижает)."""
    return all(v.price is None for v in getattr(product, "active_variants", ()))


def attach_promos(products, *, with_lowest=True):
    """SF-4b: bulk-атрибуты промо для карточных поверхностей (каталог/главная/
    related/upsell/wishlist/quick-add): `promo`, `promo_price` (None, если
    у варианта своя цена — «from …» с промо врал бы), `promo_badge`, `promo_lowest`
    (§11 PAngV: карточка с промо-ценой анонсирует снижение — референс рядом).

    Один запрос акций + один батч PriceLog; без акций — ноль лишних запросов."""
    from apps.catalog.prefetch import prefetch_cards

    # KA-12 E10: карточка читает варианты/опции (`has_variants` ниже, в шаблоне —
    # ещё 3–4 раза) — одним запросом на список вместо запроса на свойство.
    products = prefetch_cards(products)
    pmap = product_promo_map([p.pk for p in products])
    if pmap:
        # SF-7: цена сравнения (30 дней до старта + прошлые акции) — батчем на
        # страницу; нужна и без `with_lowest` — `has_discount` читает её всегда.
        from . import reference_price

        # у акции — тот же товар с готовыми вариантами, а не свой запрос на каждую
        for p in products:
            promo = pmap.get(p.pk)
            if promo is not None and promo.product_id == p.pk:
                promo.product = p
        reference_price.attach(list(pmap.values()))
    for p in products:
        # W4-6b: у «nur auf Anfrage» нет цены корзины — ни бейджа, ни «−10 % von 0».
        promo = None if getattr(p, "primary_action", "") == "request" else pmap.get(p.pk)
        p.promo = promo
        p.promo_price = promo_line_price(promo, p) if promo and one_price(p) else None
        # SF-7 (§11 PAngV): объявлять снижение — только от цены сравнения. Акция,
        # чья цена не ниже минимума 30 дней, продаёт по своей цене, но без
        # зачёркнутой цены, процента и «Sie sparen».
        announce = bool(promo and p.promo_price is not None and promo.has_discount)
        pct = promo.discount_percent_display if announce else None
        # festpreis без процента раньше вырождался в одинокий «%» — человеческая
        # подпись честнее (находка сверки Sparfuchs-ТЗ).
        # PR-2: «−1,00 €» — выгода в евро и подписана в евро (процент от неё вводил бы в заблуждение).
        off = promo.discount_off_label if announce else ""
        p.promo_badge = off or (f"−{pct} %" if pct else (_("Aktion") if promo else ""))
        p.promo_old = promo.old_price if announce else None
        p.promo_lowest = promo.lowest_30d_display if announce and with_lowest else None
        # DL-19: выгода в евро — формам «Regal»/«Deal-Kachel» она нужна строкой
        # («Sie sparen 0,50 €»); в шаблоне вычесть нельзя, а второй запрос ради
        # этого не нужен — обе цены уже здесь.
        p.promo_savings = (p.promo_old - p.promo_price) if p.promo_old is not None else None
    return products


def promo_for_product(product):
    """P6: активная акция на товар → Promotion | None (для показа на витрине;
    чекаут по промо-цене живёт на детали АКЦИИ — /p/<uuid>/kaufen/).

    При нескольких — максимальная выгода клиенту (минимальная new_price). PR-1: тот же
    резолвер, что карточки/корзина/чекаут (своя акция · категория · весь магазин)."""
    if product is None:
        return None
    return product_promo_map([product.pk]).get(product.pk)


def _is_gift(promo) -> bool:
    meta = promo.metadata if isinstance(promo.metadata, dict) else {}
    return bool(meta.get("gift_min_order"))


def _usable(promo, now, timeless_only) -> bool:
    if timeless_only and promo.target_rules:
        return False
    return rules_match(promo.target_rules, now)


def _scope_q():
    """PR-1: акции на категорию / весь магазин (процент или «−X €» — PR-2)."""
    return (
        models.Q(
            product__isnull=True,
            service__isnull=True,
            stay_unit__isnull=True,
            combo__isnull=True,
            price_override__isnull=True,
            compare_at_price__isnull=True,
        )
        & (models.Q(discount_percent__isnull=False) | models.Q(discount_off__isnull=False))
        & (models.Q(whole_shop=True) | models.Q(category__isnull=False))
    )


def _category_chains(products) -> dict:
    """{product_id: {category_id, parent_id, …}} — товар входит в акцию категории и
    всех её предков (подкатегория «Vollkornbrot» — часть «Brot»)."""
    from apps.catalog.models import Category

    parents = dict(Category.objects.values_list("pk", "parent_id"))
    out = {}
    for product in products:
        chain, cur, guard = set(), product.category_id, 0
        while cur is not None and cur not in chain and guard < 20:
            chain.add(cur)
            cur, guard = parents.get(cur), guard + 1
        out[product.pk] = chain
    return out


def scope_copy(promo, product):
    """Виртуальная копия акции области, привязанная к товару: все цены/§11/бейджи
    считаются свойствами модели от ЭТОГО товара. Сохранить нельзя (Promotion.save)."""
    import copy

    clone = copy.copy(promo)
    # copy.copy делит `_state` (и кэш связей) с оригиналом — без своей копии
    # `clone.product = …` переписал бы товар и у настоящей акции.
    clone._state = copy.copy(promo._state)
    clone._state.fields_cache = dict(promo._state.fields_cache)
    clone.__dict__.pop("_prior_low", None)
    clone.product = product
    clone._scope_virtual = True
    clone._scope_origin = promo.scope_kind
    clone._scope_origin_pk = promo.pk
    return clone


def product_promo_map(product_ids, *, now=None, timeless_only=False, light=False):
    """P6: bulk-версия для карточек листинга — {product_id: Promotion} одним
    запросом (без N+1 на странице каталога).

    KA-12 E3.6: акция с окном (`target_rules` дни/часы) действует только внутри
    окна — та же проверка у карточки, корзины и create_order («показано =
    списано»; момент — время ЗАКАЗА). `timeless_only` — для внешних фидов (Google
    не знает часовых окон): акции с правилами туда не уходят вовсе.

    KA-12 PR-1: + акции на категорию (с подкатегориями) и на весь магазин — копией
    с этим товаром; правило конфликта прежнее: лучшая цена клиенту, без суммирования.
    `light` — нужны только цены (фильтр, счётчик по всему каталогу): у товара акции области
    загружены лишь раздел и цена, показывать такую акцию нельзя."""
    now = now or timezone.now()
    product_ids = list(product_ids)
    out = {}
    scoped = []
    if not product_ids:
        return out
    # Стабильный порядок: при равной цене побеждает более ранняя акция — иначе выбор
    # (и вместе с ним фид Merchant: mystery исключает товар) зависел бы от порядка строк.
    # SF-9: без mystery — см. `promo_for_product`. PR-1: акции области — тем же запросом.
    for promo in (
        Promotion.objects.filter(Promotion.on_sale_q())
        .filter(models.Q(product_id__in=product_ids) | _scope_q())
        .exclude(discount_style="mystery")
        .select_related("product")
        .order_by("created_at", "pk")
    ):
        if not _usable(promo, now, timeless_only):
            continue
        if _is_gift(promo):  # PR-4: подарок не меняет цену товара — отдельная строка 0 €
            continue
        if promo.product_id is None:
            if not promo.price_condition:
                scoped.append(promo)
            continue
        if not promo.lowers_price:
            continue
        cur = out.get(promo.product_id)
        if cur is None or promo.new_price < cur.new_price:
            out[promo.product_id] = promo
    if not scoped:
        return out
    from apps.catalog.models import Product

    goods = Product.objects.filter(pk__in=product_ids)
    products = list(goods.only("category", "base_price") if light else goods)
    chains = _category_chains(products) if any(p.category_id for p in scoped) else {}
    for product in products:
        for promo in scoped:
            if not (promo.whole_shop or promo.category_id in chains.get(product.pk, ())):
                continue
            clone = scope_copy(promo, product)
            # Ревью PR-2: «−1 € auf alle» не делает дешёвый товар бесплатным — пропуск.
            if not clone.lowers_price or not clone.new_price or clone.new_price <= 0:
                continue
            cur = out.get(product.pk)
            if cur is None or clone.new_price < cur.new_price:
                out[product.pk] = clone
    return out


def service_promos(service):
    """P6: активные акции услуги с ценой (материализованный список — сетка слотов
    зовёт матчер десятки раз, запрос к БД нужен один)."""
    if service is None:
        return []
    return [
        p
        for p in Promotion.objects.filter(Promotion.on_sale_q(), service=service).exclude(
            discount_style="mystery"
        )
        if p.new_price is not None and not p.price_condition
    ]


def service_promos_map(service_pks) -> dict:
    """{service_pk: [акции]} — `service_promos` для многих услуг одним запросом."""
    out = {}
    rows = Promotion.objects.filter(Promotion.on_sale_q(), service_id__in=list(service_pks))
    for p in rows.exclude(discount_style="mystery"):
        if p.new_price is not None and not p.price_condition:
            out.setdefault(p.service_id, []).append(p)
    return out


def promo_for_service(service, start, resource_id=None, promos=None):
    """Активная акция на услугу, действующая в момент `start` у мастера.

    → (promotion, price_cents) или None. При нескольких — максимальная выгода
    клиенту (минимальная цена), как «не суммируем, берём лучшее» у stays.
    `promos` — предзагруженный `service_promos()` (сетка слотов, без N+1)."""
    if service is None:
        return None
    if promos is None:
        promos = Promotion.objects.filter(Promotion.on_sale_q(), service=service)
    best = None
    for promo in promos:
        if promo.discount_style == "mystery":
            continue  # SF-9: сетка слотов/форма раскрыли бы секрет
        if promo.price_condition:
            continue  # В2: условие не применяется к одиночной записи
        if not rules_match(promo.target_rules, start, resource_id):
            continue
        price = promo.new_price
        if price is None:
            continue
        cents = int(round(float(price) * 100))
        if best is None or cents < best[1]:
            best = (promo, cents)
    return best


# KA-12 E6.4c: публичного вызова нет. Подключая к витрине — пропустить через
# booking.public_views._no_show_gate (правило «Anzahlung nach Nichterscheinen»).
@transaction.atomic
def purchase_service(
    promotion,
    *,
    resource,
    start,
    end,
    name,
    email="",
    phone="",
    note="",
    source_channel="",
    channel="",
):
    """Чекаут акции-услуги СТАНДАРТНОЙ бронью (двойное списание в одной
    транзакции): лимит кампании + слот мастера (anti-double-book штатный).
    SlotTaken/ResourceClosed откатывают и лимит. Правила времени/мастера
    проверяются здесь же — API нельзя обойти хитрым POST'ом."""
    from apps.booking import services as booking_services

    if promotion.service_id is None:
        raise ValueError("promotion has no service target")
    if promotion.price_condition:
        raise ValueError("conditional promotion is not sold online")  # В2
    if not rules_match(promotion.target_rules, start, resource.pk):
        raise OutOfStock()  # вне окна акции — по промо-цене не продаём
    price = promotion.new_price
    return booking_services.book(
        resource,
        channel=channel,  # AIS W4-5d: витрина обязана передать "storefront"
        start=start,
        end=end,
        name=name,
        email=email,
        phone=phone,
        note=note,
        source_channel=source_channel or "promo",
        service=promotion.service,
        price_cents=int(round(float(price) * 100)) if price is not None else 0,
        promotion=promotion,  # лимит кампании — внутри atomic book()
    )


def stay_promos(unit_ids) -> dict:
    """{номер: [акции в продаже]} одним запросом — для `stay_promo(…, promos=…)` списком."""
    out = {uid: [] for uid in unit_ids}
    for promo in Promotion.objects.filter(
        Promotion.on_sale_q(), stay_unit_id__in=list(out)
    ).exclude(discount_style="mystery"):
        out[promo.stay_unit_id].append(promo)
    return out


def stay_promo(unit, arrival=None, *, promos=None):
    """P4: активная акция на номер → (promotion, percent, label) | None.

    Скидка задаётся процентом (`discount_percent`); правило окна проживания —
    `target_rules {"stay_from","stay_to"}` (ISO-даты, проверяется ЗАЕЗД;
    мусор = fail-closed). При нескольких — максимальный процент (норма G4)."""
    from datetime import date

    if unit is None:
        return None
    best = None
    # SF-9: mystery — не часть цены номера (quote/«ab …»/бейдж раскрыли бы секрет).
    for promo in stay_promos([unit.pk])[unit.pk] if promos is None else promos:
        if promo.price_condition:
            continue  # В2: условие не применяется ко всей брони
        percent = promo.discount_percent or 0
        if not percent:
            continue
        rules = promo.target_rules if isinstance(promo.target_rules, dict) else {}
        frm, to = rules.get("stay_from"), rules.get("stay_to")
        if (frm or to) and arrival is not None:
            try:
                if frm and arrival < date.fromisoformat(frm):
                    continue
                if to and arrival > date.fromisoformat(to):
                    continue
            except (TypeError, ValueError):
                continue  # кривые правила = акция не действует
        if best is None or percent > best[1]:
            title = promo.title.get("de") or next(iter(promo.title.values()), "Aktion")
            # I18N-13: метка попадает в снимок брони — язык БИЗНЕСА.
            from apps.stays.pricing import label_locale

            with translation.override(label_locale()):
                label = _("Aktion −%(pct)s%% · %(title)s") % {"pct": percent, "title": title}
            best = (promo, percent, label[:80])
    return best


def mystery_promo_for_product(product):
    """SF-9: активная акция-сюрприз на товар — только для нейтрального баннера
    «Überraschungsaktion» на детали товара (без цены и процента)."""
    if product is None:
        return None
    return (
        Promotion.objects.filter(Promotion.on_sale_q(), product=product, discount_style="mystery")
        .order_by("created_at", "pk")
        .first()
    )

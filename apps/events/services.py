"""Покупка билета на событие с анти-овердрафтом мест (A6).

Внутри транзакции блокируем строку Event (select_for_update — конкурентные
покупки сериализуются), считаем проданные места и пускаем, только если
capacity безлимитна или хватает мест. Customer переиспользуется по email.
"""

import secrets
import string
from decimal import Decimal

from django.db import models, transaction

from apps.promotions.models import Customer

from . import ticket_lines
from .models import Event, EventWaitlistEntry, InstallmentPlan, Ticket, TicketWaiver

_ALPHABET = string.ascii_uppercase + string.digits


class SoldOut(Exception):
    """Не хватает свободных мест на запрошенное количество."""

    def __init__(self, available=0, label=""):
        self.available = available
        self.label = label  # вид билета, на который не хватило мест; "" — мест нет у события
        super().__init__(f"sold out (available {available})")


class TierClosed(Exception):
    """KA-12 T-3: выбранная ранняя цена (тир с датой `until`) уже не продаётся."""


class TierUnknown(ValueError):
    """Витрина прислала заказ без вида билета или с чужим видом, а у события виды есть."""


class EventNotBookable(Exception):
    """Событие не опубликовано / отменено."""


class EventOver(EventNotBookable):
    """FB-33 21i: событие прошло — витрина больше не бронирует, не пишет в лист ожидания и не
    начинает оплату. Наследник `EventNotBookable`: кто ловит общее «недоступно», ловит и это."""


def is_over(event, now=None) -> bool:
    """FB-33 21i: «событие прошло» — его конец (`ends_at`, без него — `starts_at`) раньше
    «сейчас». Сравниваются моменты времени (aware), поэтому пояс и переход на летнее время
    на ответ не влияют; идущее событие (начато, не кончилось) и граница «ровно сейчас» —
    ещё не прошло. Единственное правило для брони, листа ожидания, оплаты и формы детали."""
    from django.utils import timezone

    end = event.ends_at or event.starts_at
    return end is not None and end < (now or timezone.now())


def has_started(event, now=None) -> bool:
    """FB-33 26c: «событие началось» — `starts_at <= now` (граница «ровно сейчас» — уже
    началось). Правило «до начала»: доплата и напоминание об оплате билета, данные участников,
    перенос билета, продвижение на портале, Stornogebühr «ab Beginn»."""
    from django.utils import timezone

    return event.starts_at is not None and event.starts_at <= (now or timezone.now())


def not_started_q(now, prefix: str = ""):
    """FB-33 26c: выборка «ещё не началось» — пара `has_started` для запросов
    (`prefix="event__"` — по связи билета)."""
    from django.db.models import Q

    return Q(**{f"{prefix}starts_at__gt": now})


def not_over_q(now, prefix: str = ""):
    """FB-33 26c: выборка «ещё не прошло» — пара `is_over` для запросов: конец не раньше
    «сейчас», без `ends_at` — начало. Идущее событие сюда входит."""
    from django.db.models import Q

    return Q(**{f"{prefix}ends_at__gte": now}) | Q(
        **{f"{prefix}ends_at__isnull": True, f"{prefix}starts_at__gte": now}
    )


class PromoInvalid(Exception):
    """Подарочный/промо-код указан, но не применим (нет/просрочен/исчерпан/мин)."""


class WaiverRequired(Exception):
    """Событие требует подписанный отказ (R8), но подпись не предоставлена."""


def map_point(event, tenant) -> dict | None:
    """R6 / RT2: точка карты страницы события — координаты события, иначе адрес бизнеса; у
    онлайн-события точки нет. {"lat", "lng"} (float) либо None. Только поля события и бизнеса —
    без запросов. FB-33 M5d-8: вынос из `public_views.veranstaltung_detail` — её же зовёт окно
    «Inhalt» (проба «Punkt auf der Karte», `apps/core/window_parts.py::_PROBES`)."""
    lat = event.latitude if event.latitude is not None else getattr(tenant, "latitude", None)
    lng = event.longitude if event.longitude is not None else getattr(tenant, "longitude", None)
    if lat is None or lng is None or event.is_online:
        return None
    return {"lat": float(lat), "lng": float(lng)}


def quote_voucher(code, base_cents) -> int:
    """Оценка скидки кода для суммы (read-only, без гашения); 0 — не применим."""
    code = (code or "").strip().upper()
    if not code:
        return 0
    from apps.loyalty.models import Voucher
    from apps.promotions.services import preview_discount

    voucher = Voucher.objects.filter(code=code).first()
    return preview_discount(voucher, base_cents) if voucher else 0  # B1.7: единый потолок


def _apply_voucher(code, base_cents):
    """(discount_cents, code_snapshot) для кода (R4), атомарно гасит. Пусто → (0, "").
    Код задан, но не применим → PromoInvalid. Зеркало stays._apply_voucher."""
    code = (code or "").strip().upper()
    if not code:
        return 0, "", 0
    from apps.promotions.services import VoucherError, spend_voucher

    # B1.5: расчёт+списание атомарно (единая точка; balance-сертификат — частично).
    try:
        discount, voucher = spend_voucher(code, base_cents)
    except VoucherError as exc:
        raise PromoInvalid() from exc
    # KA-12 B2-1: сертификат с остатком — оплата (третий элемент), промокод — Rabatt.
    paid = discount if getattr(voucher, "balance_cents", None) is not None else 0
    return discount, code, paid


def _unique_ticket_code() -> str:
    for _ in range(10):
        code = "E-" + "".join(secrets.choice(_ALPHABET) for _ in range(6))
        if not Ticket.objects.filter(reference_code=code).exists():
            return code
    raise RuntimeError("could not generate unique ticket code")


def _get_or_create_customer(*, name, email, phone) -> Customer:
    if email:
        customer = Customer.objects.filter(email__iexact=email).order_by("created_at").first()
        if customer is not None:
            if not customer.phone and phone:
                customer.phone = phone
                customer.save(update_fields=["phone", "updated_at"])
            return customer
    return Customer.objects.create(name=name, email=email, phone=phone)


@transaction.atomic
def book_ticket(
    event,
    *,
    name,
    email="",
    phone="",
    quantity=1,
    answers=None,
    note="",
    source_channel="",
    auto_confirm=False,
    tier_label="",
    extras=None,
    stay_unit_id=None,
    voucher_code="",
    waiver_signed_name="",
    health_confirmed=False,
    signed_ip="",
    channel="",
    tiers=None,
):
    """Создать билет, атомарно проверив наличие мест. Бросает ValueError,
    EventNotBookable, EventOver (21i: прошло — только `channel="storefront"`), SoldOut,
    PromoInvalid. tier_label (A6) — выбранный ценовой
    тир: цена билета берётся из него (иначе event.price_cents). extras (#7) — доп-услуги.
    tiers (FB-34.70.21) — несколько видов в одном заказе [(label, число)]: `quantity` и
    `tier_label` тогда не читаются; неизвестный вид или ноль билетов — ValueError.
    stay_unit_id (R5) — выбранный тип номера: создаётся привязанная StayBooking на
    даты ретрита (анти-овербукинг stays), цена входит в total_cents (одна оплата);
    номер недоступен → stays.StayUnavailable (вся бронь откатывается).
    voucher_code (R4) — подарочный/промо-код (Voucher): скидка на сумму билета,
    атомарно гасится; задан, но не применим → PromoInvalid. deposit_percent события
    (R4) → снимок онлайн-депозита (Ticket.deposit_cents)."""
    if channel == "storefront":
        # AIS W4-5d: касса витрины — гейт готовности до любых записей (кабинет channel не передаёт).
        from django.db import connection

        from apps.core import readiness

        readiness.require_sell(getattr(connection, "tenant", None), "tickets")
    if quantity < 1:
        raise ValueError("quantity must be >= 1")

    event_id = getattr(event, "id", event)
    event = Event.objects.select_for_update().get(id=event_id)
    if not event.is_published:
        raise EventNotBookable()
    if channel == "storefront" and is_over(event):
        # FB-33 21i: только витрина — ручная запись в кабинете (касса на входе), сидер демо и
        # стенды бронируют и задним числом. Под блокировкой строки события, до любых записей.
        raise EventOver()
    lines = None
    if tiers is not None:
        lines = ticket_lines.wanted(event, tiers)
        quantity = sum(line["quantity"] for line in lines)
        if len(lines) == 1:  # один вид хранится как прежде
            tier_label, lines = lines[0]["label"], None

    # SM-3: занятость через реестр (built-in ∪ кастом-active тенанта) — билет в
    # кастом-статусе владельца продолжает держать место (иначе двойная продажа).
    from apps.core import status_registry

    if event.capacity:
        sold = (
            event.tickets.filter(
                status__in=status_registry.active_statuses_for("ticket")
            ).aggregate(n=models.Sum("quantity"))["n"]
            or 0
        )
        available = event.capacity - sold
        if quantity > available:
            raise SoldOut(available=max(available, 0))

    # Цена из выбранного тира (Frühbucher/Standard…), иначе единая цена события.
    from .details import tier_open

    matched_tier = ticket_lines.kind(event, tier_label) if lines is None else None
    if channel == "storefront" and lines is None and event.tier_list and matched_tier is None:
        # Иначе цена события (часто 0) вместо цены вида — платный билет даром, мимо мест вида.
        # Ручная запись в кабинете без вида остаётся: там решает сотрудник.
        raise TierUnknown()
    asked = (
        [(matched_tier, quantity)]
        if lines is None
        else [(ticket_lines.kind(event, line["label"]), line["quantity"]) for line in lines]
    )
    for tier, _n in asked:
        if tier is not None and not tier_open(tier):
            raise TierClosed()  # под блокировкой события: страница могла быть открыта вчера
    price_cents = matched_tier["price_cents"] if matched_tier else event.price_cents
    if lines is not None:
        price_cents = 0  # цены — в строках билета
    # R11: анти-овердрафт на уровне тира (под той же блокировкой строки Event —
    # конкурентные покупки этого тира сериализуются). capacity тира 0 = без лимита.
    limited = [(t, n) for t, n in asked if (t or {}).get("capacity")]
    sold_by_tier = event.tier_sold_map() if limited else {}
    for tier, n in limited:
        tier_available = tier["capacity"] - sold_by_tier.get(tier["label"], 0)
        if n > tier_available:
            raise SoldOut(available=max(tier_available, 0), label=tier["label"])
    customer = _get_or_create_customer(name=name, email=email, phone=phone)
    ticket = Ticket.objects.create(
        event=event,
        customer=customer,
        reference_code=_unique_ticket_code(),
        quantity=quantity,
        price_cents=price_cents,
        # DC-8: снимок ставки НДС события на момент покупки билета.
        vat_rate=event.vat_rate,
        tier_label=ticket_lines.words(lines)
        if lines
        else (matched_tier["label"] if matched_tier else ""),
        lines=lines or [],
        status=Ticket.STATUS_PENDING,
        answers=answers or {},
        extras=list(extras or []),
        note=note,
        source_channel=(source_channel or "")[:50],
    )
    # MX-2e: трекеры опций билета (пул/склад) — в той же atomic, что билет.
    from apps.core import option_trackers

    if stay_unit_id and ticket.extras and _retreat_dates(event):
        from apps.stays.models import StayUnit

        # 34d2: номер — раньше складских опций, как у брони номера; проверки — ниже, на месте
        StayUnit.objects.select_for_update().filter(pk=stay_unit_id).first()
    option_trackers.commit_options(ticket.extras, kind="ticket", deal=ticket)
    # R5: привязать проживание (выбранный тип номера) — внутри той же транзакции.
    if stay_unit_id:
        _attach_accommodation(event, ticket, customer, stay_unit_id, quantity)
    # R4: применить подарочный/промо-код к итогу билета (после проживания/Extras).
    fields = []
    if voucher_code:
        discount, code_snap, voucher_paid = _apply_voucher(voucher_code, ticket.total_cents)
        ticket.discount_cents = discount
        ticket.voucher_code = code_snap
        ticket.voucher_paid_cents = voucher_paid
        fields += ["discount_cents", "voucher_code", "voucher_paid_cents"]
    # R4: депозит (онлайн-предоплата %) — снимок от суммы к оплате (после скидки).
    pct = event.deposit_percent
    if 0 < pct < 100 and ticket.payable_cents > 0:
        ticket.deposit_cents = ticket.payable_cents * pct // 100
        fields.append("deposit_cents")
    if fields:
        fields.append("updated_at")
        ticket.save(update_fields=fields)
    # R8: подписанный отказ от ответственности — если событие требует.
    if event.waiver_required:
        _attach_waiver(event, ticket, waiver_signed_name, health_confirmed, signed_ip)
    # письмо «Anmeldung erhalten» — Notification в этой же транзакции (A6c)
    from .notifications import enqueue_ticket_email

    enqueue_ticket_email(ticket, "created")
    # auto_confirm (ручная запись/оплата) → переводим FSM-ом, чтобы сработал
    # finance-хук (выручка пишется на pending→confirmed, идемпотентно).
    if channel == "storefront":
        # «Бесплатно» решает сам билет под блокировкой: оценку вьюха сделала раньше, и цену вида или
        # остаток ваучера могли сменить — платный билет подтвердился бы без оплаты.
        auto_confirm = auto_confirm and ticket.payable_cents == 0
    if auto_confirm:
        from .state_machine import TicketSM

        TicketSM().apply(ticket, Ticket.STATUS_CONFIRMED)
    return ticket


def _attach_waiver(event, ticket, signed_name, health_confirmed, signed_ip):
    """R8: создать подписанный TicketWaiver; без подписи → WaiverRequired (откат)."""
    from django.utils import timezone

    from .models import TicketWaiver

    signed_name = (signed_name or "").strip()
    if not signed_name:
        raise WaiverRequired()
    TicketWaiver.objects.create(
        ticket=ticket,
        waiver_text_snapshot=event.effective_waiver_text,
        health_confirmed=bool(health_confirmed),
        signed_name=signed_name[:200],
        signed_at=timezone.now(),
        signed_ip=signed_ip or None,
    )


def _retreat_dates(event):
    """(arrival, departure) дат ретрита для проживания, либо None при невалидных."""
    if not event.offers_accommodation or not event.ends_at:
        return None
    arrival, departure = event.starts_at.date(), event.ends_at.date()
    return (arrival, departure) if departure > arrival else None


def _attach_accommodation(event, ticket, customer, stay_unit_id, quantity):
    """Создать привязанную StayBooking на даты ретрита (анти-овербукинг stays).

    Оплата — вместе с билетом (payment_state=none); цена номера → ticket.
    Недоступно → StayUnavailable (вся транзакция book_ticket откатывается).
    Невалидный выбор (не из набора / нет дат) — тихо игнорируем (без номера).
    """
    dates = _retreat_dates(event)
    if not dates or not event.accommodation_units.filter(id=stay_unit_id, is_active=True).exists():
        return
    from apps.stays import availability, pricing
    from apps.stays.models import StayBooking, StayUnit
    from apps.stays.services import StayUnavailable, _unique_stay_code

    arrival, departure = dates
    unit = StayUnit.objects.select_for_update().get(id=stay_unit_id, is_active=True)
    if not availability.range_available(unit, arrival, departure, needed=1):
        raise StayUnavailable()
    # KA-12 Z-2: цена — с поночным слоем; правила продаж витрины (стоп-продажа,
    # G12) ретрит НЕ применяет осознанно: номер продаётся пакетом события,
    # который владелец собрал сам (как кабинет/walk-in).
    room_cents = pricing.quote_total_cents(unit, arrival, departure)
    guests = min(max(1, quantity), unit.max_guests) or 1
    booking = StayBooking.objects.create(
        unit=unit,
        customer=customer,
        reference_code=_unique_stay_code(),
        arrival=arrival,
        departure=departure,
        guests=guests,
        adults=guests,
        children=0,
        rooms=1,
        price_cents=unit.price_cents,
        total_cents=room_cents,
        night_prices=pricing.night_snapshot(unit, arrival, departure),  # KA-12 Z-1
        status=StayBooking.STATUS_PENDING,
        payment_state=StayBooking.PAYMENT_NONE,  # оплата через билет ретрита
        note=f"Retreat: {event.title} ({ticket.reference_code})",
        source_channel="retreat",
    )
    ticket.stay_booking = booking
    ticket.accommodation_cents = room_cents
    ticket.save(update_fields=["stay_booking", "accommodation_cents", "updated_at"])


def release_linked_stay(ticket) -> None:
    """MX-0: освободить companion-бронь проживания отменённого билета — ЕДИНЫЙ узел.

    До MX-0 освобождение жило в ДВУХ вьюха-хелперах (кабинет + публичная отмена),
    а путь единой доски (apply_action / drag / кастом-статус) койку НЕ освобождал —
    латентный oversell ретрита. Теперь вызывается из TicketSM.on_transition и из
    зеркала кастом-статусов (status_effects.restore_stock_for).

    Статус меняем прямым save, НЕ StayBookingSM.apply: companion-бронь создаётся
    внутренне (без промо/ваучера/своей оплаты), а SM-путь отправил бы гостю ВТОРОЕ
    письмо об отмене того же заказа. Идемпотентно: уже отменённая — no-op."""
    booking = ticket.stay_booking
    if booking and booking.status in (booking.STATUS_PENDING, booking.STATUS_CONFIRMED):
        from apps.core import option_trackers

        booking.status = booking.STATUS_CANCELLED
        with transaction.atomic():
            booking.save(update_fields=["status", "updated_at"])
            # 34-CR: складские опции проживания возвращаются тоже; товары билета — тем же захватом,
            # их вернёт вызывающий следом
            option_trackers.lock_sold(("stay", booking), ("ticket", ticket))
            option_trackers.release_options("stay", booking)


def accommodation_quote(event, stay_unit_id) -> int:
    """Цена проживания выбранного типа на даты ретрита (центы, read-only); 0 — нет."""
    dates = _retreat_dates(event)
    if not (stay_unit_id and dates):
        return 0
    unit = event.accommodation_units.filter(id=stay_unit_id, is_active=True).first()
    if not unit:
        return 0
    from apps.stays import pricing

    return pricing.quote_total_cents(unit, *dates)


def accommodation_options(event) -> list:
    """Типы номеров на даты ретрита для витрины: [{unit, price_cents, price_eur,
    nights, available}] (порядок — по цене). Пусто, если проживание не предлагается."""
    dates = _retreat_dates(event)
    if not dates:
        return []
    from apps.stays import availability, pricing

    arrival, departure = dates
    nights = (departure - arrival).days
    out = []
    for unit in event.accommodation_units.filter(is_active=True).order_by("price_cents"):
        price = pricing.quote_total_cents(unit, arrival, departure)
        out.append(
            {
                "unit": unit,
                "price_cents": price,
                "price_eur": Decimal(price) / 100,
                "nights": nights,
                "available": availability.range_available(unit, arrival, departure, needed=1),
            }
        )
    return out


def cancellation_state(ticket, now=None) -> dict:
    """R12: политика отмены билета по событию (зеркало stays.cancellation_state).

    Активный билет (pending/confirmed) отменяем; «free» (без штрафа / с возвратом
    онлайн-оплаты) — для flexible до `free_cancel_days` дней до начала события;
    non_refundable → отмена без возврата. attended/cancelled — нельзя.
    """
    from datetime import timedelta

    from django.utils import timezone

    if now is None:
        now = timezone.now()
    if ticket.status not in (Ticket.STATUS_PENDING, Ticket.STATUS_CONFIRMED):
        return {"can_cancel": False, "free": False, "deadline": None}
    event = ticket.event
    if event.cancellation == Event.CANCEL_NONREF:
        return {"can_cancel": True, "free": False, "deadline": None, "fee_percent": 100}
    from . import details

    steps = details.normalize_fee_steps(event.cancel_fee_steps or [])
    if steps:
        # KA-12 T-4: шкала Stornogebühr сильнее `free_cancel_days`.
        # Ab Beginn (или позже) — 100 %, даже если шкала не задаёт ступень «0».
        percent = (
            100
            if has_started(event, now)
            else details.fee_percent(steps, (event.starts_at - now).days)
        )
        return {"can_cancel": True, "free": percent == 0, "deadline": None, "fee_percent": percent}
    deadline = event.starts_at - timedelta(days=int(event.free_cancel_days or 0))
    free = now <= deadline
    return {
        "can_cancel": True,
        "free": free,
        "deadline": deadline,
        "fee_percent": 0 if free else 100,
    }


def cancel_fee_split(ticket, state) -> dict:
    """KA-12 T-4: что остаётся бизнесу и что возвращается при самоотмене гостем.

    База — полученная ОНЛАЙН сумма (полная оплата или Anzahlung); наличных/
    неоплаченного здесь нет — удерживать нечего. mode: «free» — вернуть всё
    (общий `refund_payment`), «keep» — ничего не возвращать, «partial» — вернуть
    часть карты. Рассрочка частично не возвращается (у каждой доли свой платёж) —
    при неполной шкале клиенту возвращается всё (в его пользу)."""
    paid = 0
    if ticket.payment_state == Ticket.PAYMENT_PAID:
        paid = ticket.payable_cents
    elif ticket.payment_state == Ticket.PAYMENT_DEPOSIT:
        paid = ticket.deposit_cents
    percent = int(state.get("fee_percent", 0 if state.get("free") else 100))
    if ticket.payment_state == Ticket.PAYMENT_INSTALLMENT and percent < 100:
        percent = 0
    if percent <= 0:
        return {"mode": "free", "percent": 0, "retained_cents": 0, "refund_cents": paid}
    if percent >= 100 or paid <= 0:
        return {"mode": "keep", "percent": percent, "retained_cents": paid, "refund_cents": 0}
    retained = (paid * percent + 50) // 100
    return {
        "mode": "partial",
        "percent": percent,
        "retained_cents": retained,
        "refund_cents": paid - retained,
        "refund_eur": (Decimal(paid - retained) / 100).quantize(Decimal("0.01")),
    }


class WaitlistEmailTooLong(ValueError):
    """A1b: e-mail листа ожидания длиннее поля модели (после приведения к нижнему регистру)."""


def join_waitlist(event, *, name="", email="", phone="", party_size=1) -> EventWaitlistEntry:
    """Записать e-mail в лист ожидания события (идемпотентно по event+email).

    A1b: e-mail длиннее поля модели — `WaitlistEmailTooLong` (иначе `DataError` → 500 на
    витрине). Длина — после `lower()`: «İ» в нижнем регистре — два символа."""
    email = (email or "").strip().lower()
    if len(email) > EventWaitlistEntry._meta.get_field("email").max_length:
        raise WaitlistEmailTooLong("email too long")
    entry, _created = EventWaitlistEntry.objects.get_or_create(
        event=event,
        email=email,
        defaults={
            "name": (name or "")[:200],
            "phone": (phone or "")[:40],
            "party_size": max(1, min(int(party_size or 1), 50)),
        },
    )
    return entry


def notify_event_waitlist(event) -> int:
    """Уведомить ещё не оповещённых из листа ожидания, если есть свободные места.

    Шлёт одно письмо на запись (R1), помечает notified=True. Возвращает число
    отправленных. Безлимитное событие (capacity=0) — тоже шлёт (мест всегда хватает.)
    KA-12 T-2: по очереди и по числу мест — запись, которой мест не хватает, ждёт
    (не получает «есть места», когда её группа не помещается), следующие поменьше —
    получают, пока хватает свободных мест.
    """
    if event.status != Event.STATUS_PUBLISHED:  # KA-H8: отменённое «место свободно» не шлёт
        return 0
    if is_over(event):  # FB-33 21i: после события «Platz frei» не шлём — бронь уже закрыта
        return 0
    left = event.seats_left  # None = безлимит
    if left is not None and left <= 0:
        return 0
    from .notifications import enqueue_event_waitlist_available

    pending = event.waitlist.filter(notified=False).order_by("created_at")
    sent = 0
    budget = left
    for entry in pending:
        size = max(1, entry.party_size or 1)
        if budget is not None:
            if size > budget:
                continue
            budget -= size
        enqueue_event_waitlist_available(entry)
        entry.notified = True
        entry.save(update_fields=["notified", "updated_at"])
        sent += 1
    return sent


# --- RT3: recurring-серии событий -------------------------------------------------
SERIES_INTERVALS = ("weekly", "biweekly", "monthly")
_SERIES_MAX = 52  # потолок повторов за раз (анти-misclick)


def _add_months(dt, n):
    """Сдвиг даты на n месяцев с поправкой на длину месяца (без dateutil)."""
    import calendar

    month0 = dt.month - 1 + n
    year = dt.year + month0 // 12
    month = month0 % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def _shift(dt, interval, i):
    """Дата повтора с тем же МЕСТНЫМ временем: курс «19:00» остаётся в 19:00 и после перевода
    часов (FB-34.70.0). Из базы время приходит в UTC — недели, прибавленные к UTC, сдвигали час,
    а месяц у полуночных событий считался по чужой дате. Часа, которого в эту ночь нет,
    не бывает — запись уходит на час вперёд; повторённый час берётся первый."""
    from datetime import UTC, timedelta

    from django.utils import timezone

    zone = timezone.get_default_timezone()  # Europe/Berlin; не зависит от activate() запроса
    wall = timezone.localtime(dt, zone).replace(tzinfo=None, fold=0)
    if interval == "weekly":
        wall += timedelta(weeks=i)
    elif interval == "biweekly":
        wall += timedelta(weeks=2 * i)
    else:  # monthly
        wall = _add_months(wall, i)
    return wall.replace(tzinfo=zone).astimezone(UTC)


def _keep_length(source, starts_at):
    """Конец повтора: та же длительность по МЕСТНЫМ часам от нового начала. Сдвигать конец отдельно
    нельзя: 29.–31.01 «раз в месяц» становилось однодневным 28.02, а в ночь перевода часов конец
    вставал раньше начала (FB-34.70.0)."""
    from datetime import UTC

    from django.utils import timezone

    zone = timezone.get_default_timezone()

    def wall(dt):
        return timezone.localtime(dt, zone).replace(tzinfo=None, fold=0)

    end = wall(starts_at) + (wall(source.ends_at) - wall(source.starts_at))
    return end.replace(tzinfo=zone).astimezone(UTC)


def create_series(source, *, interval, count):
    """RT3: создать `count` повторов события `source` с шагом interval.

    Копирует все поля события (включая JSON и M2M teachers/accommodation_units),
    сдвигая starts_at/ends_at; все повторы (и источник) получают общий series_id.
    Билеты НЕ копируются. Возвращает список созданных Event.

    FB-33 M6b2 (решение 21): своя структура страницы — копией исходного без маркеров
    переноса (`object_structure.prepare_clone`); исходный `{}` со старыми отличиями даёт
    клону кандидата, хоста клону не создаётся. Значение считается один раз на серию (каждому
    клону — своя копия), конфиг — свежим чтением сайта, как и само событие."""
    import uuid

    from django.db import connection

    from apps.core import object_structure
    from apps.tenants.models import Tenant

    if interval not in SERIES_INTERVALS:
        interval = "weekly"
    count = max(1, min(int(count or 0), _SERIES_MAX))
    series_id = source.series_id or uuid.uuid4()
    created = []
    with transaction.atomic():
        if not source.series_id:
            source.series_id = series_id
            source.save(update_fields=["series_id", "updated_at"])
        fresh = Event.objects.get(pk=source.pk)
        tenant_pk = getattr(getattr(connection, "tenant", None), "pk", None)
        config = (
            Tenant.objects.filter(pk=tenant_pk).values_list("site_config", flat=True).first()
            if tenant_pk
            else None
        ) or {}
        # несохранённый образец: кандидат считается один раз, клоны берут копию образца
        proto = Event()
        object_structure.prepare_clone(config, "event", fresh, proto)
        for i in range(1, count + 1):
            clone = Event.objects.get(pk=source.pk)
            object_structure.prepare_clone(config, "event", proto, clone)
            clone.pk = None
            clone._state.adding = True
            clone.series_id = series_id
            clone.starts_at = _shift(source.starts_at, interval, i)
            if source.ends_at:
                clone.ends_at = _keep_length(source, clone.starts_at)
            clone.save()
            clone.teachers.set(source.teachers.all())
            clone.accommodation_units.set(source.accommodation_units.all())
            created.append(clone)
    return created


# FB-33 27d (ответ владельца 4): не больше 25 билетов (вызовов возврата) за проход задачи —
# остаток следующей задачей через минуту; потолок проходов — против бесконечной цепочки.
REFUND_CALLS_MAX = 25
CANCEL_PASSES_MAX = 40
CANCEL_PASS_COUNTDOWN = 60


def _json_pk(pk):
    return pk if isinstance(pk, int) else str(pk)


def cancel_event_tickets_now(
    event, actor=None, tenant=None, *, limit=None, exclude=(), carry=None
) -> dict:
    """KA-H8: отменить активные билеты отменённого события (синхронное ядро задачи).

    Каждый билет — своей транзакцией через `transactions.apply_action` (тот же путь,
    что кнопка ✕: письмо клиенту, возврат карты, стоп рассрочки, сторно выручки).
    Пришедшие (attended) не трогаем. Что вернуть автоматически нельзя (рассрочка,
    Vorkasse/на месте, отказ Stripe, свой статус без ребра в отмену) — в сводку
    владельцу «bitte manuell prüfen». Повтор — без двойных возвратов и писем.

    FB-33 27d: `limit` — сколько билетов взять за проход (`None` — все), `exclude` — pk,
    упавших в прошлых проходах (не берём снова — иначе цикл), `carry` — сводка прошлых
    проходов. `rest` в ответе — сколько осталось; сводка владельцу — только без остатка."""
    import logging

    from apps.core import refunds, status_registry, transactions

    log = logging.getLogger(__name__)
    carry = carry or {}
    active = set(status_registry.active_statuses_for("ticket", tenant)) - {Ticket.STATUS_ATTENDED}
    cancelled = int(carry.get("cancelled") or 0)
    refunded = int(carry.get("refunded") or 0)
    manual: list[str] = list(carry.get("manual") or [])
    failed = [_json_pk(pk) for pk in exclude]
    pending = list(
        event.tickets.filter(status__in=active)
        .exclude(pk__in=failed)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    batch = pending if limit is None else pending[:limit]
    for pk in batch:
        try:
            with transaction.atomic():
                ticket = Ticket.objects.select_for_update().filter(pk=pk).first()
                if ticket is None or ticket.status not in active:
                    continue
                paid_before = ticket.payment_state
                result = transactions.apply_action(
                    "ticket", ticket, Ticket.STATUS_CANCELLED, actor=actor, tenant=tenant
                )
        except Exception:  # noqa: BLE001 — один билет не валит отмену остальных
            log.warning("event cancel: ticket %s not cancelled", pk, exc_info=True)
            failed.append(_json_pk(pk))
            manual.append(
                Ticket.objects.filter(pk=pk).values_list("reference_code", flat=True).first()
                or str(pk)
            )
            continue
        cancelled += 1
        if result in (refunds.RefundResult.REFUNDED, refunds.RefundResult.ALREADY):
            refunded += 1
        elif result in (refunds.RefundResult.MANUAL, refunds.RefundResult.FAILED) or (
            paid_before not in ("none", "pending", "refunded", "")
        ):
            manual.append(ticket.reference_code)
    summary = {
        "cancelled": cancelled,
        "refunded": refunded,
        "manual": manual,
        "failed": failed,
        "rest": len(pending) - len(batch),
    }
    if not summary["rest"] and (cancelled or manual):
        _notify_owner_event_cancelled(event, summary, tenant)
    return summary


def cancel_event_tickets_pass(
    event, *, actor=None, tenant=None, pass_no=1, failed=(), carry=None, schedule
) -> dict:
    """FB-33 27d: один проход массовой отмены (задача `cancel_event_tickets`).

    Не больше `REFUND_CALLS_MAX` билетов; остаток — `schedule(аргументы следующего прохода)`
    (задача ставит себя с `CANCEL_PASS_COUNTDOWN`). Потолок проходов или сбой постановки —
    ERROR и сводка владельцу с тем, что есть, а неотменённые билеты — в «manuell prüfen»."""
    import logging

    log = logging.getLogger(__name__)
    summary = cancel_event_tickets_now(
        event, actor=actor, tenant=tenant, limit=REFUND_CALLS_MAX, exclude=failed, carry=carry
    )
    if not summary["rest"]:
        return summary
    if pass_no >= CANCEL_PASSES_MAX:
        log.error(
            "event cancel: pass ceiling %s reached event=%s rest=%s",
            CANCEL_PASSES_MAX,
            event.pk,
            summary["rest"],
        )
    else:
        try:
            schedule(
                {
                    "pass_no": pass_no + 1,
                    "failed": summary["failed"],
                    "carry": {k: summary[k] for k in ("cancelled", "refunded", "manual")},
                }
            )
            return summary
        except Exception:  # noqa: BLE001 — брокер недоступен: сводка с тем, что есть
            log.error(
                "event cancel: next pass not queued event=%s rest=%s",
                event.pk,
                summary["rest"],
                exc_info=True,
            )
    return finish_with_rest(event, tenant, failed=summary["failed"], carry=summary)


def finish_with_rest(event, tenant, *, failed=(), carry=None) -> dict:
    """FB-33 27d: цепочка проходов остановлена (потолок, сбой постановки, падение прохода) —
    сводка владельцу с тем, что есть; неотменённые билеты — в «manuell prüfen»."""
    from apps.core import status_registry

    carry = carry or {}
    failed = [_json_pk(pk) for pk in failed]
    active = set(status_registry.active_statuses_for("ticket", tenant)) - {Ticket.STATUS_ATTENDED}
    summary = {
        "cancelled": int(carry.get("cancelled") or 0),
        "refunded": int(carry.get("refunded") or 0),
        "manual": list(carry.get("manual") or [])
        + list(
            event.tickets.filter(status__in=active)
            .exclude(pk__in=failed)
            .order_by("pk")
            .values_list("reference_code", flat=True)
        ),
        "failed": failed,
        "rest": 0,
    }
    _notify_owner_event_cancelled(event, summary, tenant)
    return summary


#: FB-33 27j (ответ владельца 7 — A): в сводке владельцу об отмене — только начало кода
#: билета («E-ABC…»); полный код — в карточке, поиск «Verkäufe» находит по началу.
CODE_PREFIX_LEN = 5
CODE_ELLIPSIS = "…"


def code_prefix(code) -> str:
    """Начало кода билета («E-…»); иное (pk, когда кода нет) — целиком: обрезок не найти."""
    code = str(code or "")
    if not code.startswith("E-") or len(code) <= CODE_PREFIX_LEN:
        return code
    return code[:CODE_PREFIX_LEN] + CODE_ELLIPSIS


def _notify_owner_event_cancelled(event, summary, tenant) -> None:
    import logging

    from django.db import connection
    from django.utils import translation
    from django.utils.translation import gettext as _

    from apps.notifications.services import email_locale, notify

    log = logging.getLogger(__name__)
    recipient = (getattr(tenant, "owner_email", "") or "").strip()
    if not recipient:
        # ревью 27-A2: сводка — единственный список ручных возвратов; без адреса — громко
        if summary["manual"]:
            log.error(
                "event cancel summary: no owner email event=%s manual=%s",
                event.pk,
                len(summary["manual"]),
            )
        return
    with translation.override(email_locale()):
        subject = _("Veranstaltung abgesagt: %(title)s") % {"title": event.title}
        body = _(
            "Storniert: %(cancelled)s · Erstattet: %(refunded)s · Bitte manuell prüfen: %(manual)s"
        ) % {
            "cancelled": summary["cancelled"],
            "refunded": summary["refunded"],
            "manual": len(summary["manual"]),
        }
        if summary["manual"]:
            body += "\n\n" + _(
                "Bitte prüfen Sie diese Anmeldungen manuell (Ratenzahlung, Vorkasse oder "
                "Fehler bei Stripe):"
            )
            body += "\n" + "\n".join(f"- {code_prefix(code)}" for code in summary["manual"])
    try:
        notify(
            dedupe_key=f"event-cancel:{connection.schema_name}:{event.id}:owner",
            type="event_cancelled_owner",
            recipient=recipient,
            subject=subject,
            body=body,
        )
    except Exception:  # noqa: BLE001 — сводка не валит отмену
        log.error(
            "event cancel summary not sent event=%s manual=%s",
            event.pk,
            len(summary["manual"]),
            exc_info=True,
        )


# --- KA-12 T-4b: перенос билета на другую дату той же серии/тура -----------------
class TransferRefused(Exception):
    """Перенос невозможен (`reason` — машинный код для сообщения кабинета)."""

    def __init__(self, reason: str, available: int = 0, label: str = ""):
        super().__init__(reason)
        self.label = label  # вид билета, которому не хватило мест; "" — зал
        self.reason = reason
        self.available = available


def transfer_targets(ticket):
    """Даты, на которые можно перенести билет: та же серия или тот же тур,
    опубликованы, ещё не начались, не текущая. Пусто — переноса нет."""
    from django.db.models import Q
    from django.utils import timezone

    event = ticket.event
    match = Q()
    if event.series_id:
        match |= Q(series_id=event.series_id)
    if event.tour_id:
        match |= Q(tour_id=event.tour_id)
    if not match:
        return Event.objects.none()
    return (
        Event.objects.filter(match, not_started_q(timezone.now()), status=Event.STATUS_PUBLISHED)
        .exclude(pk=event.pk)
        .order_by("starts_at")
    )


def _sold(event) -> int:
    from apps.core import status_registry

    qs = event.tickets.filter(status__in=status_registry.active_statuses_for("ticket"))
    return qs.aggregate(n=models.Sum("quantity"))["n"] or 0


def transfer_ticket(ticket, target_id, *, actor=None) -> dict:
    """Перенести билет на другой заезд. Деньги, тир, ставка и оплата остаются на
    билете (v1 без доплаты); разница цены возвращается для предупреждения владельцу.

    Оба события блокируются в порядке pk (взаимной блокировки нет), места цели и
    лимит её тира проверяются под блокировкой — как при покупке. → {"from", "to",
    "price_diff_cents"}; отказ — TransferRefused(reason)."""
    from django.db import transaction as tx

    with tx.atomic():
        # Без select_related: событие блокируем ниже вместе с целью в порядке pk.
        locked = Ticket.objects.select_for_update().get(pk=ticket.pk)
        if locked.status not in (Ticket.STATUS_PENDING, Ticket.STATUS_CONFIRMED):
            raise TransferRefused("status")
        if locked.stay_booking_id:
            raise TransferRefused("accommodation")
        if locked.extras:
            raise TransferRefused("extras")
        if InstallmentPlan.objects.filter(ticket_id=locked.pk).exists():
            raise TransferRefused("installment")  # график долей посчитан от старой даты
        allowed = {str(pk) for pk in transfer_targets(locked).values_list("pk", flat=True)}
        if str(target_id) not in allowed:
            raise TransferRefused("target")
        ids = [locked.event_id, target_id]
        events = {
            str(e.pk): e
            for e in Event.objects.select_for_update().filter(pk__in=ids).order_by("pk")
        }
        source, target = events[str(locked.event_id)], events[str(target_id)]
        from django.utils import timezone

        # Под блокировкой: цель могли отменить или она уже началась после выборки.
        if target.status != Event.STATUS_PUBLISHED or has_started(target, timezone.now()):
            raise TransferRefused("target")
        if target.waiver_required and not TicketWaiver.objects.filter(ticket_id=locked.pk).exists():
            raise TransferRefused("waiver")  # гость не подписывал Haftungserklärung цели
        if target.capacity:
            free = target.capacity - _sold(target)
            if locked.quantity > free:
                raise TransferRefused("full", available=max(free, 0))
        price_diff = 0
        sold_by_tier = target.tier_sold_map() if target.tier_list else {}
        for line in ticket_lines.rows(locked):
            tier = ticket_lines.kind(target, line["label"])
            if tier is None and (target.tier_list or locked.lines):
                raise TransferRefused("tier")  # вида билета у цели нет — учёт тиров разъехался бы
            if tier and tier.get("capacity"):
                free = tier["capacity"] - sold_by_tier.get(tier["label"], 0)
                if line["quantity"] > free:
                    raise TransferRefused("full", available=max(free, 0), label=tier["label"])
            new_price = tier["price_cents"] if tier else target.price_cents
            price_diff += (new_price - line["price_cents"]) * line["quantity"]
        locked.event = target
        locked.reminder_sent_at = None
        locked.post_event_sent_at = None
        locked.save(update_fields=["event", "reminder_sent_at", "post_event_sent_at", "updated_at"])
        from apps.core.audit import audit_event

        audit_event(
            action="ticket.transfer",
            resource_type="ticket",
            resource_id=str(locked.pk),
            actor=actor,
            changes={"from": str(source.pk), "to": str(target.pk)},
        )
        tx.on_commit(lambda: _after_transfer(locked, source))
    ticket.refresh_from_db()
    return {
        "from": source,
        "to": target,
        "price_diff_cents": price_diff,
        # Ответы анкеты — по вопросам старой даты; другие вопросы → владелец уточнит.
        "questions_differ": list(source.questions or []) != list(target.questions or []),
    }


def _after_transfer(ticket, source) -> None:
    """После коммита: лист ожидания и снимок мест старой даты, письмо гостю."""
    import logging

    log = logging.getLogger(__name__)
    try:
        notify_event_waitlist(source)
    except Exception:  # noqa: BLE001 — побочное, перенос уже состоялся
        log.exception("transfer: waitlist notify failed %s", source.pk)
    try:
        from apps.aggregator.stock_sync import touch_event

        touch_event(source.pk)
    except Exception:  # noqa: BLE001
        log.exception("transfer: listing resync failed %s", source.pk)
    from .notifications import enqueue_ticket_email

    # Суффикс — цель + момент переноса: A→B→A→B каждый раз даёт письмо.
    stamp = int(ticket.updated_at.timestamp() * 1_000_000) if ticket.updated_at else 0
    enqueue_ticket_email(ticket, "moved", dedupe_suffix=f":{ticket.event_id}:{stamp}")

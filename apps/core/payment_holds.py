"""SH-23d (решение владельца Р-4): удержание места без оплаты.

«Счёт на 14 дней» и «Vorkasse 3 дня» означают, что место/номер/билет держатся
ровно до срока: без экспирации Zahlungsziel заморозил бы инвентарь на две недели
(и anti-oversell работал бы против владельца). Экспирация — ШТАТНЫЙ путь FSM
(`cancelled`), поэтому ёмкость, склад, лимит акции и письма отрабатывают, как
при обычной отмене; повторный проход идемпотентен — отменённая сделка выпадает
из выборки.

Паттерн взят у `orders.tasks.expire_due_anprobe`: блокировка строки и повторная
проверка ПОД локом (иначе оплата «в последнюю минуту» затирается устаревшим
снимком).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from django.db import connection, transaction
from django.utils import timezone

from apps.core import money_contract, status_registry, transactions

logger = logging.getLogger(__name__)

# Виды сделок, у которых удержание имеет смысл: место/номер/билет физически
# заняты. Заказ ведёт свой TTL (Anprobe), заявка ничего не блокирует.
HOLD_KINDS = ("booking", "stay", "ticket")

# Состояния «денег ещё нет» per-kind (те же, что у ERP-2 «Offene Posten»).
_UNPAID = money_contract.UNPAID_HOLD_STATES


def expire_overdue(tenant, *, now=None, kinds=HOLD_KINDS) -> int:
    """Отменить сделки текущей схемы, у которых прошёл срок оплаты.

    Возвращает число отменённых. Сделка без `payment_due_at` не трогается
    никогда — срок ставится только при способах, которые его требуют (счёт и
    Vorkasse), поэтому «оплата на месте» и онлайн-оплата не экспирируются.
    """
    now = now or timezone.now()
    total = 0
    for kind in kinds:
        module = transactions.KIND_MODULE.get(kind)
        if module and tenant is not None and not tenant.is_module_active(module):
            continue
        model = transactions.model_for(kind)
        if model is None:
            continue
        cancelled = status_registry.cancelled_statuses_for(kind, tenant)
        pks = list(
            model.objects.filter(payment_due_at__lt=now, payment_state__in=_UNPAID[kind])
            .exclude(status__in=list(cancelled))
            .values_list("pk", flat=True)[:500]
        )
        for pk in pks:
            try:
                with transaction.atomic():
                    obj = model.objects.select_for_update().get(pk=pk)
                    if (
                        not obj.payment_due_at
                        or obj.payment_due_at >= now
                        or obj.payment_state not in _UNPAID[kind]
                        or obj.status in cancelled
                    ):
                        continue  # оплатили/закрыли под локом — не трогаем
                    transactions.sm_for(kind).apply(obj, "cancelled", actor="system:payment-hold")
                    total += 1
            except Exception:  # noqa: BLE001 — одна сделка не роняет проход
                logger.exception("payment-hold: не удалось отменить %s %s", kind, pk)
                continue
    return total


# --- KA-P6: удержание на время онлайн-оплаты -----------------------------------------

#: Сколько держать номер/время/место, пока клиент на странице оплаты Stripe. 24 ч —
#: максимум жизни сессии Stripe; напоминание B2 (через 6 ч) ведёт на новую сессию,
#: которая удержание продлевает.
ONLINE_HOLD = timedelta(hours=24)
#: Сессия Stripe закрывается раньше конца удержания: оплата «в последнюю секунду»
#: уже не пройдёт, когда сделка снимается.
SESSION_MARGIN = timedelta(minutes=15)


#: Stripe принимает `expires_at` не раньше чем через 30 минут от создания сессии.
STRIPE_MIN_SESSION = timedelta(minutes=30)
#: SEC-D3: отложенный способ (SEPA) зачисляется до ~14 дней — держим сделку дольше.
PROCESSING_HOLD = timedelta(days=14)


def start_online_hold(obj, *, now=None) -> int | None:
    """Поставить срок удержания сделки на время онлайн-оплаты.

    Возвращает `expires_at` для сессии Stripe (unix-время) или None — сессия без своего
    срока (поздняя оплата отменённой сделки вернётся автоматически, `settle_late_payment`).

    SEC-D6 (аудит 2026-11-01): срок ставится один раз и не продлевается. Раньше каждое
    открытие страницы оплаты сдвигало его на сутки вперёд, и место держалось бессрочно.
    - Срока ещё нет: сутки от создания сделки; сделка старше (владелец прислал ссылку
      на оплату позже) — сутки от сейчас.
    - Срок уже есть (первая сессия, Vorkasse, счёт): не трогаем, сессия живёт до него.
    """
    now = now or timezone.now()
    current = getattr(obj, "payment_due_at", None)
    if current is None:
        due = now + ONLINE_HOLD
        created = getattr(obj, "created_at", None)
        if (
            created is not None
            and created + ONLINE_HOLD >= now + STRIPE_MIN_SESSION + SESSION_MARGIN
        ):
            due = created + ONLINE_HOLD
        type(obj).objects.filter(pk=obj.pk).update(payment_due_at=due)
        obj.payment_due_at = due
    else:
        due = current
    expires = min(due, now + ONLINE_HOLD) - SESSION_MARGIN
    if expires - now < STRIPE_MIN_SESSION:
        return None
    return int(expires.timestamp())


#: SEC-D3: metadata.kind Checkout → (вид сделки, ключ id в metadata).
_PROCESSING_KINDS = {
    "booking_deposit": ("booking", "booking_id"),
    "stay_deposit": ("stay", "booking_id"),
    "event_ticket": ("ticket", "ticket_id"),
    "event_installment": ("ticket", "ticket_id"),
}


def _inflight_key(schema: str, kind: str, deal_id: str) -> str:
    return f"pay-inflight:{schema}:{kind}:{deal_id}"


def _processing_target(meta: dict):
    spec = _PROCESSING_KINDS.get(str(meta.get("kind") or ""))
    schema = str(meta.get("tenant_schema") or "")
    if spec is None or not schema:
        return None
    kind, key = spec
    deal_id = str(meta.get(key) or "")
    model = transactions.model_for(kind)
    if model is None or not deal_id:
        return None
    return schema, kind, deal_id, model


def _service_start(kind: str, obj):
    """Начало услуги: удержание не держит место дольше, чем есть смысл."""
    from datetime import datetime, time

    if kind == "stay" and getattr(obj, "arrival", None):
        return timezone.make_aware(datetime.combine(obj.arrival, time.min))
    if kind == "booking":
        return getattr(obj, "start", None)
    if kind == "ticket":
        return getattr(getattr(obj, "event", None), "starts_at", None)
    return None


def hold_while_processing(meta: dict, *, now=None) -> bool:
    """SEC-D3: Checkout завершён, а деньги ещё в пути (SEPA). Сделку не снимаем по
    сроку онлайн-оплаты: срок продлевается до `PROCESSING_HOLD`, но не дальше начала
    услуги. Иначе `expire_overdue` отменял бронь через сутки, а пришедшая через три
    дня оплата возвращалась клиенту.

    Ревью волны 1: продлевается ОДИН раз — только обычное суточное удержание (повторная
    SEPA-сессия или повтор события Stripe срок не двигают), а пока деньги в пути,
    повторная оплата закрыта (`payment_in_flight`). True — срок продлён."""
    target = _processing_target(meta)
    if target is None:
        return False
    schema, kind, deal_id, model = target
    from django.core.cache import cache
    from django.core.exceptions import ValidationError
    from django_tenants.utils import schema_context

    now = now or timezone.now()
    due = now + PROCESSING_HOLD
    try:
        with schema_context(schema), transaction.atomic():
            obj = (
                model.objects.select_for_update()
                .filter(pk=deal_id, payment_state__in=_UNPAID[kind])
                .first()
            )
            if obj is None:
                return False
            current = obj.payment_due_at
            if current is not None and current > now + ONLINE_HOLD + SESSION_MARGIN:
                return False  # уже продлено (или длинное удержание Vorkasse/счёта)
            start = _service_start(kind, obj)
            if start is not None:
                due = min(due, start)
            if current is not None and due <= current:
                return False
            model.objects.filter(pk=obj.pk).update(payment_due_at=due)
    except (ValidationError, ValueError):
        return False
    try:
        cache.set(_inflight_key(schema, kind, deal_id), 1, int(PROCESSING_HOLD.total_seconds()))
    except Exception:  # noqa: BLE001 — кэш недоступен: продление срока уже записано
        logger.warning("payment-hold: in-flight marker not stored")
    return True


#: SEC-D3: после неудачного SEPA-списания — время на оплату другим способом.
FAILED_GRACE = timedelta(hours=1)


def release_after_failed(meta: dict, *, now=None) -> bool:
    """SEC-D3 (ревью волны 1): списание не прошло — место больше не держим 14 дней.
    Срок удержания — через час (клиент успеет заплатить картой), дальше сделку снимает
    `expire_overdue`."""
    target = _processing_target(meta)
    if target is None:
        return False
    schema, kind, deal_id, model = target
    from django.core.cache import cache
    from django.core.exceptions import ValidationError
    from django_tenants.utils import schema_context

    due = (now or timezone.now()) + FAILED_GRACE
    try:
        with schema_context(schema):
            updated = (
                model.objects.filter(pk=deal_id, payment_state__in=_UNPAID[kind])
                .filter(payment_due_at__gt=due)
                .update(payment_due_at=due)
            )
    except (ValidationError, ValueError):
        return False
    try:
        cache.delete(_inflight_key(schema, kind, deal_id))
    except Exception:  # noqa: BLE001
        pass
    return bool(updated)


def clear_in_flight(meta: dict) -> None:
    """Деньги пришли (или окончательно нет) — повторная оплата снова доступна."""
    target = _processing_target(meta)
    if target is None:
        return
    schema, kind, deal_id, _model = target
    from django.core.cache import cache

    try:
        cache.delete(_inflight_key(schema, kind, deal_id))
    except Exception:  # noqa: BLE001
        pass


def payment_in_flight(kind: str, obj) -> bool:
    """SEC-D3 (ревью волны 1): SEPA-оплата сделки ещё в пути — повторная онлайн-оплата
    закрыта, иначе клиент платил бы картой второй раз и обе оплаты проходили."""
    from django.core.cache import cache

    try:
        return bool(cache.get(_inflight_key(connection.schema_name, kind, str(obj.pk))))
    except Exception:  # noqa: BLE001 — кэш недоступен: не блокируем оплату
        return False


def payable(kind: str, obj, tenant=None) -> bool:
    """Сделку можно оплатить онлайн: она не отменена и оплата не в пути (ревью волны 1:
    страница «Jetzt bezahlen» по отменённой брони создавала сессию Stripe, а
    автовозврат стоил бизнесу комиссию)."""
    if getattr(obj, "status", "") in status_registry.cancelled_statuses_for(kind, tenant):
        return False
    return not payment_in_flight(kind, obj)


def is_new_payment(kind: str, obj, intent: str) -> bool:
    """FB-33 D4a: пришли новые деньги — платёж, которого нет в книге сделки (повтор вебхука
    находит свою строку). Легаси без книги (ревью H1): повтор по главному intent уже
    оплаченной сделки новым платежом не считаем — иначе вернули бы законный платёж."""
    from apps.core import folio

    if not intent:
        return False
    model = type(obj)
    unpaid = (getattr(model, "PAYMENT_UNPAID", None),) + tuple(_UNPAID.get(kind, ()))
    if (
        getattr(obj, "stripe_payment_intent", "") == intent
        and getattr(obj, "payment_state", "") not in unpaid
    ):
        return False
    return not folio.has_payment(kind, obj, intent)


def is_extra_payment(kind: str, obj, intent: str, *, newly_paid: bool) -> bool:
    """FB-33 D4b: второй платёж Stripe к сделке, у которой главный платёж уже записан
    (оплачена, возвращена, отменена с «nicht erstatten»): этот вебхук оплату не ставит,
    главный intent есть и другой, платежа нет в книге. Решать по строке под блокировкой."""
    main = getattr(obj, "stripe_payment_intent", "") or ""
    return (
        bool(intent)
        and not newly_paid
        and bool(main)
        and intent != main
        and is_new_payment(kind, obj, intent)
    )


def record_extra_payment(
    kind: str,
    obj,
    *,
    intent: str,
    amount_cents: int | None = None,
    default_cents: int | None = None,
):
    """FB-33 D4b: строка книги второго платежа — на сумму, которую списал Stripe
    (`amount_total`); без неё — `default_cents` вида (заказ — его итог, FB-33 D3), иначе
    как онлайн-платёж сделки. Пишется и у возвращённой сделки (иначе деньги выпали бы из
    книги). Звать под блокировкой сделки."""
    from apps.core import folio, money_contract

    if not amount_cents:
        if default_cents is not None:
            # заказ: на его итог (FB-33 D3, ревью — текст по ветке)
            logger.warning(
                "%s: %s %s, second payment %s without amount_total — booked at the %s total",
                connection.schema_name,
                kind,
                obj.pk,
                intent,
                kind,
            )
            amount_cents = default_cents
        else:
            logger.warning(
                "%s: %s %s, second payment %s without amount_total — booked as the online share",
                connection.schema_name,
                kind,
                obj.pk,
                intent,
            )
            total = money_contract._total(kind, obj)
            online = min(money_contract._online_paid(kind, obj, total), total)
            amount_cents = int((online * 100).to_integral_value())
    # ревью (§10.7): строка нового пути — `EXTRA_SOURCE`, её одну трогает автоповтор
    return folio.record(
        kind,
        obj,
        amount_cents=int(amount_cents),
        purpose="full",
        method="stripe",
        source=EXTRA_SOURCE,
        intent=intent,
    )


def settle_extra_safely(kind: str, obj, *, intent: str) -> None:
    """Вебхук: вернуть второй платёж после блокировки; сбой не роняет вебхук. Упавший код —
    письмо `duplicate` (одно на платёж) у любого вида; строка `extra` остаётся открытой —
    пометка «Rückerstattung offen» в карточке (`refund_open`, у заказа — его
    `orders.payments.refund_open`); повтор — `retry_extra_refunds`."""
    try:
        settle_extra_payment(kind, obj, intent=intent)
    except Exception:  # noqa: BLE001 — оплата записана; Stripe не должен получить 500
        logger.exception("%s %s: refund of a second payment crashed", kind, obj.pk)
        _mail_duplicate(kind, obj, intent)


def settle_late_safely(kind: str, obj, *, newly_paid: bool) -> None:
    """Вебхук записи, номера, билета: возврат поздней оплаты (как у заказа) — сбой не роняет
    вебхук (Stripe не должен получить 500 за принятую оплату), владельцу — письмо."""
    schema = connection.schema_name
    try:
        if connection.in_atomic_block:
            # FB-33 D1 (ревью): зовут и из транзакции перехода (`InvoiceSM.apply` предоплаты) —
            # ошибка БД в возврате сломала бы её целиком: «bezahlt» откатился бы, письмо не
            # ушло бы. Точка сохранения — только там; вне транзакции (вебхуки) записи возврата
            # фиксируются по ходу, как раньше, и блокировки на время вызова Stripe не держатся.
            with transaction.atomic():
                settle_late_payment(kind, obj, newly_paid=newly_paid)
        else:
            settle_late_payment(kind, obj, newly_paid=newly_paid)
    except Exception:  # noqa: BLE001 — оплата записана
        logger.exception(
            "%s %s: refund of a late payment crashed (schema %s)", kind, obj.pk, schema
        )
        from django_tenants.utils import get_tenant_model

        from apps.core import refunds

        try:
            tenant = get_tenant_model().objects.filter(schema_name=connection.schema_name).first()
            intent = getattr(obj, "stripe_payment_intent", "") or ""
            refunds._notify_owner_failed(
                kind, obj, tenant, once="late-" + refunds.duplicate_key(kind, obj.pk, intent)
            )
        except Exception:  # noqa: BLE001
            logger.exception(
                "%s %s: late-refund failure mail not sent (schema %s)", kind, obj.pk, schema
            )


def _mail_duplicate(kind: str, obj, intent: str) -> None:
    from django_tenants.utils import get_tenant_model

    from apps.core import refunds

    try:
        tenant = get_tenant_model().objects.filter(schema_name=connection.schema_name).first()
        refunds.notify_duplicate_failed(kind, obj, tenant, intent=intent)
    except Exception:  # noqa: BLE001
        logger.exception("%s %s: duplicate-refund mail not sent", kind, obj.pk)


def locked_deal(model, pk):
    """Строка сделки под `FOR UPDATE OF` самой сделки (ревью H3: связанные ресурс, юнит,
    событие не запираются — порядок замков `lock_scope` и «сделка → документ» цел).
    Битый id — None."""
    from django.core.exceptions import ValidationError

    try:
        return model.objects.select_for_update(of=("self",)).filter(pk=pk).first()
    except (ValidationError, ValueError):
        return None


def refund_open(kind: str, obj, tenant=None) -> bool:
    """FB-33 D3 (S13-refund-open): пометка «Rückerstattung offen» в карточке записи,
    номера, билета — по образцу заказа (`orders.payments.refund_open`). Деньги должны были
    уйти назад, а Stripe этого не подтвердил:
    - отменённая (роль `cancelled`, своя отмена без «ohne Erstattung») сделка, по которой
      возврат НЕ СОСТОЯЛСЯ (ревью D3: факт — `refunds.refund_failure_open`, письмо о сбое
      новее последнего возврата), а деньги картой ещё у бизнеса: сделка «оплачена» или
      открыта иная карточная строка (доплата остатка, Stripe не ответил). Законно
      оставленное — Stornogebühr билета, платная гостевая отмена номера, «nicht erstatten»
      — сбоя не имеет и не помечается;
    - второй платёж (строка `EXTRA_SOURCE`) с открытым остатком — его возврат не прошёл
      (доплата остатка `deal_balance` неотменённой сделки — законная строка, не пометка).
    +1–4 запроса, только у сделки с платежом Stripe."""
    from apps.core import folio, refunds

    main = (getattr(obj, "stripe_payment_intent", "") or "").strip()
    status = getattr(obj, "status", "")
    paid = getattr(obj, "payment_state", "") in refunds._refundable_states(type(obj))

    def cancelled_unrefunded(money_open) -> bool:
        return (
            status in status_registry.cancelled_statuses_for(kind, tenant)
            and not getattr(status_registry.resolve(kind, status, tenant), "no_refund", False)
            and money_open()
            and refunds.refund_failure_open(kind, obj)
        )

    if not main:
        # FB-33 25h: банковский аванс отменённой сделки — платежа Stripe нет, факт — письмо
        # владельцу «bitte manuell» (`_mail_not_refundable`)
        return paid and cancelled_unrefunded(lambda: True)
    other_rows = folio.open_card_rows(kind, obj, exclude_intent=main)
    if cancelled_unrefunded(lambda: paid or other_rows.exists()):
        return True
    if other_rows.filter(source=EXTRA_SOURCE).exists():
        return True
    # 34b2: поздняя оплата помечена «вернуть», а Stripe ещё не подтвердил (письма могло не быть)
    return status in status_registry.cancelled_statuses_for(kind, tenant) and late_refund_pending(
        kind, obj
    )


def deposit_target(obj) -> str:
    """KA-H6: Anzahlung меньше итога → «deposit» (остаток открыт), иначе «paid»
    (запись и номер; у билета — свой признак депозита)."""
    model = type(obj)
    if 0 < obj.deposit_cents < obj.total_cents:
        return model.PAYMENT_DEPOSIT
    return model.PAYMENT_PAID


#: FB-33 M2i-7: предел адреса плательщика из Stripe (RFC 5321).
PAYER_EMAIL_MAX = 254


def clean_payer_email(raw) -> str:
    """FB-33 M2i-7: адрес плательщика из Stripe — строка, без управляющих знаков, ≤ 254,
    валидный по `validate_email`; иначе пусто. Адрес пишет отправитель — не верим."""
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email

    if not isinstance(raw, str):
        return ""
    email = raw.strip()
    if not email or len(email) > PAYER_EMAIL_MAX or any(ord(ch) < 32 for ch in email):
        return ""
    try:
        validate_email(email)
    except ValidationError:
        return ""
    return email


def adopt_payer_email(deal, raw) -> str:
    """FB-33 M2i-7 (заказ), 25e (запись, номер, билет, доплата) — решение владельца: сделка
    оформлена без e-mail — адрес плательщика из оплаченной сессии Stripe пишется её клиенту,
    только если у того адреса нет. Клиента не меняем и не ищем по адресу (сделка не
    перепривязывается), аккаунт не заводим. Зовёт только вебхук после сверки аккаунта и
    `payment_status`.

    Возвращает причину для лога: "adopted" — записан сейчас; "same" — у клиента уже этот
    адрес (повтор вебхука после сбоя писем — письма догоняем снова, дедуп защищает);
    "own" — у клиента свой адрес; "no_payer_email" / "rejected" — адреса нет / негоден.
    Адрес отписан у другого клиента — отписка от адреса, переносим флаг."""
    from apps.promotions.models import Customer

    email = clean_payer_email(raw)
    if not email:
        return "rejected" if isinstance(raw, str) and raw.strip() else "no_payer_email"
    if not deal.customer_id:
        return "no_customer"
    with transaction.atomic():
        customer = Customer.objects.select_for_update().filter(pk=deal.customer_id).first()
        if customer is None:
            return "no_customer"
        if customer.email:
            deal.customer = customer
            return "same" if customer.email.lower() == email.lower() else "own"
        customer.email = email
        fields = ["email", "updated_at"]
        if (
            not customer.unsubscribed
            and Customer.objects.filter(email__iexact=email, unsubscribed=True)
            .exclude(pk=customer.pk)
            .exists()
        ):
            customer.unsubscribed = True
            fields.append("unsubscribed")
        customer.save(update_fields=fields)
    deal.customer = customer
    return "adopted"


#: FB-33 25f: вид → префикс `dedupe_key` писем сделки (`booking:{id}:{событие}:customer`).
MAIL_PREFIX = {"booking": "booking", "stay": "stay", "ticket": "ticket"}


def _enqueue_customer_mail(kind: str, obj, event: str) -> None:
    """Письмо события сделки — прежним путём вида (ключи дедупа прежние)."""
    if kind == "booking":
        from apps.booking.notifications import enqueue_booking_email

        enqueue_booking_email(obj, event)
    elif kind == "stay":
        from apps.stays.notifications import enqueue_stay_email

        enqueue_stay_email(obj, event)
    elif kind == "ticket":
        from apps.events.notifications import enqueue_ticket_email

        enqueue_ticket_email(obj, event)


def customer_mailed(kind: str, obj) -> bool:
    """Клиенту по сделке уже ушло хоть одно письмо (один запрос к `Notification`)."""
    from apps.notifications.models import Notification

    prefix = f"{MAIL_PREFIX[kind]}:{obj.pk}:"
    return Notification.objects.filter(
        dedupe_key__startswith=prefix, dedupe_key__endswith=":customer"
    ).exists()


def catch_up_customer_mails(kind: str, obj, event: str) -> None:
    """FB-33 25f: письмо, не ушедшее без адреса, — после записи адреса из Stripe.

    Ревью 25-B2: сбой письма не держит авто-confirm, синк предоплаты и книгу доплаты (иначе 500
    вебхука до отказа Stripe) — ERROR в лог; следующий вебхук сделки догонит письмо."""
    try:
        _enqueue_customer_mail(kind, obj, event)
    except Exception:
        logger.exception("payer mail catch-up failed: %s %s %s", kind, obj.pk, event)
        _schedule_catch_up_retry(kind, obj, event)


def _schedule_catch_up_retry(kind: str, obj, event: str) -> None:
    """Один отложенный повтор (`retry_customer_mail`, idempotent_task + dedupe_key); дубль письма
    гасит прежний `dedupe_key` записи `Notification`. Сбой постановки — ERROR, пометка в карточке."""
    from apps.core.tasks import retry_customer_mail

    try:
        retry_customer_mail.apply_async(
            kwargs={
                "schema": connection.schema_name,
                "kind": kind,
                "deal_id": str(obj.pk),
                "event": event,
                "dedupe_key": f"catch-up:{connection.schema_name}:{kind}:{obj.pk}:{event}",
            },
            countdown=CATCH_UP_RETRY_SECONDS,
        )
    except Exception:
        logger.exception("payer mail retry not scheduled: %s %s %s", kind, obj.pk, event)


def retry_catch_up(kind: str, deal_id: str, event: str) -> None:
    """Тело отложенного повтора: письмо — только если статус сделки ещё тот же и письма нет."""
    model = transactions.model_for(kind)
    obj = model.objects.select_related("customer").filter(pk=deal_id).first()
    if obj is None or {"created": "pending", "confirmed": "confirmed"}.get(event) != obj.status:
        return
    try:
        _enqueue_customer_mail(kind, obj, event)
    except Exception:
        logger.exception("payer mail retry failed: %s %s %s", kind, obj.pk, event)


def should_catch_up(kind: str, obj, adopt: str) -> bool:
    """FB-33 25f — письма «по разу и по состоянию»: адрес записан сейчас, или он тот же, а
    клиенту по сделке ещё ничего не ушло (сбой писем после записи — лечит повтор вебхука;
    гость ввёл адрес в форме — письма уже идут, повторно не рендерим). Отменённой — нет."""
    if kind not in MAIL_PREFIX or adopt not in ("adopted", "same"):
        return False
    if obj.status in status_registry.cancelled_statuses_for(kind):
        return False
    return adopt == "adopted" or not customer_mailed(kind, obj)


def mark_deal_paid(
    kind: str,
    *,
    tenant_schema: str,
    deal_id: str,
    payment_intent: str = "",
    amount_cents: int | None = None,
    target,
    manual_confirm,
    after_paid=None,
    payer_email=None,
) -> bool:
    """FB-33 D3 (S13-mark-paid): одно тело вебхука «оплачено» записи, номера, билета.
    Кросс-схемно, идемпотентно. Различия вида — параметрами: `target(obj)` — состояние
    оплаты после платежа; `manual_confirm(obj)` — подтверждает только владелец (иначе
    pending → confirmed); `after_paid(obj)` — шаг после оплаты (синк предоплаты).

    FB-33 D4b: строка — под блокировкой (`locked_deal`, как у заказа), вызовы Stripe —
    после неё. Второй платёж Stripe к сделке с уже записанным главным (решение владельца
    2026-11-24: и у неотменённой) — строкой книги на `amount_cents` и назад только он
    (`settle_extra_payment`); главный intent не перезаписывается, у номера с «nicht
    erstatten» главный остаётся у бизнеса."""
    from django_tenants.utils import get_tenant_model, schema_context

    from apps.core import folio
    from apps.core.fsm import IllegalTransition

    if not tenant_schema or not deal_id:
        return False
    model = transactions.model_for(kind)
    # свои статусы отмены бизнеса (SM-3) под schema_context не видны — тенант заранее
    tenant = get_tenant_model().objects.filter(schema_name=tenant_schema).first()
    with schema_context(tenant_schema):
        cancelled = status_registry.cancelled_statuses_for(kind, tenant)
        with transaction.atomic():
            obj = locked_deal(model, deal_id)
            if obj is None:
                return False
            fields = []
            state = target(obj)
            # refunded не воскрешаем повтором вебхука (иначе возврат стал бы возможен снова).
            # Уже полностью оплаченную (стойка) сделку вебхук не понижает.
            newly = obj.payment_state not in (state, model.PAYMENT_PAID, model.PAYMENT_REFUNDED)
            extra = is_extra_payment(kind, obj, payment_intent, newly_paid=newly)
            # 34b2: деньги пришли к уже отменённой сделке. Решение — здесь, под блокировкой, и
            # записывается вместе с «оплачено»: процесс убит до возврата — его доделает повтор.
            late = newly and obj.status in cancelled
            if newly:
                obj.payment_state = state
                fields.append("payment_state")
            # Главный платёж вторым не перезаписываем; главного нет (касса, потом онлайн) —
            # этот становится главным, как раньше.
            if (
                payment_intent
                and obj.stripe_payment_intent != payment_intent
                and (newly or not obj.stripe_payment_intent)
            ):
                obj.stripe_payment_intent = payment_intent
                fields.append("stripe_payment_intent")
            if obj.payment_due_at is not None:  # KA-P6: оплачено — удержание снято
                obj.payment_due_at = None
                fields.append("payment_due_at")
            if extra:
                record_extra_payment(kind, obj, intent=payment_intent, amount_cents=amount_cents)
            elif (
                "payment_state" in fields or "stripe_payment_intent" in fields
            ) and obj.payment_state != "refunded":
                # KA-12 B2-3: платёж в фолио ДО записи состояния (opening легаси);
                # новый intent пишется и у уже «оплаченной» сделки (поздний вебхук
                # после кассы) — иначе онлайн-деньги выпали бы из книги.
                source = LATE_SOURCE if late else "webhook"
                folio.record_online(kind, obj, intent=payment_intent, source=source)
            if fields:
                fields.append("updated_at")
                obj.save(update_fields=fields)
        # ревью H3: возвраты, FSM и синк предоплаты — после блокировки строки
        settle_late_safely(kind, obj, newly_paid=late or late_refund_pending(kind, obj))
        if extra:
            settle_extra_safely(kind, obj, intent=payment_intent)
        # FB-33 25e/25f: адрес плательщика — в пустой адрес клиента; письма, не ушедшие без
        # адреса, — «created» ДО авто-confirm, затем письмо текущего статуса (дубли гасит
        # прежний dedupe_key; письмо «confirmed» при авто-confirm шлёт и сама машина).
        try:  # §50 MEDIUM: сбой записи адреса не держит авто-confirm и `after_paid` (500 → повтор с newly=False)
            adopt = adopt_payer_email(obj, payer_email)
        except Exception:
            logger.exception("payer email adopt failed: %s %s", kind, obj.pk)
            adopt = "error"
        catch_up = should_catch_up(kind, obj, adopt)
        if catch_up and obj.status == model.STATUS_PENDING:  # «по состоянию» (ревью 25-B2)
            catch_up_customer_mails(kind, obj, "created")
        # Авто-подтверждение, если вид не требует ручной проверки (анти-фрод).
        if not manual_confirm(obj) and obj.status == model.STATUS_PENDING:
            try:
                transactions.sm_for(kind).apply(obj, model.STATUS_CONFIRMED)
            except IllegalTransition:
                logger.warning("%s %s: paid, auto-confirm refused by FSM", kind, obj.pk)
        if catch_up and obj.status == model.STATUS_CONFIRMED:
            catch_up_customer_mails(kind, obj, "confirmed")
        warn_paid_without_contact(kind, obj, adopt)
        if after_paid is not None:
            after_paid(obj)
    return True


def paid_without_contact(kind: str, obj) -> bool:
    """FB-33 25f: оплачено онлайн (вся сумма или Anzahlung), а адреса у клиента нет — письмо
    с подтверждением не ушло. Пометка в карточках записи, номера, билета (как у заказа)."""
    return (
        kind in MAIL_PREFIX
        and obj.payment_state in ("paid", "deposit")
        and bool(obj.stripe_payment_intent)
        and not getattr(obj.customer, "email", "")
    )


#: §50: пометка «Bestätigung nicht gesendet» — только у сделок после выката (у прежних журнал писем
#: неполон: импорт, создание до журнала — пометка вспыхнула бы на старых оплатах; ревью django MEDIUM).
NOT_MAILED_SINCE = datetime(2026, 12, 14, tzinfo=UTC)
#: Отложенный повтор письма-догонялки после сбоя (временные сбои БД/Redis; ревью silent MEDIUM).
CATCH_UP_RETRY_SECONDS = 600


def paid_not_mailed(kind: str, obj) -> bool:
    """§50 MEDIUM (письма «по состоянию»): оплачено онлайн, адрес у клиента есть и он не отписан,
    канал клиента (e-mail или Telegram) для события включён, а письма ТЕКУЩЕГО статуса
    (`created` / `confirmed`) нет или его доставка `failed`. Пометка «Bezahlt — Bestätigung nicht
    gesendet» в карточке; снимается, когда письмо этого статуса уйдёт (отложенный повтор
    `retry_customer_mail` или следующий вебхук сделки)."""
    from django.db.models import Q

    from apps.notifications.models import Notification
    from apps.notifications.prefs import channel_enabled

    customer = obj.customer
    event = {"pending": "created", "confirmed": "confirmed"}.get(obj.status)
    if not (
        event
        and kind in MAIL_PREFIX
        and obj.payment_state in ("paid", "deposit")
        and obj.stripe_payment_intent
        and getattr(customer, "email", "")
        and not getattr(customer, "unsubscribed", False)
        and obj.created_at
        and obj.created_at >= NOT_MAILED_SINCE
    ):
        return False
    tenant = getattr(connection, "tenant", None)
    if not any(
        channel_enabled(tenant, "customer", kind, event, ch) for ch in ("email", "telegram")
    ):
        return False
    return not (
        Notification.objects.filter(dedupe_key__startswith=f"{MAIL_PREFIX[kind]}:{obj.pk}:{event}")
        .filter(Q(dedupe_key__endswith=":customer") | Q(dedupe_key__endswith=":tg"))
        .exclude(status="failed")
        .exists()
    )


def warn_paid_without_contact(kind: str, obj, adopt: str) -> None:
    """Деньги есть, писать некуда — лог (без адреса); владелец видит пометку в карточке."""
    if paid_without_contact(kind, obj):
        logger.warning(
            "%s %s: paid online without a contact email (%s) — confirmation not sent",
            kind,
            obj.pk,
            adopt,
        )


#: Виды, чей второй платёж повторяет beat (`retry_extra_refunds` из
#: `orders.tasks.retry_late_refunds`) — все виды с книгой.
EXTRA_RETRY_KINDS = ("order", "booking", "stay", "ticket")
#: Виды с пометкой «Rückerstattung offen» в карточке: «Stripe не ответил» — без письма
#: сразу (письмо после исчерпания повторов); у прочих — письмо сразу (ревью H4, §10.7).
EXTRA_FLAGGED_KINDS = ("order",)

#: FB-33 D4a: `DealPayment.source` строки второго платежа, записанной новым путём. Повтор
#: возврата трогает только их: прежние двойные оплаты задним числом не возвращаем.
EXTRA_SOURCE = "extra"
#: 34b2: `source` строки поздней оплаты — деньги пришли к уже отменённой сделке и должны уйти
#: назад. Ставится той же транзакцией, что «оплачено»; строка с открытым остатком — возврат не
#: подтверждён. «Nicht erstatten» владельца (KA-D3) — оплата ДО отмены, такой отметки у неё нет.
LATE_SOURCE = "late"
#: То же у рассрочки (в книге её долей нет): `last_error` первой доли, до подтверждения Stripe.
LATE_CHARGE = "late-refund"
#: 34b3: `last_error` доли, которую возвращает обычная отмена, — до ответа Stripe.
CLAIM_CHARGE = "claim-refund"
#: Повтор возврата второго платежа: попыток, срок после платежа, строк за проход, просмотр.
EXTRA_RETRY_MAX = 4
EXTRA_RETRY_DAYS = 3
EXTRA_RETRY_BATCH = 50
EXTRA_SCAN_MAX = 500
#: Строки моложе не повторяем: возврат того же платежа вебхуком ещё может идти.
EXTRA_RETRY_MIN_AGE = timedelta(minutes=5)
#: 34b3: паузы между попытками. Stripe не меньше суток повторяет сохранённый ответ (отказ и 500) на
#: тот же ключ, поэтому последняя попытка — позже суток после первой; раньше все укладывались в
#: четыре часа и спрашивали впустую.
REFUND_RETRY_PAUSES = (timedelta(minutes=15), timedelta(hours=2), timedelta(hours=24))
#: Исход `_extra_retry_state`.
RETRY_DUE, RETRY_WAIT, RETRY_EXHAUSTED, RETRY_BLIND = "due", "wait", "exhausted", "blind"


def _extra_retry_key(schema: str, kind: str, pk, intent: str) -> str:
    return f"extra-refund-retry:{schema}:{kind}:{pk}:{intent}"


def refund_retry_pause(done: int) -> timedelta:
    """Сколько ждать после попытки номер `done + 1` — одно расписание на все повторы возврата."""
    return REFUND_RETRY_PAUSES[min(done, len(REFUND_RETRY_PAUSES) - 1)]


def _extra_retry_state(schema: str, kind: str, pk, intent: str, now) -> str:
    """Счётчик повтора на (сделка, платёж): не больше `EXTRA_RETRY_MAX` раз, паузы —
    `REFUND_RETRY_PAUSES`. Кэш недоступен — `RETRY_BLIND`: повторять вслепую нельзя (письма без предела), а
    «ждать» вечно — тихая потеря; поэтому письмо владельцу."""
    from django.core.cache import cache

    key = _extra_retry_key(schema, kind, pk, intent)
    try:
        state = cache.get(key) or {"n": 0, "next": 0}
        if state["n"] >= EXTRA_RETRY_MAX:
            return RETRY_EXHAUSTED
        if now.timestamp() < state["next"]:
            return RETRY_WAIT
        pause = refund_retry_pause(state["n"])
        cache.set(
            key,
            {"n": state["n"] + 1, "next": (now + pause).timestamp()},
            (EXTRA_RETRY_DAYS + 1) * 86400,
        )
    except Exception:  # noqa: BLE001
        logger.warning("extra-refund-retry %s: счётчик недоступен — %s %s", schema, kind, pk)
        return RETRY_BLIND
    return RETRY_DUE


def _mailed_key(schema: str, kind: str, pk, intent: str) -> str:
    return _extra_retry_key(schema, kind, pk, intent) + ":mailed"


def _exhausted_mailed(schema: str, kind: str, pk, intent: str) -> bool:
    """Флаг «исчерпано, письмо ушло» (кэш недоступен — False: пробуем снова, дубль гасит
    ключ письма `once`)."""
    from django.core.cache import cache

    try:
        return bool(cache.get(_mailed_key(schema, kind, pk, intent)))
    except Exception:  # noqa: BLE001
        return False


def _mark_mailed(schema: str, kind: str, pk, intent: str) -> None:
    """Флаг ставится только ПОСЛЕ постановки письма (ревью §10.8): упавшая постановка —
    попытка на следующем проходе."""
    from django.core.cache import cache

    try:
        cache.set(_mailed_key(schema, kind, pk, intent), 1, (EXTRA_RETRY_DAYS + 1) * 86400)
    except Exception:  # noqa: BLE001
        logger.warning("extra-refund-retry %s: флаг письма не записан — %s %s", schema, kind, pk)


def retry_extra_refunds(now=None, *, kinds=EXTRA_RETRY_KINDS) -> int:
    """FB-33 D4a: повтор возврата ВТОРОГО платежа текущей схемы (Stripe не ответил или
    отказал). Только строки нового пути (`EXTRA_SOURCE`), свежие (`EXTRA_RETRY_DAYS`), без
    частичного возврата, не главный платёж сделки; свежие первыми — исчерпанные не держат
    окно; `EXTRA_RETRY_BATCH` попыток за проход. Исчерпано или счётчик недоступен — письмо
    `duplicate` (одно на платёж). Строки моложе `EXTRA_RETRY_MIN_AGE` не трогаем: возврат
    вебхука ещё «в полёте» (тот же ключ → IdempotencyError, ложное письмо). → сколько вернули."""
    from django.db.models import Exists, OuterRef
    from django_tenants.utils import get_tenant_model

    from apps.core import folio, refunds

    now = now or timezone.now()
    schema = connection.schema_name
    tenant = None
    done = tried = 0
    for kind in kinds:
        model = transactions.model_for(kind)
        second = (
            model.objects.filter(pk=OuterRef("deal_id"))
            .exclude(stripe_payment_intent="")
            .exclude(stripe_payment_intent=OuterRef("stripe_payment_intent"))
        )
        rows = (
            folio.open_card_rows(kind)
            .filter(
                Exists(second),
                source=EXTRA_SOURCE,
                refunded_cents=0,
                created_at__gte=now - timedelta(days=EXTRA_RETRY_DAYS),
                created_at__lte=now - EXTRA_RETRY_MIN_AGE,
            )
            .order_by("-created_at")
            .values_list("deal_id", "stripe_payment_intent")[:EXTRA_SCAN_MAX]
        )
        rows = list(rows)
        if len(rows) >= EXTRA_SCAN_MAX:
            logger.warning(
                "extra-refund-retry %s: %s — selection hit EXTRA_SCAN_MAX=%d, rest next pass",
                schema,
                kind,
                EXTRA_SCAN_MAX,
            )
        for deal_id, intent in rows:
            if tried >= EXTRA_RETRY_BATCH:
                return done
            state = _extra_retry_state(schema, kind, deal_id, intent, now)
            if state == RETRY_WAIT:
                continue
            if state == RETRY_EXHAUSTED and _exhausted_mailed(schema, kind, deal_id, intent):
                continue
            obj = model.objects.filter(pk=deal_id).first()
            if obj is None:
                continue
            if tenant is None:  # лениво: обычно повторять нечего
                tenant = get_tenant_model().objects.filter(schema_name=schema).first()
            if state != RETRY_DUE:
                sent = refunds.notify_duplicate_failed(
                    kind, obj, tenant, intent=intent, uncertain=True
                )
                if sent and state == RETRY_EXHAUSTED:
                    _mark_mailed(schema, kind, deal_id, intent)
                continue
            tried += 1
            try:
                result = refunds.refund_intent(kind, obj, intent, tenant)
            except Exception:  # noqa: BLE001 — один платёж не роняет проход
                logger.exception("extra-refund-retry %s: %s %s — сбой", schema, kind, deal_id)
                continue
            logger.warning("extra-refund-retry %s: %s %s → %s", schema, kind, deal_id, result)
            if result in (refunds.RefundResult.REFUNDED, refunds.RefundResult.ALREADY):
                done += 1
    return done


def settle_extra_payment(kind: str, obj, *, intent: str):
    """FB-33 D4a: второй платёж Stripe к НЕотменённой сделке (решение владельца
    2026-11-24) — уже записан строкой книги, возвращается только он (`refund_intent`).
    Звать после блокировки сделки. Сбой → письмо владельцу `duplicate` (одно на платёж);
    «Stripe не ответил» у вида с повтором — без письма (письмо после исчерпания повторов),
    у прочих — письмо сразу (повтора нет, ревью H4)."""
    from django_tenants.utils import get_tenant_model

    from apps.core import refunds

    tenant = get_tenant_model().objects.filter(schema_name=connection.schema_name).first()
    result = refunds.refund_intent(kind, obj, intent, tenant)
    logger.warning("second payment on %s %s → %s", kind, obj.pk, result)
    # NONE — нет Connect у бизнеса или строки: деньги остались, владелец должен знать
    if result in (refunds.RefundResult.FAILED, refunds.RefundResult.NONE) or (
        result == refunds.RefundResult.UNCERTAIN and kind not in EXTRA_FLAGGED_KINDS
    ):
        refunds.notify_duplicate_failed(
            kind, obj, tenant, intent=intent, uncertain=result == refunds.RefundResult.UNCERTAIN
        )
    return result


def _claim_settled():
    """34b3: захват раньше этого — возврат уже не идёт в другом процессе."""
    return timezone.now() - EXTRA_RETRY_MIN_AGE


def late_rows(kind: str, obj):
    """Строки сделки, возврат которых Stripe ещё не подтвердил: поздняя оплата (34b2; частичный
    возврат владельца — его решение: такую автоматически не трогаем) и прерванная обычная отмена
    (34b3: `folio.claim_refund`, решение «вернуть всё» уже принято)."""
    from django.db.models import Q

    from apps.core import folio

    late = Q(source=LATE_SOURCE, refunded_cents=0)
    claimed = Q(pk__in=folio.claimed_rows(kind, obj).filter(updated_at__lte=_claim_settled()))
    return folio.open_card_rows(kind, obj).filter(late | claimed)


def late_charges():
    """Доли рассрочки, возврат которых не подтверждён: первая, оплаченная к отменённому билету
    (34b2), и все доли прерванной обычной отмены (34b3)."""
    from django.db.models import Q

    from apps.events.models import InstallmentCharge

    return InstallmentCharge.objects.filter(
        Q(sequence=1, last_error=LATE_CHARGE)
        | Q(last_error=CLAIM_CHARGE, updated_at__lte=_claim_settled())
    ).exclude(stripe_payment_intent="")


def refund_interrupted(kind: str, obj) -> bool:
    """34b3: обычная отмена с возвратом оборвалась между захватом и ответом Stripe."""
    from apps.core import folio

    if folio.claimed_rows(kind, obj).filter(updated_at__lte=_claim_settled()).exists():
        return True
    return (
        kind == "ticket"
        and late_charges().filter(plan__ticket_id=obj.pk, last_error=CLAIM_CHARGE).exists()
    )


def late_refund_pending(kind: str, obj) -> bool:
    """Возврат начат или обязан начаться, а Stripe его не подтвердил: прерванная отмена (34b3) или
    поздняя оплата (34b2). Поздняя, но бизнес оставил деньги себе (запись «{id}:retained»,
    «nicht erstatten») — его решение, возвращать нечего."""
    from apps.finance.models import RevenueEntry

    if refund_interrupted(kind, obj):
        return True
    pending = late_rows(kind, obj).exists() or (
        kind == "ticket" and late_charges().filter(plan__ticket_id=obj.pk).exists()
    )
    return (
        pending
        and not RevenueEntry.objects.filter(source=kind, source_ref=f"{obj.pk}:retained").exists()
    )


def _late_candidates(now) -> list[tuple]:
    """(вид, id сделки, платёж) — сделки с неподтверждённым возвратом, по одной строке на сделку:
    свежие (`EXTRA_RETRY_DAYS`), но не моложе `EXTRA_RETRY_MIN_AGE` — возврат ещё может идти. Срок
    поздней оплаты — от платежа, прерванной отмены — от захвата (`updated_at`)."""
    from django.db.models import Q

    from apps.core import folio
    from apps.core.models import DealPayment

    def window(field):
        return Q(
            **{
                f"{field}__gte": now - timedelta(days=EXTRA_RETRY_DAYS),
                f"{field}__lte": now - EXTRA_RETRY_MIN_AGE,
            }
        )

    late = Q(source=LATE_SOURCE, refunded_cents=0, amount_cents__gt=0) & window("created_at")
    claimed = Q(pk__in=folio.claimed_rows()) & window("updated_at")
    rows = (
        DealPayment.objects.filter(late | claimed)
        .exclude(stripe_payment_intent="")
        .order_by("-created_at", "stripe_payment_intent")
        .values_list("deal_kind", "deal_id", "stripe_payment_intent")[:EXTRA_SCAN_MAX]
    )
    charges = (
        late_charges()
        .filter(
            (Q(last_error=LATE_CHARGE) & window("created_at"))
            | (Q(last_error=CLAIM_CHARGE) & window("updated_at"))
        )
        .order_by("-plan__created_at", "sequence")
        .values_list("plan__ticket_id", "stripe_payment_intent")[:EXTRA_SCAN_MAX]
    )
    found = {}
    for kind, pk, intent in [*rows, *(("ticket", pk, intent) for pk, intent in charges)]:
        found.setdefault((kind, pk), intent)
    return [(kind, pk, intent) for (kind, pk), intent in found.items()]


def retry_late_payments(now=None) -> int:
    """34b2: довести до конца возврат поздней оплаты (процесс убит, Stripe не ответил или
    отказал) — все виды, текущая схема. Счётчик и пауза — как у второго платежа; исчерпано или
    счётчик недоступен — письмо владельцу, одно на платёж. Заказ «отменён · оплачен» повторяет
    `orders.tasks.retry_late_refunds`; здесь — его прерванный возврат («возвращено» записано, а
    Stripe не подтвердил). 34b3: тем же проходом — прерванная обычная отмена всех видов, вместе с
    заявкой и рассрочкой. → сколько подтверждено."""
    from django_tenants.utils import get_tenant_model

    from apps.core import refunds

    now = now or timezone.now()
    schema = connection.schema_name
    candidates = _late_candidates(now)
    if not candidates:
        return 0
    tenant = get_tenant_model().objects.filter(schema_name=schema).first()
    done = tried = 0
    for kind, deal_id, intent in candidates:
        if tried >= EXTRA_RETRY_BATCH:
            break
        obj = transactions.model_for(kind).objects.filter(pk=deal_id).first()
        if (
            obj is None
            or not late_refund_pending(kind, obj)
            or not (
                refund_interrupted(kind, obj)
                or obj.status in status_registry.cancelled_statuses_for(kind, tenant)
            )
            or (kind == "order" and obj.payment_state != type(obj).PAYMENT_REFUNDED)
        ):
            continue
        state = _extra_retry_state(schema, kind, deal_id, intent, now)
        if state == RETRY_WAIT:
            continue
        if state == RETRY_EXHAUSTED and _exhausted_mailed(schema, kind, deal_id, intent):
            continue
        if state != RETRY_DUE:
            sent = refunds._notify_owner_failed(
                kind,
                obj,
                tenant,
                once="late-" + refunds.duplicate_key(kind, obj.pk, intent),
                uncertain=True,
            )
            if sent and state == RETRY_EXHAUSTED:
                _mark_mailed(schema, kind, deal_id, intent)
            continue
        tried += 1
        try:
            once = "late-" + refunds.duplicate_key(kind, obj.pk, intent)
            settle_late_payment(kind, obj, newly_paid=True, once=once)
        except Exception:  # noqa: BLE001 — одна сделка не роняет проход
            logger.exception("late-refund-retry %s: %s %s — сбой", schema, kind, deal_id)
            continue
        obj.refresh_from_db(fields=["payment_state"])
        # отказ снимает отметку прерванной отмены — это не «подтверждено»
        done += obj.payment_state == type(obj).PAYMENT_REFUNDED and not late_refund_pending(
            kind, obj
        )
    return done


def settle_late_payment(kind: str, obj, *, newly_paid: bool, once: str = "") -> None:
    """Оплата пришла, а сделка уже снята (удержание истекло, отменили вручную):
    деньги не должны остаться у бизнеса за отменённую бронь — возвращаем сразу.
    Ошибка Stripe → `refund_payment` откатывает состояние и пишет владельцу.

    `newly_paid` — именно этот вебхук перевёл оплату в «оплачено», или (34b2) платёж помечен
    `LATE_SOURCE` и его возврат не подтверждён. Повтор вебхука по уже оплаченной сделке без
    отметки НЕ возвращает: владелец мог отменить с «nicht erstatten» (KA-D3) — деньги остаются
    по его решению.

    34b2: «возвращено» записано, а Stripe не подтвердил (процесс убит между захватом и ответом) —
    `refunds.confirm_claimed`: тот же вопрос тем же ключом. `once` — ключ письма о сбое: проход
    `retry_late_payments` пишет владельцу одно на платёж, а не по письму на попытку (34-AR)."""
    from apps.core import refunds

    if not newly_paid:
        return
    from django_tenants.utils import get_tenant_model

    # Ревью волны 1: тенант — ДО проверки статуса, иначе свои статусы отмены (SM-3) под
    # schema_context не видны и поздняя оплата отменённой сделки оставалась у бизнеса.
    tenant = get_tenant_model().objects.filter(schema_name=connection.schema_name).first()
    # Статус — из БД: снятие удержания могло пройти между загрузкой и сохранением.
    obj.refresh_from_db(fields=["status"])
    # 34b3: возврат прерванной отмены уже решён и начат — доводим при любом статусе.
    if getattr(obj, "status", "") not in status_registry.cancelled_statuses_for(
        kind, tenant
    ) and not refund_interrupted(kind, obj):
        return
    obj.refresh_from_db(fields=["payment_state"])
    if obj.payment_state == type(obj).PAYMENT_REFUNDED and not refunds._has_installment_plan(obj):
        result = refunds.confirm_claimed(kind, obj, late_rows(kind, obj), tenant)
    else:
        result = refunds.refund_payment(kind, obj, tenant, once=once)
    logger.warning("late payment on cancelled %s %s → %s", kind, obj.pk, result)
    if result == refunds.RefundResult.NONE:
        _mail_not_refundable(kind, obj, tenant)


def _mail_not_refundable(kind: str, obj, tenant) -> None:
    """FB-33 25h (решение владельца 2026-12-13): поздняя оплата отменённой сделки, которую
    вернуть автоматически нельзя (нет Stripe Connect; банковский аванс — платежа Stripe нет),
    а деньги у бизнеса (состояние «оплачено»/«депозит»), — письмо владельцу «bitte manuell»,
    одно на платёж (`reason="manual"`); оно же — факт для пометки «Rückerstattung offen»
    (`refund_open`, `refunds.FAILED_OPEN_REASONS`)."""
    from apps.core import refunds

    obj.refresh_from_db(fields=["payment_state"])
    if obj.payment_state not in refunds._refundable_states(type(obj)):
        return  # вернуть нечего (уже возвращено, не оплачено) — письма нет
    intent = (getattr(obj, "stripe_payment_intent", "") or "").strip()
    logger.warning("%s %s: late payment kept — no automatic refund possible", kind, obj.pk)
    queued = refunds._notify_owner_failed(
        kind,
        obj,
        tenant,
        reason="manual",
        once="late-" + refunds.duplicate_key(kind, obj.pk, intent or "bank"),
    )
    if not queued:
        # ревью: без письма нет и пометки «Rückerstattung offen» — громко в лог
        logger.error(
            "%s %s: late payment kept and owner mail NOT queued — refund manually", kind, obj.pk
        )

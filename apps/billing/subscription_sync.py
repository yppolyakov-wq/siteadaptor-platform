"""FB-33 34b: статус подписки бизнеса решает ответ Stripe — единственное место.

События Stripe приходят не по порядку и повторно, поэтому тело события говорит только, О КОМ
спросить; что записать — решает `sync` по подпискам клиента на сейчас. Писатели статуса прежние:
`services.activate_subscription`, `services.mark_past_due` и `services.mark_canceled`.

- Один замок на платформу: порядок записи = порядок чтения. Строку `Tenant`, пока ждём сеть, не держим.
- Stripe не ответил или отказал — ничего не пишем, `SyncRetry`: вебхук отвечает 503, Stripe повторит.
- Закрываем только по полному ответу и после поиска по `metadata`: бизнес мог платить другим
  клиентом Stripe (`33-d3-rest`).
"""

import json
import logging
import time
from datetime import UTC, datetime

import stripe
from django.db import OperationalError, connection, transaction
from django.utils import timezone
from psycopg.errors import LockNotAvailable

from apps.tenants.models import Tenant

from . import connect, services
from .state_machine import ACTIVE, CANCELED, PAST_DUE, lock_tenant

logger = logging.getLogger("billing")

#: Ключ общего замка (`pg_advisory_xact_lock`): один вопрос к Stripe на всю платформу.
LOCK_KEY = 3_402_026
#: Сколько ждём замок. Воркеров три: ждущие вебхуки не должны занять их все.
LOCK_WAIT = "2s"
#: Потолок на все вопросы одного события, секунд; на один — соединение и ответ.
TOTAL_SECONDS = 10
CONNECT_SECONDS = 3
READ_SECONDS = 5
#: Меньше этого спрашивать нет смысла: вопрос всё равно не успеет.
MIN_SECONDS = 1
PAGE = 100

#: Ответ Stripe о бизнесе.
PAYING = "paying"  # есть живая подписка
UNPAID = "unpaid"  # живых нет
PENDING = "pending"  # живых нет, но решение ещё не принято (первая оплата, пробный без карты)
HELD = "held"  # ответ неполный или непонятный — решать нельзя

_LIVE = frozenset({"active", "trialing"})
_WAITING = frozenset({"incomplete", "paused"})
_OVERDUE = frozenset({"past_due", "unpaid"})
_ENDED = frozenset({"canceled", "incomplete_expired"})

_clock = time.monotonic


class SyncRetry(Exception):
    """Решить сейчас нельзя: ничего не записано, событие нужно повторить. Причина уже в журнале.

    `answered` — Stripe ответил, но решать по ответу нельзя (нет такого клиента): сервис жив, и
    суточный проход спрашивает дальше."""

    answered = False


class SyncRefused(SyncRetry):
    answered = True


# --- даты периода -----------------------------------------------------------------------------


def _epoch_to_dt(epoch, key="current_period_end"):
    """FB-33 27a: мусор от Stripe (строка, вне диапазона, не число) — WARNING и `None`, а не 500
    вебхука (Stripe повторял бы событие трое суток)."""
    if not epoch:
        return None
    try:
        return datetime.fromtimestamp(int(epoch), tz=UTC)
    except (ValueError, TypeError, OverflowError, OSError):
        logger.warning("stripe subscription: unusable %s %r — ignored", key, epoch)
        return None


def _period(obj: dict, key: str):
    """FB-33 26a: граница оплаченного периода. До API `2025-03-31.basil` — верхний уровень, с
    basil — у позиций `items.data[]` (берём самую позднюю); `None` — даты нет ни там, ни там."""
    top = _epoch_to_dt(obj.get(key), key)
    if top is not None:
        return top
    items = obj.get("items")
    rows = (items.get("data") if isinstance(items, dict) else None) or []
    dates = [_epoch_to_dt(row.get(key), key) for row in rows if isinstance(row, dict)]
    return max((d for d in dates if d is not None), default=None)


def _end_reason(row: dict) -> str:
    details = row.get("cancellation_details")
    return str(details.get("reason") or "") if isinstance(details, dict) else ""


def _lost_to_non_payment(row: dict) -> bool:
    """Stripe сам закончил подписку после всех попыток списать — последний период не оплачен."""
    return _end_reason(row) == "payment_failed"


def _own_cancellation(subs: list[dict]) -> dict | None:
    """34b4: подписка, которую отменили по просьбе (портал или Dashboard), если решила она: ни одной
    просроченной нет, закончилась последней. Спор, другая причина или нет даты — непонятно, `None`."""
    if any(row.get("status") in _OVERDUE for row in subs):
        return None
    ended = [
        (_epoch_to_dt(row.get("ended_at"), "ended_at"), _end_reason(row), row)
        for row in subs
        if row.get("status") == "canceled"
    ]
    if not ended or any(at is None for at, _reason, _row in ended):
        return None
    last = max(at for at, _reason, _row in ended)
    rows = [(reason, row) for at, reason, row in ended if at == last]
    if any(reason != "cancellation_requested" for reason, _row in rows):
        return None
    return rows[0][1]


def _unpaid_since(subs: list[dict], now) -> tuple[datetime | None, bool]:
    """(с какого дня не оплачено, известно ли это как неоплаченный период).

    Stripe сдвигает период ДО оплаты, поэтому у `past_due` показан период, за который счёт
    выставлен, но не оплачен: конец впереди — не оплачено от его начала; конец прошёл — от конца.
    Второе значение `False` — подписку отменили сами (оплаченный срок в силе) или Stripe дат не
    дал: дату, что уже записана, трогать нельзя. «Отменил сам» до сюда доходит, только когда в базе
    уже стоит неоплата (`_own_cancellation`, `services.mark_canceled`)."""
    overdue, ended = [], []
    for row in subs:
        start = _period(row, "current_period_start")
        if row.get("status") in _ENDED:
            ended_at = _epoch_to_dt(row.get("ended_at"), "ended_at")
            if ended_at is not None:
                lost = start is not None and _lost_to_non_payment(row)
                ended.append((ended_at, start if lost else ended_at, lost))
            continue
        end = _period(row, "current_period_end")
        overdue.append(end if end is not None and end <= now else start)
    known = [d for d in overdue if d is not None]
    if known:
        since, unpaid = max(known + [value for _at, value, _lost in ended]), True
    elif ended and not overdue:
        _at, since, unpaid = max(ended)
    else:
        since, unpaid = max((at for at, _v, _l in ended), default=None), False
    return (min(since, now) if since is not None else None), unpaid


# --- вопросы к Stripe -------------------------------------------------------------------------


def _is_transient(exc) -> bool:
    if isinstance(exc, (stripe.error.APIConnectionError, stripe.error.RateLimitError)):
        return True
    status = getattr(exc, "http_status", None)
    return status == 429 or (status or 0) >= 500


class _Stripe:
    """Вопросы об одном бизнесе с общим потолком времени. Ответы — обычные `dict`."""

    def __init__(self, tenant_id):
        self.tenant_id = str(tenant_id)
        self.deadline = _clock() + TOTAL_SECONDS
        self.missing = False  # Stripe не знает такого клиента
        self.partial = False  # ответ не поместился на страницу

    def _call(self, method: str, params: dict) -> dict:
        left = self.deadline - _clock()
        if left < MIN_SECONDS:
            logger.warning(
                "stripe sync: no time left for %s (tenant=%s) — will retry", method, self.tenant_id
            )
            raise SyncRetry
        wait = min(CONNECT_SECONDS, left / 2)
        client = connect._sync_client((wait, min(READ_SECONDS, left - wait)))
        try:
            answer = getattr(client.v1.subscriptions, method)(params=params)
        except stripe.error.StripeError as exc:
            if getattr(exc, "code", None) == "resource_missing" and method == "list":
                self.missing = True
                logger.warning("stripe sync: customer is unknown (tenant=%s)", self.tenant_id)
                return {}
            # текст ошибки и трассировку не пишем: в них бывает e-mail клиента
            logger.log(
                logging.WARNING if _is_transient(exc) else logging.ERROR,
                "stripe sync: %s failed (tenant=%s, %s, code=%s, request=%s) — nothing written",
                method,
                self.tenant_id,
                type(exc).__name__,
                getattr(exc, "code", None) or "-",
                getattr(exc, "request_id", None) or "-",
            )
            raise SyncRetry from None
        body = json.loads(str(answer))  # StripeObject — не dict; приводим на всю глубину
        self.partial = self.partial or bool(body.get("has_more"))
        return body

    def of_customer(self, customer: str) -> list[dict]:
        body = self._call("list", {"customer": customer, "status": "all", "limit": PAGE})
        return body.get("data") or []

    def customers_by_metadata(self) -> list[str]:
        """Клиенты, чьи подписки помечены нашим бизнесом (метку ставит `create_checkout_session`).

        Только клиенты: индекс поиска отстаёт до минуты (при сбоях — до часа), и отменённая
        подписка в нём ещё «живая». Состояние читает `of_customer`."""
        query = f'metadata["tenant_id"]:"{self.tenant_id}"'
        rows = self._call("search", {"query": query, "limit": PAGE}).get("data") or []
        found = []
        for row in rows:
            customer = row.get("customer")
            if isinstance(customer, dict):
                customer = customer.get("id")
            if customer and customer not in found:
                found.append(customer)
        return found

    def ours(self, rows: list[dict]) -> list[dict]:
        """У клиента, не записанного за бизнесом, — только подписки без чужой метки."""
        return [
            row
            for row in rows
            if str((row.get("metadata") or {}).get("tenant_id") or self.tenant_id) == self.tenant_id
        ]


def _ask(tenant_id, own: str, named: str, *, deleted: bool) -> tuple[str, list[dict]]:
    """Что Stripe знает о бизнесе: `own` — клиент из базы, `named` — клиент из события."""
    ask = _Stripe(tenant_id)
    asked = [c for c in dict.fromkeys((own, named)) if c]
    subs: list[dict] = []
    for customer in asked:
        rows = ask.of_customer(customer)
        subs += rows if customer == own else ask.ours(rows)
    extra: list[str] = []
    if not any(row.get("status") in _LIVE for row in subs):
        extra = [c for c in ask.customers_by_metadata() if c not in asked]
        for customer in extra:
            subs += ask.ours(ask.of_customer(customer))
    live = [row for row in subs if row.get("status") in _LIVE]
    if live:
        if extra:
            logger.warning("stripe sync: tenant=%s pays as another Stripe customer", tenant_id)
        if len(live) > 1:
            logger.error("stripe sync: tenant=%s pays %s subscriptions", tenant_id, len(live))
        return PAYING, live
    if ask.partial:
        logger.error("stripe sync: tenant=%s has unread pages — nothing written", tenant_id)
        return HELD, subs
    if ask.missing and (extra or not deleted):
        # Чужой ключ ответил бы «нет такого клиента» всем: закрываем только по событию об удалении.
        logger.error("stripe sync: no such customer (tenant=%s) — nothing written", tenant_id)
        raise SyncRefused
    statuses = {str(row.get("status")) for row in subs}
    unknown = statuses - _WAITING - _OVERDUE - _ENDED
    if unknown:
        logger.error("stripe sync: tenant=%s unknown status %s", tenant_id, sorted(unknown))
        return HELD, subs
    return (PENDING if statuses & _WAITING else UNPAID), subs


def payable_customer(tenant) -> tuple[str, str]:
    """34-BR: где бизнесу платить — `(ответ Stripe, клиент Stripe с незакрытой подпиской)`.

    Клиент пуст — все подписки закончились, нужна новая; иначе новая стала бы второй. Ничего не
    пишет. `SyncRetry` — не узнать: новую не открываем."""
    if not tenant.stripe_customer_id:
        return UNPAID, ""
    verdict, subs = _ask(tenant.pk, tenant.stripe_customer_id, "", deleted=False)
    if verdict == HELD:
        raise SyncRefused
    for statuses in (_LIVE, _OVERDUE, _WAITING):
        for row in subs:
            if row.get("status") in statuses:
                customer = row.get("customer")
                customer = customer.get("id") if isinstance(customer, dict) else customer
                return verdict, customer or tenant.stripe_customer_id
    return verdict, ""


# --- запись -----------------------------------------------------------------------------------


def _lock_platform() -> None:
    with connection.cursor() as cur:
        cur.execute(f"SET LOCAL lock_timeout = '{LOCK_WAIT}'")
        cur.execute("SELECT pg_advisory_xact_lock(%s)", [LOCK_KEY])


def _write_paying(tenant, live: list[dict], *, opens: bool) -> None:
    status, is_open = tenant.subscription_status, tenant.is_active
    if not opens and not (status == ACTIVE or (status in (PAST_DUE, CANCELED) and is_open)):
        logger.warning(
            "stripe sync: tenant=%s pays but is %s (is_active=%s) — a refusal does not open it",
            tenant.pk,
            status,
            is_open,
        )
        return
    ends = [_period(row, "current_period_end") for row in live]
    ends_at = max((d for d in ends if d is not None), default=None)
    if ends_at is None:
        # FB-33 26a: дату конца не нашли ни в одном формате — прежнюю не трогаем
        logger.warning(
            "stripe sync: active subscription without current_period_end — "
            "subscription_ends_at of tenant %s unchanged",
            tenant.pk,
        )
    services.activate_subscription(tenant, ends_at=ends_at)


def _write_unpaid(tenant, subs: list[dict]) -> None:
    now = timezone.now()
    own = _own_cancellation(subs)
    if own is not None and services.mark_canceled(
        tenant, paid_until=_period(own, "current_period_end")
    ):
        return
    since, unpaid = _unpaid_since(subs, now)
    if tenant.subscription_status == ACTIVE and tenant.subscription_ends_at is None:
        # FB-33 27a: без даты конца приостановка не сработала бы никогда
        logger.warning(
            "stripe sync: tenant %s is unpaid without subscription_ends_at — "
            "grace period starts at %s",
            tenant.pk,
            since or now,
        )
    services.mark_past_due(tenant, unpaid_since=since or now, unpaid_period=unpaid)


def sync(tenant, *, customer="", opens=False, closes=True, deleted=False) -> str:
    """Спросить Stripe о бизнесе и записать ответ. Возвращает `PAYING|UNPAID|PENDING|HELD`.

    `customer` — клиент из события (в базе может быть другой); `opens` — событие об оплате: только
    оно открывает приостановленный бизнес; `closes=False` — «не платит» только вернуть, не писать;
    `deleted` — событие об удалении подписки. `SyncRetry` — ничего не записано, повторить."""
    try:
        with transaction.atomic():
            _lock_platform()
            row = Tenant.objects.filter(pk=tenant.pk).values_list("stripe_customer_id").first()
            if row is None:
                logger.warning("stripe sync: tenant=%s is gone", tenant.pk)
                return HELD
            verdict, subs = _ask(tenant.pk, row[0], customer, deleted=deleted)
            if verdict == PENDING:
                logger.info("stripe sync: tenant=%s undecided at Stripe", tenant.pk)
            elif verdict == PAYING or (verdict == UNPAID and closes):
                lock_tenant(tenant, "subscription_status", "is_active", "subscription_ends_at")
                if verdict == PAYING:
                    _write_paying(tenant, subs, opens=opens)
                else:
                    _write_unpaid(tenant, subs)
    except OperationalError as exc:
        if not isinstance(exc.__cause__, LockNotAvailable):
            raise
        logger.warning("stripe sync: tenant=%s — lock is busy, will retry", tenant.pk)
        raise SyncRetry from None
    return verdict

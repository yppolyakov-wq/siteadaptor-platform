"""FB-33 34b2: «процесс убит на шаге N, Stripe повторил событие» — общий стенд замков.

Шаг — запись в базу или возврат в Stripe. Процесс умирает ПЕРЕД шагом N, то есть сразу после
предыдущего; перебор N от первого до последнего проходит и все точки «после коммита». База
настоящая (`transaction=True`): открытая транзакция откатывается, зафиксированное остаётся.
"""

import re
import uuid

import stripe
from django.db import connection

from apps.billing import webhooks

ACCOUNT = "acct_s34b2"
_WRITE = re.compile(r"^\s*(INSERT|UPDATE|DELETE)\b", re.I)


class Killed(BaseException):
    """Не `Exception`: обработчики с `except Exception` убитый процесс не переживает."""


class Steps:
    """Считает шаги; на шаге `at` — смерть процесса."""

    def __init__(self, at=None):
        self.at, self.count = at, 0

    def step(self):
        self.count += 1
        if self.count == self.at:
            raise Killed

    def sql(self, execute, sql, params, many, context):
        if _WRITE.match(str(sql)):
            self.step()
        return execute(sql, params, many, context)


class Refunds:
    """`connect.refund` как у Stripe: тот же ключ — прежний ответ, второй полный возврат другим
    ключом — отказ `charge_already_refunded`. `returned` — сколько раз деньги ушли на самом деле."""

    def __init__(self):
        self.keys, self.returned, self.calls, self.steps = {}, [], [], None
        self.error = None

    def __call__(self, *, payment_intent, idempotency_key, **kw):
        if self.steps is not None:
            self.steps.step()
        self.calls.append((payment_intent, idempotency_key))
        if self.error is not None:
            raise self.error
        if idempotency_key in self.keys:
            return
        if payment_intent in self.returned:
            raise stripe.error.InvalidRequestError("again", None, code="charge_already_refunded")
        self.keys[idempotency_key] = payment_intent
        self.returned.append(payment_intent)


def event(kind, id_key, pk, *, amount=5000, intent=None, **meta):
    """Оплаченный Checkout: `(вид события, объект)` — как их видит `handle_event`."""
    return {
        "id": f"cs_{uuid.uuid4().hex[:8]}",
        "payment_intent": intent or f"pi_{uuid.uuid4().hex[:10]}",
        "payment_status": "paid",
        "amount_total": amount,
        "customer_details": {"email": "gast@example.com"},
        "metadata": {
            "kind": kind,
            "tenant_schema": connection.schema_name,
            id_key: str(pk),
            **meta,
        },
    }


def deliver(obj, *, kill_at=None, refunds=None):
    """Доставить событие. → True — обработано, False — процесс умер на шаге `kill_at`."""
    steps = Steps(kill_at)
    if refunds is not None:
        refunds.steps = steps
    try:
        with connection.execute_wrapper(steps.sql):
            webhooks.handle_event("checkout.session.completed", obj, account=ACCOUNT)
    except Killed:
        return False
    finally:
        if refunds is not None:
            refunds.steps = None
    return True

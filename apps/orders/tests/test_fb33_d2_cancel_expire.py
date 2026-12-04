"""FB-33 D2 (S13-§9.5): отмена заказа владельцем или клиентом закрывает его открытые сессии
Stripe Checkout, как автоотмена (D4a) — иначе клиент оплачивает уже отменённый заказ.

Л2 плана: закрытие сессии — внешний вызов, не в транзакции перехода. Эффект перехода
`OrderSM` → `cancelled` ставит после коммита задачу `tasks.expire_cancelled_order_sessions`
(`idempotent_task`, `dedupe_key`), задача зовёт тот же `payments.expire_open_sessions`.
Автоотмена закрывает свои сессии сама (проход `ExpirePass`) — задачу не ставит.
"""

import logging

import pytest
import stripe
from django.db import connection, transaction
from django_tenants.utils import schema_context

from apps.orders import payments, tasks
from apps.orders.models import Order
from apps.orders.state_machine import OrderSM
from apps.orders.tests import test_fb33_d4a_session_expire as d4a
from apps.orders.tests.test_fb33_m2i71_abandoned import _order

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.xfail(strict=True, reason="FB-33 D2: отмена ещё не закрывает сессии"),
]

ACCOUNT = d4a.ACCOUNT
fake = d4a.fake
biz = d4a.biz


@pytest.fixture(autouse=True)
def _tenant_urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture(autouse=True)
def _clean_cache():
    from django.core.cache import cache

    cache.clear()


@pytest.fixture
def queued(monkeypatch):
    """Задачи, поставленные в очередь (`.delay` без брокера): список kwargs."""
    calls = []
    monkeypatch.setattr(
        tasks.expire_cancelled_order_sessions, "delay", lambda **kw: calls.append(kw)
    )
    return calls


def _fresh(**kw):
    """Свежий онлайн-заказ (не брошенный: автоотмена его не берёт)."""
    return _order(hours_ago=1, **kw)


def _run(kw):
    return tasks.expire_cancelled_order_sessions(**kw)


def test_manual_cancel_queues_expiry_after_commit(
    biz, fake, queued, django_capture_on_commit_callbacks
):
    order = _fresh()
    d4a._checkout(order, biz, n=2)
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        OrderSM().apply(order, "cancelled", actor=None)
        assert queued == []  # до коммита — ничего
    assert fake.expired == []  # в транзакции перехода Stripe не зовётся
    for cb in callbacks:
        cb()
    assert queued == [
        {
            "dedupe_key": f"order-expire:{connection.schema_name}:{order.pk}",
            "tenant_schema": connection.schema_name,
            "order_id": str(order.pk),
        }
    ]


def test_task_closes_sessions_outside_atomic(biz, fake, queued, django_capture_on_commit_callbacks):
    order = _fresh()
    d4a._checkout(order, biz, n=2)
    with django_capture_on_commit_callbacks(execute=True):
        OrderSM().apply(order, "cancelled", actor=None)
    base = len(connection.atomic_blocks)
    with schema_context("public"):  # задача сама входит в схему бизнеса
        assert _run(queued[0]) == {"closed": 2}
    assert sorted(fake.expired) == [("cs_1", ACCOUNT), ("cs_2", ACCOUNT)]
    assert fake.atomic_depth == [base, base]
    assert payments.remembered_sessions(order.pk) == []


def test_no_sessions_no_task(biz, fake, queued, django_capture_on_commit_callbacks):
    order = _fresh(method=Order.METHOD_ON_SITE)
    with django_capture_on_commit_callbacks(execute=True):
        OrderSM().apply(order, "cancelled", actor=None)
    assert queued == [] and fake.expired == []


def test_paid_order_cancel_no_task(biz, fake, queued, django_capture_on_commit_callbacks):
    """Оплаченный заказ: сессия уже завершена; возврат — свой путь (`refund_on_cancel`)."""
    order = _fresh()
    d4a._checkout(order, biz)
    Order.objects.filter(pk=order.pk).update(payment_state=Order.PAYMENT_PAID)
    order.refresh_from_db()
    with django_capture_on_commit_callbacks(execute=True):
        OrderSM().apply(order, "cancelled", actor=None)
    assert queued == [] and fake.expired == []


def test_rolled_back_cancel_no_task(biz, fake, queued, django_capture_on_commit_callbacks):
    order = _fresh()
    d4a._checkout(order, biz)
    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(RuntimeError):
            with transaction.atomic():
                OrderSM().apply(order, "cancelled", actor=None)
                raise RuntimeError("rollback")
    assert queued == [] and fake.expired == []
    order.refresh_from_db()
    assert order.status == Order.STATUS_NEW


def test_auto_cancel_does_not_queue_twice(biz, fake, queued, django_capture_on_commit_callbacks):
    order = _order()  # брошенный: его отменит автоотмена
    d4a._checkout(order, biz, n=2)
    with django_capture_on_commit_callbacks(execute=True):
        assert tasks.expire_abandoned_online() == 1
    assert queued == []
    assert sorted(fake.expired) == [("cs_1", ACCOUNT), ("cs_2", ACCOUNT)]


def test_repeat_is_harmless(biz, fake, queued, django_capture_on_commit_callbacks):
    order = _fresh()
    d4a._checkout(order, biz)
    with django_capture_on_commit_callbacks(execute=True):
        OrderSM().apply(order, "cancelled", actor=None)
        OrderSM().apply(order, "cancelled", actor=None)  # повтор — no-op перехода
    assert len(queued) == 1
    assert _run(queued[0]) == {"closed": 1}
    assert _run(queued[0])["reason"] == "duplicate"  # тот же dedupe_key
    assert fake.expired == [("cs_1", ACCOUNT)]


def test_stripe_failure_retries_and_cancel_stays(
    biz, fake, queued, caplog, django_capture_on_commit_callbacks
):
    from django.core.cache import cache

    order = _fresh()
    d4a._checkout(order, biz)
    fake.errors["cs_1"] = stripe.error.APIConnectionError("timeout")
    with django_capture_on_commit_callbacks(execute=True):
        OrderSM().apply(order, "cancelled", actor=None)
    with caplog.at_level(logging.WARNING), pytest.raises(RuntimeError):
        _run(queued[0])  # autoretry_for=RuntimeError — Celery повторит
    assert "not expired" in caplog.text
    order.refresh_from_db()
    assert order.status == Order.STATUS_CANCELLED
    assert len(payments.remembered_sessions(order.pk)) == 1
    assert cache.get(f"job_lock:{queued[0]['dedupe_key']}") is None  # повтор не «duplicate»
    del fake.errors["cs_1"]
    assert _run(queued[0]) == {"closed": 1}


def test_tenant_without_stripe_account(biz, fake, queued, django_capture_on_commit_callbacks):
    order = _fresh()
    d4a._checkout(order, biz)
    with django_capture_on_commit_callbacks(execute=True):
        OrderSM().apply(order, "cancelled", actor=None)
    type(biz).objects.filter(pk=biz.pk).update(stripe_connect_id="")
    assert _run(queued[0]) == {"skipped": True}
    assert fake.expired == []


def test_task_skips_order_not_cancelled(biz, fake, queued):
    order = _fresh()
    d4a._checkout(order, biz)
    kw = {
        "dedupe_key": "x",
        "tenant_schema": connection.schema_name,
        "order_id": str(order.pk),
    }
    assert _run(kw) == {"skipped": True}
    assert fake.expired == []

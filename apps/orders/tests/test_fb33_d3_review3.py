"""FB-33 D3 (стопка 20), правки ревью, круг 3: «факт сбоя возврата» у заказа.

- п.1: у заказа нет записи «{id}:retained» — письмо о сбое ЧАСТИЧНОГО возврата
  (Preisminderung/поштучный, причина `partial`) до отмены своим статусом / `returned` не
  делает отмену незавершённым возвратом: фактом у заказа считаются только письма `cancel`;
- п.2: удачный возврат второго платежа (строка `extra`) не гасит факт сбоя главного;
- п.3: отбор повтора не ищет тенанта на каждом кандидате.
"""

from datetime import timedelta

import pytest
import stripe
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.core import refunds
from apps.notifications.models import Notification
from apps.orders import payments, tasks
from apps.orders.models import Order
from apps.orders.tests import test_fb33_d3_custom_cancel as cc
from apps.orders.tests import test_fb33_d3_review2 as r2
from apps.orders.tests.test_fb33_m2i71_abandoned import _order

pytestmark = pytest.mark.django_db

# фикстуры соседнего модуля (регистрация в этом модуле)
_urlconf, _clean_cache, biz, stripe_refunds = (
    cc._urlconf,
    cc._clean_cache,
    cc.biz,
    cc.stripe_refunds,
)

STORNO = cc.STORNO
STORNO_OHNE = cc.STORNO_OHNE
DONE = r2.DONE


def _declined(**kw):
    raise stripe.error.CardError("declined", None, "card_declined")


def _paid_main():
    order = cc._paid(_order(hours_ago=1, email="gast@example.com"), "pi_main")
    assert order.payment_state == Order.PAYMENT_PAID
    return order


def _failed_minderung(order, biz, monkeypatch):
    """Владелец снижает цену на 1 € с возвратом картой — Stripe отказывает: письмо
    `partial`, возврат в книге откатан."""
    monkeypatch.setattr("apps.billing.connect.refund", _declined)
    result = refunds.refund_partial(
        "order", order, cents=100, method="card", tenant=biz, reason="minderung"
    )
    assert result == refunds.RefundResult.FAILED
    prefix = refunds._failed_key_prefix("order", order.pk, "partial")
    assert Notification.objects.filter(
        type="refund_failed_owner", dedupe_key__startswith=prefix
    ).exists()
    order.refresh_from_db()
    assert order.payment_state == Order.PAYMENT_PAID


def _assert_kept(order, monkeypatch):
    calls = []
    monkeypatch.setattr("apps.billing.connect.refund", lambda **kw: calls.append(kw))
    assert payments.refund_open(order) is False
    assert tasks._late_refunds_due(timezone.now() + timedelta(hours=1), None) == []
    r2._retry()
    order.refresh_from_db()
    assert calls == []
    assert order.payment_state == Order.PAYMENT_PAID


# --- п.1 -------------------------------------------------------------------------------


def test_no_refund_cancel_after_failed_minderung_does_not_refund_order(biz, monkeypatch):
    cc._with_no_refund_code(biz)
    order = _paid_main()
    _failed_minderung(order, biz, monkeypatch)
    cc._set_status(order, STORNO_OHNE)
    _assert_kept(order, monkeypatch)


def test_role_changed_to_cancelled_after_failed_minderung_does_not_refund(biz, monkeypatch):
    r2._config(biz, [{"code": DONE, "role": "active"}])
    order = _paid_main()
    _failed_minderung(order, biz, monkeypatch)
    cc._set_status(order, DONE)
    r2._config(biz, [{"code": DONE, "role": "cancelled"}])
    _assert_kept(order, monkeypatch)


def test_returned_after_failed_minderung_does_not_refund(biz, monkeypatch):
    order = _paid_main()
    _failed_minderung(order, biz, monkeypatch)
    cc._set_status(order, Order.STATUS_RETURNED)
    _assert_kept(order, monkeypatch)


def test_cancel_failure_on_custom_cancel_still_flagged(biz):
    """Письмо `cancel` (сбой возврата при отмене своим статусом «с возвратом») — факт."""
    order = _paid_main()
    cc._set_status(order, STORNO)
    assert refunds._notify_owner_failed("order", order, biz)
    assert payments.refund_open(order) is True
    assert tasks._late_refunds_due(timezone.now() + timedelta(hours=1), biz) == [order]


# --- п.2 -------------------------------------------------------------------------------


def test_failure_fact_survives_later_extra_row_refund(biz, monkeypatch):
    """Поздняя первая оплата к `returned` не вернулась (письмо `cancel`, главный платёж),
    затем второй платёж (строка `extra`) возвращён повтором — его `refunded_at` не гасит
    факт сбоя главного."""
    from apps.core import payment_holds

    order = _order(hours_ago=1, email="gast@example.com")
    cc._set_status(order, Order.STATUS_RETURNED)
    monkeypatch.setattr("apps.billing.connect.refund", _declined)
    order = cc._paid(order, "pi_late")
    assert refunds.refund_failure_open("order", order) is True
    order = cc._paid(order, "pi_second", amount_cents=700)
    assert cc._row(order, "pi_second").source == payment_holds.EXTRA_SOURCE
    assert cc._row(order, "pi_second").refunded_at is None
    calls = []
    monkeypatch.setattr("apps.billing.connect.refund", lambda **kw: calls.append(kw))
    payment_holds.retry_extra_refunds(timezone.now() + timedelta(hours=1))
    assert [c["payment_intent"] for c in calls] == ["pi_second"]
    assert cc._row(order, "pi_second").refunded_at is not None
    order.refresh_from_db()
    assert order.stripe_payment_intent == "pi_late"
    assert refunds.refund_failure_open("order", order) is True
    assert payments.refund_open(order) is True


# --- п.3 -------------------------------------------------------------------------------


def _returned_with_failure(biz, n):
    for i in range(n):
        order = cc._paid(_order(hours_ago=1, email=f"g{i}@example.com"), f"pi_r{i}")
        cc._set_status(order, Order.STATUS_RETURNED)
        assert refunds._notify_owner_failed("order", order, biz)


def test_late_refunds_due_resolves_tenant_once(biz, django_assert_max_num_queries):
    """Тенант схемы не найден (`tenant=None`): не искать его на каждом кандидате.
    Остаётся O(N) — факт сбоя (`refund_failure_open`, ≤3 запроса на кандидата)."""
    now = timezone.now() + timedelta(hours=1)
    _returned_with_failure(biz, 1)
    with CaptureQueriesContext(connection) as one:
        assert len(tasks._late_refunds_due(now, None)) == 1
    _returned_with_failure(biz, 3)
    with django_assert_max_num_queries(len(one) + 3 * 3):
        assert len(tasks._late_refunds_due(now, None)) == 4

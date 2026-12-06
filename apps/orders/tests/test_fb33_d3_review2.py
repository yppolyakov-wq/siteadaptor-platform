"""FB-33 D3 (стопка 20), правки ревью, круг 2: пометка «Rückerstattung offen» и повтор
возврата заказа (`retry_late_refunds`) — по ФАКТУ сбоя возврата, а не по догадке о статусе.

Правило для заказа (одно для пометки и для повтора):
- встроенный `cancelled` — по состоянию (как до D3): отменён · оплачен · Stripe;
- любой СВОЙ статус роли cancelled (в т. ч. «ohne Erstattung») и встроенный `returned` —
  только при факте сбоя возврата (`refunds.refund_failure_open`: письмо владельцу о сбое
  новее последнего возврата по книге).

Иначе правка настроек своих статусов задним числом (роль → cancelled, снятие «ohne
Erstattung») заставила бы beat вернуть весь заказ, оставленный бизнесу.
"""

from datetime import timedelta

import pytest
import stripe
from django.db import connection
from django.utils import timezone

from apps.core.models import DealPayment
from apps.orders import payments, tasks
from apps.orders.models import Order
from apps.orders.tests import test_fb33_d3_custom_cancel as cc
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
DONE = "abgeschl"


def _declined(**kw):
    raise stripe.error.CardError("declined", None, "card_declined")


def _config(biz, defs):
    biz.site_config = {
        "status_defs": {"order": defs},
        "status_edges": {"order": [{"src": "new", "dst": d["code"]} for d in defs]},
    }
    biz.save()


def _retry():
    return tasks.retry_late_refunds(timezone.now() + timedelta(hours=1))


def _paid_kept(status):
    """Заказ оплачен картой (главный платёж), затем статус сменён без возврата."""
    order = cc._paid(_order(hours_ago=1, email="gast@example.com"), "pi_main")
    cc._set_status(order, status)
    assert order.payment_state == Order.PAYMENT_PAID
    return order


# --- п.1: повтор возврата — только при факте сбоя --------------------------------------


def test_retry_late_refunds_skips_custom_cancel_without_refund_failure(stripe_refunds):
    order = _paid_kept(STORNO)
    stripe_refunds.clear()
    _retry()
    order.refresh_from_db()
    assert stripe_refunds == []
    assert order.payment_state == Order.PAYMENT_PAID
    assert payments.refund_open(order) is False


def test_role_change_to_cancelled_does_not_refund(biz, stripe_refunds):
    """Свой статус `abgeschl` роли active → сотрудник меняет роль на cancelled."""
    _config(biz, [{"code": DONE, "role": "active"}])
    order = _paid_kept(DONE)
    _config(biz, [{"code": DONE, "role": "cancelled"}])
    stripe_refunds.clear()
    _retry()
    order.refresh_from_db()
    assert stripe_refunds == []
    assert order.payment_state == Order.PAYMENT_PAID
    assert payments.refund_open(order) is False


def test_no_refund_flag_removed_later_does_not_refund(biz, stripe_refunds):
    """Заказ в своей отмене «ohne Erstattung» оставлен бизнесу; владелец снимает флаг."""
    cc._with_no_refund_code(biz)
    order = _paid_kept(STORNO_OHNE)
    _config(
        biz, [{"code": STORNO, "role": "cancelled"}, {"code": STORNO_OHNE, "role": "cancelled"}]
    )
    stripe_refunds.clear()
    _retry()
    order.refresh_from_db()
    assert stripe_refunds == []
    assert order.payment_state == Order.PAYMENT_PAID
    assert payments.refund_open(order) is False


# --- п.2: поздняя первая оплата к «ohne Erstattung»/`returned` — сбой виден и повторяется --


@pytest.mark.parametrize("status", [STORNO_OHNE, Order.STATUS_RETURNED])
def test_late_first_payment_on_no_refund_cancel_refund_failed_is_flagged_and_retried(
    status, biz, monkeypatch, caplog
):
    cc._with_no_refund_code(biz)
    order = _order(hours_ago=1)
    cc._set_status(order, status)
    monkeypatch.setattr("apps.billing.connect.refund", _declined)
    caplog.set_level("ERROR", logger="apps.orders.payments")
    order = cc._paid(order, "pi_late")
    assert order.payment_state == Order.PAYMENT_PAID
    assert payments.refund_open(order) is True
    assert "is not refunded" in caplog.text
    calls = []
    monkeypatch.setattr("apps.billing.connect.refund", lambda **kw: calls.append(kw))
    _retry()
    order.refresh_from_db()
    assert [c["payment_intent"] for c in calls] == ["pi_late"]
    assert order.payment_state == Order.PAYMENT_REFUNDED
    assert payments.refund_open(order) is False


def test_processing_payment_bound_as_on_d2_for_no_refund_and_returned(biz):
    """п.2: `mark_order_processing` — как на D2 для отмены «ohne Erstattung» и `returned`
    (платёж в пути привязывается; зачисление вернётся поздней оплатой)."""
    cc._with_no_refund_code(biz)
    for status in (STORNO_OHNE, Order.STATUS_RETURNED):
        order = _order(hours_ago=1)
        cc._set_status(order, status)
        assert payments.mark_order_processing(
            tenant_schema=connection.schema_name,
            order_id=str(order.pk),
            payment_intent=f"pi_sepa_{status}",
        )


# --- п.5: сбой набора статусов не снимает повтор вторых платежей -------------------------


def test_retry_extra_refunds_runs_when_status_set_fails(monkeypatch):
    from apps.core import payment_holds, status_registry

    def boom(*a, **kw):
        raise ValueError("broken status_defs")

    monkeypatch.setattr(payments, "_cancelled_statuses", boom)
    monkeypatch.setattr(status_registry, "cancelled_statuses_for", boom)
    called = []
    monkeypatch.setattr(payment_holds, "retry_extra_refunds", lambda now: called.append(now) or 0)
    _retry()
    assert len(called) == 1


# --- п.6: покрытие ----------------------------------------------------------------------


def test_second_payment_to_returned_refunds_only_second(biz, stripe_refunds):
    order = _paid_kept(Order.STATUS_RETURNED)
    stripe_refunds.clear()
    order = cc._paid(order, "pi_second", amount_cents=700)
    assert [c["payment_intent"] for c in stripe_refunds] == ["pi_second"]
    row = DealPayment.objects.get(
        deal_kind="order", deal_id=order.pk, stripe_payment_intent="pi_second"
    )
    assert row.refunded_cents == 700
    assert order.payment_state == Order.PAYMENT_PAID


@pytest.mark.parametrize("status", [STORNO_OHNE, Order.STATUS_RETURNED])
def test_retry_skips_no_refund_and_returned_without_failure(status, biz, stripe_refunds):
    cc._with_no_refund_code(biz)
    order = _paid_kept(status)
    stripe_refunds.clear()
    _retry()
    order.refresh_from_db()
    assert stripe_refunds == []
    assert order.payment_state == Order.PAYMENT_PAID

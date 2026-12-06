"""FB-33 D3 (стопка 20, доп. пункт ревью D2): отмена заказа СВОИМ статусом бизнеса с ролью
`cancelled` — то же, что встроенный `cancelled`, для оплаты заказа.

Дефект до стопки: `_is_late_new_payment`, `_late_refund_open`, `mark_order_processing` и
`mark_order_paid` сравнивали статус с литералом `cancelled` — у своего статуса отмены
поздняя оплата не помечалась «Rückerstattung offen», платёж «в пути» привязывался к
отменённому заказу, а поздний платёж к возвращённому шёл веткой «второй платёж».
Роль — через `status_registry.cancelled_statuses_for("order", tenant)` (как
`payment_holds.settle_late_payment`).
"""

import pytest
import stripe
from django.db import connection

from apps.core.models import DealPayment
from apps.orders import payments
from apps.orders.models import Order
from apps.orders.tests.test_fb33_m2i71_abandoned import _order
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

ACCOUNT = "acct_d3cc"
STORNO = "storno_kunde"


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture(autouse=True)
def _clean_cache():
    from django.core.cache import cache

    cache.clear()


@pytest.fixture(autouse=True)
def biz():
    return TenantFactory(
        schema_name=connection.schema_name,
        stripe_connect_id=ACCOUNT,
        orders_prepay=True,
        payments_enabled=True,
        owner_email="chef@example.com",
        site_config={
            "status_defs": {"order": [{"code": STORNO, "role": "cancelled"}]},
            "status_edges": {"order": [{"src": "new", "dst": STORNO}]},
        },
    )


@pytest.fixture
def stripe_refunds(monkeypatch):
    calls = []
    monkeypatch.setattr("apps.billing.connect.refund", lambda **kw: calls.append(kw))
    return calls


def _paid(order, intent, **kw):
    payments.mark_order_paid(
        tenant_schema=connection.schema_name, order_id=str(order.pk), payment_intent=intent, **kw
    )
    order.refresh_from_db()
    return order


def _storno(order):
    Order.objects.filter(pk=order.pk).update(status=STORNO)
    order.refresh_from_db()


def test_failed_late_refund_flagged_on_custom_cancel(monkeypatch):
    def declined(**kw):
        raise stripe.error.CardError("declined", None, "card_declined")

    monkeypatch.setattr("apps.billing.connect.refund", declined)
    order = _order(hours_ago=1)
    _storno(order)
    _paid(order, "pi_late")
    assert order.payment_state == Order.PAYMENT_PAID
    assert payments.refund_open(order) is True


def test_processing_payment_not_bound_to_custom_cancelled_order():
    order = _order(hours_ago=1)
    _storno(order)
    bound = payments.mark_order_processing(
        tenant_schema=connection.schema_name, order_id=str(order.pk), payment_intent="pi_sepa"
    )
    order.refresh_from_db()
    assert bound is False
    assert order.stripe_payment_intent == ""


def test_late_payment_to_refunded_custom_cancelled_is_late_not_extra(stripe_refunds):
    """Как у встроенного `cancelled` (замок-характеризация `second_after_refunded_cancel`):
    поздний платёж к отменённому и возвращённому заказу — новая оплата (строка вебхука),
    возврат — по нему; не строка «второго платежа» на `amount_total`."""
    from apps.core import refunds

    order = _paid(_order(hours_ago=1, email="gast@example.com"), "pi_main")
    _storno(order)
    refunds.refund_payment("order", order, TenantFactory.build(stripe_connect_id=ACCOUNT))
    order.refresh_from_db()
    assert order.payment_state == Order.PAYMENT_REFUNDED
    stripe_refunds.clear()
    _paid(order, "pi_late", amount_cents=500)
    row = DealPayment.objects.get(
        deal_kind="order", deal_id=order.pk, stripe_payment_intent="pi_late"
    )
    assert row.source != "extra"
    assert row.refunded_cents == row.amount_cents
    assert [c["payment_intent"] for c in stripe_refunds] == ["pi_late"]


def test_builtin_cancel_unchanged(stripe_refunds):
    """Встроенный `cancelled` — как раньше (поздняя оплата возвращается, пометки нет)."""
    order = _order(hours_ago=1)
    Order.objects.filter(pk=order.pk).update(status=Order.STATUS_CANCELLED)
    _paid(order, "pi_late")
    assert order.payment_state == Order.PAYMENT_REFUNDED
    assert payments.refund_open(order) is False


# --- FB-33 D3, правки ревью: набор «отмена» для оплаты заказа -------------------------
# = встроенный `cancelled` + СВОИ коды роли cancelled без «ohne Erstattung» (`no_refund`).
# Встроенный `returned` и своя отмена «ohne Erstattung» — не отмена для поздней оплаты:
# второй платёж к такому заказу идёт путём второго платежа (как на ветке D2) — назад
# только он, главный платёж остаётся у бизнеса.

STORNO_OHNE = "storno_ohne"


def _with_no_refund_code(biz):
    biz.site_config = {
        "status_defs": {
            "order": [
                {"code": STORNO, "role": "cancelled"},
                {"code": STORNO_OHNE, "role": "cancelled", "no_refund": True},
            ]
        },
        "status_edges": {"order": [{"src": "new", "dst": STORNO}]},
    }
    biz.save()


def _set_status(order, status):
    Order.objects.filter(pk=order.pk).update(status=status)
    order.refresh_from_db()


def _row(order, intent):
    return DealPayment.objects.get(
        deal_kind="order", deal_id=order.pk, stripe_payment_intent=intent
    )


@pytest.mark.parametrize("status", [STORNO_OHNE, Order.STATUS_RETURNED])
def test_second_payment_to_no_refund_custom_cancel_refunds_only_second(
    status, biz, stripe_refunds, caplog
):
    """Ревью D3 п.1–2 (CRITICAL): отмена «ohne Erstattung» и `returned` — второй платёж
    назад один (как на D2), главный платёж не трогается, ложного ERROR нет."""
    _with_no_refund_code(biz)
    order = _paid(_order(hours_ago=1, email="gast@example.com"), "pi_main")
    _set_status(order, status)
    stripe_refunds.clear()
    caplog.set_level("ERROR", logger="apps.orders.payments")
    order = _paid(order, "pi_second", amount_cents=1000)
    assert [c["payment_intent"] for c in stripe_refunds] == ["pi_second"]
    assert _row(order, "pi_main").refunded_cents == 0
    assert _row(order, "pi_second").refunded_cents == 1000
    assert order.payment_state == Order.PAYMENT_PAID
    assert order.stripe_payment_intent == "pi_main"
    assert "is not refunded" not in caplog.text


def test_no_flag_on_no_refund_custom_cancel_order(biz, stripe_refunds):
    """Ревью D3 п.3: заказ, отменённый «ohne Erstattung» и оплаченный картой, — деньги у
    бизнеса по решению владельца, пометки «Rückerstattung offen» нет."""
    _with_no_refund_code(biz)
    order = _paid(_order(hours_ago=1, email="gast@example.com"), "pi_main")
    _set_status(order, STORNO_OHNE)
    assert order.payment_state == Order.PAYMENT_PAID
    assert payments.refund_open(order) is False


def test_retry_late_refunds_custom_cancel(monkeypatch):
    """Ревью D3 п.6: свой статус отмены с упавшим поздним возвратом помечен — beat его
    повторяет (как встроенный `cancelled`)."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.orders import tasks

    def declined(**kw):
        raise stripe.error.CardError("declined", None, "card_declined")

    monkeypatch.setattr("apps.billing.connect.refund", declined)
    order = _order(hours_ago=1)
    _storno(order)
    _paid(order, "pi_late")
    assert payments.refund_open(order) is True
    calls = []
    monkeypatch.setattr("apps.billing.connect.refund", lambda **kw: calls.append(kw))
    tasks.retry_late_refunds(timezone.now() + timedelta(hours=1))
    order.refresh_from_db()
    assert [c["payment_intent"] for c in calls] == ["pi_late"]
    assert order.payment_state == Order.PAYMENT_REFUNDED


def test_cancelled_statuses_without_tenant_warns(biz, caplog):
    """Ревью D3 п.9: тенант схемы не найден — встроенная отмена и WARNING со схемой."""
    type(biz).objects.filter(pk=biz.pk).update(schema_name="d3_elsewhere")
    caplog.set_level("WARNING", logger="apps.orders.payments")
    assert payments._cancelled_statuses() == (Order.STATUS_CANCELLED,)
    assert connection.schema_name in caplog.text

"""FB-33 26a (roadmap `25a-stripe-get-rest`, план стопки 26 §1.1).

1. Сторож: в `apps/billing/connect.py` ответы Stripe SDK читаются `connect._val` или `[...]`, а не
   `.get(` — у `StripeObject` (stripe ≥ 15) `.get` нет. Законный `.get` — только на своих словарях.
2. Checkout заказа без id сессии — WARNING со схемой и заказом (сессию закроет только её срок).
3. `customer.subscription.updated` с API `2025-03-31.basil`: `current_period_end` живёт в
   `items.data[]` — дата берётся оттуда (максимум); активная подписка без даты — WARNING, дата
   конца не трогается.
"""

import ast
import logging
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import pytest

from apps.billing import webhooks
from apps.billing.state_machine import ACTIVE, PAST_DUE
from apps.tenants.tests.factories import TenantFactory

CONNECT = Path(__file__).resolve().parents[1] / "connect.py"
#: имена своих словарей, на которых `.get(` законен (не ответы SDK)
OWN_DICTS = {"table"}
#: замок до кода (снимается срезом 26a)
TODO_26A = pytest.mark.xfail(strict=True, reason="26a — до кода")


def test_connect_reads_sdk_responses_without_dot_get():
    tree = ast.parse(CONNECT.read_text(encoding="utf-8"))
    bad = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
        ):
            recv = node.func.value
            if not (isinstance(recv, ast.Name) and recv.id in OWN_DICTS):
                bad.append((node.lineno, ast.unparse(node)))
    assert not bad, f"`.get(` на ответе Stripe SDK — читать через `_val`: {bad}"


@TODO_26A
def test_order_checkout_without_session_id_warns(caplog):
    from apps.orders import payments

    order = mock.Mock(pk=7)
    with caplog.at_level(logging.WARNING, logger=payments.logger.name):
        payments._remember_session(order, "", "acct_1", schema="shop9")
    text = caplog.text
    assert "shop9" in text and "7" in text and "session" in text


@TODO_26A
@pytest.mark.django_db
def test_subscription_updated_basil_period_end_in_items():
    tenant = TenantFactory(subscription_status=PAST_DUE, stripe_customer_id="cus_b")
    webhooks.handle_event(
        "customer.subscription.updated",
        {
            "customer": "cus_b",
            "status": "active",
            "items": {
                "data": [
                    {"current_period_end": 1893456000},
                    {"current_period_end": 1893542400},
                ]
            },
        },
    )
    tenant.refresh_from_db()
    assert tenant.subscription_status == ACTIVE
    assert tenant.subscription_ends_at == datetime.fromtimestamp(1893542400, tz=UTC)


@pytest.mark.django_db
def test_subscription_updated_top_level_period_end_wins():
    tenant = TenantFactory(subscription_status=PAST_DUE, stripe_customer_id="cus_c")
    webhooks.handle_event(
        "customer.subscription.updated",
        {
            "customer": "cus_c",
            "status": "active",
            "current_period_end": 1893456000,
            "items": {"data": [{"current_period_end": 1893542400}]},
        },
    )
    tenant.refresh_from_db()
    assert tenant.subscription_ends_at == datetime.fromtimestamp(1893456000, tz=UTC)


@TODO_26A
@pytest.mark.django_db
def test_subscription_updated_active_without_date_warns_and_keeps_date(caplog):
    old = datetime(2030, 1, 1, tzinfo=UTC)
    tenant = TenantFactory(
        subscription_status=PAST_DUE, stripe_customer_id="cus_d", subscription_ends_at=old
    )
    with caplog.at_level(logging.WARNING, logger="billing"):
        webhooks.handle_event(
            "customer.subscription.updated",
            {"customer": "cus_d", "status": "active", "items": {"data": [{}]}},
        )
    tenant.refresh_from_db()
    assert tenant.subscription_status == ACTIVE
    assert tenant.subscription_ends_at == old
    assert "current_period_end" in caplog.text

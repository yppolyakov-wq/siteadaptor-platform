"""FB-33 27a (roadmap `26b-mandate-tails`, план стопки 27 §1.1; ответы владельца 2, 3, 10).

1. Мусорный `current_period_end` (верхний уровень и `items.data[]`) — WARNING и `None`, вебхук
   не падает, `subscription_ends_at` не тронут.
2. `past_due`/`unpaid` при пустом `subscription_ends_at` — WARNING (статус ставится как раньше).
3. Вебхук первой доли: Stripe ответил, а мандата нет (пустые customer/pm или `resource_missing`) —
   отметка `NO_MANDATE` и письмо владельцу сразу; Stripe не ответил — как раньше (дочитает проход).
5. Неудачное чтение мандата трогает `updated_at` плана; проход берёт планы по давности попытки —
   «вечный» план не съедает потолок `MANDATE_CALLS_MAX` у остальных.
6. `mandate_from_payment_intent` сверяет `metadata.tenant_schema`/`kind`: расхождение —
   `MandateMismatch(final)`, ключей нет (старые планы до 25a) — допуск с WARNING.
"""

import logging
from datetime import UTC, datetime, timedelta
from unittest import mock

import pytest
import stripe
from django.db import connection
from django.utils import timezone

from apps.billing import connect, subscription_sync, webhooks
from apps.billing.state_machine import ACTIVE, PAST_DUE
from apps.billing.tests.platform_fake import patch_subscriptions, sub
from apps.events import installments, payments
from apps.events.models import Event, InstallmentPlan
from apps.events.services import book_ticket
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


# --- 1. мусорная дата конца периода --------------------------------------------------------


@pytest.mark.parametrize("raw", ["abc", 10**20, -(10**20), [1], {"x": 1}])
def test_epoch_to_dt_garbage_is_none(raw, caplog):
    with caplog.at_level(logging.WARNING, logger="billing"):
        assert subscription_sync._epoch_to_dt(raw) is None
    assert "current_period_end" in caplog.text


@pytest.mark.parametrize(
    "obj",
    [
        {"current_period_end": "abc"},
        {"items": {"data": [{"current_period_end": "abc"}, {"current_period_end": 1893456000}]}},
        {"items": {"data": [{"current_period_end": "1e400"}]}},
    ],
)
def test_subscription_updated_garbage_period_end_keeps_date(obj, monkeypatch, caplog):
    old = datetime(2030, 1, 1, tzinfo=UTC)
    tenant = TenantFactory(
        subscription_status=PAST_DUE, stripe_customer_id="cus_g", subscription_ends_at=old
    )
    patch_subscriptions(monkeypatch, cus_g=[sub("active", **obj)])
    with caplog.at_level(logging.WARNING, logger="billing"):
        webhooks.handle_event("customer.subscription.updated", {"customer": "cus_g"})
    tenant.refresh_from_db()
    assert tenant.subscription_status == ACTIVE
    if "items" in obj and len(obj["items"]["data"]) == 2:
        # мусорная позиция пропущена, годная — взята
        assert tenant.subscription_ends_at == datetime.fromtimestamp(1893456000, tz=UTC)
    else:
        assert tenant.subscription_ends_at == old
    assert "current_period_end" in caplog.text


# --- 2. past_due без даты конца ------------------------------------------------------------


@pytest.mark.parametrize("status", ["past_due", "unpaid"])
def test_past_due_without_ends_at_warns(status, monkeypatch, caplog):
    """34b: предупреждение осталось, но отсрочка начинается — дата больше не пустая."""
    patch_subscriptions(monkeypatch, cus_p=[sub(status)])
    tenant = TenantFactory(
        subscription_status=ACTIVE, stripe_customer_id="cus_p", subscription_ends_at=None
    )
    with caplog.at_level(logging.WARNING, logger="billing"):
        webhooks.handle_event(
            "customer.subscription.updated", {"customer": "cus_p", "status": status}
        )
    tenant.refresh_from_db()
    assert tenant.subscription_status == PAST_DUE
    assert tenant.subscription_ends_at is not None
    assert "subscription_ends_at" in caplog.text and str(tenant.pk) in caplog.text


def test_past_due_with_ends_at_is_quiet(monkeypatch, caplog):
    patch_subscriptions(monkeypatch, cus_q=[sub("past_due")])
    TenantFactory(
        subscription_status=ACTIVE,
        stripe_customer_id="cus_q",
        subscription_ends_at=datetime(2030, 1, 1, tzinfo=UTC),
    )
    with caplog.at_level(logging.WARNING, logger="billing"):
        webhooks.handle_event(
            "customer.subscription.updated", {"customer": "cus_q", "status": "past_due"}
        )
    assert "subscription_ends_at" not in caplog.text


# --- 3. вебхук первой доли: «Stripe ответил без мандата» -----------------------------------


def _event():
    return Event.objects.create(
        title="Retreat",
        starts_at=timezone.now() + timedelta(days=90),
        status=Event.STATUS_PUBLISHED,
        price_cents=150000,
        allow_installments=True,
        installment_mode=Event.INSTALLMENT_FIXED,
        installment_count=3,
    )


def _webhook(read=None, side_effect=None, mail_effect=None):
    ticket = book_ticket(_event(), name="W", email="w@test.de")
    fake_tenant = mock.Mock(stripe_connect_id="acct_9")
    with (
        mock.patch.object(
            payments.connect,
            "mandate_from_payment_intent",
            return_value=read,
            side_effect=side_effect,
        ) as m_read,
        mock.patch("apps.tenants.models.Tenant.objects") as objs,
        mock.patch(
            "apps.events.notifications.enqueue_installment_no_mandate", side_effect=mail_effect
        ) as m_mail,
    ):
        objs.filter.return_value.first.return_value = fake_tenant
        ok = payments.create_installment_plan(
            tenant_schema=connection.schema_name, ticket_id=str(ticket.id), payment_intent="pi_w"
        )
    plan = InstallmentPlan.objects.get(ticket=ticket)
    return ok, plan, m_read, m_mail


@pytest.mark.parametrize(
    "kw",
    [
        {"read": ("", "")},
        {"read": ("cus_1", "")},
        {
            "side_effect": stripe.error.InvalidRequestError(
                "No such payment_intent", param="id", code="resource_missing"
            )
        },
        # ревью 27-A2 (silent-failure): чужой билет/схема — ответ окончательный, сразу
        {"side_effect": connect.MandateMismatch("foreign tenant_schema", final=True)},
    ],
)
def test_webhook_answered_without_mandate_marks_and_mails(kw):
    ok, plan, m_read, m_mail = _webhook(**kw)
    assert ok is True
    assert plan.charges.get(sequence=1).last_error == installments.NO_MANDATE
    m_mail.assert_called_once()
    assert m_mail.call_args.args[0].pk == plan.pk
    assert m_read.call_args.kwargs["tenant_schema"] == connection.schema_name


@pytest.mark.parametrize(
    "err",
    [
        stripe.error.APIConnectionError("timeout"),
        stripe.error.APIError("5xx"),
        stripe.error.InvalidRequestError("bad", param="id", code="parameter_invalid"),
        connect.MandateMismatch("status='processing'"),
    ],
)
def test_webhook_no_answer_leaves_plan_to_pass(err):
    ok, plan, _r, m_mail = _webhook(side_effect=err)
    assert ok is True
    assert plan.charges.get(sequence=1).last_error == ""
    m_mail.assert_not_called()


def test_webhook_mail_failure_does_not_raise_and_unmarks(caplog):
    with caplog.at_level(logging.ERROR, logger="apps.events.payments"):
        ok, plan, _r, m_mail = _webhook(read=("", ""), mail_effect=RuntimeError("smtp"))
    assert ok is True
    m_mail.assert_called_once()
    assert plan.charges.get(sequence=1).last_error == ""  # повтор — в проходе
    assert any(r.levelname == "ERROR" for r in caplog.records)


# --- 5. очередь дочитывания по давности попытки --------------------------------------------


def _plan(email):
    ticket = book_ticket(_event(), name="M", email=email)
    plan = installments.create_plan(ticket, payment_intent=f"pi_{email}")
    plan.charges.filter(sequence__gt=1).update(due_date=timezone.localdate())
    return plan


def test_failed_read_moves_plan_to_queue_end():
    stuck = _plan("a@test.de")
    healthy = _plan("b@test.de")
    InstallmentPlan.objects.filter(pk=stuck.pk).update(
        updated_at=timezone.now() - timedelta(days=2)
    )
    InstallmentPlan.objects.filter(pk=healthy.pk).update(
        updated_at=timezone.now() - timedelta(days=1)
    )
    seen = []

    def read(**kw):
        seen.append(kw["payment_intent"])
        raise stripe.error.APIConnectionError("timeout")

    with (
        mock.patch.object(payments, "MANDATE_CALLS_MAX", 1),
        mock.patch.object(payments.connect, "mandate_from_payment_intent", side_effect=read),
        mock.patch.object(payments.connect, "charge_off_session"),
    ):
        payments.charge_due_installments("acct_1")
        payments.charge_due_installments("acct_1")
    assert seen == ["pi_a@test.de", "pi_b@test.de"]


# --- 6. сверка metadata PaymentIntent ------------------------------------------------------


def _client(meta):
    pi = stripe.PaymentIntent.construct_from(
        {
            "id": "pi_1",
            "customer": "c",
            "payment_method": "p",
            "metadata": {"ticket_id": "T", **meta},
            "status": "succeeded",
        },
        "sk_test",
    )
    return type(
        "C",
        (),
        {"v1": type("V", (), {"payment_intents": type("I", (), {"retrieve": lambda *a: pi})()})},
    )


@pytest.mark.parametrize(
    "meta",
    [
        {"tenant_schema": "other", "kind": "event_installment"},
        {"tenant_schema": "shop", "kind": "event_ticket"},
    ],
)
def test_connect_mandate_foreign_schema_or_kind_is_final(monkeypatch, meta):
    monkeypatch.setattr(connect, "_payment_client", lambda cid: _client(meta))
    with pytest.raises(connect.MandateMismatch) as exc:
        connect.mandate_from_payment_intent(
            connect_id="acct_1", payment_intent="pi_1", ticket_id="T", tenant_schema="shop"
        )
    assert exc.value.final is True


def test_connect_mandate_own_metadata_ok(monkeypatch):
    meta = {"tenant_schema": "shop", "kind": "event_installment"}
    monkeypatch.setattr(connect, "_payment_client", lambda cid: _client(meta))
    got = connect.mandate_from_payment_intent(
        connect_id="acct_1", payment_intent="pi_1", ticket_id="T", tenant_schema="shop"
    )
    assert got == ("c", "p")


def test_connect_mandate_old_metadata_allowed_with_warning(monkeypatch, caplog):
    monkeypatch.setattr(connect, "_payment_client", lambda cid: _client({}))
    with caplog.at_level(logging.WARNING, logger="billing"):
        got = connect.mandate_from_payment_intent(
            connect_id="acct_1", payment_intent="pi_1", ticket_id="T", tenant_schema="shop"
        )
    assert got == ("c", "p")
    assert "tenant_schema" in caplog.text and "pi_1" in caplog.text

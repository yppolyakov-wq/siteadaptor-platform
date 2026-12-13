"""FB-33 25a (S13-timeouts, остаток 20-stripe-client): off-session списание доли рассрочки,
чтение мандата и обмен OAuth-кода идут своим клиентом Stripe с таймаутом и одним повтором
(`connect._payment_client` / `_platform_client`), а не общим `stripe.*` (до 80 с × 2).

Пустой `connect_id` — явный отказ Stripe-исключением без запроса в сеть (раньше — `ValueError`
библиотеки мимо `except StripeError`). «Не ответил» (обрыв, таймаут, `IdempotencyError` 409)
≠ «отказал»: доля рассрочки остаётся в графике без попытки и без письма клиенту — следующий
проход повторит её тем же ключом идемпотентности."""

import logging
from unittest import mock

import pytest
import stripe
from django.utils import timezone

from apps.billing import connect


class _Rec:
    """Клиент оплат без сети: что ушло бы в Stripe."""

    def __init__(self, result=None):
        self.calls = []
        self.accounts = []
        self.result = result

    def client(self, connect_id=None):
        rec = self
        rec.accounts.append(connect_id)

        def call(name):
            def fn(*args, params=None, options=None):
                rec.calls.append((name, args, params, options))
                return rec.result

            return fn

        class _Intents:
            create = staticmethod(call("intent.create"))
            retrieve = staticmethod(call("intent.retrieve"))

        class _OAuth:
            token = staticmethod(call("oauth.token"))

        class _V1:
            payment_intents = _Intents

        class _Client:
            v1 = _V1
            oauth = _OAuth

        return _Client


@pytest.fixture
def no_global_calls(monkeypatch):
    def refuse(*a, **k):
        pytest.fail("вызов через общий клиент stripe.*")

    monkeypatch.setattr(stripe.PaymentIntent, "create", refuse)
    monkeypatch.setattr(stripe.PaymentIntent, "retrieve", refuse)
    monkeypatch.setattr(stripe.OAuth, "token", refuse)


def test_charge_off_session_uses_payment_client_with_idempotency_key(monkeypatch, no_global_calls):
    rec = _Rec({"id": "pi_off"})
    monkeypatch.setattr(connect, "_payment_client", rec.client)
    pi = connect.charge_off_session(
        connect_id="acct_1",
        customer_id="cus_1",
        payment_method_id="pm_1",
        amount_cents=1000,
        metadata={"kind": "event_installment_charge"},
        idempotency_key="installment:c1:0",
    )
    assert pi == "pi_off"
    assert rec.accounts == ["acct_1"]
    name, _args, params, options = rec.calls[0]
    assert name == "intent.create"
    assert params["off_session"] is True and params["confirm"] is True
    assert params["amount"] == 1000 and params["customer"] == "cus_1"
    assert options == {"idempotency_key": "installment:c1:0"}


def test_mandate_uses_payment_client(monkeypatch, no_global_calls):
    rec = _Rec({"customer": "cus_9", "payment_method": "pm_9"})
    monkeypatch.setattr(connect, "_payment_client", rec.client)
    got = connect.mandate_from_payment_intent(connect_id="acct_1", payment_intent="pi_1")
    assert got == ("cus_9", "pm_9")
    assert rec.accounts == ["acct_1"]
    assert rec.calls[0][0] == "intent.retrieve" and rec.calls[0][1] == ("pi_1",)


def test_complete_oauth_uses_platform_client_with_timeout(monkeypatch, no_global_calls):
    rec = _Rec({"stripe_user_id": "acct_123"})
    monkeypatch.setattr(connect, "_platform_client", rec.client)
    assert connect.complete_oauth("code_abc") == "acct_123"
    name, _args, params, _opts = rec.calls[0]
    assert name == "oauth.token"
    assert params == {"grant_type": "authorization_code", "code": "code_abc"}


def test_platform_client_has_timeout_and_no_account(monkeypatch):
    seen = {}

    class _Fake:
        def __init__(self, api_key, **kw):
            seen.update(kw)

    monkeypatch.setattr(stripe, "StripeClient", _Fake)
    connect._platform_client()
    assert "stripe_account" not in seen or not seen["stripe_account"]
    assert seen["max_network_retries"] == connect.PAYMENT_RETRIES


@pytest.mark.parametrize("call", ["charge", "mandate"])
def test_empty_connect_id_is_explicit_stripe_refusal(call, monkeypatch, no_global_calls):
    def refuse(*a, **k):
        pytest.fail("без аккаунта бизнеса клиент не строится")

    monkeypatch.setattr(connect, "_payment_client", refuse)
    with pytest.raises(stripe.error.InvalidRequestError):
        if call == "charge":
            connect.charge_off_session(
                connect_id="",
                customer_id="cus_1",
                payment_method_id="pm_1",
                amount_cents=100,
                metadata={},
                idempotency_key="k",
            )
        else:
            connect.mandate_from_payment_intent(connect_id="", payment_intent="pi_1")


# --- «не ответил» ≠ «отказал» у доли рассрочки ------------------------------------------


def _due_plan():
    from apps.events import installments
    from apps.events.services import book_ticket
    from apps.events.tests.test_installment_payment import _event

    ticket = book_ticket(_event(), name="P", email="p@test.de")
    plan = installments.create_plan(
        ticket, payment_intent="pi_1", customer_id="cus_1", payment_method_id="pm_1"
    )
    plan.charges.filter(sequence__gt=1).update(due_date=timezone.localdate())
    return plan


@pytest.mark.django_db
@pytest.mark.parametrize(
    "err",
    [
        stripe.error.APIConnectionError("timeout"),
        stripe.error.IdempotencyError("in progress"),
    ],
    ids=["timeout", "idempotency"],
)
def test_no_answer_keeps_installment_scheduled_without_attempt(err, caplog):
    from apps.events import payments

    plan = _due_plan()
    with (
        mock.patch.object(payments.connect, "charge_off_session", side_effect=err),
        mock.patch("apps.events.notifications.enqueue_installment_failed") as mail,
        caplog.at_level(logging.WARNING),
    ):
        res = payments.charge_due_installments("acct_1", today=timezone.localdate())
    assert res == {"charged": 0, "failed": 0}
    assert not mail.called  # клиенту «списание не прошло» не пишем — его не было
    c2 = plan.charges.get(sequence=2)
    assert (c2.attempts, c2.status) == (0, "scheduled")  # тот же ключ на следующем проходе
    assert "did not answer" in caplog.text


@pytest.mark.django_db
def test_mandate_failure_is_logged_not_swallowed(monkeypatch, caplog):
    from django.db import connection

    from apps.events import payments
    from apps.events.services import book_ticket
    from apps.events.tests.test_installment_payment import _event
    from apps.tenants.tests.factories import TenantFactory

    TenantFactory(schema_name=connection.schema_name, stripe_connect_id="acct_m")
    ticket = book_ticket(_event(), name="P", email="p@test.de")

    def boom(**kw):
        raise stripe.error.APIConnectionError("down")

    monkeypatch.setattr(payments.connect, "mandate_from_payment_intent", boom)
    with caplog.at_level(logging.WARNING):
        assert payments.create_installment_plan(
            tenant_schema=connection.schema_name, ticket_id=str(ticket.pk), payment_intent="pi_1"
        )
    assert "mandate" in caplog.text

"""FB-33 26b (roadmap `25a-stripe-get-rest`, рассрочка; план стопки 26 §1.1, вопрос 2 — A).

План рассрочки без мандата (`stripe_customer_id` пуст — вебхук не прочитал его из Stripe):
суточный проход `charge_due_installments` один раз на план дочитывает мандат из PaymentIntent
первой доли (потолок вызовов за проход) и записывает его условным `update` (один писатель —
`installments.adopt_mandate`). Мандата нет — одно письмо владельцу и отметка на первой доле
(больше не читаем); Stripe не ответил — ни письма, ни записи, следующий проход повторит.
"""

from datetime import timedelta
from pathlib import Path
from unittest import mock

import pytest
import stripe
from django.utils import timezone

from apps.events import installments, payments
from apps.events.models import Event
from apps.events.services import book_ticket

pytestmark = pytest.mark.django_db
TODO_26B = pytest.mark.xfail(strict=True, reason="26b — до кода")
ROOT = Path(__file__).resolve().parents[3]


def _plan(email="m@test.de", pi="pi_first"):
    event = Event.objects.create(
        title="Retreat",
        starts_at=timezone.now() + timedelta(days=90),
        status=Event.STATUS_PUBLISHED,
        price_cents=150000,
        allow_installments=True,
        installment_mode=Event.INSTALLMENT_FIXED,
        installment_count=3,
    )
    ticket = book_ticket(event, name="M", email=email)
    plan = installments.create_plan(ticket, payment_intent=pi)
    plan.charges.filter(sequence__gt=1).update(due_date=timezone.localdate())
    return plan


def _run(read=None, side_effect=None):
    with (
        mock.patch.object(
            payments.connect,
            "mandate_from_payment_intent",
            return_value=read,
            side_effect=side_effect,
        ) as m_read,
        mock.patch.object(payments.connect, "charge_off_session", return_value="pi_n") as m_chg,
        mock.patch("apps.events.notifications.enqueue_installment_no_mandate") as m_mail,
    ):
        result = payments.charge_due_installments("acct_1")
    return result, m_read, m_chg, m_mail


@TODO_26B
def test_mandate_read_once_per_plan_then_charges():
    plan = _plan()
    result, m_read, m_chg, m_mail = _run(read=("cus_9", "pm_9"))
    assert m_read.call_count == 1  # одна доля плана читает, вторая — уже с мандатом
    assert m_read.call_args.kwargs == {"connect_id": "acct_1", "payment_intent": "pi_first"}
    plan.refresh_from_db()
    assert (plan.stripe_customer_id, plan.stripe_payment_method_id) == ("cus_9", "pm_9")
    assert m_chg.call_count == 2 and result["charged"] == 2
    m_mail.assert_not_called()


@TODO_26B
def test_no_mandate_mails_owner_once_and_stops_reading():
    plan = _plan()
    _r, m_read, m_chg, m_mail = _run(read=("", ""))
    assert m_read.call_count == 1
    m_chg.assert_not_called()
    m_mail.assert_called_once()
    assert m_mail.call_args.args[0].pk == plan.pk
    first = plan.charges.get(sequence=1)
    assert first.last_error == installments.NO_MANDATE
    # следующий проход: Stripe не читаем, письмо не повторяем
    _r, m_read2, _c, m_mail2 = _run(read=("cus_x", "pm_x"))
    m_read2.assert_not_called()
    m_mail2.assert_not_called()


@TODO_26B
def test_first_charge_without_intent_mails_without_stripe_call():
    plan = _plan(pi="")
    _r, m_read, m_chg, m_mail = _run(read=("cus_9", "pm_9"))
    m_read.assert_not_called()
    m_chg.assert_not_called()
    m_mail.assert_called_once()
    assert m_mail.call_args.args[0].pk == plan.pk


@TODO_26B
def test_invalid_request_is_no_mandate():
    _plan()
    err = stripe.error.InvalidRequestError("No such payment_intent", param="id")
    _r, _m, m_chg, m_mail = _run(side_effect=err)
    m_chg.assert_not_called()
    m_mail.assert_called_once()


@TODO_26B
@pytest.mark.parametrize(
    "err",
    [
        stripe.error.APIConnectionError("timeout"),
        stripe.error.APIError("5xx"),
        stripe.error.RateLimitError("429"),
        stripe.error.AuthenticationError("key"),
    ],
)
def test_stripe_no_answer_neither_mail_nor_write(err):
    plan = _plan()
    _r, m_read, m_chg, m_mail = _run(side_effect=err)
    assert m_read.call_count == 1
    m_chg.assert_not_called()
    m_mail.assert_not_called()
    plan.refresh_from_db()
    assert plan.stripe_customer_id == ""
    assert plan.charges.get(sequence=1).last_error == ""


@TODO_26B
def test_mandate_calls_capped_per_pass():
    _plan(email="a@test.de")
    _plan(email="b@test.de")
    with mock.patch.object(payments, "MANDATE_CALLS_MAX", 1):
        _r, m_read, _c, _m = _run(read=("", ""))
    assert m_read.call_count == 1


@TODO_26B
def test_adopt_mandate_writes_only_empty():
    plan = _plan()
    assert installments.adopt_mandate(plan, "cus_1", "pm_1") is True
    assert installments.adopt_mandate(plan, "cus_2", "pm_2") is False
    plan.refresh_from_db()
    assert (plan.stripe_customer_id, plan.stripe_payment_method_id) == ("cus_1", "pm_1")


@TODO_26B
def test_owner_mail_once_per_plan():
    from apps.events import notifications

    plan = _plan()
    with (
        mock.patch.object(notifications, "_tenant"),
        mock.patch.object(notifications, "_owner_email", return_value="owner@test.de"),
        mock.patch.object(notifications, "notify") as notify,
    ):
        notifications.enqueue_installment_no_mandate(plan)
    kw = notify.call_args.kwargs
    assert kw["recipient"] == "owner@test.de"
    assert kw["dedupe_key"] == f"installment-plan:{plan.id}:no-mandate:owner"
    assert plan.ticket.reference_code in kw["body"]
    assert "Lastschriftmandat" in kw["subject"]


@TODO_26B
def test_ticket_row_shows_no_mandate_line():
    src = (ROOT / "templates/events/event_detail.html").read_text(encoding="utf-8")
    assert "Raten: kein Mandat — bitte manuell kassieren" in src

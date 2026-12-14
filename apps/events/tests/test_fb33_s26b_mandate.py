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
from django.db import connection
from django.utils import timezone

from apps.events import installments, payments
from apps.events.models import Event
from apps.events.services import book_ticket

pytestmark = pytest.mark.django_db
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


def test_mandate_read_once_per_plan_then_charges():
    plan = _plan()
    result, m_read, m_chg, m_mail = _run(read=("cus_9", "pm_9"))
    assert m_read.call_count == 1  # одна доля плана читает, вторая — уже с мандатом
    assert m_read.call_args.kwargs == {
        "connect_id": "acct_1",
        "payment_intent": "pi_first",
        "ticket_id": str(plan.ticket_id),
        "tenant_schema": connection.schema_name,  # FB-33 27a п.6
    }
    plan.refresh_from_db()
    assert (plan.stripe_customer_id, plan.stripe_payment_method_id) == ("cus_9", "pm_9")
    assert m_chg.call_count == 2 and result["charged"] == 2
    m_mail.assert_not_called()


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


def test_first_charge_without_intent_mails_without_stripe_call():
    plan = _plan(pi="")
    _r, m_read, m_chg, m_mail = _run(read=("cus_9", "pm_9"))
    m_read.assert_not_called()
    m_chg.assert_not_called()
    m_mail.assert_called_once()
    assert m_mail.call_args.args[0].pk == plan.pk


def test_invalid_request_is_no_mandate():
    _plan()
    err = stripe.error.InvalidRequestError(
        "No such payment_intent", param="id", code="resource_missing"
    )
    _r, _m, m_chg, m_mail = _run(side_effect=err)
    m_chg.assert_not_called()
    m_mail.assert_called_once()


def test_invalid_request_other_code_is_retry(caplog):
    """Ревью 26-A (MEDIUM): окончательно «мандата нет» — только `resource_missing`; прочие
    `InvalidRequestError` (неверный параметр, ключ) — повтор без отметки и письма, код — в лог."""
    plan = _plan()
    err = stripe.error.InvalidRequestError("empty", param="id", code="parameter_invalid_empty")
    _r, _m, m_chg, m_mail = _run(side_effect=err)
    m_chg.assert_not_called()
    m_mail.assert_not_called()
    assert plan.charges.get(sequence=1).last_error == ""
    assert "parameter_invalid_empty" in caplog.text


def test_foreign_intent_is_not_adopted(caplog):
    """Ревью 26-A (MEDIUM): PaymentIntent чужого билета или не оплаченный — `MandateMismatch`:
    WARNING, ни мандата, ни отметки, ни письма."""
    from apps.billing import connect

    plan = _plan()
    _r, _m, m_chg, m_mail = _run(side_effect=connect.MandateMismatch("ticket"))
    m_chg.assert_not_called()
    m_mail.assert_not_called()
    plan.refresh_from_db()
    assert plan.stripe_customer_id == ""
    assert plan.charges.get(sequence=1).last_error == ""
    assert "not settled" in caplog.text


def test_foreign_ticket_intent_is_final(caplog):
    """Проверочный круг 26-A (MEDIUM): intent чужого билета сам не исправится — отметка, письмо,
    ERROR; иначе доли молча не списываются каждый день и съедают потолок чтений."""
    from apps.billing import connect

    plan = _plan()
    _r, _m, m_chg, m_mail = _run(side_effect=connect.MandateMismatch("ticket", final=True))
    m_chg.assert_not_called()
    m_mail.assert_called_once()
    assert plan.charges.get(sequence=1).last_error == installments.NO_MANDATE
    assert any(r.levelname == "ERROR" and "mismatch" in r.getMessage() for r in caplog.records)


def test_revoked_access_logs_error(caplog):
    plan = _plan()
    _r, _m, _c, m_mail = _run(side_effect=stripe.error.PermissionError("revoked"))
    m_mail.assert_not_called()
    assert plan.charges.get(sequence=1).last_error == ""
    assert any(r.levelname == "ERROR" for r in caplog.records)


@pytest.mark.parametrize(
    ("meta", "status"),
    [({"ticket_id": "other"}, "succeeded"), ({"ticket_id": "T"}, "requires_payment_method")],
)
def test_connect_checks_ticket_and_status(monkeypatch, meta, status):
    from apps.billing import connect

    pi = stripe.PaymentIntent.construct_from(
        {"id": "pi_1", "customer": "c", "payment_method": "p", "metadata": meta, "status": status},
        "sk_test",
    )
    client = type(
        "C",
        (),
        {"v1": type("V", (), {"payment_intents": type("I", (), {"retrieve": lambda *a: pi})()})},
    )
    monkeypatch.setattr(connect, "_payment_client", lambda cid: client)
    with pytest.raises(connect.MandateMismatch) as exc:
        connect.mandate_from_payment_intent(
            connect_id="acct_1", payment_intent="pi_1", ticket_id="T"
        )
    assert exc.value.final is (meta["ticket_id"] != "T")


def test_customer_without_method_is_no_mandate():
    """Ревью 26-A (MEDIUM): одно правило «мандат есть» = customer И payment_method — план с
    customer без метода дочитывается, а не пропускается молча каждый день."""
    plan = _plan()
    type(plan).objects.filter(pk=plan.pk).update(stripe_customer_id="cus_1")
    plan.refresh_from_db()
    assert installments.has_mandate(plan) is False
    result, m_read, m_chg, _m = _run(read=("cus_1", "pm_1"))
    assert m_read.call_count == 1 and result["charged"] == 2
    plan.refresh_from_db()
    assert plan.stripe_payment_method_id == "pm_1"


def test_mail_failure_keeps_pass_and_unmarks(caplog):
    """Ревью 26-A (MEDIUM): сбой письма не роняет проход и не теряет письмо навсегда —
    отметка и письмо в одной транзакции, сбой — `logger.exception`, следующий проход повторит."""
    plan = _plan()
    with (
        mock.patch.object(payments.connect, "mandate_from_payment_intent", return_value=("", "")),
        mock.patch(
            "apps.events.notifications.enqueue_installment_no_mandate",
            side_effect=RuntimeError("render"),
        ),
    ):
        result = payments.charge_due_installments("acct_1")
    assert result == {"charged": 0, "failed": 0}
    assert plan.charges.get(sequence=1).last_error == ""
    assert "no-mandate mail failed" in caplog.text


def test_owner_without_email_still_marked(caplog):
    """Владелец без e-mail — отметка ставится (плашка в списке билетов), в логе — «not notified»."""
    plan = _plan()
    with (
        mock.patch.object(payments.connect, "mandate_from_payment_intent", return_value=("", "")),
        mock.patch("apps.events.notifications.enqueue_installment_no_mandate", return_value=False),
    ):
        payments.charge_due_installments("acct_1")
    assert plan.charges.get(sequence=1).last_error == installments.NO_MANDATE
    assert "owner notified=False" in caplog.text


def test_plaque_only_on_no_mandate_mark():
    """Ревью 26-A (MEDIUM): плашка «kein Mandat» — только по отметке NO_MANDATE (иначе владелец
    кассирует вручную, а проход потом дочитает мандат и спишет второй раз)."""
    plan = _plan()
    assert plan.no_mandate is False
    installments.mark_no_mandate(plan)
    plan = type(plan).objects.get(pk=plan.pk)
    assert plan.no_mandate is True
    src = (ROOT / "templates/events/event_detail.html").read_text(encoding="utf-8")
    assert "p.no_mandate" in src and "not p.stripe_payment_method_id" not in src


def test_mark_charge_paid_keeps_no_mandate_on_other_charges():
    """LOW ревью: отметка живёт на первой доле — оплата другой доли её не снимает."""
    plan = _plan()
    installments.mark_no_mandate(plan)
    installments.mark_charge_paid(plan.charges.get(sequence=2), "pi_2")
    assert plan.charges.get(sequence=1).last_error == installments.NO_MANDATE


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


def test_mandate_calls_capped_per_pass():
    _plan(email="a@test.de")
    _plan(email="b@test.de")
    with mock.patch.object(payments, "MANDATE_CALLS_MAX", 1):
        _r, m_read, _c, _m = _run(read=("", ""))
    assert m_read.call_count == 1


def test_adopt_mandate_writes_only_empty():
    plan = _plan()
    assert installments.adopt_mandate(plan, "cus_1", "pm_1") is True
    assert installments.adopt_mandate(plan, "cus_2", "pm_2") is False
    plan.refresh_from_db()
    assert (plan.stripe_customer_id, plan.stripe_payment_method_id) == ("cus_1", "pm_1")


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


def test_ticket_row_shows_no_mandate_line():
    src = (ROOT / "templates/events/event_detail.html").read_text(encoding="utf-8")
    assert "Raten: kein Mandat — bitte manuell kassieren" in src

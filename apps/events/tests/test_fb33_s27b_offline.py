"""FB-33 27b (roadmap `25a-offline-owner`, план стопки 27 §1.1; ответ владельца 1 — A).

Доля рассрочки, на которой Stripe «не ответил» (`NO_ANSWER`), остаётся в графике. Если с даты
доли прошло ≥ `OFFLINE_OWNER_DAYS` дней или до начала события ≤ 1 дня — одно письмо владельцу
«Ratenzahlung: Stripe antwortet nicht» (после коммита, `dedupe_key`
`installment:<доля>:offline:owner`). Исход «в пути» (`IN_FLIGHT`, SEPA «processing») — не пишем.
"""

from datetime import timedelta
from unittest import mock

import pytest
import stripe
from django.utils import timezone

from apps.crm import dsgvo
from apps.events import installments, payments
from apps.events.models import Event
from apps.events.services import book_ticket

pytestmark = pytest.mark.django_db


def _plan(days_ago=0, starts_in=90):
    event = Event.objects.create(
        title="Retreat",
        starts_at=timezone.now() + timedelta(days=starts_in),
        status=Event.STATUS_PUBLISHED,
        price_cents=150000,
        allow_installments=True,
        installment_mode=Event.INSTALLMENT_FIXED,
        installment_count=2,
    )
    ticket = book_ticket(event, name="O", email="o@test.de")
    plan = installments.create_plan(
        ticket, payment_intent="pi_1", customer_id="cus_1", payment_method_id="pm_1"
    )
    plan.charges.filter(sequence=2).update(due_date=timezone.localdate() - timedelta(days=days_ago))
    return plan


def _run(capture=None, side_effect=None, found=None):
    """`capture` — фикстура `django_capture_on_commit_callbacks`: колбэки после коммита
    выполняются внутри подмены письма; без неё — коммита нет (тест в atomic)."""
    with (
        mock.patch.object(payments.connect, "charge_off_session", side_effect=side_effect),
        mock.patch.object(payments.connect, "find_charge_intent", return_value=found),
        mock.patch("apps.events.notifications.enqueue_installment_offline") as m_mail,
    ):
        if capture is None:
            payments.charge_due_installments("acct_1")
        else:
            with capture(execute=True):
                payments.charge_due_installments("acct_1")
    return m_mail


@pytest.mark.parametrize("days_ago", [3, 10])
def test_no_answer_after_three_days_mails_owner(days_ago, django_capture_on_commit_callbacks):
    plan = _plan(days_ago=days_ago)
    m_mail = _run(
        django_capture_on_commit_callbacks, side_effect=stripe.error.APIConnectionError("timeout")
    )
    m_mail.assert_called_once()
    charge = plan.charges.get(sequence=2)
    assert m_mail.call_args.args[0] == charge.pk
    assert charge.status == charge.STATUS_SCHEDULED  # доля остаётся в графике
    assert charge.last_error == payments.NO_ANSWER


def test_no_answer_fresh_charge_is_quiet(django_capture_on_commit_callbacks):
    _plan(days_ago=1)
    m_mail = _run(django_capture_on_commit_callbacks, side_effect=stripe.error.APIError("5xx"))
    m_mail.assert_not_called()


def test_no_answer_event_tomorrow_mails_owner(django_capture_on_commit_callbacks):
    _plan(days_ago=0, starts_in=1)
    m_mail = _run(
        django_capture_on_commit_callbacks, side_effect=stripe.error.RateLimitError("429")
    )
    m_mail.assert_called_once()


def test_in_flight_is_not_offline(django_capture_on_commit_callbacks):
    plan = _plan(days_ago=10)
    plan.charges.filter(sequence=2).update(last_error=payments.NO_ANSWER)
    m_mail = _run(django_capture_on_commit_callbacks, found=("processing", "pi_x"))
    m_mail.assert_not_called()


def test_mail_after_commit_only():
    _plan(days_ago=5)
    m_mail = _run(side_effect=stripe.error.APIConnectionError("timeout"))
    m_mail.assert_not_called()  # без коммита (тест в atomic) — письма нет


def test_owner_mail_once_and_key_in_erasure_registry(settings):
    from apps.events import notifications
    from apps.notifications.models import Notification

    plan = _plan(days_ago=5)
    charge = plan.charges.get(sequence=2)
    with mock.patch.object(notifications, "_owner_email", return_value="owner@test.de"):
        assert notifications.enqueue_installment_offline(charge.pk) is True
        assert notifications.enqueue_installment_offline(charge.pk) is True
    rows = Notification.objects.filter(dedupe_key=f"installment:{charge.pk}:offline:owner")
    assert rows.count() == 1
    row = rows.get()
    assert row.recipient == "owner@test.de"
    assert "Stripe" in row.subject and plan.ticket.reference_code in row.payload["body"]
    prefixes = {p for p, _path in dsgvo.OWNER_MAIL_KEYS["events.Ticket"]}
    assert "installment" in prefixes


def test_owner_without_email_warns(caplog):
    from apps.events import notifications

    plan = _plan(days_ago=5)
    charge = plan.charges.get(sequence=2)
    with (
        mock.patch.object(notifications, "_owner_email", return_value=""),
        caplog.at_level("WARNING", logger=notifications.logger.name),
    ):
        assert notifications.enqueue_installment_offline(charge.pk) is False
    assert str(charge.pk) in caplog.text


def test_mail_failure_does_not_break_pass(django_capture_on_commit_callbacks, caplog):
    _plan(days_ago=5)
    with (
        mock.patch.object(
            payments.connect,
            "charge_off_session",
            side_effect=stripe.error.APIConnectionError("timeout"),
        ),
        mock.patch(
            "apps.events.notifications.enqueue_installment_offline",
            side_effect=RuntimeError("smtp"),
        ),
        caplog.at_level("ERROR", logger="apps.events.payments"),
        django_capture_on_commit_callbacks(execute=True),
    ):
        payments.charge_due_installments("acct_1")
    assert any(r.levelname == "ERROR" for r in caplog.records)

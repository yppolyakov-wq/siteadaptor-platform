"""FB-33 34b2: деньги не вернуть дважды, не вернуть лишнего и не потерять молча.

Полный перебор «процесс убит на шаге N» — `test_fb33_s34b2_killed.py`; здесь — отдельные решения:
«nicht erstatten» владельца (KA-D3), суточный повтор, отказ и молчание Stripe, смета.
"""

import logging
import threading
from datetime import timedelta

import pytest
import stripe
from django.db import connections
from django.utils import timezone

from apps.billing.tests import test_fb33_s34b2_killed as killed
from apps.billing.tests.killed_process import deliver
from apps.billing.tests.test_fb33_s34b2_killed import _env, refunds  # noqa: F401 — фикстуры
from apps.core import payment_holds
from apps.core.models import DealPayment
from apps.events.models import InstallmentCharge
from apps.jobs.models import Job
from apps.notifications.models import Notification

pytestmark = pytest.mark.django_db

HOUR = timedelta(hours=1)
SPLIT = ("booking", "stay", "ticket", "installment")


def _fresh(obj):
    return type(obj).objects.get(pk=obj.pk)


def _claimed(name, refunds):  # noqa: F811
    """Поздняя оплата: «возвращено» записано, процесс убит ДО вызова Stripe."""
    obj, evt = killed._make(name, late=True)
    state = {"left": 1}
    real = refunds.__class__.__call__

    def die(self, **kw):
        if state.pop("left", None):
            raise KeyboardInterrupt
        return real(self, **kw)

    refunds.__class__ = type("Dying", (refunds.__class__,), {"__call__": die})
    with pytest.raises(KeyboardInterrupt):
        deliver(evt)
    # в тестовой транзакции захват откатился вместе с точкой сохранения — ставим его, как в бою
    if name == "installment":
        InstallmentCharge.objects.filter(plan__ticket_id=obj.pk, sequence=1).update(
            status="refunded"
        )
    else:
        type(obj).objects.filter(pk=obj.pk).update(payment_state="refunded")
    return obj, evt


def _retry(at=None):
    return payment_holds.retry_late_payments(at or timezone.now() + HOUR)


def _owner_mails(obj):
    return Notification.objects.filter(
        type="refund_failed_owner", dedupe_key__contains=str(obj.pk)
    ).count()


# --- суточный проход -------------------------------------------------------------------------


@pytest.mark.parametrize("name", killed.LATE)
def test_the_pass_finishes_an_interrupted_refund(name, refunds):  # noqa: F811
    obj, _evt = _claimed(name, refunds)
    assert refunds.returned == []
    assert _retry() == 1
    assert len(refunds.returned) == 1 and _fresh(obj).payment_state == "refunded"
    assert _retry() == 0 and len(refunds.returned) == 1


def test_the_beat_task_runs_the_pass(refunds, monkeypatch):  # noqa: F811
    from apps.orders import tasks

    _claimed("booking", refunds)
    assert tasks.retry_late_refunds(timezone.now() + HOUR) == 1
    assert len(refunds.returned) == 1


@pytest.mark.parametrize("name", SPLIT)
def test_the_pass_leaves_a_fresh_payment_to_the_webhook(name, refunds):  # noqa: F811
    _claimed(name, refunds)
    assert _retry(timezone.now()) == 0
    assert refunds.returned == []


@pytest.mark.parametrize("name", ("booking", "installment"))
def test_silent_stripe_keeps_refunded_and_mails_the_owner_once(name, refunds):  # noqa: F811
    obj, _evt = _claimed(name, refunds)
    refunds.error = stripe.error.IdempotencyError("in progress")
    now = timezone.now()
    for hour in range(1, 32):  # попытки растянуты за сутки (34b3)
        _retry(now + HOUR * hour)
    assert refunds.returned == [] and _owner_mails(obj) == 1
    assert len(refunds.calls) == payment_holds.EXTRA_RETRY_MAX
    assert payment_holds.late_refund_pending("ticket" if name == "installment" else name, obj)


def test_refusal_takes_the_false_refunded_back(refunds):  # noqa: F811
    obj, _evt = _claimed("booking", refunds)
    refunds.error = stripe.error.PermissionError("no access")
    assert _retry() == 0
    obj = _fresh(obj)
    assert obj.payment_state == "deposit" and _owner_mails(obj) == 1
    assert payment_holds.refund_open("booking", obj)


# --- не вернуть лишнего ----------------------------------------------------------------------


@pytest.mark.parametrize("name", ("booking", "stay", "ticket"))
def test_money_paid_before_the_cancellation_is_never_returned_by_a_repeat(
    name,
    refunds,  # noqa: F811
):
    """KA-D3: владелец отменил оплаченную с «nicht erstatten» — ни повтор, ни проход не вернут."""
    obj, evt = killed._make(name, late=False)
    assert deliver(evt)
    killed._cancel(obj)
    assert deliver(evt)
    assert _retry() == 0
    assert refunds.calls == [] and _fresh(obj).payment_state in ("paid", "deposit")


def test_installment_paid_before_the_cancellation_is_not_returned_by_a_repeat(refunds):  # noqa: F811
    obj, evt = killed._make("installment", late=False)
    assert deliver(evt)
    killed._cancel(obj)
    assert deliver(evt)
    assert _retry() == 0 and refunds.calls == []


def test_kept_money_is_not_returned(refunds):  # noqa: F811
    from apps.core.money_contract import retain_on_cancel

    refunds.error = stripe.error.CardError("no", None, "card_declined")
    obj, evt = killed._make("stay", late=True)
    assert deliver(evt)
    refunds.error = None
    assert retain_on_cancel("stay", _fresh(obj)) > 0
    assert deliver(evt)
    assert _retry() == 0 and refunds.returned == []


def test_partly_returned_by_the_owner_is_left_alone(refunds):  # noqa: F811
    refunds.error = stripe.error.CardError("no", None, "card_declined")
    obj, evt = killed._make("booking", late=True)
    assert deliver(evt)
    refunds.error = None
    DealPayment.objects.filter(deal_id=obj.pk).update(refunded_cents=500)
    assert deliver(evt)
    assert _retry() == 0 and refunds.returned == []


def test_after_a_day_stripe_says_already_refunded_and_nothing_is_paid_twice(refunds):  # noqa: F811
    obj, evt = killed._make("booking", late=True)
    assert deliver(evt)
    DealPayment.objects.filter(deal_id=obj.pk).update(refunded_cents=0, refunded_at=None)
    refunds.keys.clear()  # Stripe забыл ключ (24 ч)
    assert _retry() == 1
    row = DealPayment.objects.get(deal_id=obj.pk)
    assert len(refunds.returned) == 1 and row.refunded_cents == row.amount_cents


def test_own_cancelled_status_of_the_business_counts(refunds, monkeypatch):  # noqa: F811
    from apps.core import status_registry

    real = status_registry.cancelled_statuses_for
    monkeypatch.setattr(
        status_registry,
        "cancelled_statuses_for",
        lambda kind, tenant=None: real(kind, tenant) + (("abgesagt",) if tenant else ()),
    )
    obj, evt = killed._make("booking", late=False)
    type(obj).objects.filter(pk=obj.pk).update(status="abgesagt")
    assert deliver(evt)
    assert len(refunds.returned) == 1


# --- смета -----------------------------------------------------------------------------------


@pytest.mark.parametrize("status", (Job.STATUS_CANCELLED, Job.STATUS_DECLINED))
def test_new_money_for_a_closed_job_is_reported(status, refunds, caplog):  # noqa: F811
    job, evt = killed._make("job", late=False)
    Job.objects.filter(pk=job.pk).update(status=status)
    with caplog.at_level(logging.ERROR, logger="billing"):
        assert deliver(evt)
        assert deliver(evt)
    assert "payment NOT booked" in caplog.text
    assert Notification.objects.filter(type="deal_unbooked_owner").count() == 1
    assert _fresh(job).payment_state == Job.PAYMENT_UNPAID and refunds.calls == []


@pytest.mark.parametrize("state", (Job.PAYMENT_PAID, Job.PAYMENT_REFUNDED))
def test_repeat_of_a_known_job_payment_is_quiet_and_a_new_one_is_not(state, refunds):  # noqa: F811
    job, evt = killed._make("job", late=False)
    assert deliver(evt)
    Job.objects.filter(pk=job.pk).update(status=Job.STATUS_CANCELLED, payment_state=state)
    assert deliver(evt)
    mails = Notification.objects.filter(type="deal_unbooked_owner")
    assert not mails.exists()
    assert deliver({**evt, "payment_intent": "pi_other"})
    assert mails.count() == 1 and _fresh(job).payment_state == state


# --- две доставки сразу ----------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("name", ("pass", "installment"))
def test_two_deliveries_at_once_have_one_effect(name, refunds):  # noqa: F811
    obj, evt = killed._make(name, late=False)
    snap = killed.Snap(obj, refunds)
    gate, errors = threading.Barrier(2, timeout=20), []

    def run():
        try:
            gate.wait()
            deliver(evt)
        except Exception as exc:  # noqa: BLE001 — ошибка потока — в проверку
            errors.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not errors, errors
    out = snap.take()
    if name == "pass":
        assert out["cards"] == 1 and out["mails"] == ["pass_issued"] and len(out["revenue"]) == 1
    else:
        assert len(out["charges"]) == 3 and out["status"] == "confirmed"


def test_card_issued_without_its_mail_gets_it_on_the_repeat(refunds):  # noqa: F811
    """Карта без письма (её оставил прежний код): повтор досылает письмо, второй карты нет."""
    plan, evt = killed._make("pass", late=False)
    snap = killed.Snap(plan, refunds)
    assert deliver(evt)
    whole = snap.take()
    Notification.objects.filter(type="pass_issued").delete()
    assert deliver(evt)
    assert snap.take() == whole and whole["cards"] == 1

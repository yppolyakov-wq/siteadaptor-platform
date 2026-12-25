"""FB-33 34-AR: находки ревью волны A — возврат поздней оплаты (34b2)."""

from datetime import timedelta

import pytest
import stripe
from django.db import connection
from django.utils import timezone

from apps.billing.tests import test_fb33_s34b2_killed as killed
from apps.billing.tests.killed_process import deliver
from apps.billing.tests.test_fb33_s34b2_killed import _env, refunds  # noqa: F401 — фикстуры
from apps.core import payment_holds, transactions
from apps.core import refunds as core_refunds
from apps.core.models import DealPayment
from apps.events.models import InstallmentCharge
from apps.notifications.models import Notification
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db(transaction=True)


def _tenant():
    return Tenant.objects.get(schema_name=connection.schema_name)


def _letters(obj):
    return Notification.objects.filter(
        type="refund_failed_owner", dedupe_key__contains=str(obj.pk)
    ).order_by("created_at")


@pytest.mark.parametrize("name", ("order", "booking", "ticket", "installment"))
def test_cancel_from_a_stale_screen_right_after_the_payment_returns_it(
    name,
    refunds,  # noqa: F811
    monkeypatch,
):
    """Отмена прочитала сделку ДО оплаты, а записалась сразу после «оплачено»: номера платежа в её
    памяти нет. Поздней оплатой вебхук такую не считает — вернуть обязана сама отмена."""
    kind = "ticket" if name == "installment" else name
    obj, evt = killed._make(name, late=False)
    stale = type(obj).objects.get(pk=obj.pk)
    real = payment_holds.settle_late_safely

    def cancel_first(*args, **kw):
        transactions.apply_action(kind, stale, "cancelled", tenant=_tenant())
        return real(*args, **kw)

    monkeypatch.setattr(payment_holds, "settle_late_safely", cancel_first)
    assert deliver(evt)
    row = type(obj).objects.get(pk=obj.pk)
    assert row.status == "cancelled" and row.payment_state == "refunded"
    assert len(refunds.returned) == 1


def test_parallel_refund_keeps_the_mark_of_the_unfinished_one(refunds, monkeypatch):  # noqa: F811
    """Долю уже захватил другой процесс и ещё ждёт Stripe — его отметку «вернуть» не снимаем."""
    ticket, evt = killed._make("installment", late=True)
    with monkeypatch.context() as patch:
        patch.setattr(payment_holds, "settle_late_safely", lambda *a, **kw: None)
        assert deliver(evt)
    charge = InstallmentCharge.objects.get(plan__ticket_id=ticket.pk, sequence=1)
    stolen = []

    def steal(execute, sql, params, many, context):
        if not stolen and sql.startswith("UPDATE") and "installmentcharge" in sql:
            stolen.append(1)
            InstallmentCharge.objects.filter(pk=charge.pk).update(status="refunded")
        return execute(sql, params, many, context)

    ticket = type(ticket).objects.get(pk=ticket.pk)
    with connection.execute_wrapper(steal):
        core_refunds.refund_payment("ticket", ticket, _tenant())
    assert stolen and refunds.returned == []
    assert payment_holds.late_refund_pending("ticket", ticket)
    assert payment_holds.retry_late_payments(timezone.now() + timedelta(hours=1)) == 1
    assert len(refunds.returned) == 1 and not payment_holds.late_refund_pending("ticket", ticket)


def test_lost_access_after_the_money_left_does_not_ask_to_pay_again(refunds):  # noqa: F811
    """Деньги ушли, ответ не записан, бизнес отключил Connect: письмо обязано предупредить, что
    возврат мог пройти, — иначе владелец вернёт второй раз руками."""
    obj, evt = killed._make("booking", late=True)
    assert deliver(evt)
    DealPayment.objects.filter(deal_id=obj.pk).update(refunded_cents=0, refunded_at=None)
    refunds.error = stripe.error.PermissionError("account access revoked")
    assert deliver(evt)
    [letter] = _letters(obj)
    assert "Möglicherweise wurde die Zahlung bereits erstattet" in str(letter.payload)


@pytest.mark.parametrize("name", ("booking", "installment"))
def test_constant_refusal_does_not_flood_the_owner(name, refunds, monkeypatch):  # noqa: F811
    """Отказ навсегда: письмо о сбое и одно от повторов — а не по письму на каждую попытку."""
    obj, evt = killed._make(name, late=True)
    refunds.error = stripe.error.CardError("no", None, "card_declined")
    assert deliver(evt)
    now = timezone.now()
    for hour in range(1, 12):
        moment = now + timedelta(hours=hour)
        monkeypatch.setattr("django.utils.timezone.now", lambda moment=moment: moment)
        payment_holds.retry_late_payments(moment)
    assert len(refunds.calls) == 1 + payment_holds.EXTRA_RETRY_MAX
    assert _letters(obj).count() == 2


def test_no_mandate_letter_is_not_sent_for_a_returned_ticket(refunds, monkeypatch):  # noqa: F811
    monkeypatch.setattr("apps.billing.connect.mandate_from_payment_intent", lambda **kw: ("", ""))
    _ticket, evt = killed._make("installment", late=True)
    assert deliver(evt)
    assert deliver(evt)
    assert len(refunds.returned) == 1
    assert not Notification.objects.filter(type="installment_no_mandate_owner").exists()

"""FB-33 25d (7.13, решение владельца 2026-12-13 — вопрос 3): владельцу — письмо об
автоотмене брошенного онлайн-заказа и о возврате поздней оплаты отменённого заказа (раньше —
только карточка и лог). Одно письмо на заказ (`dedupe_key` на причину), transactional; нет
адреса владельца — без письма и без падения прохода; в теме и теле — код заказа, не PII."""

import pytest
from django.db import connection

from apps.notifications.models import Notification
from apps.orders import tasks
from apps.orders.models import Order
from apps.orders.tests import test_fb33_m2i71_abandoned as base
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

_tenant_urlconf, refunds = base._tenant_urlconf, base.refunds
OWNER = "inhaber@example.de"


@pytest.fixture
def biz():
    return TenantFactory(
        schema_name=connection.schema_name,
        stripe_connect_id=base.ACCOUNT,
        orders_prepay=True,
        owner_email=OWNER,
    )


def _mails(type_):
    return list(Notification.objects.filter(type=type_))


def test_auto_cancel_mails_owner_once(biz, django_capture_on_commit_callbacks):
    order = base._order()
    with django_capture_on_commit_callbacks(execute=True):
        assert tasks.expire_abandoned_online() == 1
        tasks.expire_abandoned_online()
    mails = _mails("order_auto_cancelled_owner")
    assert len(mails) == 1
    assert mails[0].recipient == OWNER
    assert order.reference_code in mails[0].subject
    assert base.NAME not in mails[0].subject + mails[0].payload.get("body", "")


def test_auto_cancel_without_owner_email_is_quiet(biz):
    biz.owner_email = ""
    biz.save(update_fields=["owner_email"])
    base._order()
    assert tasks.expire_abandoned_online() == 1
    assert _mails("order_auto_cancelled_owner") == []


def test_late_payment_refunded_mails_owner_once(biz, refunds):
    order = base._order()
    tasks.expire_abandoned_online()
    base._hook(order, intent="pi_late")
    base._hook(order, intent="pi_late")  # повтор вебхука
    assert order.payment_state == Order.PAYMENT_REFUNDED
    mails = _mails("order_late_refunded_owner")
    assert len(mails) == 1 and order.reference_code in mails[0].subject


def test_failed_late_refund_is_not_reported_as_refunded(biz, monkeypatch):
    def boom(**kw):
        raise RuntimeError("stripe down")

    monkeypatch.setattr("apps.billing.connect.refund", boom)
    order = base._order()
    tasks.expire_abandoned_online()
    base._hook(order, intent="pi_late")
    assert order.payment_state == Order.PAYMENT_PAID
    assert _mails("order_late_refunded_owner") == []


def test_no_refunded_mail_while_refund_still_open(biz, refunds, monkeypatch):
    """Ревью: «вернули, делать нечего» — только если пометки «Rückerstattung offen» нет."""
    monkeypatch.setattr("apps.orders.payments.refund_open", lambda order: True)
    order = base._order()
    tasks.expire_abandoned_online()
    base._hook(order, intent="pi_late")
    assert _mails("order_late_refunded_owner") == []

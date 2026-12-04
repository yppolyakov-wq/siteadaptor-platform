"""FB-33 D3 (стопка 20, S13-refund-open): пометка «Rückerstattung offen» в карточках
записи, номера, билета — по образцу заказа (тот же текст, разметка `data-refund-open`).

Видна, когда деньги клиента должны были уйти назад, а Stripe этого не подтвердил:
- поздняя оплата отменённой сделки, возврат отклонён (сделка «отменена», оплата «оплачено»);
- второй платёж к неотменённой сделке, возврат отклонён (открытая строка `extra`).
Не видна: обычная оплаченная сделка; возврат прошёл; номер отменён с «nicht erstatten»
(деньги у бизнеса по решению владельца); законная доплата остатка (`deal_balance`).
"""

import uuid
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection
from django.test import RequestFactory

from apps.booking.tests.test_cabinet import _with_owner_role
from apps.core import refunds
from apps.core.tests import test_fb33_d3_mark_paid_characterization as char

pytestmark = pytest.mark.django_db

# общие фикстуры замка-характеризации (регистрация в этом модуле)
_clean_cache, _urlconf, advance_spy, biz, fake_stripe = (
    char._clean_cache,
    char._urlconf,
    char.advance_spy,
    char.biz,
    char.fake_stripe,
)

KINDS = ("booking", "stay", "ticket")
FLAG = "data-refund-open"
TEXT = "Rückerstattung offen — bitte in Stripe prüfen"


def _card(kind, obj, tenant):
    from apps.booking import views as booking_views
    from apps.events import views as event_views
    from apps.stays import views as stay_views

    view = {
        "booking": booking_views.booking_detail,
        "stay": stay_views.booking_detail,
        "ticket": event_views.ticket_detail,
    }[kind]
    request = RequestFactory().get("/dashboard/")
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    o = uuid.uuid4().hex[:8]
    request.user = _with_owner_role(
        get_user_model().objects.create_user(f"d3-{o}", f"d3-{o}@t.de", "pw12345678")
    )
    request.tenant = tenant
    return view(request, pk=obj.pk).content.decode()


def _cancel(obj):
    type(obj).objects.filter(pk=obj.pk).update(status="cancelled")
    obj.refresh_from_db()


@pytest.mark.xfail(strict=True, reason="FB-33 D3: пометки у записи, номера, билета ещё нет")
@pytest.mark.parametrize("kind", KINDS)
def test_flag_on_failed_late_refund(kind, fake_stripe, biz):
    obj = char._make(kind)
    _cancel(obj)
    fake_stripe.mode = "declined"
    char._call(kind, str(obj.pk), "pi_late")
    body = _card(kind, obj, biz)
    assert FLAG in body and TEXT in body


@pytest.mark.xfail(strict=True, reason="FB-33 D3: пометки у записи, номера, билета ещё нет")
@pytest.mark.parametrize("kind", KINDS)
def test_flag_on_failed_second_payment_refund(kind, fake_stripe, biz):
    obj = char._make(kind)
    char._call(kind, str(obj.pk), "pi_main")
    fake_stripe.mode = "declined"
    char._call(kind, str(obj.pk), "pi_second", amount=700)
    body = _card(kind, obj, biz)
    assert FLAG in body and TEXT in body


@pytest.mark.parametrize("kind", KINDS)
def test_no_flag_when_paid_or_refunded(kind, fake_stripe, biz):
    live = char._make(kind)
    char._call(kind, str(live.pk), "pi_main")
    char._call(kind, str(live.pk), "pi_second", amount=700)  # второй вернулся
    assert FLAG not in _card(kind, live, biz)
    late = char._make(kind)
    _cancel(late)
    char._call(kind, str(late.pk), "pi_late")  # поздняя оплата вернулась
    assert FLAG not in _card(kind, late, biz)
    unpaid = char._make(kind)
    _cancel(unpaid)
    assert FLAG not in _card(kind, unpaid, biz)


def test_no_flag_when_stay_kept_by_owner(fake_stripe, biz):
    """«nicht erstatten» (KA-D3): отменён, оплачен, деньги у бизнеса — не «offen»."""
    obj = char._make("stay")
    char._call("stay", str(obj.pk), "pi_main")
    obj.refresh_from_db()
    source = obj.status
    _cancel(obj)
    refunds.refund_on_cancel("stay", obj, "cancelled", source, biz, refund=False)
    assert obj.payment_state == "paid"
    assert FLAG not in _card("stay", obj, biz)


def test_no_flag_for_legit_balance_payment(fake_stripe, biz, monkeypatch):
    """Доплата остатка (`deal_balance`) — законная вторая строка, не второй платёж."""
    from apps.core import balance_pay
    from apps.promotions import notifications

    monkeypatch.setattr(
        notifications, "_tenant", lambda s: SimpleNamespace(stripe_connect_id=char.ACCOUNT)
    )
    obj = char._make("stay", deposit=True)
    char._call("stay", str(obj.pk), "pi_main")
    balance_pay.mark_balance_paid(
        tenant_schema=connection.schema_name,
        deal_kind="stay",
        deal_id=str(obj.pk),
        payment_intent="pi_rest",
        amount_cents=13000,
        account=char.ACCOUNT,
    )
    assert FLAG not in _card("stay", obj, biz)

"""FB-33 D3 (стопка 20), правки ревью: пометка «Rückerstattung offen» записи, номера,
билета — по ФАКТУ несостоявшегося возврата, а не по отсутствию записи «{id}:retained».

Ложная пометка хуже отсутствующей: она приглашает вернуть деньги, оставленные законно
(Stornogebühr билета, платная гостевая отмена номера). Факт сбоя — письмо владельцу о сбое
возврата (`refunds._notify_owner_failed`), новее последнего возврата по книге.

Здесь же: лог второго платежа заказа (п.7), карточка не падает на сбое чтения пометки (п.8),
пометка в панели номера `?box=1` (п.10).
"""

import uuid

import pytest
import stripe
from django.contrib.auth import get_user_model
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection
from django.test import RequestFactory

from apps.booking.tests.test_cabinet import _with_owner_role
from apps.core import balance_pay, refunds
from apps.core.models import DealPayment
from apps.core.tests import test_fb33_d3_mark_paid_characterization as char
from apps.core.tests.test_fb33_d3_refund_open import FLAG, TEXT, _cancel, _card

pytestmark = pytest.mark.django_db

# общие фикстуры замка-характеризации (регистрация в этом модуле)
_clean_cache, _urlconf, advance_spy, biz, fake_stripe = (
    char._clean_cache,
    char._urlconf,
    char.advance_spy,
    char.biz,
    char.fake_stripe,
)


def _main_row(kind, obj, intent="pi_main"):
    return DealPayment.objects.get(deal_kind=kind, deal_id=obj.pk, stripe_payment_intent=intent)


# --- п.4: пометка по факту сбоя возврата ---------------------------------------------


def test_no_flag_when_ticket_cancel_fee_kept(fake_stripe, biz):
    """(а) Гостевая отмена билета со Stornogebühr: `keep` — оплата остаётся бизнесу целиком,
    `partial` — часть вернулась картой, удержание — законно. Возврат не сорвался — пометки нет."""
    keep = char._make("ticket")
    char._call("ticket", str(keep.pk), "pi_main")
    _cancel(keep)
    assert keep.payment_state in refunds._refundable_states(type(keep))
    assert FLAG not in _card("ticket", keep, biz)

    partial = char._make("ticket")
    char._call("ticket", str(partial.pk), "pi_main")
    _cancel(partial)
    paid = _main_row("ticket", partial).amount_cents
    result = refunds.refund_cancel_fee("ticket", partial, retained_cents=paid // 2, tenant=biz)
    assert result == refunds.RefundResult.REFUNDED
    partial.refresh_from_db()
    assert 0 < _main_row("ticket", partial).refunded_cents < paid
    assert FLAG not in _card("ticket", partial, biz)


def test_no_flag_when_stay_guest_paid_cancel(fake_stripe, biz):
    """(б) Платная гостевая отмена номера вне бесплатного окна: ни возврата, ни удержания
    (`stays/public_views.py`) — деньги у бизнеса по правилам отмены, пометки нет."""
    obj = char._make("stay")
    char._call("stay", str(obj.pk), "pi_main")
    _cancel(obj)
    assert obj.payment_state == "paid"
    assert FLAG not in _card("stay", obj, biz)


def test_flag_cleared_after_successful_retry(fake_stripe, biz):
    """Сбой возврата, потом возврат прошёл (повтор, ручной в кабинете) — пометка снята."""
    obj = char._make("ticket")
    _cancel(obj)
    fake_stripe.mode = "declined"
    char._call("ticket", str(obj.pk), "pi_late")
    assert FLAG in _card("ticket", obj, biz)
    fake_stripe.mode = "ok"
    obj.refresh_from_db()
    assert refunds.refund_payment("ticket", obj, biz) == refunds.RefundResult.REFUNDED
    obj.refresh_from_db()
    assert FLAG not in _card("ticket", obj, biz)


# --- п.5: открытая строка доплаты остатка у отменённой и возвращённой сделки -------------


def test_flag_on_open_balance_row_of_refunded_cancelled_stay(fake_stripe, biz, monkeypatch):
    """Номер: депозит `pi_main` + остаток `pi_rest`; отмена с возвратом; по `pi_rest` Stripe
    не ответил (`ROW_UNCERTAIN`) — главный возвращён, строка остатка открыта: пометка."""
    from types import SimpleNamespace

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
    obj.refresh_from_db()
    assert FLAG not in _card("stay", obj, biz)

    def refund(**kw):
        fake_stripe.calls.append(kw)
        if kw["payment_intent"] == "pi_rest":
            raise stripe.error.APIConnectionError("timeout")

    monkeypatch.setattr("apps.billing.connect.refund", refund)
    _cancel(obj)
    assert refunds.refund_payment("stay", obj, biz) == refunds.RefundResult.UNCERTAIN
    obj.refresh_from_db()
    assert obj.payment_state == "refunded"
    assert _main_row("stay", obj, "pi_rest").refunded_cents == 0
    body = _card("stay", obj, biz)
    assert FLAG in body and TEXT in body


# --- п.7: лог второго платежа заказа без суммы -------------------------------------------


def test_order_second_payment_log_names_order_total(fake_stripe, biz, caplog):
    order = char._make("order")
    char._call("order", str(order.pk), "pi_main")
    caplog.set_level("WARNING", logger="apps.core.payment_holds")
    char._call("order", str(order.pk), "pi_second")
    text = caplog.text
    assert "order total" in text
    assert "online share" not in text
    assert connection.schema_name in text and "pi_second" in text and str(order.pk) in text


# --- п.8: сбой чтения пометки не роняет карточку -----------------------------------------


def test_card_survives_refund_open_failure(fake_stripe, biz, monkeypatch, caplog):
    from apps.core import payment_holds

    def boom(*a, **kw):
        raise RuntimeError("ledger down")

    monkeypatch.setattr(payment_holds, "refund_open", boom)
    obj = char._make("booking")
    caplog.set_level("ERROR", logger="apps.core.deal_card")
    body = _card("booking", obj, biz)
    assert FLAG not in body
    assert "ledger down" in caplog.text


# --- п.10: пометка в панели номера (`?box=1`) --------------------------------------------


def _stay_box(obj, tenant):
    from apps.stays import views as stay_views

    request = RequestFactory().get("/dashboard/", {"box": "1"})
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    o = uuid.uuid4().hex[:8]
    request.user = _with_owner_role(
        get_user_model().objects.create_user(f"d3b-{o}", f"d3b-{o}@t.de", "pw12345678")
    )
    request.tenant = tenant
    return stay_views.booking_detail(request, pk=obj.pk).content.decode()


def test_stay_flag_in_box_panel_and_once_on_page(fake_stripe, biz):
    obj = char._make("stay")
    _cancel(obj)
    fake_stripe.mode = "declined"
    char._call("stay", str(obj.pk), "pi_late")
    box = _stay_box(obj, biz)
    assert FLAG in box and TEXT in box
    assert _card("stay", obj, biz).count(FLAG) == 1

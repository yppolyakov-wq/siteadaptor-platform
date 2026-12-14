"""Хвосты стопки 25 (повторное ревью 25-B2, §50, два MEDIUM денег).

(а) `mark_deal_paid`: сбой записи адреса плательщика (`adopt_payer_email`) не держит
    авто-confirm и `after_paid` — ERROR в лог, подтверждение идёт дальше.
(б) Письмо-догонялка не ушло, а адрес у клиента есть — вебхук отвечает 200 без повтора, пометка
    «keine E-Mail» не ставится. Пометка «по состоянию»: оплачено онлайн, адрес есть, клиент не
    отписан, а писем клиенту по сделке нет — «Bezahlt — Bestätigung nicht gesendet».
"""

import pytest

from apps.core.tests import test_fb33_d3_mark_paid_characterization as char
from apps.core.tests.test_fb33_d3_refund_open import _card
from apps.notifications.models import Notification
from apps.promotions.models import Customer

pytestmark = pytest.mark.django_db

_clean_cache, _urlconf, advance_spy, biz, fake_stripe = (
    char._clean_cache,
    char._urlconf,
    char.advance_spy,
    char.biz,
    char.fake_stripe,
)

KINDS = ("booking", "stay", "ticket")
FLAG = "data-paid-not-mailed"
TEXT = "Bezahlt — Bestätigung nicht gesendet"
PAYER = "zahler@example.com"


def _no_email(kind):
    obj = char._make(kind)
    Customer.objects.filter(pk=obj.customer_id).update(email="")
    obj.refresh_from_db()
    return obj


def _boom(*a, **kw):
    raise RuntimeError("down")


@pytest.mark.parametrize("kind", KINDS)
def test_adopt_failure_does_not_hold_the_auto_confirm(kind, fake_stripe, monkeypatch, caplog):
    from apps.core import payment_holds

    control = _no_email(kind)
    char._call(kind, str(control.pk), "pi_main", payer_email=PAYER)
    control.refresh_from_db()

    obj = _no_email(kind)
    monkeypatch.setattr(payment_holds, "adopt_payer_email", _boom)
    assert char._call(kind, str(obj.pk), "pi_main", payer_email=PAYER)
    obj.refresh_from_db()
    assert obj.status == control.status
    assert obj.payment_state == control.payment_state
    assert any(r.levelname == "ERROR" for r in caplog.records)


@pytest.mark.parametrize("kind", KINDS)
def test_flag_when_the_catch_up_mail_failed(kind, fake_stripe, biz, monkeypatch):
    from apps.core import payment_holds

    obj = _no_email(kind)
    monkeypatch.setattr(payment_holds, "_enqueue_customer_mail", _boom)
    char._call(kind, str(obj.pk), "pi_main", payer_email=PAYER)
    _fail_current(kind, obj)
    body = _card(kind, obj, biz)
    assert FLAG in body and TEXT in body
    assert "data-paid-no-email" not in body


def _fail_current(kind, obj):
    """Письмо текущего статуса (подтверждение) — `failed` после всех повторов доставки; прочие
    письма сделки (Anfrage erhalten) остаются отправленными (ревью silent MEDIUM)."""
    obj.refresh_from_db()
    event = "confirmed" if obj.status == "confirmed" else "created"
    mails = Notification.objects.filter(dedupe_key__startswith=f"{kind}:{obj.pk}:{event}")
    assert mails.exists()
    mails.update(status="failed")


@pytest.mark.parametrize("kind", KINDS)
def test_no_flag_when_the_customer_channels_are_off(kind, fake_stripe, biz, monkeypatch):
    from apps.notifications import prefs

    obj = _no_email(kind)
    char._call(kind, str(obj.pk), "pi_main", payer_email=PAYER)
    _fail_current(kind, obj)
    monkeypatch.setattr(prefs, "channel_enabled", lambda *a, **kw: False)
    assert FLAG not in _card(kind, obj, biz)


@pytest.mark.parametrize("kind", KINDS)
def test_no_flag_on_deals_before_the_rollout(kind, fake_stripe, biz):
    from apps.core import payment_holds

    obj = _no_email(kind)
    char._call(kind, str(obj.pk), "pi_main", payer_email=PAYER)
    _fail_current(kind, obj)
    before = payment_holds.NOT_MAILED_SINCE - __import__("datetime").timedelta(days=1)
    type(obj).objects.filter(pk=obj.pk).update(created_at=before)
    obj.refresh_from_db()
    assert FLAG not in _card(kind, obj, biz)


@pytest.mark.parametrize("kind", KINDS)
def test_failed_catch_up_is_retried_once_later(kind, fake_stripe, monkeypatch):
    """Ревью silent MEDIUM: временный сбой (БД, Redis) — один отложенный повтор через Celery."""
    from apps.core import payment_holds, tasks

    calls = []
    monkeypatch.setattr(payment_holds, "_enqueue_customer_mail", _boom)
    monkeypatch.setattr(tasks.retry_customer_mail, "apply_async", lambda **kw: calls.append(kw))
    obj = _no_email(kind)
    char._call(kind, str(obj.pk), "pi_main", payer_email=PAYER)
    assert calls and all(c["countdown"] > 0 for c in calls)
    kw = calls[0]["kwargs"]
    assert kw["kind"] == kind and kw["deal_id"] == str(obj.pk) and kw["dedupe_key"]


@pytest.mark.parametrize("kind", KINDS)
def test_no_flag_once_the_mail_went_out(kind, fake_stripe, biz):
    obj = _no_email(kind)
    char._call(kind, str(obj.pk), "pi_main", payer_email=PAYER)
    assert FLAG not in _card(kind, obj, biz)


@pytest.mark.parametrize("kind", KINDS)
def test_no_flag_without_online_payment(kind, fake_stripe, biz):
    obj = char._make(kind)
    assert FLAG not in _card(kind, obj, biz)


@pytest.mark.parametrize("kind", KINDS)
def test_no_flag_for_an_unsubscribed_customer(kind, fake_stripe, biz, monkeypatch):
    from apps.core import payment_holds

    obj = _no_email(kind)
    monkeypatch.setattr(payment_holds, "_enqueue_customer_mail", _boom)
    char._call(kind, str(obj.pk), "pi_main", payer_email=PAYER)
    _fail_current(kind, obj)
    Customer.objects.filter(pk=obj.customer_id).update(unsubscribed=True)
    assert FLAG not in _card(kind, obj, biz)


@pytest.mark.parametrize(
    "path",
    [
        "templates/booking/booking_detail.html",
        "templates/booking/_booking_drawer.html",
        "templates/stays/_stay_payment.html",
        "templates/events/ticket_detail.html",
    ],
)
def test_cards_and_drawers_show_the_flag(path):
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    text = (root / path).read_text(encoding="utf-8")
    assert FLAG in text and "deal_paid_not_mailed" in text


@pytest.mark.parametrize("view", ["apps/stays/views.py", "apps/booking/views.py"])
def test_drawers_pass_the_flag(view):
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    assert '"deal_paid_not_mailed":' in (root / view).read_text(encoding="utf-8")

"""FB-33 D1 (S13-advance): оплата Anzahlungsrechnung по отменённой сделке возвращается тем же
защищённым путём, что у остальных видов (`payment_holds.settle_late_safely`): сбой возврата не
откатывает отметку «bezahlt» и не уходит наружу, но виден в логах и в письме владельцу."""

import logging
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.utils import timezone

from apps.core import payment_holds, refunds
from apps.core.models import DealPayment
from apps.finance import advance
from apps.finance.state_machine import InvoiceSM

pytestmark = pytest.mark.django_db

TENANT = SimpleNamespace(small_business=False, invoice_terms_days=14)


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    settings.ADVANCE_INVOICES_ENABLED = True


def _stay(deposit=5000):
    from apps.stays import services
    from apps.stays.models import StayUnit

    unit = StayUnit.objects.create(name=f"Zimmer {uuid.uuid4().hex[:6]}", price_cents=8000)
    arrival = timezone.localdate() + timedelta(days=10)
    s = services.book_stay(unit, arrival=arrival, departure=arrival + timedelta(days=2), name="G")
    s.deposit_cents = deposit
    s.save(update_fields=["deposit_cents"])
    return s


def _paid_rows(stay):
    return list(DealPayment.objects.filter(deal_kind="stay", deal_id=stay.pk))


def test_late_refund_crash_keeps_the_payment_and_is_reported(monkeypatch, caplog):
    stay = _stay()
    inv = advance.create_advance_invoice("stay", stay, TENANT)
    mails = []

    def boom(kind, obj, *, newly_paid):
        raise RuntimeError("stripe down")

    monkeypatch.setattr(payment_holds, "settle_late_payment", boom)
    monkeypatch.setattr(
        refunds, "_notify_owner_failed", lambda kind, obj, tenant, **kw: mails.append((kind, kw))
    )
    with caplog.at_level(logging.ERROR):
        InvoiceSM().apply(inv, "paid", source="bank")  # не бросает: банк и кнопка не падают
    inv.refresh_from_db()
    stay.refresh_from_db()
    assert inv.status == "paid"  # отметка оплаты документа не откатилась
    assert stay.payment_state == "deposit"
    assert sum(r.amount_cents for r in _paid_rows(stay)) == 5000  # и строка книги на месте
    assert "refund of a late payment crashed" in caplog.text  # не молча
    assert len(mails) == 1 and mails[0][0] == "stay"
    assert mails[0][1]["once"].startswith("late-")  # одно письмо на платёж


def test_goes_through_the_shared_safe_path(monkeypatch):
    stay = _stay()
    inv = advance.create_advance_invoice("stay", stay, TENANT)
    seen = []
    monkeypatch.setattr(
        payment_holds,
        "settle_late_safely",
        lambda kind, obj, *, newly_paid: seen.append((kind, obj.pk, newly_paid)),
    )
    monkeypatch.setattr(
        payment_holds, "settle_late_payment", lambda *a, **k: pytest.fail("прямой вызов")
    )
    InvoiceSM().apply(inv, "paid", source="bank")
    assert seen == [("stay", stay.pk, True)]


def test_repeat_does_not_settle_or_record_twice(monkeypatch):
    """Повтор того же события (вторая доставка, двойной клик): депозит уже получен."""
    stay = _stay()
    inv = advance.create_advance_invoice("stay", stay, TENANT)
    calls = []
    monkeypatch.setattr(
        payment_holds, "settle_late_payment", lambda kind, obj, *, newly_paid: calls.append(kind)
    )
    InvoiceSM().apply(inv, "paid", source="bank")
    inv.refresh_from_db()
    assert advance.on_advance_paid(inv, source="bank") is None
    assert calls == ["stay"]
    assert len(_paid_rows(stay)) == 1


def test_cancelled_deal_is_refunded_once(monkeypatch):
    """Сделку отменили, а документ предоплаты всё же оплатили: деньги возвращаются."""
    from apps.stays.models import StayBooking

    stay = _stay()
    inv = advance.create_advance_invoice("stay", stay, TENANT)
    StayBooking.objects.filter(pk=stay.pk).update(status="cancelled")  # подготовка, не код
    refunded = []
    monkeypatch.setattr(
        refunds,
        "refund_payment",
        lambda kind, obj, tenant, **kw: refunded.append((kind, obj.pk)) or "ok",
    )
    InvoiceSM().apply(inv, "paid", source="bank")
    assert refunded == [("stay", stay.pk)]


def test_job_and_already_settled_deals_never_reach_the_late_path(monkeypatch):
    """Смета идёт своим путём (`settle_payment`), уже оплаченная сделка — ранний выход."""
    monkeypatch.setattr(
        payment_holds, "settle_late_safely", lambda *a, **k: pytest.fail("не должен зваться")
    )
    monkeypatch.setattr(
        payment_holds, "settle_late_payment", lambda *a, **k: pytest.fail("не должен зваться")
    )
    stay = _stay()
    inv = advance.create_advance_invoice("stay", stay, TENANT)
    type(stay).objects.filter(pk=stay.pk).update(payment_state="paid")
    assert advance.on_advance_paid(inv, source="bank") is None
    assert _paid_rows(stay) == []


# --- правки ревью (круг 1) ---------------------------------------------------------


def test_late_refund_db_error_keeps_invoice_paid(monkeypatch, caplog):
    """Ошибка БД в возврате ломала бы транзакцию перехода «bezahlt»: возврат идёт в своей
    точке сохранения, оплата документа остаётся, письмо владельцу ставится."""
    from django.db import connection

    from apps.notifications.models import Notification

    stay = _stay()
    inv = advance.create_advance_invoice("stay", stay, TENANT)
    mails = []

    def db_error(kind, obj, *, newly_paid):
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1/0")

    def mail(kind, obj, tenant, **kw):
        Notification.objects.count()  # транзакция жива: письмо можно записать
        mails.append(kind)

    monkeypatch.setattr(payment_holds, "settle_late_payment", db_error)
    monkeypatch.setattr(refunds, "_notify_owner_failed", mail)
    with caplog.at_level(logging.ERROR):
        InvoiceSM().apply(inv, "paid", source="bank")
    inv.refresh_from_db()
    stay.refresh_from_db()
    assert inv.status == "paid" and stay.payment_state == "deposit"
    assert sum(r.amount_cents for r in _paid_rows(stay)) == 5000
    assert mails == ["stay"]
    crashed = [r for r in caplog.records if "refund of a late payment crashed" in r.getMessage()]
    assert crashed and connection.schema_name in crashed[0].getMessage()  # схема — в логе

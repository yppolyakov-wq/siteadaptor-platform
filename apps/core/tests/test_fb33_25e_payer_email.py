"""FB-33 25e/25f (M2i-7b): адрес плательщика из Stripe у записи, номера, билета и доплаты.

Правило заказа M2i-7 дословно (решение владельца, план стопки 25 §3.1 п.2): адрес из оплаченного
события своего аккаунта пишется только в ПУСТОЙ `Customer.email`, клиента по адресу не ищем,
сделку не перепривязываем, адрес — не в лог. После записи — письма «по разу и по состоянию»
(«created» + письмо текущего статуса, дубли гасит прежний `dedupe_key`).
"""

from __future__ import annotations

import logging
import uuid

import pytest
from django.db import connection

from apps.billing import webhooks
from apps.core.tests.test_ka_h4_refunds import _booking, _stay, _ticket
from apps.notifications.models import Notification
from apps.promotions.models import Customer
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

ACCOUNT = "acct_25e"
PAYER = "zahler@example.com"
KINDS = ("booking", "stay", "ticket")
#: вид → (metadata.kind, ключ id в metadata, префикс dedupe_key письма клиенту)
META = {
    "booking": ("booking_deposit", "booking_id", "booking"),
    "stay": ("stay_deposit", "booking_id", "stay"),
    "ticket": ("event_ticket", "ticket_id", "ticket"),
}
_MISSING = object()


@pytest.fixture(autouse=True)
def _tenant_urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture(autouse=True)
def biz():
    return TenantFactory(
        schema_name=connection.schema_name,
        stripe_connect_id=ACCOUNT,
        payments_enabled=True,
        owner_email="chef@example.com",
    )


@pytest.fixture(autouse=True)
def _no_stripe(monkeypatch):
    monkeypatch.setattr("apps.billing.connect.refund", lambda **kw: None)


def _make(kind, email=""):
    if kind == "ticket":
        from apps.events import services
        from apps.events.models import Event

        event = _ticket().event
        obj = services.book_ticket(Event.objects.get(pk=event.pk), name="Gast", email=email)
    else:
        obj = {"booking": _booking, "stay": _stay}[kind]()
        if email:
            Customer.objects.filter(pk=obj.customer_id).update(email=email)
    obj.refresh_from_db()
    Customer.objects.filter(pk=obj.customer_id).update(email=email)
    return obj


def _obj(kind, deal, *, status="paid", details=_MISSING, email=PAYER):
    meta_kind, id_key, _prefix = META[kind]
    obj = {
        "payment_intent": f"pi_{uuid.uuid4().hex[:8]}",
        "payment_status": status,
        "amount_total": 1000,
        "metadata": {
            "kind": meta_kind,
            "tenant_schema": connection.schema_name,
            id_key: str(deal.pk),
        },
    }
    if details is _MISSING:
        obj["customer_details"] = {"email": email, "name": "Zahler"}
    elif details is not None:
        obj["customer_details"] = details
    return obj


def _hook(kind, deal, event="checkout.session.completed", account=ACCOUNT, **kw):
    webhooks.handle_event(event, _obj(kind, deal, **kw), account=account)
    deal.refresh_from_db()
    return deal


def _email_of(deal):
    return Customer.objects.get(pk=deal.customer_id).email


def _customer_mails(kind, deal):
    prefix = META[kind][2]
    return Notification.objects.filter(
        dedupe_key__startswith=f"{prefix}:{deal.pk}:", dedupe_key__endswith=":customer"
    )


@pytest.mark.parametrize("kind", KINDS)
def test_paid_session_adopts_the_payer_email_and_mails_once(kind):
    deal = _make(kind)
    assert not _customer_mails(kind, deal).exists()
    _hook(kind, deal)
    assert _email_of(deal) == PAYER
    keys = set(_customer_mails(kind, deal).values_list("dedupe_key", flat=True))
    assert keys, "письмо клиенту после записи адреса"
    assert all(r == PAYER for r in _customer_mails(kind, deal).values_list("recipient", flat=True))
    _hook(kind, deal)  # повтор вебхука — второго письма нет
    assert set(_customer_mails(kind, deal).values_list("dedupe_key", flat=True)) == keys
    assert _customer_mails(kind, deal).count() == len(keys)


@pytest.mark.parametrize("kind", KINDS)
def test_email_from_the_form_wins_over_the_payer_email(kind):
    deal = _make(kind, email="form@example.com")
    _hook(kind, deal)
    assert _email_of(deal) == "form@example.com"


@pytest.mark.parametrize("kind", KINDS)
def test_unpaid_session_writes_nothing(kind):
    deal = _make(kind)
    _hook(kind, deal, status="unpaid")
    assert _email_of(deal) == ""
    assert not _customer_mails(kind, deal).exists()


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "details",
    [
        None,
        {"email": None},
        {"email": "kein-adresse"},
        {"email": "evil\r\n@example.com"},
        {"email": "a" * 250 + "@example.com"},
        {"email": ["x@example.com"]},
        "x@example.com",
    ],
)
def test_bad_payer_email_is_ignored_and_the_deal_still_paid(kind, details):
    deal = _make(kind)
    _hook(kind, deal, details=details)
    assert _email_of(deal) == ""
    assert deal.payment_state in ("paid", "deposit")


@pytest.mark.parametrize("kind", KINDS)
def test_foreign_account_writes_no_email(kind):
    deal = _make(kind)
    _hook(kind, deal, account="acct_evil")
    assert _email_of(deal) == ""


@pytest.mark.parametrize("kind", KINDS)
def test_deal_is_not_moved_to_another_customer(kind):
    other = Customer.objects.create(name="Andere", email=PAYER)
    deal = _make(kind)
    own = deal.customer_id
    _hook(kind, deal)
    assert deal.customer_id == own and deal.customer_id != other.pk
    assert _email_of(deal) == PAYER


@pytest.mark.parametrize("kind", KINDS)
def test_payer_email_never_reaches_the_logs(kind, caplog):
    caplog.set_level(logging.DEBUG)
    _hook(kind, _make(kind))
    _hook(kind, _make(kind), email="evil\r\n@example.com")
    assert PAYER not in caplog.text and "evil" not in caplog.text and "zahler" not in caplog.text


@pytest.mark.parametrize("kind", KINDS)
def test_cancelled_before_payment_gets_the_email_without_mails(kind):
    from apps.core import transactions

    deal = _make(kind)
    model = transactions.model_for(kind)
    transactions.sm_for(kind).apply(deal, model.STATUS_CANCELLED)
    _hook(kind, deal)
    assert _email_of(deal) == PAYER
    assert not _customer_mails(kind, deal).exists()


@pytest.mark.parametrize("kind", KINDS)
def test_unsubscribed_elsewhere_gets_the_flag_and_no_mails(kind):
    Customer.objects.create(name="Alt", email=PAYER, unsubscribed=True)
    deal = _make(kind)
    _hook(kind, deal)
    customer = Customer.objects.get(pk=deal.customer_id)
    assert customer.email == PAYER and customer.unsubscribed
    assert not _customer_mails(kind, deal).exists()


@pytest.mark.parametrize("kind", KINDS)
def test_mail_failure_after_adopting_is_healed_by_the_webhook_retry(kind, monkeypatch, caplog):
    """Ревью 25-B2 (silent MEDIUM): сбой письма не держит авто-confirm и вебхук (500 до отказа
    Stripe) — ERROR в лог; повтор вебхука догоняет письмо."""
    from apps.core import payment_holds

    deal = _make(kind)

    def boom(*a, **kw):
        raise RuntimeError("smtp down")

    real = payment_holds._enqueue_customer_mail
    monkeypatch.setattr(payment_holds, "_enqueue_customer_mail", boom)
    _hook(kind, deal)
    assert _email_of(deal) == PAYER
    assert any(r.levelname == "ERROR" for r in caplog.records)
    assert not _customer_mails(kind, deal).exists()
    monkeypatch.setattr(payment_holds, "_enqueue_customer_mail", real)
    _hook(kind, deal)
    assert _customer_mails(kind, deal).exists()


@pytest.mark.parametrize("kind", ("stay", "ticket"))
def test_confirmed_deal_gets_no_stale_created_mail(kind):
    """Ревью 25-B2 (django/silent MEDIUM): «по состоянию» — сделка уже подтверждена, «Anfrage
    erhalten» (created) после оплаты не уходит; только письмо текущего статуса."""
    deal = _make(kind)
    type(deal).objects.filter(pk=deal.pk).update(status="confirmed")
    deal.refresh_from_db()
    _hook(kind, deal)
    keys = list(_customer_mails(kind, deal).values_list("dedupe_key", flat=True))
    assert keys and not [k for k in keys if ":created" in k], keys


def test_deal_balance_mail_failure_does_not_block_the_ledger(monkeypatch, caplog):
    """Ревью 25-B2 HIGH (silent): сбой адреса/писем доплаты — до книги; платёж всё равно в книге."""
    from apps.booking.models import Booking
    from apps.core import payment_holds
    from apps.core.models import DealPayment

    deal = _make("booking")
    Booking.objects.filter(pk=deal.pk).update(price_cents=5000, deposit_cents=2000)

    def boom(*a, **kw):
        raise RuntimeError("db down")

    monkeypatch.setattr(payment_holds, "adopt_payer_email", boom)
    intent = f"pi_{uuid.uuid4().hex[:8]}"
    obj = {
        "payment_intent": intent,
        "payment_status": "paid",
        "amount_total": 3000,
        "customer_details": {"email": PAYER},
        "metadata": {
            "kind": "deal_balance",
            "tenant_schema": connection.schema_name,
            "deal_kind": "booking",
            "deal_id": str(deal.pk),
        },
    }
    webhooks.handle_event("checkout.session.completed", obj, account=ACCOUNT)
    assert DealPayment.objects.filter(stripe_payment_intent=intent).exists()
    assert any(r.levelname == "ERROR" for r in caplog.records)


@pytest.mark.parametrize("kind", KINDS)
def test_mails_go_out_inside_the_tenant_schema(kind, monkeypatch):
    """Грабля §1: `Notification` — TENANT; письмо из вебхука — внутри `schema_context`."""
    import importlib

    module = importlib.import_module(
        {"booking": "apps.booking", "stay": "apps.stays", "ticket": "apps.events"}[kind]
        + ".notifications"
    )
    seen = []
    real = module.notify

    def spy(*a, **kw):
        seen.append(connection.schema_name)
        return real(*a, **kw)

    monkeypatch.setattr(module, "notify", spy)
    _hook(kind, _make(kind))
    assert seen and set(seen) == {connection.schema_name}


def test_deal_balance_adopts_the_payer_email():
    """Доплата остатка (`deal_balance`) — то же правило: только пустой адрес своего аккаунта."""
    from apps.booking.models import Booking

    deal = _make("booking")
    Booking.objects.filter(pk=deal.pk).update(price_cents=5000, deposit_cents=2000)
    deal.refresh_from_db()
    obj = {
        "payment_intent": f"pi_{uuid.uuid4().hex[:8]}",
        "payment_status": "paid",
        "amount_total": 5000,
        "customer_details": {"email": PAYER},
        "metadata": {
            "kind": "deal_balance",
            "tenant_schema": connection.schema_name,
            "deal_kind": "booking",
            "deal_id": str(deal.pk),
        },
    }
    webhooks.handle_event("checkout.session.completed", dict(obj), account="acct_evil")
    assert _email_of(deal) == ""
    webhooks.handle_event("checkout.session.completed", dict(obj), account=ACCOUNT)
    assert _email_of(deal) == PAYER
    assert _customer_mails("booking", deal).exists()


def test_deal_balance_keeps_the_own_address():
    deal = _make("stay", email="form@example.com")
    obj = {
        "payment_intent": f"pi_{uuid.uuid4().hex[:8]}",
        "payment_status": "paid",
        "amount_total": 100,
        "customer_details": {"email": PAYER},
        "metadata": {
            "kind": "deal_balance",
            "tenant_schema": connection.schema_name,
            "deal_kind": "stay",
            "deal_id": str(deal.pk),
        },
    }
    webhooks.handle_event("checkout.session.completed", obj, account=ACCOUNT)
    assert _email_of(deal) == "form@example.com"


def test_order_keeps_its_names_from_the_core():
    """Заказ зовёт ядро (поведение байт-в-байт): одна реализация правила."""
    from apps.core import payment_holds
    from apps.orders import payments

    assert payments._clean_payer_email is payment_holds.clean_payer_email
    assert payments.PAYER_EMAIL_MAX == payment_holds.PAYER_EMAIL_MAX == 254


@pytest.mark.parametrize("email", ["", "  "])
def test_installments_without_email_are_refused_before_booking(email):
    """§3.1 п.8: рассрочка билета — e-mail обязателен (письма о сбое доли идут только на него)."""
    from apps.events.models import Ticket
    from apps.events.public_views import EVENT_INPUT_KEY
    from apps.events.tests.test_fb33_s21i_event_over import _book, _event

    event = _event(price_cents=50000, allow_installments=True)
    data = {"name": "Anna", "email": email, "quantity": "1", "pay_mode": "installments"}
    request, resp = _book(event, data)
    assert resp.status_code == 302
    assert not Ticket.objects.filter(event=event).exists()
    kept = request.session[EVENT_INPUT_KEY]["data"]
    assert kept["error"] == "Für die Ratenzahlung brauchen wir Ihre E-Mail-Adresse."
    assert "email" in kept["invalid"]


def test_ticket_without_installments_still_books_without_email():
    from apps.events.models import Ticket
    from apps.events.tests.test_fb33_s21i_event_over import _book, _event

    event = _event(price_cents=0, allow_installments=True)
    _book(event, {"name": "Anna", "email": "", "quantity": "1"})
    assert Ticket.objects.filter(event=event).exists()

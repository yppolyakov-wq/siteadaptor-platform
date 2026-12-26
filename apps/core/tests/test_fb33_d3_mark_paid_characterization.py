"""FB-33 D3 (стопка 20, S13-mark-paid): замок-характеризация вебхука оплаты «до == после».

Тело `mark_*_paid` записи, номера, билета сведено в один помощник, второй платёж заказа —
через него же (Л1: поведение вебхука НЕ меняется). Этот замок снят на коде ДО свода и
обязан остаться зелёным после: для каждого из четырёх видов один набор сценариев даёт те же
статус сделки, `payment_state`, главный intent, строки книги, письма (ключи дедупа), вызовы
возврата Stripe, записи выручки и возвращаемое значение.

FB-33 34b2: строка поздней оплаты отменённой сделки несёт `source="late"` (отметка «вернуть») —
в снимках изменилось только это поле.

Сеть: `connect.refund` подменён в каждом сценарии; Stripe не зовётся.
"""

import re
import uuid

import pytest
import stripe
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.core import payment_holds, refunds
from apps.core.models import DealPayment
from apps.core.tests.test_ka_h4_refunds import _booking, _stay, _ticket, _urlconf  # noqa: F401
from apps.finance.models import RevenueEntry
from apps.notifications.models import Notification
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

ACCOUNT = "acct_d3char"
KINDS = ("order", "booking", "stay", "ticket")
TABLE = {
    "order": "orders_order",
    "booking": "booking_booking",
    "stay": "stays_staybooking",
    "ticket": "events_ticket",
}


@pytest.fixture(autouse=True)
def biz():
    return TenantFactory(
        schema_name=connection.schema_name,
        stripe_connect_id=ACCOUNT,
        payments_enabled=True,
        orders_prepay=True,
        owner_email="chef@example.com",
    )


@pytest.fixture(autouse=True)
def _clean_cache():
    from django.core.cache import cache

    cache.clear()


class Stripe:
    """Подмена `connect.refund`: запись вызовов и выбранный исход."""

    def __init__(self):
        self.calls = []
        self.mode = "ok"

    def __call__(self, **kw):
        self.calls.append(kw)
        if self.mode == "declined":
            raise stripe.error.CardError("declined", None, "card_declined")
        if self.mode == "timeout":
            raise stripe.error.APIConnectionError("timeout")


@pytest.fixture
def fake_stripe(monkeypatch, advance_spy):
    fake = Stripe()
    fake.advance = advance_spy
    monkeypatch.setattr("apps.billing.connect.refund", fake)
    return fake


def _order(email=""):
    from apps.orders.tests.test_fb33_m2i71_abandoned import _order as make

    return make(hours_ago=1, email=email)


def _make(kind, *, deposit=False, email="gast@example.com"):
    if kind == "order":
        return _order(email=email)
    obj = {"booking": _booking, "stay": _stay, "ticket": _ticket}[kind]()
    model = type(obj)
    upd = {}
    if kind == "booking":
        upd = {"price_cents": 5000, "deposit_cents": 2000 if deposit else 0}
    elif kind == "stay":
        upd = {"deposit_cents": 3000 if deposit else 0}
    elif kind == "ticket" and deposit:
        upd = {"deposit_cents": 1000}
    if upd:
        model.objects.filter(pk=obj.pk).update(**upd)
    obj.refresh_from_db()
    return obj


def _call(kind, deal_id, intent, *, amount=None, payer_email=None, schema=None):
    from apps.booking.payments import mark_deposit_paid
    from apps.events.payments import mark_ticket_paid
    from apps.orders.payments import mark_order_paid
    from apps.stays.payments import mark_stay_paid

    kw = {"tenant_schema": connection.schema_name if schema is None else schema}
    kw["payment_intent"] = intent
    if amount is not None:
        kw["amount_cents"] = amount
    if payer_email is not None:  # FB-33 25e: адрес плательщика — у всех четырёх видов
        kw["payer_email"] = payer_email
    if kind == "order":
        return mark_order_paid(order_id=deal_id, **kw)
    if kind == "booking":
        return mark_deposit_paid(booking_id=deal_id, **kw)
    if kind == "stay":
        return mark_stay_paid(booking_id=deal_id, **kw)
    return mark_ticket_paid(ticket_id=deal_id, **kw)


INTENTS = ("pi_main", "pi_late", "pi_second", "pi_online")


def _norm(text, obj, kind=""):
    text = str(text)
    if kind:  # ключи возврата и писем — хеш от (схема, сделка, платёж): по платежу
        for intent in INTENTS:
            text = text.replace(refunds.duplicate_key(kind, obj.pk, intent), f"<key:{intent}>")
    text = re.sub(rf"(?<![0-9a-f]){re.escape(str(obj.pk))}(?![0-9a-f])", "<pk>", text)
    text = text.replace(connection.schema_name, "<schema>")
    return re.sub(r"\d{12}$", "<ts>", text)


@pytest.fixture(autouse=True)
def advance_spy(monkeypatch):
    """Синк предоплаты (B2-8b) после оплаты — вызовы по виду."""
    from apps.finance import advance

    calls = []
    real = advance.sync_advance_paid

    def spy(kind, obj, *a, **kw):
        calls.append(kind)
        return real(kind, obj, *a, **kw)

    monkeypatch.setattr(advance, "sync_advance_paid", spy)
    return calls


class Recorder:
    """Снимок сделки и всего, что вебхук оставил после себя (дельта с момента `start`)."""

    def __init__(self, kind, obj, fake):
        self.kind, self.obj, self.fake = kind, obj, fake
        self.advance = fake.advance
        self.start()

    def start(self):
        self.mails0 = set(Notification.objects.values_list("pk", flat=True))
        self.rev0 = set(RevenueEntry.objects.values_list("pk", flat=True))
        self.calls0 = len(self.fake.calls)
        self.advance0 = len(self.advance)

    def snap(self, result):
        obj = type(self.obj).objects.get(pk=self.obj.pk)
        rows = sorted(
            (
                r.stripe_payment_intent,
                r.amount_cents,
                r.refunded_cents,
                r.source,
                r.purpose,
                r.method,
            )
            for r in DealPayment.objects.filter(deal_kind=self.kind, deal_id=obj.pk)
        )
        mails = sorted(
            (_norm(n.dedupe_key, obj, self.kind), n.type)
            for n in Notification.objects.exclude(pk__in=self.mails0)
        )
        revenue = sorted(
            (r.source, _norm(r.source_ref, obj), str(r.amount))
            for r in RevenueEntry.objects.exclude(pk__in=self.rev0)
        )
        calls = [
            (
                c.get("payment_intent"),
                c.get("amount_cents"),
                _norm(c.get("idempotency_key"), obj, self.kind),
            )
            for c in self.fake.calls[self.calls0 :]
        ]
        return {
            "result": result,
            "status": obj.status,
            "payment_state": obj.payment_state,
            "intent": obj.stripe_payment_intent,
            "due_cleared": getattr(obj, "payment_due_at", None) is None,
            "rows": rows,
            "mails": mails,
            "revenue": revenue,
            "refunds": calls,
            "advance_sync": self.advance[self.advance0 :],
        }


def _cancel(kind, obj):
    type(obj).objects.filter(pk=obj.pk).update(status="cancelled")
    obj.refresh_from_db()


def _pay(rec, intent, **kw):
    return _call(rec.kind, str(rec.obj.pk), intent, **kw)


# --- сценарии: каждый возвращает снимок последнего вызова -----------------------------


def sc_first(kind, fake):
    """Первый платёж обычной сделки (+ авто-подтверждение)."""
    rec = Recorder(kind, _make(kind), fake)
    return rec.snap(_pay(rec, "pi_main"))


def sc_repeat(kind, fake):
    """Повтор того же события: без второй строки книги, письма, возврата."""
    rec = Recorder(kind, _make(kind), fake)
    _pay(rec, "pi_main")
    rec.start()
    return rec.snap(_pay(rec, "pi_main"))


def sc_deposit(kind, fake):
    """Частичная сумма: Anzahlung меньше итога (у заказа аванса нет — первый платёж)."""
    rec = Recorder(kind, _make(kind, deposit=True), fake)
    return rec.snap(_pay(rec, "pi_main"))


def sc_manual_confirm(kind, fake):
    """Ресурс/юнит/событие требуют ручного подтверждения: оплата не подтверждает."""
    obj = _make(kind)
    if kind == "booking":
        type(obj.resource).objects.filter(pk=obj.resource_id).update(require_manual_confirm=True)
    elif kind == "stay":
        type(obj.unit).objects.filter(pk=obj.unit_id).update(require_manual_confirm=True)
    elif kind == "ticket":
        type(obj.event).objects.filter(pk=obj.event_id).update(require_manual_confirm=True)
    obj.refresh_from_db()
    rec = Recorder(kind, obj, fake)
    return rec.snap(_pay(rec, "pi_main"))


def sc_late(kind, fake):
    """Платёж по отменённой сделке — сразу назад (`settle_late_safely`)."""
    obj = _make(kind)
    _cancel(kind, obj)
    rec = Recorder(kind, obj, fake)
    return rec.snap(_pay(rec, "pi_late"))


def sc_late_repeat(kind, fake):
    obj = _make(kind)
    _cancel(kind, obj)
    rec = Recorder(kind, obj, fake)
    _pay(rec, "pi_late")
    rec.start()
    return rec.snap(_pay(rec, "pi_late"))


def sc_late_declined(kind, fake):
    """Возврат поздней оплаты отклонён Stripe: откат состояния, письмо владельцу."""
    obj = _make(kind)
    _cancel(kind, obj)
    fake.mode = "declined"
    rec = Recorder(kind, obj, fake)
    return rec.snap(_pay(rec, "pi_late"))


def sc_late_crash(kind, fake, monkeypatch):
    """Код возврата упал — вебхук не падает, письмо владельцу."""

    def boom(*a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(payment_holds, "settle_late_payment", boom)
    obj = _make(kind)
    _cancel(kind, obj)
    rec = Recorder(kind, obj, fake)
    return rec.snap(_pay(rec, "pi_late"))


def sc_second(kind, fake):
    """Второй intent к оплаченной неотменённой сделке — строкой и сразу назад."""
    rec = Recorder(kind, _make(kind), fake)
    _pay(rec, "pi_main")
    rec.start()
    return rec.snap(_pay(rec, "pi_second", amount=777))


def sc_second_no_amount(kind, fake):
    rec = Recorder(kind, _make(kind), fake)
    _pay(rec, "pi_main")
    rec.start()
    return rec.snap(_pay(rec, "pi_second"))


def sc_second_repeat(kind, fake):
    rec = Recorder(kind, _make(kind), fake)
    _pay(rec, "pi_main")
    _pay(rec, "pi_second", amount=777)
    rec.start()
    return rec.snap(_pay(rec, "pi_second", amount=777))


def sc_second_declined(kind, fake):
    rec = Recorder(kind, _make(kind), fake)
    _pay(rec, "pi_main")
    fake.mode = "declined"
    rec.start()
    return rec.snap(_pay(rec, "pi_second", amount=777))


def sc_second_timeout(kind, fake):
    rec = Recorder(kind, _make(kind), fake)
    _pay(rec, "pi_main")
    fake.mode = "timeout"
    rec.start()
    return rec.snap(_pay(rec, "pi_second", amount=777))


def sc_second_after_refunded_cancel(kind, fake, biz):
    """Отменена с возвратом (refunded), потом ещё платёж — назад только он."""
    rec = Recorder(kind, _make(kind), fake)
    _pay(rec, "pi_main")
    _cancel(kind, rec.obj)
    refunds.refund_payment(kind, rec.obj, biz)
    rec.start()
    return rec.snap(_pay(rec, "pi_late", amount=500))


def sc_cash_then_online(kind, fake):
    """«Касса, потом онлайн»: главного intent нет — этот платёж становится главным."""
    obj = _make(kind)
    model = type(obj)
    model.objects.filter(pk=obj.pk).update(payment_state=model.PAYMENT_PAID)
    obj.refresh_from_db()
    rec = Recorder(kind, obj, fake)
    return rec.snap(_pay(rec, "pi_online"))


def sc_not_found(kind, fake):
    rec = Recorder(kind, _make(kind), fake)
    return {
        "missing": _call(kind, str(uuid.uuid4()), "pi_x"),
        "bad_id": _call(kind, "not-an-id", "pi_x"),
        "no_schema": _call(kind, str(rec.obj.pk), "pi_x", schema=""),
        "no_id": _call(kind, "", "pi_x"),
        "after": rec.snap(None),
    }


SCENARIOS = {
    "first": sc_first,
    "repeat": sc_repeat,
    "deposit": sc_deposit,
    "manual_confirm": sc_manual_confirm,
    "late": sc_late,
    "late_repeat": sc_late_repeat,
    "late_declined": sc_late_declined,
    "late_crash": sc_late_crash,
    "second": sc_second,
    "second_no_amount": sc_second_no_amount,
    "second_repeat": sc_second_repeat,
    "second_declined": sc_second_declined,
    "second_timeout": sc_second_timeout,
    "second_after_refunded_cancel": sc_second_after_refunded_cancel,
    "cash_then_online": sc_cash_then_online,
    "not_found": sc_not_found,
}


def _run(name, kind, fake, monkeypatch, biz):
    fn = SCENARIOS[name]
    args = fn.__code__.co_varnames[: fn.__code__.co_argcount]
    extra = {"monkeypatch": monkeypatch, "biz": biz}
    return fn(kind, fake, *(extra[a] for a in args[2:]))


#: Снято на коде ДО свода (D2, 9ab0551) — не править под новый код (Л1).
EXPECTED = {
    ("order", "first"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [("pi_main", 1000, 0, "webhook", "full", "stripe")],
        "mails": [("order:<pk>:confirmed:customer", "order_confirmed")],
        "revenue": [],
        "refunds": [],
        "advance_sync": [],
    },
    ("order", "repeat"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [("pi_main", 1000, 0, "webhook", "full", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": [],
    },
    ("order", "deposit"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [("pi_main", 1000, 0, "webhook", "full", "stripe")],
        "mails": [("order:<pk>:confirmed:customer", "order_confirmed")],
        "revenue": [],
        "refunds": [],
        "advance_sync": [],
    },
    ("order", "manual_confirm"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [("pi_main", 1000, 0, "webhook", "full", "stripe")],
        "mails": [("order:<pk>:confirmed:customer", "order_confirmed")],
        "revenue": [],
        "refunds": [],
        "advance_sync": [],
    },
    ("order", "late"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "refunded",
        "intent": "pi_late",
        "due_cleared": True,
        "rows": [("pi_late", 1000, 1000, "late", "full", "stripe")],
        "mails": [("order:<pk>:late_refunded:owner", "order_late_refunded_owner")],  # 25d
        "revenue": [],
        "refunds": [("pi_late", None, "refund:<key:pi_late>")],
        "advance_sync": [],
    },
    ("order", "late_repeat"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "refunded",
        "intent": "pi_late",
        "due_cleared": True,
        "rows": [("pi_late", 1000, 1000, "late", "full", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": [],
    },
    ("order", "late_declined"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "paid",
        "intent": "pi_late",
        "due_cleared": True,
        "rows": [("pi_late", 1000, 0, "late", "full", "stripe")],
        "mails": [("refund-failed:<schema>:order:<pk>:cancel:0:<ts>", "refund_failed_owner")],
        "revenue": [],
        "refunds": [("pi_late", None, "refund:<key:pi_late>")],
        "advance_sync": [],
    },
    ("order", "late_crash"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "paid",
        "intent": "pi_late",
        "due_cleared": True,
        "rows": [("pi_late", 1000, 0, "late", "full", "stripe")],
        "mails": [
            ("refund-failed:<schema>:order:<pk>:cancel:late-<key:pi_late>", "refund_failed_owner")
        ],
        "revenue": [],
        "refunds": [],
        "advance_sync": [],
    },
    ("order", "second"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 1000, 0, "webhook", "full", "stripe"),
            ("pi_second", 777, 777, "extra", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [("pi_second", None, "refund:<key:pi_second>")],
        "advance_sync": [],
    },
    ("order", "second_no_amount"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 1000, 0, "webhook", "full", "stripe"),
            ("pi_second", 1000, 1000, "extra", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [("pi_second", None, "refund:<key:pi_second>")],
        "advance_sync": [],
    },
    ("order", "second_repeat"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 1000, 0, "webhook", "full", "stripe"),
            ("pi_second", 777, 777, "extra", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": [],
    },
    ("order", "second_declined"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 1000, 0, "webhook", "full", "stripe"),
            ("pi_second", 777, 0, "extra", "full", "stripe"),
        ],
        "mails": [
            ("refund-failed:<schema>:order:<pk>:duplicate:<key:pi_second>", "refund_failed_owner")
        ],
        "revenue": [],
        "refunds": [("pi_second", None, "refund:<key:pi_second>")],
        "advance_sync": [],
    },
    ("order", "second_timeout"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 1000, 0, "webhook", "full", "stripe"),
            ("pi_second", 777, 0, "extra", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [("pi_second", None, "refund:<key:pi_second>")],
        "advance_sync": [],
    },
    ("order", "second_after_refunded_cancel"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "refunded",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_late", 1000, 1000, "late", "full", "stripe"),
            ("pi_main", 1000, 1000, "webhook", "full", "stripe"),
        ],
        "mails": [("order:<pk>:late_refunded:owner", "order_late_refunded_owner")],  # 25d
        "revenue": [],
        "refunds": [("pi_late", None, "refund:<key:pi_late>")],
        "advance_sync": [],
    },
    ("order", "cash_then_online"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_online",
        "due_cleared": True,
        "rows": [
            ("", 1000, 0, "legacy", "opening", "stripe"),
            ("pi_online", 1000, 0, "webhook", "full", "stripe"),
        ],
        "mails": [("order:<pk>:confirmed:customer", "order_confirmed")],
        "revenue": [],
        "refunds": [],
        "advance_sync": [],
    },
    ("order", "not_found"): {
        "missing": False,
        "bad_id": False,
        "no_schema": False,
        "no_id": False,
        "after": {
            "result": None,
            "status": "new",
            "payment_state": "unpaid",
            "intent": "",
            "due_cleared": True,
            "rows": [],
            "mails": [],
            "revenue": [],
            "refunds": [],
            "advance_sync": [],
        },
    },
    ("booking", "first"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [("pi_main", 5000, 0, "webhook", "full", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": ["booking"],
    },
    ("booking", "repeat"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [("pi_main", 5000, 0, "webhook", "full", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": ["booking"],
    },
    ("booking", "deposit"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "deposit",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [("pi_main", 2000, 0, "webhook", "deposit", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": ["booking"],
    },
    ("booking", "manual_confirm"): {
        "result": True,
        "status": "pending",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [("pi_main", 5000, 0, "webhook", "full", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": ["booking"],
    },
    ("booking", "late"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "refunded",
        "intent": "pi_late",
        "due_cleared": True,
        "rows": [("pi_late", 5000, 5000, "late", "full", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [("pi_late", None, "refund:<key:pi_late>")],
        "advance_sync": ["booking"],
    },
    ("booking", "late_repeat"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "refunded",
        "intent": "pi_late",
        "due_cleared": True,
        "rows": [("pi_late", 5000, 5000, "late", "full", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": ["booking"],
    },
    ("booking", "late_declined"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "paid",
        "intent": "pi_late",
        "due_cleared": True,
        "rows": [("pi_late", 5000, 0, "late", "full", "stripe")],
        "mails": [("refund-failed:<schema>:booking:<pk>:cancel:0:<ts>", "refund_failed_owner")],
        "revenue": [],
        "refunds": [("pi_late", None, "refund:<key:pi_late>")],
        "advance_sync": ["booking"],
    },
    ("booking", "late_crash"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "paid",
        "intent": "pi_late",
        "due_cleared": True,
        "rows": [("pi_late", 5000, 0, "late", "full", "stripe")],
        "mails": [
            ("refund-failed:<schema>:booking:<pk>:cancel:late-<key:pi_late>", "refund_failed_owner")
        ],
        "revenue": [],
        "refunds": [],
        "advance_sync": ["booking"],
    },
    ("booking", "second"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 5000, 0, "webhook", "full", "stripe"),
            ("pi_second", 777, 777, "extra", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [("pi_second", None, "refund:<key:pi_second>")],
        "advance_sync": ["booking"],
    },
    ("booking", "second_no_amount"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 5000, 0, "webhook", "full", "stripe"),
            ("pi_second", 5000, 5000, "extra", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [("pi_second", None, "refund:<key:pi_second>")],
        "advance_sync": ["booking"],
    },
    ("booking", "second_repeat"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 5000, 0, "webhook", "full", "stripe"),
            ("pi_second", 777, 777, "extra", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": ["booking"],
    },
    ("booking", "second_declined"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 5000, 0, "webhook", "full", "stripe"),
            ("pi_second", 777, 0, "extra", "full", "stripe"),
        ],
        "mails": [
            ("refund-failed:<schema>:booking:<pk>:duplicate:<key:pi_second>", "refund_failed_owner")
        ],
        "revenue": [],
        "refunds": [("pi_second", None, "refund:<key:pi_second>")],
        "advance_sync": ["booking"],
    },
    ("booking", "second_timeout"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 5000, 0, "webhook", "full", "stripe"),
            ("pi_second", 777, 0, "extra", "full", "stripe"),
        ],
        "mails": [
            ("refund-failed:<schema>:booking:<pk>:duplicate:<key:pi_second>", "refund_failed_owner")
        ],
        "revenue": [],
        "refunds": [("pi_second", None, "refund:<key:pi_second>")],
        "advance_sync": ["booking"],
    },
    ("booking", "second_after_refunded_cancel"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "refunded",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_late", 500, 500, "extra", "full", "stripe"),
            ("pi_main", 5000, 5000, "webhook", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [("pi_late", None, "refund:<key:pi_late>")],
        "advance_sync": ["booking"],
    },
    ("booking", "cash_then_online"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_online",
        "due_cleared": True,
        "rows": [
            ("", 5000, 0, "legacy", "opening", ""),
            ("pi_online", 5000, 0, "webhook", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": ["booking"],
    },
    ("booking", "not_found"): {
        "missing": False,
        "bad_id": False,
        "no_schema": False,
        "no_id": False,
        "after": {
            "result": None,
            "status": "pending",
            "payment_state": "none",
            "intent": "",
            "due_cleared": True,
            "rows": [],
            "mails": [],
            "revenue": [],
            "refunds": [],
            "advance_sync": [],
        },
    },
    ("stay", "first"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [("pi_main", 16000, 0, "webhook", "full", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": ["stay"],
    },
    ("stay", "repeat"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [("pi_main", 16000, 0, "webhook", "full", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": ["stay"],
    },
    ("stay", "deposit"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "deposit",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [("pi_main", 3000, 0, "webhook", "deposit", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": ["stay"],
    },
    ("stay", "manual_confirm"): {
        "result": True,
        "status": "pending",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [("pi_main", 16000, 0, "webhook", "full", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": ["stay"],
    },
    ("stay", "late"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "refunded",
        "intent": "pi_late",
        "due_cleared": True,
        "rows": [("pi_late", 16000, 16000, "late", "full", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [("pi_late", None, "refund:<key:pi_late>")],
        "advance_sync": ["stay"],
    },
    ("stay", "late_repeat"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "refunded",
        "intent": "pi_late",
        "due_cleared": True,
        "rows": [("pi_late", 16000, 16000, "late", "full", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": ["stay"],
    },
    ("stay", "late_declined"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "paid",
        "intent": "pi_late",
        "due_cleared": True,
        "rows": [("pi_late", 16000, 0, "late", "full", "stripe")],
        "mails": [("refund-failed:<schema>:stay:<pk>:cancel:0:<ts>", "refund_failed_owner")],
        "revenue": [],
        "refunds": [("pi_late", None, "refund:<key:pi_late>")],
        "advance_sync": ["stay"],
    },
    ("stay", "late_crash"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "paid",
        "intent": "pi_late",
        "due_cleared": True,
        "rows": [("pi_late", 16000, 0, "late", "full", "stripe")],
        "mails": [
            ("refund-failed:<schema>:stay:<pk>:cancel:late-<key:pi_late>", "refund_failed_owner")
        ],
        "revenue": [],
        "refunds": [],
        "advance_sync": ["stay"],
    },
    ("stay", "second"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 16000, 0, "webhook", "full", "stripe"),
            ("pi_second", 777, 777, "extra", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [("pi_second", None, "refund:<key:pi_second>")],
        "advance_sync": ["stay"],
    },
    ("stay", "second_no_amount"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 16000, 0, "webhook", "full", "stripe"),
            ("pi_second", 16000, 16000, "extra", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [("pi_second", None, "refund:<key:pi_second>")],
        "advance_sync": ["stay"],
    },
    ("stay", "second_repeat"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 16000, 0, "webhook", "full", "stripe"),
            ("pi_second", 777, 777, "extra", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": ["stay"],
    },
    ("stay", "second_declined"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 16000, 0, "webhook", "full", "stripe"),
            ("pi_second", 777, 0, "extra", "full", "stripe"),
        ],
        "mails": [
            ("refund-failed:<schema>:stay:<pk>:duplicate:<key:pi_second>", "refund_failed_owner")
        ],
        "revenue": [],
        "refunds": [("pi_second", None, "refund:<key:pi_second>")],
        "advance_sync": ["stay"],
    },
    ("stay", "second_timeout"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 16000, 0, "webhook", "full", "stripe"),
            ("pi_second", 777, 0, "extra", "full", "stripe"),
        ],
        "mails": [
            ("refund-failed:<schema>:stay:<pk>:duplicate:<key:pi_second>", "refund_failed_owner")
        ],
        "revenue": [],
        "refunds": [("pi_second", None, "refund:<key:pi_second>")],
        "advance_sync": ["stay"],
    },
    ("stay", "second_after_refunded_cancel"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "refunded",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_late", 500, 500, "extra", "full", "stripe"),
            ("pi_main", 16000, 16000, "webhook", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [("pi_late", None, "refund:<key:pi_late>")],
        "advance_sync": ["stay"],
    },
    ("stay", "cash_then_online"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_online",
        "due_cleared": True,
        "rows": [
            ("", 16000, 0, "legacy", "opening", ""),
            ("pi_online", 16000, 0, "webhook", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": ["stay"],
    },
    ("stay", "not_found"): {
        "missing": False,
        "bad_id": False,
        "no_schema": False,
        "no_id": False,
        "after": {
            "result": None,
            "status": "pending",
            "payment_state": "none",
            "intent": "",
            "due_cleared": True,
            "rows": [],
            "mails": [],
            "revenue": [],
            "refunds": [],
            "advance_sync": [],
        },
    },
    ("ticket", "first"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [("pi_main", 5000, 0, "webhook", "full", "stripe")],
        "mails": [("ticket:<pk>:confirmed:customer", "ticket_confirmed")],
        "revenue": [("event", "<pk>", "50.00")],
        "refunds": [],
        "advance_sync": [],
    },
    ("ticket", "repeat"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [("pi_main", 5000, 0, "webhook", "full", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": [],
    },
    ("ticket", "deposit"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "deposit",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [("pi_main", 1000, 0, "webhook", "deposit", "stripe")],
        "mails": [("ticket:<pk>:confirmed:customer", "ticket_confirmed")],
        "revenue": [("event", "<pk>", "50.00")],
        "refunds": [],
        "advance_sync": [],
    },
    ("ticket", "manual_confirm"): {
        "result": True,
        "status": "pending",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [("pi_main", 5000, 0, "webhook", "full", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": [],
    },
    ("ticket", "late"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "refunded",
        "intent": "pi_late",
        "due_cleared": True,
        "rows": [("pi_late", 5000, 5000, "late", "full", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [("pi_late", None, "refund:<key:pi_late>")],
        "advance_sync": [],
    },
    ("ticket", "late_repeat"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "refunded",
        "intent": "pi_late",
        "due_cleared": True,
        "rows": [("pi_late", 5000, 5000, "late", "full", "stripe")],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": [],
    },
    ("ticket", "late_declined"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "paid",
        "intent": "pi_late",
        "due_cleared": True,
        "rows": [("pi_late", 5000, 0, "late", "full", "stripe")],
        "mails": [("refund-failed:<schema>:ticket:<pk>:cancel:0:<ts>", "refund_failed_owner")],
        "revenue": [],
        "refunds": [("pi_late", None, "refund:<key:pi_late>")],
        "advance_sync": [],
    },
    ("ticket", "late_crash"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "paid",
        "intent": "pi_late",
        "due_cleared": True,
        "rows": [("pi_late", 5000, 0, "late", "full", "stripe")],
        "mails": [
            ("refund-failed:<schema>:ticket:<pk>:cancel:late-<key:pi_late>", "refund_failed_owner")
        ],
        "revenue": [],
        "refunds": [],
        "advance_sync": [],
    },
    ("ticket", "second"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 5000, 0, "webhook", "full", "stripe"),
            ("pi_second", 777, 777, "extra", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [("pi_second", None, "refund:<key:pi_second>")],
        "advance_sync": [],
    },
    ("ticket", "second_no_amount"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 5000, 0, "webhook", "full", "stripe"),
            ("pi_second", 5000, 5000, "extra", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [("pi_second", None, "refund:<key:pi_second>")],
        "advance_sync": [],
    },
    ("ticket", "second_repeat"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 5000, 0, "webhook", "full", "stripe"),
            ("pi_second", 777, 777, "extra", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [],
        "advance_sync": [],
    },
    ("ticket", "second_declined"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 5000, 0, "webhook", "full", "stripe"),
            ("pi_second", 777, 0, "extra", "full", "stripe"),
        ],
        "mails": [
            ("refund-failed:<schema>:ticket:<pk>:duplicate:<key:pi_second>", "refund_failed_owner")
        ],
        "revenue": [],
        "refunds": [("pi_second", None, "refund:<key:pi_second>")],
        "advance_sync": [],
    },
    ("ticket", "second_timeout"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_main", 5000, 0, "webhook", "full", "stripe"),
            ("pi_second", 777, 0, "extra", "full", "stripe"),
        ],
        "mails": [
            ("refund-failed:<schema>:ticket:<pk>:duplicate:<key:pi_second>", "refund_failed_owner")
        ],
        "revenue": [],
        "refunds": [("pi_second", None, "refund:<key:pi_second>")],
        "advance_sync": [],
    },
    ("ticket", "second_after_refunded_cancel"): {
        "result": True,
        "status": "cancelled",
        "payment_state": "refunded",
        "intent": "pi_main",
        "due_cleared": True,
        "rows": [
            ("pi_late", 500, 500, "extra", "full", "stripe"),
            ("pi_main", 5000, 5000, "webhook", "full", "stripe"),
        ],
        "mails": [],
        "revenue": [],
        "refunds": [("pi_late", None, "refund:<key:pi_late>")],
        "advance_sync": [],
    },
    ("ticket", "cash_then_online"): {
        "result": True,
        "status": "confirmed",
        "payment_state": "paid",
        "intent": "pi_online",
        "due_cleared": True,
        "rows": [
            ("", 5000, 0, "legacy", "opening", ""),
            ("pi_online", 5000, 0, "webhook", "full", "stripe"),
        ],
        "mails": [("ticket:<pk>:confirmed:customer", "ticket_confirmed")],
        "revenue": [("event", "<pk>", "50.00")],
        "refunds": [],
        "advance_sync": [],
    },
    ("ticket", "not_found"): {
        "missing": False,
        "bad_id": False,
        "no_schema": False,
        "no_id": False,
        "after": {
            "result": None,
            "status": "pending",
            "payment_state": "none",
            "intent": "",
            "due_cleared": True,
            "rows": [],
            "mails": [],
            "revenue": [],
            "refunds": [],
            "advance_sync": [],
        },
    },
}


@pytest.mark.parametrize("name", list(SCENARIOS))
@pytest.mark.parametrize("kind", KINDS)
def test_mark_paid_before_equals_after(kind, name, fake_stripe, monkeypatch, biz):
    got = _run(name, kind, fake_stripe, monkeypatch, biz)
    assert got == EXPECTED[(kind, name)]


@pytest.mark.parametrize("kind", KINDS)
def test_mark_paid_locks_deal_row_first(kind, fake_stripe):
    """Гонка двух вебхуков: первая блокировка — строка самой сделки (у записи, номера,
    билета — `FOR UPDATE OF` без связанных строк)."""
    obj = _make(kind)
    with CaptureQueriesContext(connection) as ctx:
        _call(kind, str(obj.pk), "pi_main")
    locks = [q["sql"] for q in ctx.captured_queries if "FOR UPDATE" in q["sql"]]
    assert locks and TABLE[kind] in locks[0]
    if kind != "order":
        assert " OF " in locks[0]

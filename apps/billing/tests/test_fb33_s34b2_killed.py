"""FB-33 34b2: повтор события Stripe доделывает начатое, а не пропускает.

После 34b повтор убитого события доходит до обработчика; здесь — что обработчик его переживает.
Стенд — `killed_process`: процесс умирает перед КАЖДОЙ записью в базу и перед каждым возвратом в
Stripe, событие приходит снова, итог обязан быть тем же, что без сбоя, — полный и один.
"""

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import connection

from apps.billing.tests.killed_process import ACCOUNT, Refunds, deliver, event
from apps.core.models import DealPayment
from apps.finance.models import RevenueEntry
from apps.notifications.models import Notification
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db(transaction=True)

#: Больше шагов ни у одного обработчика нет; столько — значит, стенд зациклился.
MAX_STEPS = 80


@pytest.fixture(autouse=True)
def _env(settings, monkeypatch):
    from django.core.cache import cache

    settings.ROOT_URLCONF = "config.urls_tenant"
    cache.clear()
    TenantFactory(
        schema_name=connection.schema_name,
        stripe_connect_id=ACCOUNT,
        payments_enabled=True,
        orders_prepay=True,
        owner_email="chef@example.com",
    )
    monkeypatch.setattr(
        "apps.billing.connect.mandate_from_payment_intent", lambda **kw: ("cus_1", "pm_1")
    )
    monkeypatch.setattr("apps.notifications.services._enqueue", lambda *a, **kw: True)
    yield
    ContentType.objects.clear_cache()


@pytest.fixture
def refunds(monkeypatch):
    fake = Refunds()
    monkeypatch.setattr("apps.billing.connect.refund", fake)
    return fake


# --- сделки ---------------------------------------------------------------------------------


def _order():
    from apps.orders.tests.test_fb33_m2i71_abandoned import _order as make

    order = make(hours_ago=1, email="gast@example.com")
    return order, event("order_payment", "order_id", order.pk, amount=1000)


def _booking():
    from apps.core.tests.test_ka_h4_refunds import _booking as make

    obj = make()
    type(obj).objects.filter(pk=obj.pk).update(price_cents=5000, deposit_cents=2000)
    return obj, event("booking_deposit", "booking_id", obj.pk, amount=2000)


def _stay():
    from apps.core.tests.test_ka_h4_refunds import _stay as make

    obj = make()
    type(obj).objects.filter(pk=obj.pk).update(deposit_cents=3000)
    return obj, event("stay_deposit", "booking_id", obj.pk, amount=3000)


def _ticket():
    from apps.core.tests.test_ka_h4_refunds import _ticket as make

    obj = make()
    return obj, event("event_ticket", "ticket_id", obj.pk)


def _installment():
    from apps.events.services import book_ticket
    from apps.events.tests.test_installment_payment import _event

    obj = book_ticket(_event(), name="A", email="gast@example.com")
    return obj, event("event_installment", "ticket_id", obj.pk, amount=50000)


def _job():
    from decimal import Decimal

    from apps.jobs import services
    from apps.jobs.models import Job

    job = services.create_job(title="Bad", name="Kunde", email="gast@example.com")
    rows = [{"text": "Arbeit", "qty": 1, "unit_price": "200.00"}]
    services.set_lines(job, rows, vat_rate=Decimal("19"))
    Job.objects.filter(pk=job.pk).update(status=Job.STATUS_QUOTED, deposit_cents=5000)
    return job, event("job_deposit", "job_id", job.pk)


def _balance():
    obj, first = _stay()
    assert deliver(first)
    return obj, event("deal_balance", "deal_id", obj.pk, amount=13000, deal_kind="stay")


def _gift():
    from apps.loyalty.gift import create_gift_voucher

    gift = create_gift_voucher(buyer_name="G", buyer_email="gast@example.com", amount_cents=5000)
    return gift, event("gift_voucher", "gift_id", gift.pk)


def _pass():
    from apps.booking.models import PassPlan

    plan = PassPlan.objects.create(label="10er Yoga", credits=10, price_cents=9900)
    return plan, event(
        "pass_purchase", "plan_id", plan.pk, amount=9900, name="Yogi", email="gast@example.com"
    )


MAKERS = {
    "order": _order,
    "booking": _booking,
    "stay": _stay,
    "ticket": _ticket,
    "installment": _installment,
    "job": _job,
    "balance": _balance,
    "gift": _gift,
    "pass": _pass,
}
#: Сделка отменена до оплаты — деньги обязаны вернуться.
LATE = ("order", "booking", "stay", "ticket", "installment")


# --- снимок ---------------------------------------------------------------------------------


class Snap:
    def __init__(self, obj, refunds):
        self.obj, self.refunds = obj, refunds
        self.mails = set(Notification.objects.values_list("pk", flat=True))
        self.revenue = set(RevenueEntry.objects.values_list("pk", flat=True))
        self.returned = len(refunds.returned)

    def take(self):
        from apps.booking.models import Pass, PassPlan
        from apps.events.models import InstallmentCharge

        obj = type(self.obj).objects.get(pk=self.obj.pk)
        out = {
            name: getattr(obj, name)
            for name in ("status", "payment_state", "payment_due_at")
            if hasattr(obj, name)
        }
        out["accepted"] = bool(getattr(obj, "accepted_at", None))
        out["rows"] = sorted(
            DealPayment.objects.filter(deal_id=obj.pk).values_list(
                "amount_cents", "refunded_cents", "purpose"
            )
        )
        out["charges"] = list(
            InstallmentCharge.objects.filter(plan__ticket_id=obj.pk)
            .order_by("sequence")
            .values_list("sequence", "amount_cents", "status", "last_error")
        )
        if isinstance(obj, PassPlan):
            out["cards"] = Pass.objects.filter(label=obj.label, customer__email="gast@example.com")
            out["cards"] = out["cards"].count()
        out["mails"] = sorted(
            Notification.objects.exclude(pk__in=self.mails).values_list("type", flat=True)
        )
        out["revenue"] = sorted(
            RevenueEntry.objects.exclude(pk__in=self.revenue).values_list("source", "amount")
        )
        out["returned"] = len(self.refunds.returned) - self.returned
        return out


def _cancel(obj):
    type(obj).objects.filter(pk=obj.pk).update(status="cancelled")


def _make(name, *, late):
    obj, evt = MAKERS[name]()
    if name == "pass":  # своя карта на каждый прогон — считаем по названию
        type(obj).objects.filter(pk=obj.pk).update(label=f"Karte {str(obj.pk)[:8]}")
        obj.refresh_from_db()
    if late:
        _cancel(obj)
    return obj, evt


def _killed_everywhere(name, refunds, *, late=False):
    obj, evt = _make(name, late=late)
    snap = Snap(obj, refunds)
    assert deliver(evt, refunds=refunds)
    clean = snap.take()
    assert deliver(evt, refunds=refunds)
    assert snap.take() == clean, "то же событие второй раз без отметки — второй эффект"
    broken = {}
    for step in range(1, MAX_STEPS):
        obj, evt = _make(name, late=late)
        snap = Snap(obj, refunds)
        done = deliver(evt, kill_at=step, refunds=refunds)
        if done:
            assert step > 1, "стенд не нашёл ни одного шага"
            break
        assert deliver(evt, refunds=refunds)
        after = snap.take()
        if after != clean:
            broken[step] = {k: (clean[k], after[k]) for k in clean if clean[k] != after[k]}
    else:
        pytest.fail("слишком много шагов")
    return clean, broken


@pytest.mark.parametrize("name", list(MAKERS))
def test_killed_at_any_step_then_repeated_gives_the_full_effect_once(name, refunds):
    clean, broken = _killed_everywhere(name, refunds)
    assert clean["returned"] == 0
    assert not broken, broken


@pytest.mark.parametrize("name", LATE)
def test_late_payment_killed_at_any_step_is_returned_exactly_once(name, refunds):
    clean, broken = _killed_everywhere(name, refunds, late=True)
    assert clean["returned"] == 1 and clean["payment_state"] == "refunded"
    assert not broken, broken

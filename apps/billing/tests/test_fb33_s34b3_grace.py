"""FB-33 34b3 (решение владельца 2026-12-25): неоплаченное продление — 14 дней ОТ ДНЯ НЕОПЛАТЫ.

Stripe сдвигает период до оплаты: `active` с новой датой приходит раньше отказа, и отсрочка шла от
конца ещё не оплаченного периода — месячный бизнес закрывался на 38-й день, годовой через год."""

from datetime import timedelta

import pytest
import stripe
from django.utils import timezone

from apps.billing import tasks, webhooks
from apps.billing.state_machine import ACTIVE, CANCELED, PAST_DUE, SUSPENDED, TRIAL_EXPIRED
from apps.billing.tests.platform_fake import patch_subscriptions, sub, warned
from apps.core.tests.test_fb33_s32abr_race import _env  # noqa: F401 — фикстура
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

DAY = timedelta(days=1)
UPDATED = "customer.subscription.updated"
DELETED = "customer.subscription.deleted"
FAILED = "invoice.payment_failed"


@pytest.fixture
def clock(monkeypatch):
    """Время идёт вперёд: `clock(дни)` — от дня продления."""
    renewal = timezone.now().replace(microsecond=0)
    monkeypatch.setattr("apps.aggregator.tasks.reconcile_aggregator_schema.delay", lambda *a: None)

    def go(days):
        moment = renewal + DAY * days
        monkeypatch.setattr("django.utils.timezone.now", lambda: moment)
        return moment

    go.renewal = renewal
    go(0)
    return go


def _tenant(status=ACTIVE, **kw):
    kw.setdefault("stripe_customer_id", "cus_x")
    return TenantFactory(subscription_status=status, **kw)


def _state(tenant):
    row = Tenant.objects.get(pk=tenant.pk)
    return row.subscription_status, row.subscription_ends_at


def _send(event, fake, *subs):
    fake.customers["cus_x"] = list(subs)
    webhooks.handle_event(event, {"customer": "cus_x"})


def _closing_day(clock, tenant, upto=500):
    """День закрытия; почта работает — письмо о неоплате уходит в ту же ночь (34-BR)."""
    for day in range(0, upto):
        now = clock(day)
        tasks.roll_subscription_lifecycle(now)
        status, since = _state(tenant)
        if status == SUSPENDED:
            return day
        if status == PAST_DUE and since is not None:
            warned(tenant, now)
    return None


@pytest.mark.parametrize("period", [30, 365])
def test_unpaid_renewal_closes_two_weeks_after_the_failure(monkeypatch, clock, period):
    start = clock.renewal
    tenant = _tenant(subscription_ends_at=start)
    dates = {"start": start, "end": start + DAY * period}
    fake = patch_subscriptions(monkeypatch)
    _send(UPDATED, fake, sub("active", **dates))  # период сдвинут, счёт ещё не оплачен
    assert _state(tenant) == (ACTIVE, start + DAY * period)
    _send(FAILED, fake, sub("past_due", **dates))
    assert _state(tenant) == (PAST_DUE, start)
    assert _closing_day(clock, tenant) == 14


def test_repeated_failures_neither_extend_nor_shorten(monkeypatch, clock):
    start = clock.renewal
    tenant = _tenant(subscription_ends_at=start + DAY * 30)
    fake = patch_subscriptions(monkeypatch)
    row = sub("past_due", start=start, end=start + DAY * 30)
    _send(FAILED, fake, row)
    for day in (3, 5, 13):
        clock(day)
        _send(FAILED, fake, row)
        _send(UPDATED, fake, sub("past_due", start=start + DAY * 2, end=start + DAY * 32))
        assert _state(tenant) == (PAST_DUE, start)


@pytest.mark.parametrize("day", [0, 5, 13])
def test_paid_in_time_or_later_gives_the_right_date(monkeypatch, clock, day):
    start, end = clock.renewal, clock.renewal + DAY * 30
    tenant = _tenant(subscription_ends_at=start)
    fake = patch_subscriptions(monkeypatch)
    if day:
        _send(FAILED, fake, sub("past_due", start=start, end=end))
    tasks.roll_subscription_lifecycle(clock(day))
    _send(UPDATED, fake, sub("active", start=start, end=end))
    assert _state(tenant) == (ACTIVE, end)
    tasks.roll_subscription_lifecycle(clock(20))
    assert _state(tenant) == (ACTIVE, end)


def test_second_failure_after_a_payment_counts_anew(monkeypatch, clock):
    start, second = clock.renewal, clock.renewal + DAY * 30
    tenant = _tenant(subscription_ends_at=start)
    fake = patch_subscriptions(monkeypatch)
    _send(FAILED, fake, sub("past_due", start=start, end=second))
    clock(10)
    _send(UPDATED, fake, sub("active", start=start, end=second))
    clock(31)
    _send(FAILED, fake, sub("past_due", start=second, end=second + DAY * 30))
    assert _state(tenant) == (PAST_DUE, second)


def test_cancelled_subscription_never_closes_before_the_paid_end(monkeypatch, clock):
    """Отменил сам и сразу: подписка закончилась сегодня, оплачено ещё на 20 дней; затем 7 дней (34b4)."""
    paid = clock.renewal + DAY * 20
    tenant = _tenant(subscription_ends_at=paid)
    now = int(clock.renewal.timestamp())
    fake = patch_subscriptions(monkeypatch)
    row = sub("canceled", start=clock.renewal - DAY * 10, end=paid, ended_at=now)
    row["cancellation_details"] = {"reason": "cancellation_requested"}
    _send(DELETED, fake, row)
    assert _state(tenant) == (CANCELED, paid)
    for day in range(0, 27):
        tasks.roll_subscription_lifecycle(clock(day))
    assert _state(tenant) == (CANCELED, paid)
    tasks.roll_subscription_lifecycle(clock(27))
    assert _state(tenant)[0] == SUSPENDED


def test_subscription_ended_by_stripe_for_non_payment_counts_from_the_unpaid_period(
    monkeypatch, clock
):
    """Отказы потерялись, дошло только удаление после всех попыток: период не оплачен."""
    start = clock.renewal
    tenant = _tenant(subscription_ends_at=start + DAY * 365)
    now = clock(5)
    fake = patch_subscriptions(monkeypatch)
    row = sub("canceled", start=start, end=start + DAY * 365, ended_at=int(now.timestamp()))
    row["cancellation_details"] = {"reason": "payment_failed"}
    _send(DELETED, fake, row)
    assert _state(tenant) == (PAST_DUE, start)


def test_failure_learned_late_still_leaves_a_week(monkeypatch, clock):
    """SEPA отказывает через две недели после начала периода: закрыть назавтра нельзя."""
    start = clock.renewal
    tenant = _tenant(subscription_ends_at=start + DAY * 30)
    now = clock(16)
    fake = patch_subscriptions(monkeypatch)
    _send(FAILED, fake, sub("past_due", start=start, end=start + DAY * 30))
    assert _state(tenant) == (PAST_DUE, now - DAY * 7)
    warned(tenant, now)
    tasks.roll_subscription_lifecycle(clock(22))
    assert _state(tenant)[0] == PAST_DUE
    tasks.roll_subscription_lifecycle(clock(23))
    assert _state(tenant)[0] == SUSPENDED


# --- уже просроченные с прежней, далёкой датой -------------------------------------------------


@pytest.mark.parametrize("late, closes", [(2, 12), (60, 7)])
def test_old_far_date_is_recounted_by_the_answer_of_stripe(monkeypatch, clock, late, closes):
    start = clock.renewal - DAY * late
    tenant = _tenant(PAST_DUE, subscription_ends_at=start + DAY * 365)
    patch_subscriptions(monkeypatch, cus_x=[sub("past_due", start=start, end=start + DAY * 365)])
    result = tasks.roll_subscription_lifecycle(clock(0))
    assert result["suspended"] == 0 and _state(tenant)[0] == PAST_DUE
    assert _closing_day(clock, tenant) == closes


def test_old_far_date_of_a_paying_business_opens_nothing_wrong(monkeypatch, clock):
    end = clock.renewal + DAY * 300
    tenant = _tenant(PAST_DUE, subscription_ends_at=clock.renewal + DAY * 100)
    patch_subscriptions(monkeypatch, cus_x=[sub("active", end=end)])
    tasks.roll_subscription_lifecycle(clock(0))
    assert _state(tenant) == (ACTIVE, end)


def test_old_far_date_stays_when_stripe_does_not_answer(monkeypatch, clock):
    far = clock.renewal + DAY * 100
    tenants = [
        _tenant(PAST_DUE, subscription_ends_at=far),
        _tenant(PAST_DUE, subscription_ends_at=far, stripe_customer_id=""),
    ]
    patch_subscriptions(monkeypatch).error = stripe.error.APIConnectionError("down")
    tasks.roll_subscription_lifecycle(clock(0))
    assert [_state(t) for t in tenants] == [(PAST_DUE, far)] * 2


# --- две настройки -----------------------------------------------------------------------------


def test_trial_keeps_its_own_grace(settings, monkeypatch, clock):
    settings.BILLING_GRACE_DAYS = 7
    settings.BILLING_UNPAID_GRACE_DAYS = 14
    then = clock.renewal - DAY * 8
    trial = _tenant(TRIAL_EXPIRED, trial_ends_at=then, stripe_customer_id="")
    unpaid = _tenant(PAST_DUE, subscription_ends_at=then, stripe_customer_id="")
    tasks.roll_subscription_lifecycle(clock(0))
    assert _state(trial)[0] == SUSPENDED and _state(unpaid)[0] == PAST_DUE


def test_defaults():
    from django.conf import settings

    assert settings.BILLING_UNPAID_GRACE_DAYS == 14

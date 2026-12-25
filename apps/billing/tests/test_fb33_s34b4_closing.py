# ruff: noqa: F811 — фикстура `clock` приходит импортом
"""FB-33 34b4 (решение владельца 2026-12-25): сам отменил подписку — сайт открыт 7 дней после
оплаченного срока; не заплатил — прежние 14 дней от дня неоплаты. День закрытия — один источник
(`closing.closes_at`): по нему закрывает проход, его же видят письмо и плашка."""

from datetime import timedelta

import pytest

from apps.billing import analytics, closing, tasks, webhooks
from apps.billing.state_machine import ACTIVE, CANCELED, PAST_DUE, SUSPENDED, TRIAL
from apps.billing.tests.platform_fake import patch_subscriptions, sub, warned
from apps.billing.tests.test_fb33_s34b3_grace import (
    DAY,
    DELETED,
    FAILED,
    UPDATED,
    _closing_day,
    _send,
    _state,
    _tenant,
    clock,  # noqa: F401 — фикстура
)

pytestmark = pytest.mark.django_db


def _ended(clock, reason, *, start, end, at=None):
    row = sub("canceled", start=start, end=end, ended_at=int((at or clock.renewal).timestamp()))
    row["cancellation_details"] = {"reason": reason}
    return row


def test_own_cancellation_closes_a_week_after_the_paid_period(monkeypatch, clock):
    """Обычный путь портала: подписка закончилась вместе с оплаченным месяцем."""
    paid = clock.renewal
    tenant = _tenant(subscription_ends_at=paid)
    row = _ended(clock, "cancellation_requested", start=paid - DAY * 30, end=paid)
    _send(DELETED, patch_subscriptions(monkeypatch), row)
    assert _state(tenant) == (CANCELED, paid)
    assert _closing_day(clock, tenant) == 7


def test_immediate_cancellation_keeps_the_whole_paid_period(monkeypatch, clock):
    paid = clock.renewal + DAY * 20
    tenant = _tenant(subscription_ends_at=None)  # дату в базе потеряли — берём у Stripe
    row = _ended(clock, "cancellation_requested", start=clock.renewal - DAY * 10, end=paid)
    _send(DELETED, patch_subscriptions(monkeypatch), row)
    assert _state(tenant) == (CANCELED, paid)
    assert _closing_day(clock, tenant) == 27


def test_cancellation_learned_late_still_leaves_a_week(monkeypatch, clock):
    paid = clock.renewal
    tenant = _tenant(subscription_ends_at=paid)
    row = _ended(clock, "cancellation_requested", start=paid - DAY * 30, end=paid)
    now = clock(10)
    _send(DELETED, patch_subscriptions(monkeypatch), row)
    assert _state(tenant) == (CANCELED, now)
    clock(12)
    _send(DELETED, patch_subscriptions(monkeypatch), row)  # повтор события срок не двигает
    assert _state(tenant) == (CANCELED, now)


@pytest.mark.parametrize("reason", ["payment_failed", "payment_disputed", "new_reason", None])
def test_only_an_explicit_request_is_an_own_cancellation(monkeypatch, clock, reason):
    """Неоплата, которую закончил Stripe, — неоплата; непонятное — прежние, более долгие 14 дней."""
    start, end = clock.renewal, clock.renewal + DAY * 30
    tenant = _tenant(subscription_ends_at=end)
    _send(DELETED, patch_subscriptions(monkeypatch), _ended(clock, reason, start=start, end=end))
    assert _state(tenant) == (PAST_DUE, start if reason == "payment_failed" else end)


@pytest.mark.parametrize("details", ["absent", None, "text"])
def test_broken_cancellation_details_are_not_an_own_cancellation(monkeypatch, clock, details):
    end = clock.renewal + DAY * 30
    tenant = _tenant(subscription_ends_at=end)
    row = _ended(clock, "", start=clock.renewal, end=end)
    row.pop("cancellation_details")
    if details != "absent":
        row["cancellation_details"] = details
    _send(DELETED, patch_subscriptions(monkeypatch), row)
    assert _state(tenant) == (PAST_DUE, end)


def test_cancelling_an_unpaid_subscription_stays_a_non_payment(monkeypatch, clock):
    """Не заплатил, потом нажал «отменить»: у Stripe «по просьбе», но день неоплаты уже идёт."""
    start, end = clock.renewal, clock.renewal + DAY * 30
    tenant = _tenant(subscription_ends_at=start)
    fake = patch_subscriptions(monkeypatch)
    _send(FAILED, fake, sub("past_due", start=start, end=end))
    row = _ended(clock, "cancellation_requested", start=start, end=end, at=clock(5))
    _send(DELETED, fake, row)
    assert _state(tenant) == (PAST_DUE, start)
    assert _closing_day(clock, tenant) == 14


def test_an_open_unpaid_subscription_outweighs_an_old_cancellation(monkeypatch, clock):
    start, end = clock.renewal, clock.renewal + DAY * 30
    tenant = _tenant(subscription_ends_at=end)
    old = _ended(clock, "cancellation_requested", start=start - DAY * 30, end=start)
    _send(FAILED, patch_subscriptions(monkeypatch), old, sub("past_due", start=start, end=end))
    assert _state(tenant) == (PAST_DUE, start)


def test_the_last_ended_subscription_decides(monkeypatch, clock):
    start, end = clock.renewal, clock.renewal + DAY * 30
    tenant = _tenant(subscription_ends_at=end)
    old = _ended(clock, "cancellation_requested", start=start - DAY * 60, end=start - DAY * 30)
    old["ended_at"] = int((start - DAY * 30).timestamp())
    _send(
        DELETED,
        patch_subscriptions(monkeypatch),
        old,
        _ended(clock, "payment_failed", start=start, end=end),
    )
    assert _state(tenant)[0] == PAST_DUE


def test_new_subscription_after_the_cancellation(monkeypatch, clock):
    paid = clock.renewal
    tenant = _tenant(CANCELED, subscription_ends_at=paid)
    fake = patch_subscriptions(monkeypatch)
    clock(5)
    _send(UPDATED, fake, sub("active", start=paid + DAY * 5, end=paid + DAY * 35))
    assert _state(tenant) == (ACTIVE, paid + DAY * 35)


def test_paying_business_is_not_closed_when_the_event_was_lost(monkeypatch, clock):
    paid = clock.renewal
    tenant = _tenant(CANCELED, subscription_ends_at=paid)
    patch_subscriptions(monkeypatch, cus_x=[sub("active", end=paid + DAY * 30)])
    tasks.roll_subscription_lifecycle(clock(8))
    assert _state(tenant) == (ACTIVE, paid + DAY * 30)


def test_unpaid_answer_moves_a_cancelled_business_to_past_due(monkeypatch, clock):
    paid, now = clock.renewal, clock(5)
    tenant = _tenant(CANCELED, subscription_ends_at=paid)
    fake = patch_subscriptions(monkeypatch)
    _send(FAILED, fake, sub("past_due", start=now, end=now + DAY * 30))
    assert _state(tenant) == (PAST_DUE, now)


# --- записи до этого среза: «сам отменил» лежит как «просрочен» -------------------------------


def test_old_record_of_an_own_cancellation_is_recounted_ahead_of_the_paid_end(monkeypatch, clock):
    paid = clock.renewal + DAY * 10
    tenant = _tenant(PAST_DUE, subscription_ends_at=paid)
    row = _ended(clock, "cancellation_requested", start=paid - DAY * 30, end=paid)
    patch_subscriptions(monkeypatch, cus_x=[row])
    tasks.roll_subscription_lifecycle(clock(0))
    assert _state(tenant) == (CANCELED, paid)


# --- один источник дня закрытия ---------------------------------------------------------------


@pytest.mark.parametrize("status, days", [(PAST_DUE, 14), (CANCELED, 7)])
def test_the_pass_never_closes_before_the_announced_day(monkeypatch, clock, status, days):
    since = clock.renewal
    tenant = _tenant(status, subscription_ends_at=since, stripe_customer_id="")
    if status == PAST_DUE:
        warned(tenant)
    assert closing.closes_at(tenant) == since + DAY * days
    tasks.roll_subscription_lifecycle(clock(days) - timedelta(seconds=1))
    assert _state(tenant)[0] == status
    tasks.roll_subscription_lifecycle(closing.closes_at(tenant))
    assert _state(tenant)[0] == SUSPENDED


def test_grace_comes_from_the_settings_everywhere(monkeypatch, settings, clock):
    settings.BILLING_UNPAID_GRACE_DAYS, settings.BILLING_CANCELED_GRACE_DAYS = 20, 3
    for status, days in ((PAST_DUE, 20), (CANCELED, 3)):
        tenant = _tenant(status, subscription_ends_at=clock.renewal, stripe_customer_id="")
        assert closing.closes_at(tenant) == clock.renewal + DAY * days
        clock(0)
        assert _closing_day(clock, tenant) == days


@pytest.mark.parametrize("status", [ACTIVE, TRIAL, SUSPENDED])
def test_other_states_have_no_closing_day(clock, status):
    assert closing.closes_at(_tenant(status, subscription_ends_at=clock.renewal)) is None
    assert closing.closes_at(_tenant(PAST_DUE, subscription_ends_at=None)) is None


def test_platform_numbers_count_the_cancelled(clock):
    before = analytics.platform_metrics()["counts"].get("canceled")
    _tenant(CANCELED, subscription_ends_at=clock.renewal)
    assert before == 0 and analytics.platform_metrics()["counts"]["canceled"] == 1


def test_event_of_an_unknown_business_changes_nothing(monkeypatch, clock):
    tenant = _tenant(CANCELED, subscription_ends_at=clock.renewal, stripe_customer_id="cus_other")
    patch_subscriptions(monkeypatch)
    webhooks.handle_event(DELETED, {"customer": "cus_x"})
    assert _state(tenant) == (CANCELED, clock.renewal)

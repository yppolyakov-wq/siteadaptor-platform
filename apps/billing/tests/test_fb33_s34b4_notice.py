# ruff: noqa: F811 — фикстура `clock` приходит импортом
"""FB-33 34b4 (решение владельца 2026-12-25): подписка не оплачена — наше письмо сразу и ещё одно за
3 дня до закрытия. По одному на случай; оплатил — второе не уходит; сбой почты и очереди не роняет
вебхук и не теряет письмо."""

import logging
from datetime import timedelta

import pytest
import stripe
from django.core import mail
from django.core.cache import cache

from apps.billing import closing, tasks
from apps.billing.state_machine import ACTIVE, CANCELED, PAST_DUE
from apps.billing.tests.platform_fake import patch_subscriptions, sub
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
from apps.notifications import tasks as ntasks
from apps.notifications.models import Notification
from apps.notifications.state_machine import FAILED as MAIL_FAILED
from apps.notifications.state_machine import SENT

pytestmark = pytest.mark.django_db

SOON = "ist noch offen"
FIRST = "ist nicht eingegangen"


@pytest.fixture
def post(monkeypatch, django_capture_on_commit_callbacks):
    """Очередь выполняет задачу сразу; `post(fn)` — событие с коммитом. `down` — очередь лежит."""
    cache.clear()

    class _Post:
        down = False

        def __call__(self, fn, *args):
            with django_capture_on_commit_callbacks(execute=True):
                return fn(*args)

    p = _Post()

    def run(task):
        def delay(**kw):
            if p.down:
                raise ConnectionError("broker unreachable")
            # свой коммит у каждой задачи: письмо ставится в очередь после записи строки
            with django_capture_on_commit_callbacks(execute=True):
                return task(**kw)

        return delay

    monkeypatch.setattr(tasks.send_unpaid_notice, "delay", run(tasks.send_unpaid_notice))
    monkeypatch.setattr(ntasks.send_notification, "delay", run(ntasks.send_notification))
    yield p
    cache.clear()


def _unpaid(clock, day=0):
    start = clock.renewal + DAY * day
    return sub("past_due", start=start, end=start + DAY * 30)


def _night(clock, post, day):
    """Суточный проход дня `day` целиком; ключи задач (час) к следующей ночи истекли."""
    cache.clear()
    now = clock(day)
    post(tasks.roll_subscription_lifecycle, now)
    return post(tasks.remind_unpaid, now)


def _failed(monkeypatch, clock, post, **kw):
    tenant = _tenant(subscription_ends_at=clock.renewal, owner_email="chef@example.de", **kw)
    fake = patch_subscriptions(monkeypatch)
    post(_send, FAILED, fake, _unpaid(clock))
    return tenant, fake


def test_first_letter_at_once_with_the_closing_day(monkeypatch, clock, post):
    tenant, _fake = _failed(monkeypatch, clock, post, name="Bäckerei Süß & Söhne")
    assert _state(tenant) == (PAST_DUE, clock.renewal)
    [letter] = mail.outbox
    assert letter.to == ["chef@example.de"]
    tenant.refresh_from_db()
    day = closing.closes_on(tenant)
    assert f"{day:%d.%m.%Y}" in letter.body and FIRST in letter.body
    assert "Bäckerei Süß & Söhne" in letter.body  # без HTML-замен
    assert f"://{tenant.slug}." in letter.body and "/dashboard/billing/" in letter.body
    assert "\n" not in letter.subject and letter.subject


def test_repeats_and_daily_passes_send_no_second_letter(monkeypatch, clock, post):
    _tenant_, fake = _failed(monkeypatch, clock, post)
    for day in range(1, 11):
        cache.clear()  # отметки повтора в Redis потеряны — держит уникальный ключ в базе
        clock(day)
        post(_send, FAILED, fake, _unpaid(clock))
        _night(clock, post, day)
    assert len(mail.outbox) == 1


def test_second_letter_three_days_before_closing_once(monkeypatch, clock, post):
    tenant, _fake = _failed(monkeypatch, clock, post)
    sent = {}
    for day in range(1, 14):
        before = len(mail.outbox)
        _night(clock, post, day)
        if len(mail.outbox) > before:
            sent[day] = mail.outbox[-1]
    assert list(sent) == [11]
    tenant.refresh_from_db()
    assert SOON in sent[11].body and f"{closing.closes_on(tenant):%d.%m.%Y}" in sent[11].body


def test_paid_business_gets_no_second_letter(monkeypatch, clock, post):
    tenant, fake = _failed(monkeypatch, clock, post)
    clock(5)
    post(_send, UPDATED, fake, sub("active", start=clock.renewal, end=clock.renewal + DAY * 30))
    for day in range(6, 14):
        _night(clock, post, day)
    assert _state(tenant)[0] == ACTIVE and len(mail.outbox) == 1


def test_paid_but_the_event_was_lost_no_second_letter(monkeypatch, clock, post):
    """Проход спрашивает Stripe до письма: платит — статус вернулся, письма нет."""
    tenant, fake = _failed(monkeypatch, clock, post)
    fake.customers["cus_x"] = [sub("active", end=clock.renewal + DAY * 30)]
    _night(clock, post, 11)
    assert _state(tenant) == (ACTIVE, clock.renewal + DAY * 30) and len(mail.outbox) == 1


def test_paid_between_queueing_and_sending(monkeypatch, clock, post):
    tenant, _fake = _failed(monkeypatch, clock, post)
    clock(11)
    type(tenant).objects.filter(pk=tenant.pk).update(subscription_status=ACTIVE)
    tasks.send_unpaid_notice(tenant_id=tenant.pk)
    assert len(mail.outbox) == 1 and Notification.objects.count() == 1


def test_next_months_failure_starts_the_letters_anew(monkeypatch, clock, post):
    _tenant_, fake = _failed(monkeypatch, clock, post)
    _night(clock, post, 11)
    clock(12)
    post(_send, UPDATED, fake, sub("active", start=clock.renewal, end=clock.renewal + DAY * 30))
    clock(30)
    post(_send, FAILED, fake, _unpaid(clock, 30))
    assert [FIRST in m.body for m in mail.outbox] == [True, False, True]
    _night(clock, post, 41)
    assert len(mail.outbox) == 4 and SOON in mail.outbox[-1].body


def test_queue_down_webhook_survives_and_the_pass_sends(monkeypatch, clock, post, caplog):
    post.down = True
    with caplog.at_level(logging.ERROR):
        tenant, _fake = _failed(monkeypatch, clock, post)
    assert _state(tenant)[0] == PAST_DUE and not mail.outbox and "unpaid notice" in caplog.text
    post.down = False
    _night(clock, post, 1)
    assert len(mail.outbox) == 1


def test_mail_that_gave_up_is_loud_and_tried_again(monkeypatch, clock, post, caplog):
    _failed(monkeypatch, clock, post)
    mail.outbox.clear()
    Notification.objects.update(
        status=MAIL_FAILED, attempts=ntasks.MAX_ATTEMPTS, last_error="smtp down"
    )
    with caplog.at_level(logging.ERROR):
        _night(clock, post, 1)
    assert "not delivered" in caplog.text
    assert len(mail.outbox) == 1 and Notification.objects.get().status == SENT


def test_mail_still_being_retried_is_left_to_the_usual_retry(monkeypatch, clock, post):
    _failed(monkeypatch, clock, post)
    mail.outbox.clear()
    Notification.objects.update(status=MAIL_FAILED, attempts=1, updated_at=clock(1))
    _night(clock, post, 1)
    assert not mail.outbox


def test_letter_whose_delivery_was_lost_is_sent_by_the_pass(monkeypatch, clock, post):
    """34-BR: процесс убит до доставки — строка навсегда `pending`, обычный повтор её не берёт."""
    _failed(monkeypatch, clock, post)
    mail.outbox.clear()
    Notification.objects.update(status="pending", attempts=0, sent_at=None, updated_at=clock(0))
    _night(clock, post, 1)
    assert len(mail.outbox) == 1 and Notification.objects.get().status == SENT


def test_refused_address_corrected_by_the_owner_gets_the_letter(monkeypatch, clock, post):
    """34-BR: постоянный отказ — исчерпан сразу, а не через сутки; повтор — на нынешний адрес."""
    tenant, _fake = _failed(monkeypatch, clock, post)
    mail.outbox.clear()
    Notification.objects.update(
        status=MAIL_FAILED, attempts=1, last_error="Invalid email", updated_at=clock(1)
    )
    type(tenant).objects.filter(pk=tenant.pk).update(owner_email="richtig@example.de")
    _night(clock, post, 1)
    assert [m.to for m in mail.outbox] == [["richtig@example.de"]]
    assert Notification.objects.get().recipient == "richtig@example.de"


@pytest.mark.parametrize("reason", ["payment_disputed", None])
def test_long_expired_business_is_warned_a_week_before_closing(monkeypatch, clock, post, reason):
    """34-BR: события терялись, срок прошёл 20 дней назад, причина конца непонятна — не закрываем
    первой же ночью без письма."""
    tenant = _tenant(subscription_ends_at=clock.renewal - DAY * 20, owner_email="chef@example.de")
    row = sub("canceled", end=clock.renewal - DAY * 20, ended_at=int(clock.renewal.timestamp()))
    row["cancellation_details"] = {"reason": reason}
    post(_send, DELETED, patch_subscriptions(monkeypatch), row)
    assert _state(tenant) == (PAST_DUE, clock.renewal - DAY * 7)
    assert len(mail.outbox) == 1
    assert _closing_day(clock, tenant) == 7


def test_stripe_silent_no_letter_today(monkeypatch, clock, post):
    _tenant_, fake = _failed(monkeypatch, clock, post)
    fake.error = stripe.error.APIConnectionError("down")
    _night(clock, post, 11)
    assert len(mail.outbox) == 1
    fake.error = None
    _night(clock, post, 12)
    assert len(mail.outbox) == 2


def test_one_broken_business_does_not_stop_the_others(monkeypatch, clock, post):
    first = _tenant(PAST_DUE, subscription_ends_at=clock.renewal, stripe_customer_id="")
    second = _tenant(PAST_DUE, subscription_ends_at=clock.renewal, stripe_customer_id="")
    whole = closing.notice_key

    def key(tenant, now):
        if tenant.pk == first.pk:
            raise RuntimeError("boom")
        return whole(tenant, now)

    monkeypatch.setattr(closing, "notice_key", key)
    type(first).objects.filter(pk=second.pk).update(owner_email="zwei@example.de")
    _night(clock, post, 1)
    assert [m.to for m in mail.outbox] == [["zwei@example.de"]]


def test_only_the_last_letter_when_the_first_was_missed(monkeypatch, clock, post):
    _tenant(
        PAST_DUE,
        subscription_ends_at=clock.renewal,
        stripe_customer_id="",
        owner_email="chef@example.de",
    )
    _night(clock, post, 12)
    _night(clock, post, 13)
    assert len(mail.outbox) == 1 and SOON in mail.outbox[0].body


@pytest.mark.parametrize(
    "kw", [{"is_demo": True}, {"is_active": False}, {"owner_email": ""}, {"status": CANCELED}]
)
def test_who_gets_no_letter(clock, post, kw):
    kw = {"status": PAST_DUE, "owner_email": "chef@example.de", **kw}
    _tenant(subscription_ends_at=clock.renewal, stripe_customer_id="", **kw)
    _night(clock, post, 1)
    _night(clock, post, 12)
    assert not mail.outbox and not Notification.objects.exists()


def test_own_cancellation_sends_no_payment_letter(monkeypatch, clock, post):
    tenant = _tenant(subscription_ends_at=clock.renewal, owner_email="chef@example.de")
    row = sub(
        "canceled",
        start=clock.renewal - DAY * 30,
        end=clock.renewal,
        ended_at=int(clock.renewal.timestamp()),
        cancellation_details={"reason": "cancellation_requested"},
    )
    post(_send, DELETED, patch_subscriptions(monkeypatch), row)
    assert _state(tenant)[0] == CANCELED and not mail.outbox


def test_old_own_cancellation_is_sorted_out_before_the_letter(monkeypatch, clock, post):
    """Записан до среза как «просрочен»: письмо «не оплачено» ему нельзя, недели хватит."""
    paid = clock.renewal - DAY * 10
    tenant = _tenant(PAST_DUE, subscription_ends_at=paid, owner_email="chef@example.de")
    row = sub(
        "canceled",
        start=paid - DAY * 30,
        end=paid,
        ended_at=int(paid.timestamp()),
        cancellation_details={"reason": "cancellation_requested"},
    )
    patch_subscriptions(monkeypatch, cus_x=[row])
    _night(clock, post, 0)
    assert _state(tenant) == (CANCELED, clock.renewal) and not mail.outbox


@pytest.mark.parametrize("locale", ["en", "tr", "ru", "uk"])
def test_letters_speak_the_language_of_the_business(monkeypatch, clock, post, locale):
    _failed(monkeypatch, clock, post, default_locale=locale)
    _night(clock, post, 11)
    assert len(mail.outbox) == 2
    for letter in mail.outbox:
        text = letter.subject + letter.body
        assert not {"Zahlung", "Bitte", "bezahlen", "Guten"} & set(text.split()), text


def test_letter_row_is_written_in_the_schema_of_the_business(monkeypatch, clock, post):
    from django.db import connection

    seen = []
    whole = Notification.objects.get_or_create

    def spy(**kw):
        seen.append(connection.schema_name)
        return whole(**kw)

    monkeypatch.setattr(Notification.objects, "get_or_create", spy)
    tenant, _fake = _failed(monkeypatch, clock, post)
    assert seen == [tenant.schema_name]


def test_day_in_the_letter_is_berlin(clock):
    from datetime import UTC, date, datetime

    late = datetime(2026, 12, 31, 23, 30, tzinfo=UTC) - timedelta(days=14)
    tenant = _tenant(PAST_DUE, subscription_ends_at=late)
    # «сейчас» задано: от сегодняшнего дня срок сдвинула бы отсрочка после письма (`WARNED_DAYS`)
    assert closing.closes_on(tenant, late) == date(2027, 1, 1)


def test_daily_task_calls_the_reminder(monkeypatch, clock):
    called = []
    monkeypatch.setattr(tasks, "remind_unpaid", lambda now, **kw: called.append(now) or 3)
    assert tasks.roll_subscriptions()["unpaid_notices"] == 3 and len(called) == 1

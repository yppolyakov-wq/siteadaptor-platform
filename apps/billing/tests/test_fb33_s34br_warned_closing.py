# ruff: noqa: F811 — фикстуры `clock`, `post` приходят импортом
"""FB-33 34-BR (решение владельца 2026-12-25): за неоплату не закрываем, пока письмо с датой
закрытия не ушло, и ещё не меньше 3 дней после. Почта не берёт письмо никогда — бизнес открыт, а
владелец платформы узнаёт об этом один раз."""

from datetime import timedelta

import pytest
from django.core import mail
from django.utils import timezone

from apps.billing import closing, tasks
from apps.billing.state_machine import CANCELED, PAST_DUE, SUSPENDED
from apps.billing.tests.platform_fake import patch_subscriptions, sub
from apps.billing.tests.test_fb33_s34b3_grace import DAY, _state, _tenant, clock  # noqa: F401
from apps.billing.tests.test_fb33_s34b4_notice import post  # noqa: F401
from apps.notifications import adapters
from apps.notifications.models import Notification

pytestmark = pytest.mark.django_db

PLATFORM = "platform@example.org"


@pytest.fixture(autouse=True)
def _platform(settings):
    settings.PLATFORM_CONTACT_EMAIL = PLATFORM
    settings.SUPPORT_NOTIFY_EMAIL = ""


@pytest.fixture
def night(monkeypatch, clock, post):
    """Вся ночь целиком, в порядке боевой задачи; `night(день)`."""
    from django.core.cache import cache

    monkeypatch.setattr(tasks, "enqueue_trial_reminders", lambda now=None: 0)

    def go(day):
        cache.clear()
        clock(day)
        return post(tasks.roll_subscriptions)

    return go


@pytest.fixture
def smtp(monkeypatch):
    """`smtp.down = True` — почта письма не берёт."""

    class _Smtp:
        down = False

    state, whole = _Smtp(), adapters.send

    def send(notification):
        if state.down:
            raise ConnectionError("smtp down")
        whole(notification)

    monkeypatch.setattr(adapters, "send", send)
    return state


def _overdue(monkeypatch, clock, **kw):
    """Срок вышел 40 дней назад — до выката этого правила; писем не было."""
    kw.setdefault("owner_email", "chef@example.de")
    since = clock.renewal - DAY * 40
    patch_subscriptions(monkeypatch, cus_x=[sub("past_due", start=since, end=since + DAY * 30)])
    return _tenant(PAST_DUE, subscription_ends_at=since, **kw)


def _to(address):
    return [m for m in mail.outbox if m.to == [address]]


def test_overdue_before_the_rollout_is_warned_first(monkeypatch, clock, night):
    """Первая ночь — письмо, а не закрытие; день в письме, на плашке и закрытие — один."""
    tenant = _overdue(monkeypatch, clock)
    night(0)
    assert _state(tenant)[0] == PAST_DUE
    [letter] = _to("chef@example.de")
    tenant.refresh_from_db()
    day = closing.closes_on(tenant)
    assert f"{day:%d.%m.%Y}" in letter.body
    assert closing.banner(tenant)["day"] == day
    assert day == timezone.localtime(clock.renewal + DAY * 3).date()
    for n in (1, 2):
        night(n)
        assert _state(tenant)[0] == PAST_DUE
    night(3)
    assert _state(tenant)[0] == SUSPENDED
    assert len(_to("chef@example.de")) == 1


def test_not_closed_while_the_mail_refuses(monkeypatch, clock, night, smtp):
    """Почта заработала через 9 дней: в письме — новая дата, закрытие — через 3 дня после него."""
    tenant = _overdue(monkeypatch, clock)
    smtp.down = True
    for n in range(9):
        night(n)
    assert _state(tenant)[0] == PAST_DUE and not _to("chef@example.de")
    smtp.down = False
    night(9)
    [letter] = _to("chef@example.de")
    day = timezone.localtime(clock.renewal + DAY * 12).date()
    assert f"{day:%d.%m.%Y}" in letter.body, "повтор уходит с нынешней датой, а не с прежней"
    night(11)
    assert _state(tenant)[0] == PAST_DUE
    night(12)
    assert _state(tenant)[0] == SUSPENDED


def test_letter_only_queued_is_not_sent(monkeypatch, clock, night, post):
    """Строка письма есть, доставки не было — это не «отправлено»."""
    tenant = _overdue(monkeypatch, clock)
    monkeypatch.setattr("apps.notifications.tasks.send_notification.delay", lambda **kw: None)
    for n in range(6):
        night(n)
    assert Notification.objects.exists() and _state(tenant)[0] == PAST_DUE


def test_letter_of_an_earlier_case_does_not_count(monkeypatch, clock, night, smtp):
    tenant = _overdue(monkeypatch, clock)
    old = clock.renewal - DAY * 90
    Notification.objects.create(
        dedupe_key=f"abo-unpaid:{tenant.pk}:{old:%Y%m%d%H%M%S}:first",
        type="subscription_unpaid",
        recipient="chef@example.de",
        status="sent",
        sent_at=old,
    )
    smtp.down = True
    night(0)
    assert _state(tenant)[0] == PAST_DUE


def test_ordinary_case_still_closes_on_the_fourteenth_day(monkeypatch, clock, night):
    """Письмо ушло в первый день — срок прежний, письма два."""
    tenant = _tenant(PAST_DUE, subscription_ends_at=clock.renewal, owner_email="chef@example.de")
    patch_subscriptions(monkeypatch, cus_x=[sub("past_due", start=clock.renewal)])
    for n in range(14):
        night(n)
        assert _state(tenant)[0] == PAST_DUE
    night(14)
    assert _state(tenant)[0] == SUSPENDED and len(_to("chef@example.de")) == 2


@pytest.mark.parametrize("why", ["mail", "no_address"])
def test_platform_owner_hears_once_about_who_cannot_be_warned(monkeypatch, clock, night, smtp, why):
    tenant = _overdue(
        monkeypatch, clock, name="Hof Nord", owner_email="" if why == "no_address" else "x@y.de"
    )
    smtp.down = why == "mail"
    for n in range(8):
        night(n)
    assert _state(tenant)[0] == PAST_DUE
    [letter] = _to(PLATFORM)
    assert "Hof Nord" in letter.body
    assert f"/admin/tenants/tenant/{tenant.pk}/change/" in letter.body


def test_platform_owner_is_not_told_while_the_first_letter_is_on_its_way(monkeypatch, clock, night):
    _overdue(monkeypatch, clock)
    night(0)
    assert not _to(PLATFORM)


def test_both_lists_come_in_one_letter(monkeypatch, clock, night):
    _overdue(monkeypatch, clock, name="Hof Nord", owner_email="")
    _tenant(subscription_ends_at=clock.renewal - DAY, name="Hof Süd", stripe_customer_id="cus_2")
    night(0)
    [letter] = _to(PLATFORM)
    assert "Hof Nord" in letter.body and "Hof Süd" in letter.body


def test_own_cancellation_needs_no_letter(monkeypatch, clock, night, smtp):
    tenant = _tenant(CANCELED, subscription_ends_at=clock.renewal, owner_email="")
    patch_subscriptions(monkeypatch)
    smtp.down = True
    night(6)
    assert _state(tenant)[0] == CANCELED
    night(7)
    assert _state(tenant)[0] == SUSPENDED and not _to(PLATFORM)


def test_three_days_count_from_the_sending(monkeypatch, clock):
    """Письмо ушло за день до срока — закрытие сдвинуто; ушло раньше — срок прежний."""
    tenant = _tenant(PAST_DUE, subscription_ends_at=clock.renewal, owner_email="chef@example.de")
    now = clock(13)
    assert closing.closes_at(tenant) == now + DAY * 3  # письма ещё не было
    row = Notification.objects.create(
        dedupe_key=closing.notice_key(tenant, now),
        type="subscription_unpaid",
        recipient="chef@example.de",
        status="sent",
        sent_at=now,
    )
    clock(14)
    assert closing.closes_at(tenant) == now + DAY * 3
    Notification.objects.filter(pk=row.pk).update(sent_at=now - timedelta(days=9))
    assert closing.closes_at(tenant) == clock.renewal + DAY * 14


def test_platform_owner_hears_when_stripe_does_not_know_the_customer(monkeypatch, clock, night):
    """Письмо ни разу не поставлено (Stripe: «нет такого клиента») — бизнес открыт, но не молча."""
    tenant = _overdue(monkeypatch, clock, name="Hof Nord")
    patch_subscriptions(monkeypatch).missing = {"cus_x"}
    for n in range(3):
        night(n)
    assert _state(tenant)[0] == PAST_DUE and not _to("chef@example.de")
    [letter] = _to(PLATFORM)
    assert "Hof Nord" in letter.body

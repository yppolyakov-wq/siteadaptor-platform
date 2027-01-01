"""FB-33 34b (владелец, 2026-12-24, вопрос 3 — а): бизнес числится оплаченным, а срок прошёл.

Суточный проход спрашивает Stripe. Подписки нет — владельцу платформы письмо со списком, статус не
меняется, об одном и том же — один раз. Живая подписка — обновить дату. Не ответил — ничего.
"""

from datetime import UTC, datetime, timedelta

import pytest
import stripe
from django.core import mail
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.billing import tasks
from apps.billing.state_machine import ACTIVE, PAST_DUE
from apps.billing.tests.platform_fake import patch_subscriptions, sub
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

NEW = datetime(2030, 1, 1, tzinfo=UTC)
ACTION = "subscription.unconfirmed"


@pytest.fixture(autouse=True)
def _mailbox(settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.PLATFORM_CONTACT_EMAIL = "platform@example.org"
    settings.SUPPORT_NOTIFY_EMAIL = ""


def _tenant(**kw):
    kw.setdefault("subscription_status", ACTIVE)
    kw.setdefault("stripe_customer_id", "cus_x")
    kw.setdefault("subscription_ends_at", timezone.now() - timedelta(days=2))
    return TenantFactory(**kw)


def _row(tenant):
    return Tenant.objects.get(pk=tenant.pk)


@pytest.mark.parametrize("rows", [[], [sub("canceled")], [sub("past_due")]])
def test_owner_is_told_and_nothing_changes(monkeypatch, rows):
    tenant = _tenant(name="Bäckerei\nEins")
    before = _row(tenant)
    patch_subscriptions(monkeypatch, cus_x=rows)
    assert tasks.check_paid_businesses() == {"unconfirmed": 1}
    after = _row(tenant)
    assert (after.subscription_status, after.is_active) == (ACTIVE, True)
    assert after.subscription_ends_at == before.subscription_ends_at
    assert after.updated_at == before.updated_at
    [letter] = mail.outbox
    assert letter.to == ["platform@example.org"]
    assert "Bäckerei Eins" in letter.body
    assert f"/admin/tenants/tenant/{tenant.pk}/change/" in letter.body
    assert AuditEvent.objects.filter(action=ACTION, resource_id=str(tenant.pk)).count() == 1


def test_all_new_businesses_go_in_one_letter_and_only_once(monkeypatch):
    first = _tenant(name="Eins", stripe_customer_id="cus_1")
    _tenant(name="Zwei", stripe_customer_id="cus_2")
    patch_subscriptions(monkeypatch)
    tasks.check_paid_businesses()
    tasks.check_paid_businesses()
    assert len(mail.outbox) == 1
    assert "Eins" in mail.outbox[0].body and "Zwei" in mail.outbox[0].body
    # новый срок у того же бизнеса — новый случай
    Tenant.objects.filter(pk=first.pk).update(
        subscription_ends_at=timezone.now() - timedelta(hours=1)
    )
    tasks.check_paid_businesses()
    assert len(mail.outbox) == 2
    assert "Zwei" not in mail.outbox[1].body


def test_letter_that_was_not_sent_is_repeated(monkeypatch):
    _tenant()
    patch_subscriptions(monkeypatch)

    def down(**kw):
        raise ConnectionError("smtp")

    with monkeypatch.context() as patch:
        patch.setattr(tasks, "send_mail", down)
        tasks.check_paid_businesses()
    assert not AuditEvent.objects.filter(action=ACTION).exists()
    tasks.check_paid_businesses()
    assert len(mail.outbox) == 1


def test_living_subscription_refreshes_the_date(monkeypatch):
    tenant = _tenant(is_active=False)
    patch_subscriptions(monkeypatch, cus_x=[sub("active", end=NEW)])
    tasks.check_paid_businesses()
    row = _row(tenant)
    assert (row.subscription_status, row.subscription_ends_at) == (ACTIVE, NEW)
    assert row.is_active is False, "закрытых открывает только владелец"
    assert mail.outbox == []


@pytest.mark.parametrize("broken", ["error", "has_more"])
def test_no_clear_answer_means_no_letter(monkeypatch, broken):
    tenant = _tenant()
    before = _row(tenant)
    value = stripe.error.APIConnectionError("down") if broken == "error" else True
    setattr(patch_subscriptions(monkeypatch, cus_x=[sub("canceled")]), broken, value)
    tasks.check_paid_businesses()
    assert _row(tenant).updated_at == before.updated_at
    assert mail.outbox == []


def test_only_paid_businesses_with_a_past_date_are_asked(monkeypatch):
    _tenant(subscription_ends_at=None)
    _tenant(subscription_ends_at=timezone.now() + timedelta(days=1))
    _tenant(subscription_status=PAST_DUE)
    fake = patch_subscriptions(monkeypatch)
    tasks.check_paid_businesses()
    assert fake.calls == [] and mail.outbox == []


def test_daily_pass_runs_the_check_and_survives_its_failure(monkeypatch):
    calls = []

    def broken(now=None, **kw):
        calls.append(now)
        raise RuntimeError("boom")

    monkeypatch.setattr(tasks, "check_paid_businesses", broken)
    result = tasks.roll_subscriptions()
    assert len(calls) == 1
    assert "suspended" in result and "reminders" in result

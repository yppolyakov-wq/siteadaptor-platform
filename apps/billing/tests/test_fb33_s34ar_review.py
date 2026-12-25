"""FB-33 34-AR: находки ревью волны A (вебхук Stripe, 34b и 34b2)."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.billing import tasks
from apps.billing.state_machine import PAST_DUE, SUSPENDED
from apps.billing.tests.platform_fake import patch_subscriptions, sub
from apps.core.tests.test_fb33_s32abr_race import _env  # noqa: F401 — фикстура
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


def _overdue(customer):
    return TenantFactory(
        subscription_status=PAST_DUE,
        stripe_customer_id=customer,
        subscription_ends_at=timezone.now() - timedelta(days=8),
    )


def test_unknown_customers_do_not_stop_the_daily_pass(monkeypatch):
    """Stripe ОТВЕТИЛ «нет такого клиента» — он не лежит: три таких бизнеса не должны каждый день
    обрывать проход для остальных."""
    gone = [_overdue(f"cus_gone{i}") for i in range(3)]
    unpaid = _overdue("cus_unpaid")
    fake = patch_subscriptions(monkeypatch, cus_unpaid=[sub("canceled")])
    fake.missing = {t.stripe_customer_id for t in gone}
    tasks.roll_subscription_lifecycle()
    assert Tenant.objects.get(pk=unpaid.pk).subscription_status == SUSPENDED
    for tenant in gone:
        assert Tenant.objects.get(pk=tenant.pk).subscription_status == PAST_DUE

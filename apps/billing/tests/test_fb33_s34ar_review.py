"""FB-33 34-AR: находки ревью волны A (вебхук Stripe, 34b и 34b2)."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.billing import tasks
from apps.billing.state_machine import PAST_DUE, SUSPENDED, TRIAL_EXPIRED
from apps.billing.tests.platform_fake import patch_subscriptions, sub, warned
from apps.core.tests.test_fb33_s32abr_race import _env  # noqa: F401 — фикстура
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


def _overdue(customer):
    return warned(
        TenantFactory(
            subscription_status=PAST_DUE,
            stripe_customer_id=customer,
            subscription_ends_at=timezone.now() - timedelta(days=15),  # отсрочка — 14 дней (34b3)
        )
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


@pytest.mark.parametrize("status, closed", [("active", False), ("canceled", True)])
def test_expired_trial_that_already_pays_is_not_closed(monkeypatch, status, closed):
    """Событие об оплате потерялось: в базе «пробный истёк», у Stripe подписка живая. Перед
    закрытием спрашиваем и здесь — как у просроченных."""
    tenant = TenantFactory(
        subscription_status=TRIAL_EXPIRED,
        stripe_customer_id="cus_x",
        trial_ends_at=timezone.now() - timedelta(days=30),
    )
    patch_subscriptions(monkeypatch, cus_x=[sub(status)])
    tasks.roll_subscription_lifecycle()
    expected = SUSPENDED if closed else TRIAL_EXPIRED
    assert Tenant.objects.get(pk=tenant.pk).subscription_status == expected

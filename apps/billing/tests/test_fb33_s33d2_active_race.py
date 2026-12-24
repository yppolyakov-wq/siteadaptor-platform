"""FB-33 33d2: «бизнес открыт» решается по строке под блокировкой, а не по прочитанной до ожидания.

Две настоящие связи с базой: админка держит строку незафиксированной, вебхук Stripe или суточный
проход ждёт её и обязан решить по тому, что она записала.
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.aggregator import tasks as aggregator_tasks
from apps.billing import tasks, webhooks
from apps.billing.state_machine import (
    ACTIVE,
    PAST_DUE,
    SUSPENDED,
    TRIAL,
    TRIAL_EXPIRED,
    SubscriptionSM,
)
from apps.billing.tests.platform_fake import patch_subscriptions, sub
from apps.core.fsm import IllegalTransition
from apps.core.tests.test_fb33_s32abr_race import _env, _race  # noqa: F401 — фикстура
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db(transaction=True)

PAID = {"customer": "cus_d2", "payment_status": "paid"}


@pytest.fixture(autouse=True)
def reconciled(monkeypatch):
    """Постановки реконсиляции каталога города — без брокера."""
    calls = []
    monkeypatch.setattr(aggregator_tasks.reconcile_aggregator_schema, "delay", calls.append)
    return calls


@pytest.fixture(autouse=True)
def stripe_says(monkeypatch):
    """34b: статус решает ответ Stripe; без оплаты в тесте — `customers["cus_d2"]` меняет он."""
    return patch_subscriptions(monkeypatch, cus_d2=[sub("active")])


def _tenant(**kw):
    kw.setdefault("subscription_ends_at", timezone.now() - timedelta(days=60))
    return TenantFactory(
        schema_name="public", slug="s33d2", name="D", stripe_customer_id="cus_d2", **kw
    )


def _writes(tenant, **values):
    return lambda _cfg: Tenant.objects.filter(pk=tenant.pk).update(**values)


def _state(tenant):
    row = Tenant.objects.get(pk=tenant.pk)
    return row.subscription_status, row.is_active


def _pay(_tenant=None):
    webhooks.handle_event("checkout.session.completed", PAID)


@pytest.mark.parametrize("before", [TRIAL_EXPIRED, PAST_DUE])
def test_payment_opens_the_shop_closed_while_it_waited(before, reconciled):
    tenant = _tenant(subscription_status=before, is_active=True)
    closed = _writes(tenant, subscription_status=SUSPENDED, is_active=False)
    assert _race(tenant, closed, _pay), "вебхук ждёт блокировку"
    assert _state(tenant) == (ACTIVE, True)
    assert reconciled == ["public"]


def test_unpaid_shop_opened_while_the_pass_waited_is_closed(stripe_says):
    """Обратный случай: оператор только открыл витрину, оплаты нет — приостановка её закрывает."""
    stripe_says.customers["cus_d2"] = [sub("canceled")]
    tenant = _tenant(subscription_status=PAST_DUE, is_active=False)
    opened = _writes(tenant, is_active=True)
    assert _race(tenant, opened, lambda _t: tasks.roll_subscription_lifecycle())
    assert _state(tenant) == (SUSPENDED, False)


def test_shop_made_active_while_the_pass_waited_stays_open(stripe_says):
    """Защита: оператор поставил «оплачено» — проход не приостанавливает по старому статусу."""
    stripe_says.customers["cus_d2"] = [sub("canceled")]
    tenant = _tenant(subscription_status=PAST_DUE, is_active=False)
    paid = _writes(tenant, subscription_status=ACTIVE, is_active=True)
    assert _race(tenant, paid, lambda _t: tasks.roll_subscription_lifecycle())
    assert _state(tenant) == (ACTIVE, True)


def test_repeated_payment_event_changes_nothing(reconciled):
    """Защита: повтор события — без записи и без новой реконсиляции."""
    tenant = _tenant(subscription_status=SUSPENDED, is_active=False)
    _pay()
    first = Tenant.objects.get(pk=tenant.pk)
    assert (first.subscription_status, first.is_active) == (ACTIVE, True)
    _pay()
    assert Tenant.objects.get(pk=tenant.pk).updated_at == first.updated_at
    assert reconciled == ["public"]


def test_repeated_payment_event_keeps_the_operator_closure():
    """Защита: бизнес с оплатой закрыл оператор — повтор и продление его не открывают."""
    tenant = _tenant(subscription_status=ACTIVE, is_active=False)
    _pay()
    assert _state(tenant) == (ACTIVE, False)


def test_refused_transition_writes_nothing():
    """Защита: отказ машины не трогает «открыт»."""
    tenant = _tenant(subscription_status=TRIAL, is_active=False)
    with pytest.raises(IllegalTransition):
        SubscriptionSM().apply(tenant, SUSPENDED)
    assert _state(tenant) == (TRIAL, False)

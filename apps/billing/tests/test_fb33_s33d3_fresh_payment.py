"""FB-33 33d3: оплата решает по строке `Tenant` под блокировкой, а не по прочитанной до ожидания.

Настоящие связи с базой: админка (или соседний вебхук) держит строку незафиксированной, событие
Stripe ждёт её и обязано решить по тому, что она записала. То же — видимость в каталоге города:
листинги удаляются только по свежей строке, иначе пропадает оплаченное продвижение.
"""

import threading
from datetime import UTC, datetime, timedelta

import pytest
from django.db import connection, connections, transaction
from django.utils import timezone

from apps.aggregator import tasks as aggregator_tasks
from apps.aggregator import visibility
from apps.aggregator.models import AggregatorListing
from apps.billing import connect, services, webhooks
from apps.billing.plans import modules_for_tier
from apps.billing.state_machine import ACTIVE, PAST_DUE, TRIAL
from apps.billing.tests.platform_fake import patch_subscriptions, sub
from apps.core.tests.test_fb33_s32abr_race import _env, _race  # noqa: F401 — фикстура
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db(transaction=True)

FULL = modules_for_tier()
ENDS = datetime(2027, 6, 1, 12, tzinfo=UTC)
LOCK_WAIT = 20


@pytest.fixture(autouse=True)
def reconciled(monkeypatch):
    """Постановки реконсиляции каталога города — без брокера."""
    calls = []
    monkeypatch.setattr(aggregator_tasks.reconcile_aggregator_schema, "delay", calls.append)
    return calls


@pytest.fixture(autouse=True)
def stripe_says(monkeypatch):
    """34b: статус решает ответ Stripe, событие — только повод спросить."""
    return patch_subscriptions(monkeypatch, cus_d3=[sub("active", end=ENDS)])


def _tenant(**kw):
    kw.setdefault("enabled_modules", FULL)
    return TenantFactory(
        schema_name="public", slug="s33d3", name="D", stripe_customer_id="cus_d3", **kw
    )


def _writes(tenant, **values):
    return lambda _cfg: Tenant.objects.filter(pk=tenant.pk).update(**values)


def _row(tenant):
    return Tenant.objects.get(pk=tenant.pk)


def _pay(_tenant=None):
    webhooks.handle_event(
        "checkout.session.completed", {"customer": "cus_d3", "payment_status": "paid"}
    )


def _renew(_tenant=None):
    webhooks.handle_event(
        "customer.subscription.updated",
        {"customer": "cus_d3", "status": "active"},
    )


def _payment_failed(_tenant=None):
    webhooks.handle_event("invoice.payment_failed", {"customer": "cus_d3"})


def _listing(**kw):
    return AggregatorListing.objects.create(
        tenant_schema="public",
        tenant_slug="s33d3",
        business_name="D",
        city="Solingen",
        title={"de": "Brötchen"},
        detail_url="https://s33d3.siteadaptor.de/p/x/",
        listing_kind="stay",
        source_ref="unit-1",
        **kw,
    )


# --- модули, дата, статус ---------------------------------------------------------------------


@pytest.mark.parametrize("before", [TRIAL, PAST_DUE, ACTIVE])
def test_paid_modules_are_written_when_the_admin_cut_them_meanwhile(before):
    tenant = _tenant(subscription_status=before)
    assert _race(tenant, _writes(tenant, enabled_modules=["catalog"]), _pay)
    row = _row(tenant)
    assert (row.subscription_status, row.enabled_modules) == (ACTIVE, FULL)


@pytest.mark.parametrize("before", [PAST_DUE, ACTIVE])
def test_paid_date_is_written_when_the_admin_changed_it_meanwhile(before):
    tenant = _tenant(subscription_status=before, subscription_ends_at=ENDS)
    earlier = _writes(tenant, subscription_ends_at=ENDS - timedelta(days=300))
    assert _race(tenant, earlier, _renew)
    assert _row(tenant).subscription_ends_at == ENDS


def test_payment_keeps_what_the_admin_wrote_beside_it():
    """Защита: вебхук пишет только свои столбцы."""
    tenant = _tenant(subscription_status=TRIAL, enabled_modules=["catalog"])
    assert _race(tenant, _writes(tenant, name="Neu", in_city_catalog=False), _renew)
    row = _row(tenant)
    assert (row.name, row.in_city_catalog, row.enabled_modules) == ("Neu", False, FULL)


def test_failed_module_write_leaves_no_half_paid_business(monkeypatch, reconciled):
    """Статус, модули и дата — одной транзакцией: сбой не оставляет «оплачено» без модулей."""
    tenant = _tenant(subscription_status=TRIAL, enabled_modules=["catalog"])
    save = Tenant.save

    def broken(self, *args, **kw):
        if "enabled_modules" in (kw.get("update_fields") or ()):
            raise RuntimeError("database gone")
        return save(self, *args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(Tenant, "save", broken)
        with pytest.raises(RuntimeError):
            _renew()
    assert _row(tenant).subscription_status == TRIAL
    assert reconciled == []
    _renew()  # повтор Stripe доводит до конца
    row = _row(tenant)
    assert (row.subscription_status, row.enabled_modules) == (ACTIVE, FULL)
    assert row.subscription_ends_at == ENDS
    assert reconciled == ["public"]


def test_repeated_event_writes_nothing(reconciled):
    """Защита: повтор вебхука — без записи и без второй реконсиляции."""
    tenant = _tenant(subscription_status=TRIAL, enabled_modules=[])
    _renew()
    first = _row(tenant)
    _renew()
    assert _row(tenant).updated_at == first.updated_at
    assert reconciled == ["public"]


def test_caller_object_carries_the_result():
    """Защита: переданный объект после вызова не устаревший."""
    tenant = _tenant(subscription_status=TRIAL, enabled_modules=[])
    services.activate_subscription(tenant, ends_at=ENDS)
    assert (tenant.subscription_status, tenant.enabled_modules) == (ACTIVE, FULL)
    assert tenant.subscription_ends_at == ENDS


def test_failed_payment_counts_against_the_status_written_meanwhile(stripe_says):
    stripe_says.customers["cus_d3"] = [sub("past_due")]
    tenant = _tenant(subscription_status=TRIAL)
    assert _race(tenant, _writes(tenant, subscription_status=ACTIVE), _payment_failed)
    assert _row(tenant).subscription_status == PAST_DUE


def test_failed_payment_does_not_crash_when_the_status_left_active(stripe_says):
    stripe_says.customers["cus_d3"] = [sub("past_due")]
    tenant = _tenant(subscription_status=ACTIVE)
    assert _race(tenant, _writes(tenant, subscription_status=TRIAL), _payment_failed)
    assert _row(tenant).subscription_status == TRIAL


@pytest.mark.parametrize("event", [_renew, _payment_failed])
def test_payment_does_not_wait_for_rows_that_reference_the_business(event, stripe_says):
    """Вставка со ссылкой на бизнес держит `FOR KEY SHARE`: `FOR UPDATE` ждал бы её."""
    if event is _payment_failed:
        stripe_says.customers["cus_d3"] = [sub("past_due")]
    tenant = _tenant(subscription_status=TRIAL if event is _renew else ACTIVE, enabled_modules=[])
    held, done = threading.Event(), threading.Event()

    def insert():
        try:
            with transaction.atomic(), connection.cursor() as cur:
                cur.execute(
                    f"SELECT 1 FROM {Tenant._meta.db_table} WHERE id = %s FOR KEY SHARE",
                    [tenant.pk],
                )
                held.set()
                done.wait(LOCK_WAIT)
        finally:
            held.set()
            connections.close_all()

    thread = threading.Thread(target=insert)
    thread.start()
    try:
        assert held.wait(LOCK_WAIT)
        with connection.cursor() as cur:
            cur.execute("SET lock_timeout = '1s'")
        event()
    finally:
        with connection.cursor() as cur:
            cur.execute("RESET lock_timeout")
        done.set()
        thread.join(LOCK_WAIT)
    assert _row(tenant).subscription_status == (ACTIVE if event is _renew else PAST_DUE)


# --- каталог города ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("hidden", "shown"),
    [
        ({"in_city_catalog": False}, {"in_city_catalog": True}),
        ({"email_pending": True}, {"email_pending": False}),
        ({"published_at": None}, {"published_at": ENDS}),
    ],
)
def test_payment_keeps_listings_of_a_business_shown_meanwhile(hidden, shown, reconciled):
    tenant = _tenant(subscription_status=TRIAL, **hidden)
    until = timezone.now() + timedelta(days=7)
    listing = _listing(featured_until=until, featured_payment_ref="pi_1")
    assert _race(tenant, _writes(tenant, **shown), _pay)
    assert AggregatorListing.objects.filter(pk=listing.pk, featured_until=until).exists()
    assert reconciled == ["public"]


def test_visibility_follows_the_row_not_the_object(reconciled):
    """Любой вызов с прочитанным раньше объектом — в обе стороны."""
    stale = _tenant(in_city_catalog=False)
    _listing()
    _writes(stale, in_city_catalog=True)(None)
    assert visibility.apply_visibility(stale) == "queued"
    assert AggregatorListing.objects.count() == 1
    stale = _row(stale)
    _writes(stale, is_internal=True)(None)
    assert visibility.apply_visibility(stale) == "removed"
    assert AggregatorListing.objects.count() == 0
    assert reconciled == ["public"]


def test_visibility_waits_for_the_row_being_changed():
    """Без блокировки решение по старой строке удалило бы листинги после чужой фиксации."""
    tenant = _tenant(in_city_catalog=False)
    _listing()
    assert _race(tenant, _writes(tenant, in_city_catalog=True), visibility.apply_visibility)
    assert AggregatorListing.objects.count() == 1


# --- тот же класс: Connect и продвижение ------------------------------------------------------


def test_connect_status_is_compared_with_the_row_written_meanwhile():
    tenant = _tenant(stripe_connect_id="acct_d3", payments_enabled=True)
    own = lambda _t: connect.set_connect_status("acct_d3", True)  # noqa: E731
    assert _race(tenant, _writes(tenant, payments_enabled=False), own)
    assert _row(tenant).payments_enabled is True


def _buy(ref):
    return services.apply_featured_purchase(
        tenant_id=Tenant.objects.get(schema_name="public").pk,
        tenant_schema="public",
        listing_kind="stay",
        source_ref="unit-1",
        days=7,
        payment_ref=ref,
    )


def test_two_promotion_payments_at_once_add_up():
    tenant, listing = _tenant(), _listing()
    assert _race(tenant, lambda _cfg: _buy("pi_1"), lambda _t: _buy("pi_2"))
    listing.refresh_from_db()
    assert listing.featured_until > timezone.now() + timedelta(days=13)


def test_one_promotion_payment_delivered_twice_at_once_counts_once():
    tenant, listing = _tenant(), _listing()
    assert _race(tenant, lambda _cfg: _buy("pi_1"), lambda _t: _buy("pi_1"))
    listing.refresh_from_db()
    assert listing.featured_until < timezone.now() + timedelta(days=8)

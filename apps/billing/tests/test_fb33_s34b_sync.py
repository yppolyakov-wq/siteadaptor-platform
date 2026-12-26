"""FB-33 34b: статус подписки решает ответ Stripe, а не тело события.

События приходят не по порядку и повторно; тело говорит только, о каком бизнесе спросить. Ответы
Stripe в замках — настоящие `StripeObject` (`platform_fake.FakeSubscriptions`).
"""

import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
import stripe
from django.db import connection, connections, transaction
from django.utils import timezone

from apps.aggregator import tasks as aggregator_tasks
from apps.billing import services, subscription_sync, tasks, webhooks
from apps.billing.state_machine import ACTIVE, PAST_DUE, SUSPENDED, TRIAL, TRIAL_EXPIRED
from apps.billing.subscription_sync import SyncRetry
from apps.billing.tests.platform_fake import patch_platform, patch_subscriptions, sub, warned
from apps.core.tests.test_fb33_s32abr_race import _env  # noqa: F401 — фикстура
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

OLD = datetime(2027, 1, 1, 12, tzinfo=UTC)
NEW = datetime(2027, 2, 1, 12, tzinfo=UTC)
WAIT = 20

CREATED = "customer.subscription.created"
UPDATED = "customer.subscription.updated"
DELETED = "customer.subscription.deleted"
FAILED = "invoice.payment_failed"
PAID = "checkout.session.completed"


@pytest.fixture(autouse=True)
def reconciled(monkeypatch):
    calls = []
    monkeypatch.setattr(aggregator_tasks.reconcile_aggregator_schema, "delay", calls.append)
    return calls


def _tenant(status=ACTIVE, **kw):
    kw.setdefault("stripe_customer_id", "cus_x")
    kw.setdefault("subscription_ends_at", OLD)
    return TenantFactory(subscription_status=status, **kw)


def _send(event_type, customer="cus_x", **obj):
    if event_type == PAID:
        obj.setdefault("payment_status", "paid")
    webhooks.handle_event(event_type, {"customer": customer, **obj})


def _state(tenant):
    row = Tenant.objects.get(pk=tenant.pk)
    return row.subscription_status, row.subscription_ends_at


# --- не по порядку (четыре случая плана §1) ----------------------------------------------------


def test_late_update_does_not_reopen_a_cancelled_business(monkeypatch):
    tenant = _tenant(PAST_DUE)
    patch_subscriptions(monkeypatch, cus_x=[sub("canceled")])
    _send(UPDATED, status="active", current_period_end=int(NEW.timestamp()))
    assert _state(tenant) == (PAST_DUE, OLD)


def test_late_payment_failure_does_not_touch_a_paying_business(monkeypatch):
    tenant = _tenant()
    patch_subscriptions(monkeypatch, cus_x=[sub("active", end=NEW)])
    _send(FAILED)
    assert _state(tenant) == (ACTIVE, NEW)


def test_late_update_does_not_bring_the_old_date_back(monkeypatch):
    tenant = _tenant(subscription_ends_at=NEW)
    patch_subscriptions(monkeypatch, cus_x=[sub("active", end=NEW)])
    _send(UPDATED, status="active", current_period_end=int(OLD.timestamp()))
    assert _state(tenant) == (ACTIVE, NEW)


def test_created_event_activates(monkeypatch):
    tenant = _tenant(TRIAL, subscription_ends_at=None)
    patch_subscriptions(monkeypatch, cus_x=[sub("active", end=NEW)])
    _send(CREATED, status="incomplete")
    assert _state(tenant) == (ACTIVE, NEW)


def test_deleting_the_old_subscription_keeps_the_new_one(monkeypatch):
    tenant = _tenant()
    patch_subscriptions(monkeypatch, cus_x=[sub("canceled", end=OLD), sub("active", end=NEW)])
    _send(DELETED, status="canceled")
    assert _state(tenant) == (ACTIVE, NEW)


def test_latest_date_of_all_living_subscriptions_wins(monkeypatch):
    tenant = _tenant()
    patch_subscriptions(monkeypatch, cus_x=[sub("trialing", end=NEW), sub("active", end=OLD)])
    _send(UPDATED)
    assert _state(tenant) == (ACTIVE, NEW)


# --- таблица «ответ → запись» -----------------------------------------------------------------


@pytest.mark.parametrize("status", ["past_due", "unpaid", "canceled", "incomplete_expired"])
@pytest.mark.parametrize("event", [UPDATED, DELETED, FAILED])
def test_nothing_alive_is_past_due(monkeypatch, status, event):
    tenant = _tenant()
    patch_subscriptions(monkeypatch, cus_x=[sub(status, end=NEW)])
    _send(event, status="active")
    assert _state(tenant) == (PAST_DUE, OLD)


@pytest.mark.parametrize("status", ["incomplete", "paused"])
def test_undecided_answer_writes_nothing(monkeypatch, status):
    tenant = _tenant()
    patch_subscriptions(monkeypatch, cus_x=[sub(status), sub("canceled")])
    _send(UPDATED, status="canceled")
    assert _state(tenant) == (ACTIVE, OLD)


def test_unknown_status_writes_nothing_and_is_reported(monkeypatch, caplog):
    tenant = _tenant()
    patch_subscriptions(monkeypatch, cus_x=[sub("brand_new_status")])
    _send(UPDATED, status="canceled")
    assert _state(tenant) == (ACTIVE, OLD)
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_unpaid_without_a_date_starts_the_grace_period(monkeypatch):
    """`past_due`: Stripe уже показывает конец НОВОГО периода — отсрочка идёт от его начала."""
    now = timezone.now().replace(microsecond=0)
    start = now - timedelta(days=1)
    tenant = _tenant(subscription_ends_at=None)
    patch_subscriptions(
        monkeypatch, cus_x=[sub("past_due", start=start, end=now + timedelta(days=29))]
    )
    _send(FAILED)
    assert _state(tenant) == (PAST_DUE, start)


def test_unpaid_with_a_finished_period_counts_from_its_end(monkeypatch):
    """Если Stripe период не сдвинул — от конца, а не за месяц до него (иначе закрыли бы сразу)."""
    now = timezone.now().replace(microsecond=0)
    end = now - timedelta(days=1)
    tenant = _tenant(subscription_ends_at=None)
    patch_subscriptions(
        monkeypatch, cus_x=[sub("past_due", start=now - timedelta(days=31), end=end)]
    )
    _send(FAILED)
    assert _state(tenant) == (PAST_DUE, end)


@pytest.mark.parametrize("rows", [[], [sub("canceled")], [sub("past_due")]])
def test_unpaid_without_any_date_counts_from_now(monkeypatch, rows):
    tenant = _tenant(subscription_ends_at=None)
    patch_subscriptions(monkeypatch, cus_x=rows)
    before = timezone.now()
    _send(DELETED)
    status, ends_at = _state(tenant)
    assert status == PAST_DUE
    assert before <= ends_at <= timezone.now()


# --- отказ не открывает, закрытых не открывает ничто ------------------------------------------


@pytest.mark.parametrize("event", [FAILED, DELETED])
@pytest.mark.parametrize("before", [SUSPENDED, TRIAL_EXPIRED])
def test_refusal_event_never_opens(monkeypatch, event, before):
    tenant = _tenant(before, is_active=before != SUSPENDED)
    patch_subscriptions(monkeypatch, cus_x=[sub("active", end=NEW)])
    _send(event)
    assert _state(tenant) == (before, OLD)


@pytest.mark.parametrize("event", [CREATED, UPDATED, PAID])
def test_payment_events_open_a_suspended_business(monkeypatch, event):
    tenant = _tenant(SUSPENDED, is_active=False)
    patch_subscriptions(monkeypatch, cus_x=[sub("active", end=NEW)])
    _send(event)
    assert _state(tenant) == (ACTIVE, NEW)
    assert Tenant.objects.get(pk=tenant.pk).is_active is True


@pytest.mark.parametrize("event", [CREATED, UPDATED, PAID, FAILED, DELETED])
def test_paid_but_closed_business_is_opened_only_by_the_owner(monkeypatch, event):
    """Решение владельца: закрытых оплативших открывает он сам, по каждому."""
    tenant = _tenant(ACTIVE, is_active=False)
    patch_subscriptions(monkeypatch, cus_x=[sub("active", end=NEW)])
    _send(event)
    assert Tenant.objects.get(pk=tenant.pk).is_active is False


# --- Stripe не ответил или отказал ------------------------------------------------------------


ERRORS = [
    stripe.error.APIConnectionError("secret@example.org"),
    stripe.error.APIError("secret@example.org", http_status=500),
    stripe.error.RateLimitError("secret@example.org", http_status=429),
    stripe.error.AuthenticationError("secret@example.org", http_status=401),
    stripe.error.PermissionError("secret@example.org", http_status=403),
]


@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__)
@pytest.mark.parametrize("event", [UPDATED, DELETED, FAILED, PAID])
def test_stripe_failure_writes_nothing(monkeypatch, caplog, error, event):
    tenant = _tenant(enabled_modules=["catalog"])
    patch_subscriptions(monkeypatch).error = error
    with pytest.raises(SyncRetry):
        _send(event, status="canceled")
    assert _state(tenant) == (ACTIVE, OLD)
    assert Tenant.objects.get(pk=tenant.pk).enabled_modules == ["catalog"]
    assert type(error).__name__ in caplog.text
    assert "secret@example.org" not in caplog.text


@pytest.mark.parametrize("error", ERRORS[3:], ids=lambda e: type(e).__name__)
def test_wrong_key_is_an_error_for_the_operator(monkeypatch, caplog, error):
    _tenant()
    patch_subscriptions(monkeypatch).error = error
    with pytest.raises(SyncRetry):
        _send(UPDATED)
    assert any(r.levelname == "ERROR" for r in caplog.records)


@pytest.mark.parametrize("event", [UPDATED, FAILED])
def test_missing_customer_does_not_close(monkeypatch, caplog, event):
    tenant = _tenant()
    patch_subscriptions(monkeypatch).missing = {"cus_x"}
    with pytest.raises(SyncRetry):
        _send(event, status="canceled")
    assert _state(tenant) == (ACTIVE, OLD)
    assert "secret@example.org" not in caplog.text


def test_missing_customer_closes_only_on_deletion_with_an_empty_search(monkeypatch):
    tenant = _tenant()
    fake = patch_subscriptions(monkeypatch)
    fake.missing = {"cus_x"}
    fake.search_error = stripe.error.APIConnectionError("down")
    with pytest.raises(SyncRetry):
        _send(DELETED)
    assert _state(tenant) == (ACTIVE, OLD)
    fake.search_error = None
    _send(DELETED)
    assert _state(tenant) == (PAST_DUE, OLD)


def test_unread_pages_do_not_close(monkeypatch, caplog):
    tenant = _tenant()
    patch_subscriptions(monkeypatch, cus_x=[sub("canceled")]).has_more = True
    _send(DELETED)
    assert _state(tenant) == (ACTIVE, OLD)
    assert any(r.levelname == "ERROR" for r in caplog.records)


# --- два клиента Stripe -----------------------------------------------------------------------


@pytest.mark.parametrize("event", [DELETED, FAILED, UPDATED])
def test_business_paying_as_another_customer_stays_open(monkeypatch, event):
    """В базе второй клиент, платит первый: находит только поиск по `metadata`."""
    tenant = _tenant(stripe_customer_id="cus_2")
    patch_subscriptions(
        monkeypatch, cus_1=[sub("active", end=NEW, tenant=tenant)], cus_2=[sub("canceled")]
    )
    _send(event, customer="cus_2", status="canceled")
    assert _state(tenant) == (ACTIVE, NEW)


def test_search_failure_does_not_close(monkeypatch):
    tenant = _tenant()
    fake = patch_subscriptions(monkeypatch, cus_x=[sub("canceled")])
    fake.search_error = stripe.error.APIConnectionError("down")
    with pytest.raises(SyncRetry):
        _send(DELETED)
    assert _state(tenant) == (ACTIVE, OLD)


def test_stale_search_index_does_not_keep_a_cancelled_business(monkeypatch):
    """Индекс поиска отстаёт: «живая» строка из него — не ответ, подписки читает `list`."""
    tenant = _tenant()
    gone = sub("canceled", id="sub_1", tenant=tenant)
    fake = patch_subscriptions(monkeypatch, cus_x=[gone], cus_1=[dict(gone, id="sub_2")])
    fake.index = {
        "cus_x": [dict(gone, status="active")],
        "cus_1": [dict(gone, id="sub_2", status="active")],
    }
    _send(DELETED)
    assert _state(tenant) == (PAST_DUE, OLD)


def test_subscription_of_another_business_does_not_count(monkeypatch):
    """Чужой клиент нашёлся поиском: считаем только подписки с меткой нашего бизнеса."""
    other = TenantFactory(stripe_customer_id="cus_o")
    tenant = _tenant()
    patch_subscriptions(
        monkeypatch,
        cus_x=[],
        cus_o=[sub("active", end=NEW, tenant=other), sub("canceled", tenant=tenant)],
    )
    _send(DELETED)
    assert _state(tenant) == (PAST_DUE, OLD)


def test_event_naming_two_businesses_changes_neither(monkeypatch, caplog):
    first, second = _tenant(), TenantFactory(subscription_status=TRIAL, stripe_customer_id="cus_y")
    fake = patch_subscriptions(monkeypatch, cus_x=[sub("canceled")])
    _send(UPDATED, metadata={"tenant_id": str(second.pk)})
    assert fake.calls == []
    assert _state(first) == (ACTIVE, OLD)
    assert _state(second)[0] == TRIAL
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_unknown_business_is_not_asked_about(monkeypatch, caplog):
    fake = patch_subscriptions(monkeypatch)
    _send(UPDATED, customer="cus_nobody")
    assert fake.calls == []
    assert "not resolved" in caplog.text


# --- второй клиент не заводится ----------------------------------------------------------------


def test_customer_written_meanwhile_is_used(monkeypatch):
    stale = _tenant(stripe_customer_id="")
    Tenant.objects.filter(pk=stale.pk).update(stripe_customer_id="cus_first")
    patch_platform(monkeypatch)  # создание клиента — ошибка теста
    assert services.ensure_stripe_customer(stale) == "cus_first"
    assert stale.stripe_customer_id == "cus_first"


def test_customer_written_during_the_request_is_not_replaced(monkeypatch):
    tenant = _tenant(stripe_customer_id="")

    def create(**params):
        Tenant.objects.filter(pk=tenant.pk).update(stripe_customer_id="cus_first")
        return {"id": "cus_second"}

    patch_platform(monkeypatch, customers=create)
    assert services.ensure_stripe_customer(tenant) == "cus_first"
    assert Tenant.objects.get(pk=tenant.pk).stripe_customer_id == "cus_first"


def test_customer_is_created_with_a_key_of_business_params_and_hour(monkeypatch):
    """Тот же запрос — тот же ключ; другое имя — другой (иначе Stripe отказывал бы сутки)."""
    tenant, keys = _tenant(stripe_customer_id=""), []
    client = patch_platform(monkeypatch)

    def create(params=None, options=None):
        keys.append((options or {}).get("idempotency_key"))
        raise stripe.error.APIConnectionError("down")

    client.v1.customers.create = create
    for name in ("Eins", "Eins", "Zwei"):
        tenant.name = name
        with pytest.raises(stripe.error.APIConnectionError):
            services.ensure_stripe_customer(tenant)
    assert keys[0] and keys[0] == keys[1] != keys[2]
    assert str(tenant.pk) in keys[0]
    assert "Eins" not in keys[0]


# --- суточный проход --------------------------------------------------------------------------


def _overdue(**kw):
    # отсрочка — 14 дней (34b3)
    since = timezone.now() - timedelta(days=15)
    return warned(_tenant(PAST_DUE, subscription_ends_at=since, **kw))


def test_daily_pass_does_not_close_a_paying_business(monkeypatch):
    tenant = _overdue()
    patch_subscriptions(monkeypatch, cus_x=[sub("active", end=NEW)])
    assert tasks.roll_subscription_lifecycle()["suspended"] == 0
    assert _state(tenant) == (ACTIVE, NEW)


def test_daily_pass_waits_when_stripe_does_not_answer(monkeypatch):
    tenant = _overdue()
    patch_subscriptions(monkeypatch).error = stripe.error.APIConnectionError("down")
    assert tasks.roll_subscription_lifecycle()["suspended"] == 0
    assert _state(tenant)[0] == PAST_DUE


def test_daily_pass_waits_when_the_answer_is_incomplete(monkeypatch):
    tenant = _overdue()
    patch_subscriptions(monkeypatch, cus_x=[sub("canceled")]).has_more = True
    assert tasks.roll_subscription_lifecycle()["suspended"] == 0
    assert _state(tenant)[0] == PAST_DUE


@pytest.mark.parametrize("status", ["past_due", "canceled", "unpaid", "incomplete"])
def test_daily_pass_closes_the_unpaid_one(monkeypatch, status):
    tenant = _overdue()
    patch_subscriptions(monkeypatch, cus_x=[sub(status)])
    assert tasks.roll_subscription_lifecycle()["suspended"] == 1
    assert _state(tenant)[0] == SUSPENDED


def test_daily_pass_does_not_open_a_closed_shop(monkeypatch):
    tenant = _overdue(is_active=False)
    patch_subscriptions(monkeypatch, cus_x=[sub("active", end=NEW)])
    assert tasks.roll_subscription_lifecycle()["suspended"] == 0
    row = Tenant.objects.get(pk=tenant.pk)
    assert (row.subscription_status, row.is_active) == (PAST_DUE, False)


def test_daily_pass_stops_asking_a_dead_stripe(monkeypatch):
    """Каждый вопрос — до 10 с: после трёх отказов подряд остальных сегодня не спрашиваем."""
    rows = [_overdue(stripe_customer_id=f"cus_{i}") for i in range(6)]
    never_paid = _overdue(stripe_customer_id="")
    fake = patch_subscriptions(monkeypatch)
    fake.error = stripe.error.APIConnectionError("down")
    tasks.roll_subscription_lifecycle()
    assert len(fake.calls) == 3
    assert {_state(t)[0] for t in rows} == {PAST_DUE}
    assert _state(never_paid)[0] == SUSPENDED


# --- время и порядок --------------------------------------------------------------------------


def test_total_time_of_all_questions_is_capped(monkeypatch):
    tenant = _tenant()
    fake = patch_subscriptions(monkeypatch, cus_x=[sub("canceled")], cus_1=[sub("canceled")])
    clock = [0.0]
    monkeypatch.setattr(subscription_sync, "_clock", lambda: clock[0])

    def slow(_name):
        assert sum(fake.timeouts[-1]) <= subscription_sync.TOTAL_SECONDS - clock[0] + 0.01
        clock[0] += 5

    fake.on_call = slow
    with pytest.raises(SyncRetry):
        webhooks.handle_event(
            UPDATED, {"customer": "cus_1", "metadata": {"tenant_id": str(tenant.pk)}}
        )
    assert len(fake.calls) == 2, "третьего вопроса нет — время вышло"
    assert fake.timeouts[0] == (3, 5)
    assert _state(tenant) == (ACTIVE, OLD)


def test_client_has_no_library_retries(settings):
    from apps.billing import connect

    settings.STRIPE_LIVE_MODE = False
    settings.STRIPE_TEST_SECRET_KEY = "sk_test_34b"
    client = connect._sync_client((3, 5))
    assert client._requestor._options.max_network_retries == 0
    assert client._requestor._client._timeout == (3, 5)


@pytest.mark.django_db(transaction=True)
def test_busy_platform_lock_gives_up_quickly(monkeypatch):
    tenant = TenantFactory(schema_name="public", stripe_customer_id="cus_x")
    fake = patch_subscriptions(monkeypatch, cus_x=[sub("active")])
    held, done = threading.Event(), threading.Event()

    def other():
        try:
            with transaction.atomic(), connection.cursor() as cur:
                cur.execute("SELECT pg_advisory_xact_lock(%s)", [subscription_sync.LOCK_KEY])
                held.set()
                done.wait(WAIT)
        finally:
            held.set()
            connections.close_all()

    thread = threading.Thread(target=other)
    thread.start()
    try:
        assert held.wait(WAIT)
        began = time.monotonic()
        with pytest.raises(SyncRetry):
            _send(UPDATED)
        assert 1.5 < time.monotonic() - began < 4
    finally:
        done.set()
        thread.join(WAIT)
    assert fake.calls == []
    assert Tenant.objects.get(pk=tenant.pk).subscription_status == TRIAL
    with connection.cursor() as cur:
        cur.execute("SHOW lock_timeout")
        assert cur.fetchone()[0] == "0", "лимит ожидания — только на эту транзакцию"


@pytest.mark.django_db(transaction=True)
def test_second_event_asks_stripe_after_the_first_wrote(monkeypatch):
    """Порядок записи = порядок чтения: иначе старый ответ лёг бы поверх нового."""
    tenant = TenantFactory(
        schema_name="public", stripe_customer_id="cus_x", subscription_status=PAST_DUE
    )
    fake = patch_subscriptions(monkeypatch, cus_x=[sub("active", end=NEW)])
    first_in, seen, errors = threading.Event(), [], []

    def on_call(name):
        if name != "list":
            return
        seen.append(Tenant.objects.get(pk=tenant.pk).subscription_status)
        if len(seen) == 1:
            first_in.set()
            time.sleep(1)  # второй обязан ждать всё это время
        else:
            fake.customers["cus_x"] = [sub("canceled")]

    fake.on_call = on_call

    def second():
        try:
            first_in.wait(WAIT)
            _send(UPDATED)
        except Exception as exc:  # noqa: BLE001 — ошибка потока — в проверку
            errors.append(exc)
        finally:
            connections.close_all()

    thread = threading.Thread(target=second)
    thread.start()
    _send(UPDATED)
    thread.join(WAIT)
    assert not errors, errors
    assert seen == [PAST_DUE, ACTIVE]
    assert Tenant.objects.get(pk=tenant.pk).subscription_status == PAST_DUE


@pytest.mark.django_db(transaction=True)
def test_business_row_is_free_while_stripe_is_asked(monkeypatch):
    """Долгий ответ Stripe не держит строку бизнеса: админка и сайт пишут её свободно."""
    tenant = TenantFactory(schema_name="public", stripe_customer_id="cus_x")
    fake = patch_subscriptions(monkeypatch, cus_x=[sub("active", end=NEW)])
    errors = []

    def write():
        try:
            with transaction.atomic(), connection.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '1s'")
                Tenant.objects.filter(pk=tenant.pk).update(name="Neu")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            connections.close_all()

    def on_call(_name):
        thread = threading.Thread(target=write)
        thread.start()
        thread.join(WAIT)

    fake.on_call = on_call
    _send(UPDATED)
    assert not errors, errors
    row = Tenant.objects.get(pk=tenant.pk)
    assert (row.name, row.subscription_status) == ("Neu", ACTIVE)

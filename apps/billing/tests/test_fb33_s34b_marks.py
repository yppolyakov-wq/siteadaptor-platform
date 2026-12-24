"""FB-33 34b: событие Stripe отмечается обработанным ПОСЛЕ успеха; режим (live/test) сверяется.

До среза отметка ставилась до обработки: процесс убит посреди события — повтор Stripe получал 200,
оплата терялась. Подпись настоящая, подменяется только обработчик.
"""

import hashlib
import hmac
import json
import time
import uuid

import pytest
import stripe
from django.core.cache import cache
from django.test import RequestFactory

from apps.aggregator import tasks as aggregator_tasks
from apps.billing import webhooks
from apps.billing.state_machine import ACTIVE, TRIAL
from apps.billing.tests.platform_fake import patch_subscriptions, sub
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

SECRET = "whsec_34b"


@pytest.fixture(autouse=True)
def _secret(settings):
    settings.STRIPE_WEBHOOK_SECRET = SECRET
    settings.STRIPE_LIVE_MODE = False


def _event(event_type="ping", obj=None, **extra):
    evt = {"id": f"evt_{uuid.uuid4().hex}", "object": "event", "type": event_type}
    return {**evt, "data": {"object": obj or {}}, "livemode": False, **extra}


def _send(event):
    payload = json.dumps(event).encode()
    ts = int(time.time())
    sig = hmac.new(SECRET.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return webhooks.stripe_webhook(
        RequestFactory().post(
            "/stripe/webhook/",
            data=payload,
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE=f"t={ts},v1={sig}",
        )
    ).status_code


def _key(event):
    return f"stripe_evt:{event['id']}"


def _handler(monkeypatch, *outcomes):
    """Обработчик: по одному исходу на вызов (исключение — бросить), дальше — успех."""
    calls, left = [], list(outcomes)

    def handle(*args, **kw):
        calls.append(args)
        if left:
            raise left.pop(0)

    monkeypatch.setattr(webhooks, "handle_event", handle)
    return calls


def test_killed_process_does_not_lose_the_event(monkeypatch):
    calls, event = _handler(monkeypatch, SystemExit()), _event()
    with pytest.raises(SystemExit):
        _send(event)
    assert _send(event) == 409, "ещё «в работе» — Stripe повторит, а не 200"
    assert len(calls) == 1
    cache.delete(_key(event))  # срок отметки вышел
    assert _send(event) == 200
    assert len(calls) == 2


def test_busy_mark_outlives_the_worker_but_not_the_retry(monkeypatch):
    """Срок «в работе» — больше таймаута gunicorn (180 с) и намного меньше трёх суток."""
    seen = {}

    def handle(*args, **kw):
        seen["ttl"] = cache._cache.get_client().ttl(cache.make_key(seen["key"]))

    monkeypatch.setattr(webhooks, "handle_event", handle)
    event = _event()
    seen["key"] = _key(event)
    assert _send(event) == 200
    assert 180 < seen["ttl"] <= 300
    assert cache._cache.get_client().ttl(cache.make_key(_key(event))) > 2 * 24 * 3600


def test_repeat_during_processing_is_refused_and_after_success_is_accepted(monkeypatch):
    event, inner = _event(), []
    monkeypatch.setattr(webhooks, "handle_event", lambda *a, **k: inner.append(_send(event)))
    assert _send(event) == 200
    assert inner == [409]
    assert _send(event) == 200
    assert inner == [409], "после успеха — не обрабатывается второй раз"


def test_mark_of_the_previous_release_still_counts_as_done(monkeypatch):
    calls, event = _handler(monkeypatch), _event()
    cache.set(_key(event), "1", 60)
    assert _send(event) == 200
    assert calls == []


def test_failed_processing_is_repeated(monkeypatch):
    calls, event = _handler(monkeypatch, RuntimeError("db")), _event()
    with pytest.raises(RuntimeError):
        _send(event)
    assert _send(event) == 200
    assert len(calls) == 2


def test_redis_down_before_processing_refuses(monkeypatch, caplog):
    calls = _handler(monkeypatch)

    def down(*a, **k):
        raise ConnectionError("redis")

    monkeypatch.setattr(webhooks.cache, "add", down)
    assert _send(_event()) == 503
    assert calls == []
    assert caplog.records


def test_redis_down_after_processing_is_still_success(monkeypatch, caplog):
    calls = _handler(monkeypatch)

    def down(*a, **k):
        raise ConnectionError("redis")

    monkeypatch.setattr(webhooks.cache, "set", down)
    assert _send(_event()) == 200
    assert len(calls) == 1
    assert "mark" in caplog.text


# --- режим ------------------------------------------------------------------------------------


@pytest.mark.parametrize("extra", [{}, {"account": "acct_1"}])
def test_live_event_while_live_is_off_is_kept_by_stripe(monkeypatch, caplog, extra):
    """Забытая настройка не теряет настоящий платёж: 503, отметки нет, после правки — обработка."""
    calls, event = _handler(monkeypatch), _event(livemode=True, **extra)
    assert _send(event) == 503
    assert calls == [] and cache.get(_key(event)) is None
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_test_event_on_the_live_platform_changes_nothing(monkeypatch, settings):
    settings.STRIPE_LIVE_MODE = True
    calls, event = _handler(monkeypatch), _event(livemode=False)
    assert _send(event) == 200
    assert calls == []


def test_live_event_on_the_live_platform_is_processed(monkeypatch, settings):
    settings.STRIPE_LIVE_MODE = True
    calls = _handler(monkeypatch)
    assert _send(_event(livemode=True)) == 200
    assert len(calls) == 1


def test_event_without_mode_is_processed_with_a_warning(monkeypatch, caplog):
    calls, event = _handler(monkeypatch), _event()
    del event["livemode"]
    assert _send(event) == 200
    assert len(calls) == 1
    assert "livemode" in caplog.text


# --- сквозь вьюху -----------------------------------------------------------------------------


def test_stripe_outage_answers_503_and_the_repeat_finishes(monkeypatch):
    tenant = TenantFactory(subscription_status=TRIAL, stripe_customer_id="cus_x")
    fake = patch_subscriptions(monkeypatch, cus_x=[sub("active")])
    fake.error = stripe.error.APIConnectionError("timeout")
    event = _event("customer.subscription.updated", {"customer": "cus_x", "status": "active"})
    assert _send(event) == 503
    tenant.refresh_from_db()
    assert tenant.subscription_status == TRIAL
    fake.error = None
    assert _send(event) == 200
    tenant.refresh_from_db()
    assert tenant.subscription_status == ACTIVE


@pytest.mark.django_db(transaction=True)
def test_broker_down_does_not_fail_a_booked_payment(monkeypatch):
    """Оплата записана; листинги вернёт ночная сверка — событие не падает."""
    tenant = TenantFactory(
        schema_name="public", subscription_status=TRIAL, stripe_customer_id="cus_x"
    )

    def down(schema):
        raise ConnectionError("broker")

    monkeypatch.setattr(aggregator_tasks.reconcile_aggregator_schema, "delay", down)
    patch_subscriptions(monkeypatch, cus_x=[sub("active")])
    event = _event("customer.subscription.updated", {"customer": "cus_x"})
    assert _send(event) == 200
    tenant.refresh_from_db()
    assert tenant.subscription_status == ACTIVE


def test_connect_status_of_an_unknown_account_is_reported(caplog):
    webhooks.handle_event(
        "account.updated", {"id": "acct_none", "charges_enabled": True}, account="acct_none"
    )
    assert "acct_none" in caplog.text

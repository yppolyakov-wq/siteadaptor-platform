"""25a-stripe-get: вебхук работает с ОБЫЧНЫМ dict, а не с объектом Stripe SDK.

stripe ≥ 15: `StripeObject` не наследует `dict`. Методы `.get/.items/...` ему возвращает
только shim `dj-stripe` (`djstripe/_stripe_compat.py`, грузится в `AppConfig.ready`), а
`isinstance(x, dict)` для вложенного объекта ложно всегда — адрес плательщика из
`customer_details` (FB-33 M2i-7) у настоящего события терялся молча. Тесты подавали dict
через подмену `construct_event` и этого не видели — здесь подпись НАСТОЯЩАЯ.
"""

import ast
import hashlib
import hmac
import json
import time
import uuid
from pathlib import Path

import pytest
from django.core.cache import cache
from django.test import RequestFactory

from apps.billing import webhooks

pytestmark = pytest.mark.django_db

SECRET = "whsec_25a_platform"
CONNECT = "whsec_25a_connect"
ROOT = Path(__file__).resolve().parents[3]


def _request(event: dict, secret: str = SECRET):
    cache.delete(f"stripe_evt:{event['id']}")
    payload = json.dumps(event).encode()
    ts = int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return RequestFactory().post(
        "/stripe/webhook/",
        data=payload,
        content_type="application/json",
        HTTP_STRIPE_SIGNATURE=f"t={ts},v1={sig}",
    )


def _event(event_type: str, obj: dict, account: str = "") -> dict:
    evt = {
        "id": f"evt_{uuid.uuid4().hex[:12]}",
        "object": "event",
        "type": event_type,
        "data": {"object": obj},
    }
    if account:
        evt["account"] = account
    return evt


def _plain(value) -> bool:
    """Только dict/list/скаляры JSON на всю глубину — ни одного объекта SDK."""
    if isinstance(value, dict):
        return type(value) is dict and all(_plain(v) for v in value.values())
    if isinstance(value, list):
        return all(_plain(v) for v in value)
    return value is None or isinstance(value, (str, int, float, bool))


CASES = [
    (
        "checkout.session.completed",
        {
            "object": "checkout.session",
            "id": "cs_1",
            "metadata": {"kind": "order_payment", "tenant_schema": "t1", "order_id": "1"},
            "customer_details": {"email": "kunde@example.org"},
        },
        "acct_1",
    ),
    (
        "payment_intent.succeeded",
        {"object": "payment_intent", "id": "pi_1", "metadata": {}, "charges": {"data": []}},
        "",
    ),
    (
        "charge.refunded",
        {"object": "charge", "id": "ch_1", "metadata": {}, "refunds": {"data": [{"id": "re_1"}]}},
        "",
    ),
    ("account.updated", {"object": "account", "id": "acct_9", "metadata": {}}, "acct_9"),
]


@pytest.mark.parametrize("event_type,obj,account", CASES)
def test_handle_event_gets_plain_dict_from_signed_event(
    settings, monkeypatch, event_type, obj, account
):
    settings.STRIPE_WEBHOOK_SECRET = SECRET
    settings.STRIPE_CONNECT_WEBHOOK_SECRET = CONNECT
    seen = {}

    def spy(etype, o, account="", event_id=""):
        seen.update(etype=etype, obj=o, account=account, event_id=event_id)

    monkeypatch.setattr(webhooks, "handle_event", spy)
    evt = _event(event_type, obj, account)
    resp = webhooks.stripe_webhook(_request(evt, CONNECT if account else SECRET))

    assert resp.status_code == 200
    assert seen["etype"] == event_type
    assert seen["obj"] == obj
    assert _plain(seen["obj"]), type(seen["obj"])
    assert seen["account"] == account
    assert seen["event_id"] == evt["id"]


def test_order_payment_keeps_payer_email_from_signed_event(settings, monkeypatch):
    """Красный на `main`: `isinstance(customer_details, dict)` ложно для StripeObject."""
    settings.STRIPE_WEBHOOK_SECRET = SECRET
    settings.STRIPE_CONNECT_WEBHOOK_SECRET = CONNECT
    captured = {}

    def fake_paid(**kw):
        captured.update(kw)
        return True

    monkeypatch.setattr(webhooks, "_connect_account_ok", lambda meta, account: True)
    monkeypatch.setattr("apps.orders.payments.mark_order_paid", fake_paid)
    obj = dict(CASES[0][1], payment_intent="pi_7", amount_total=1250, payment_status="paid")
    resp = webhooks.stripe_webhook(
        _request(_event("checkout.session.completed", obj, "acct_1"), CONNECT)
    )

    assert resp.status_code == 200
    assert captured["payer_email"] == "kunde@example.org"
    assert captured["amount_cents"] == 1250
    assert captured["payment_intent"] == "pi_7"


def test_construct_event_result_is_never_read():
    """Сторож: результат `construct_event` (объект SDK) не читают — только проверка подписи;
    событие дальше — `json.loads` проверенного тела. Новый `.get` на объекте SDK не появится."""
    offenders = []
    for path in (ROOT / "apps").rglob("*.py"):
        if "tests" in path.parts:
            continue
        src = path.read_text(encoding="utf-8")
        if "construct_event" not in src:
            continue
        tree = ast.parse(src)
        parents = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "construct_event"
                and not isinstance(parents.get(node), ast.Expr)
            ):
                offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert offenders == [], offenders


def test_signed_malformed_body_is_400(settings):
    """Битое тело с верной подписью — 400 (JSONDecodeError — ValueError), не 500."""
    settings.STRIPE_WEBHOOK_SECRET = SECRET
    payload = b'{"id": "evt_bad", '
    ts = int(time.time())
    sig = hmac.new(SECRET.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    request = RequestFactory().post(
        "/stripe/webhook/",
        data=payload,
        content_type="application/json",
        HTTP_STRIPE_SIGNATURE=f"t={ts},v1={sig}",
    )
    assert webhooks.stripe_webhook(request).status_code == 400

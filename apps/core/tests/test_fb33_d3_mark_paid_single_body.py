"""FB-33 D3 (стопка 20, S13-mark-paid): тело вебхука оплаты — одно.

Запись, номер и билет зовут один помощник `payment_holds.mark_deal_paid` (различия вида —
параметрами: целевое состояние оплаты, «подтверждает только владелец», шаг после оплаты);
второй платёж заказа решается и пишется теми же `payment_holds.is_extra_payment` и
`record_extra_payment`, что у прочих видов. Проверка — подменой помощника, без грепа по
исходнику. Поведение (Л1) держит `test_fb33_d3_mark_paid_characterization.py`.
"""

import uuid

import pytest
from django.db import connection

from apps.core import payment_holds
from apps.core.tests.test_fb33_d3_mark_paid_characterization import (  # noqa: F401
    _call,
    _clean_cache,
    _make,
    _urlconf,
    advance_spy,
    biz,
    fake_stripe,
)

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.xfail(strict=True, reason="FB-33 D3: тело ещё не сведено"),
]


@pytest.mark.parametrize("kind", ("booking", "stay", "ticket"))
def test_three_kinds_delegate_to_one_body(kind, monkeypatch):
    seen = []
    sentinel = object()

    def spy(k, **kw):
        seen.append((k, kw))
        return sentinel

    monkeypatch.setattr(payment_holds, "mark_deal_paid", spy, raising=False)
    deal_id = str(uuid.uuid4())
    got = _call(kind, deal_id, "pi_x", amount=123)
    assert got is sentinel
    assert len(seen) == 1
    k, kw = seen[0]
    assert k == kind
    assert kw["tenant_schema"] == connection.schema_name
    assert kw["deal_id"] == deal_id
    assert kw["payment_intent"] == "pi_x"
    assert kw["amount_cents"] == 123


@pytest.mark.usefixtures("fake_stripe")
def test_order_second_payment_goes_through_shared_helpers(monkeypatch):
    decided, written = [], []
    real_is, real_rec = payment_holds.is_extra_payment, payment_holds.record_extra_payment

    def is_spy(kind, obj, intent, **kw):
        result = real_is(kind, obj, intent, **kw)
        decided.append((kind, intent, result))
        return result

    def rec_spy(kind, obj, **kw):
        written.append((kind, kw.get("intent"), kw.get("amount_cents")))
        return real_rec(kind, obj, **kw)

    monkeypatch.setattr(payment_holds, "is_extra_payment", is_spy)
    monkeypatch.setattr(payment_holds, "record_extra_payment", rec_spy)
    order = _make("order")
    _call("order", str(order.pk), "pi_main")
    _call("order", str(order.pk), "pi_second", amount=777)
    assert ("order", "pi_second", True) in decided
    assert written == [("order", "pi_second", 777)]

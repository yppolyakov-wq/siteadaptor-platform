"""FB-33 25c (20-await-q): «онлайн не оплачен, Checkout не завершён» — одно условие
`payments.awaiting_online_payment_q()` для доски KDS, напоминания об оплате и предиката
«оплата в пути» (`payment_processing` — его дополнение). Набор заказов прежний."""

import inspect

import pytest

from apps.orders import payments, tasks, views
from apps.orders.models import Order
from apps.orders.tests.test_fb33_m2i71_abandoned import _order

pytestmark = pytest.mark.django_db


def test_awaiting_q_selects_exactly_unfinished_online_checkouts():
    waiting = _order(hours_ago=1)
    in_flight = _order(hours_ago=1, stripe_payment_intent="pi_x")
    paid = _order(hours_ago=1, payment_state=Order.PAYMENT_PAID)
    cash = _order(hours_ago=1, method=Order.METHOD_ON_SITE)
    got = set(
        Order.objects.filter(payments.awaiting_online_payment_q()).values_list("pk", flat=True)
    )
    assert waiting.pk in got
    assert not {in_flight.pk, paid.pk, cash.pk} & got
    assert payments.payment_processing(in_flight) and not payments.payment_processing(waiting)


def test_kds_and_reminder_use_the_one_condition():
    for fn in (views._kds_unpaid_online_q, tasks.send_due_payment_reminders):
        src = inspect.getsource(fn)
        assert "awaiting_online_payment_q()" in src
        assert 'stripe_payment_intent=""' not in src

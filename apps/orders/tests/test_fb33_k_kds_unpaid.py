"""FB-33 стопка 20, срез K: кухонная доска (KDS).

- S13-§10.2-L6: онлайн-заказ «new», оплата которого не дошла (Stripe, не оплачен, Checkout не
  завершён — нет `stripe_payment_intent`), не стоит в голове доски: идёт после остальных, среди
  таких — старые сверху. Оплата «в пути» (`stripe_payment_intent` есть) — обычный заказ.
- 5.4: ответы на свои вопросы расшифровываются только у показанных заказов (потолок D2).
"""

import uuid

import pytest
from django.contrib.auth import get_user_model
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory
from django.utils import timezone

from apps.catalog.tests.factories import ProductFactory
from apps.core import form_answers
from apps.orders import services, views
from apps.orders.models import Order
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _tenant_urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _req():
    request = RequestFactory().get("/dashboard/orders/kitchen/board/")
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    owner = uuid.uuid4().hex[:8]
    request.user = get_user_model().objects.create_user(
        username=f"k-{owner}", email=f"k-{owner}@test.de", password="pw12345678"
    )
    request.tenant = TenantFactory.build(business_type="restaurant", disabled_modules=[])
    return request


def _orders(n):
    """`n` активных заказов по порядку создания (старые — первые)."""
    product = ProductFactory(name={"de": "Brot"})
    start = timezone.now() - timezone.timedelta(hours=2)
    made = []
    for i in range(n):
        order = services.create_order(items=[(product, 1)], name=f"K{i}")
        Order.objects.filter(pk=order.pk).update(created_at=start + timezone.timedelta(minutes=i))
        made.append(order.pk)
    return made


def _online_unpaid(pk, *, intent=""):
    Order.objects.filter(pk=pk).update(
        status=Order.STATUS_NEW,
        payment_method=Order.METHOD_STRIPE,
        payment_state=Order.PAYMENT_UNPAID,
        stripe_payment_intent=intent,
    )


def _shown():
    return [o.pk for o in views._kitchen_context(_req())["orders"]]


def test_unpaid_online_new_is_not_at_the_head():
    a, b, c, d = _orders(4)
    _online_unpaid(a)
    _online_unpaid(c)
    assert _shown() == [b, d, a, c]


def test_paid_or_on_site_orders_keep_fifo():
    a, b, c = _orders(3)
    Order.objects.filter(pk=a).update(
        payment_method=Order.METHOD_STRIPE, payment_state=Order.PAYMENT_PAID
    )
    Order.objects.filter(pk=b).update(
        payment_method=Order.METHOD_ON_SITE, payment_state=Order.PAYMENT_UNPAID
    )
    assert _shown() == [a, b, c]


def test_payment_in_transit_keeps_its_place():
    """SEPA/Klarna: Checkout завершён, деньги в пути — заказ на своём месте."""
    a, b = _orders(2)
    _online_unpaid(a, intent="pi_k_transit")
    assert _shown() == [a, b]


def test_confirmed_unpaid_online_keeps_its_place():
    """Владелец уже принял онлайн-заказ без оплаты — решение за ним, доска не переставляет."""
    a, b = _orders(2)
    _online_unpaid(a)
    Order.objects.filter(pk=a).update(status=Order.STATUS_CONFIRMED)
    assert _shown() == [a, b]


def test_unpaid_online_beyond_limit_still_counted(monkeypatch):
    monkeypatch.setattr(views, "KDS_MAX_ORDERS", 2)
    a, b, c = _orders(3)
    _online_unpaid(a)
    ctx = views._kitchen_context(_req())
    assert [o.pk for o in ctx["orders"]] == [b, c]
    # решение владельца (стопка 20, K-6): брошенный Checkout за потолком в «davon N neu» не идёт
    assert ctx["kds_more"] == 1 and ctx["kds_more_new"] == 0


def test_answers_decoded_only_for_shown(monkeypatch):
    """5.4: расшифровка ответов ограничена показанными (потолок доски)."""
    monkeypatch.setattr(views, "KDS_MAX_ORDERS", 2)
    _orders(5)
    calls = []
    real = form_answers.rows

    def counting(stored):
        calls.append(1)
        return real(stored)

    monkeypatch.setattr(form_answers, "rows", counting)
    views._kitchen_context(_req())
    assert len(calls) == 2


def test_equal_created_at_ordered_by_pk():
    """Равное `created_at` — порядок стабилен: последний ключ сортировки `pk`."""
    pks = _orders(4)
    same = timezone.now() - timezone.timedelta(hours=1)
    # обновляем в обратном порядке — физический порядок строк расходится с pk
    for pk in reversed(pks):
        Order.objects.filter(pk=pk).update(created_at=same)
    assert list(views._active_kitchen_orders().query.order_by)[-1] == "pk"
    assert _shown() == sorted(pks)


def test_kds_more_new_excludes_unpaid_online():
    """K-6 (решение владельца): «davon N neu» за потолком не считает брошенные Checkout —
    то же условие, что уводит заказ в хвост; `kds_more` их по-прежнему считает."""
    pks = _orders(views.KDS_MAX_ORDERS + 3)
    paid, abandoned = pks[: views.KDS_MAX_ORDERS], pks[views.KDS_MAX_ORDERS :]
    Order.objects.filter(pk__in=paid).update(
        payment_method=Order.METHOD_STRIPE, payment_state=Order.PAYMENT_PAID
    )
    for pk in abandoned:
        _online_unpaid(pk)
    ctx = views._kitchen_context(_req())
    assert [o.pk for o in ctx["orders"]] == paid
    assert ctx["kds_more"] == 3
    assert ctx["kds_more_new"] == 0, "брошенный Checkout посчитан в «davon N neu»"


def test_kds_more_new_counts_payment_in_transit(monkeypatch):
    """Оплата «в пути» (SEPA/Klarna) — обычный новый заказ: и на месте, и в счётчике."""
    monkeypatch.setattr(views, "KDS_MAX_ORDERS", 2)
    pks = _orders(3)
    _online_unpaid(pks[-1], intent="pi_k_transit")
    ctx = views._kitchen_context(_req())
    assert ctx["kds_more"] == 1 and ctx["kds_more_new"] == 1

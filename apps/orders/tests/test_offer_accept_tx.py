"""Клиент принимает предложение: `accept_offer` сама открывает транзакцию.

Обычный тест этого не видит — `django_db` уже оборачивает его в транзакцию, а живой запрос
идёт в autocommit: декоратор забрал себе хелпер, и «Annehmen» отвечало 500."""

import pytest
from django.db import connections

from apps.orders import offers
from apps.orders.models import Offer, OfferLine, Order


@pytest.mark.django_db(transaction=True)
def test_accept_offer_works_outside_of_a_transaction():
    assert not connections["default"].in_atomic_block
    offer = Offer.objects.create(customer_name="K", customer_email="k@example.com")
    OfferLine.objects.create(offer=offer, position=0, title="Torte", qty=1, unit_price="30.00")
    order = offers.accept_offer(offer, name="K", email="k@example.com")
    assert Order.objects.get().pk == order.pk

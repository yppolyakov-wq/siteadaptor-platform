"""Мусор в `product` у корзины — 404, а не сбой сервера (ревью безопасности 2027-01-01)."""

import pytest
from django.http import Http404

from apps.orders import public_views
from apps.orders.tests.test_pickup_slots import _req, _tenant

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("product", ["abc", "a\x00b", "-1", "", None])
def test_garbage_product_is_not_found(settings, product):
    settings.ROOT_URLCONF = "config.urls_tenant"
    data = {} if product is None else {"product": product}
    req = _req(data=data, session={}, tenant=_tenant())
    with pytest.raises(Http404):
        public_views.cart_add(req)
    assert not req.session.get("cart")

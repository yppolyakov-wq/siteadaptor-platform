"""FB-34.90.0: акцию раскупили или сняли между чтением цены и списанием её лимита.

Тот же сбой, что был у брони номера: исключение лимита акции никто не ловил — страница ошибки."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory

from apps.catalog.models import Product
from apps.catalog.tests.factories import ProductFactory
from apps.orders import views as order_views
from apps.orders.models import Order
from apps.orders.services import create_order
from apps.promotions import price_layer, public_views
from apps.promotions.models import Promotion
from apps.promotions.tests.factories import PromotionFactory
from apps.stays import services as stays
from apps.stays.models import StayBooking, StayUnit, UnitBlock
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

D0 = date(2030, 6, 3)


@pytest.fixture(autouse=True)
def _urls(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _post(path, data, tenant):
    request = RequestFactory().post(path, data)
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = tenant
    return request


def _said(request):
    return " ".join(str(m) for m in get_messages(request))


def _product():
    return Product.objects.create(
        name={"de": "Kleid"}, base_price=Decimal("45.00"), stock_quantity=20
    )


def _product_promo(product, quantity):
    return PromotionFactory(
        product=product,
        status="active",
        available_quantity=quantity,
        price_override=Decimal("30.00"),
    )


def _claims_fail(monkeypatch, times):
    """Сосед забрал акцию: первые `times` списаний лимита не проходят."""
    real, left = price_layer.claim_units, [times]

    def claim(promotion, quantity):
        if left[0]:
            left[0] -= 1
            raise price_layer.OutOfStock()
        return real(promotion, quantity)

    monkeypatch.setattr(price_layer, "claim_units", claim)


def test_order_edit_beyond_the_campaign_limit_is_an_answer():
    """Гонка не нужна: владелец ставит больше штук, чем осталось у акции."""
    product = _product()
    promo = _product_promo(product, 2)
    order = create_order(items=[(product, None, 1)], name="Mia")
    item = order.items.get()
    assert price_layer.Promotion.objects.get(pk=promo.pk).available_quantity == 1
    tenant = TenantFactory.build()
    request = _post(f"/x/{order.pk}/", {"action": "items", f"qty_{item.pk}": "5"}, tenant)
    request.user = get_user_model().objects.create_user(
        username="chef", email="chef@example.de", password="x"
    )
    response = order_views.order_edit(request, pk=order.pk)
    assert response.status_code == 302 and "limit" in _said(request).lower()
    item.refresh_from_db()
    product.refresh_from_db()
    assert item.qty == 1 and product.stock_quantity == 19  # склад вернулся вместе с правкой


def test_anprobe_when_the_promotion_is_gone(monkeypatch):
    product = _product()
    _product_promo(product, 1)
    _claims_fail(monkeypatch, 1)
    tenant = TenantFactory.build(business_type="clothing", site_config={"anprobe": True})
    data = {"name": "Mia", "email": f"{product.pk}@example.de"}
    request = _post(f"/sortiment/{product.pk}/anprobe/", data, tenant)
    response = public_views.product_anprobe_reserve(request, pk=product.pk)
    assert response.status_code == 302 and "ausverkauft" in _said(request)
    product.refresh_from_db()
    assert not Order.objects.exists() and product.stock_quantity == 20


def test_anprobe_names_the_rule_not_the_limit():
    """«Nur Neukunden» и знакомый адрес: акция не кончилась, она не для этого клиента."""
    product = _product()
    promo = _product_promo(product, 5)
    Promotion.objects.filter(pk=promo.pk).update(metadata={"customer_rule": "new"})
    create_order(items=[(ProductFactory(), None, 1)], name="Mia", email="mia@example.de")
    tenant = TenantFactory.build(business_type="clothing", site_config={"anprobe": True})
    data = {"name": "Mia", "email": "mia@example.de"}
    request = _post(f"/sortiment/{product.pk}/anprobe/", data, tenant)
    public_views.product_anprobe_reserve(request, pk=product.pk)
    assert _said(request) and "ausverkauft" not in _said(request)
    assert Order.objects.count() == 1


def _once_then_none(hit):
    hits = [hit]
    return lambda *args: hits.pop() if hits else None


def _import(unit):
    return stays.import_external_booking(
        kind="booking",
        unit=unit,
        arrival=D0,
        departure=D0 + timedelta(days=2),
        name="OTA Gast",
        external_ref="BKG-7",
    )


def _stay_deal():
    unit = StayUnit.objects.create(name="Z", quantity=1, price_cents=9000, max_guests=2)
    promo = PromotionFactory(
        product=None, stay_unit=unit, status="active", discount_percent=20, available_quantity=1
    )
    return unit, promo


def test_external_booking_survives_a_sold_out_promotion(monkeypatch):
    """Бронь канала уже продана: акция ушла — берём бронь по цене на сейчас, а не теряем."""
    unit, promo = _stay_deal()
    monkeypatch.setattr(
        price_layer, "stay_promo", _once_then_none(price_layer.stay_promo(unit, D0))
    )
    _claims_fail(monkeypatch, 1)
    booking = _import(unit)
    assert booking is not None and booking.external_ref == "BKG-7"
    assert booking.auto_discount_cents == 0 and booking.total_cents == 18000
    assert StayBooking.objects.count() == 1 and not UnitBlock.objects.exists()


def test_retry_works_over_the_channels_own_calendar_block(monkeypatch):
    """Даты закрыты фидом того же канала — повтор действует и на этом пути."""
    unit, _promo = _stay_deal()
    UnitBlock.objects.create(
        unit=unit, start_date=D0, end_date=D0 + timedelta(days=1), source_id_ref="feed-1"
    )
    _claims_fail(monkeypatch, 1)
    assert _import(unit) is not None and not UnitBlock.objects.exists()


def test_external_booking_never_gets_lost(monkeypatch):
    """Акция не даётся и со второго раза — прежний путь «Import-Konflikt»: даты закрыты."""
    unit, _promo = _stay_deal()
    _claims_fail(monkeypatch, 9)
    assert _import(unit) is None
    assert UnitBlock.objects.filter(unit=unit, start_date=D0).exists()
    assert Promotion.objects.get(stay_unit=unit).available_quantity == 1

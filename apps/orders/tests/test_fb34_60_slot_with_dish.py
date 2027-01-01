"""FB-34.60.9.3: время вместе с блюдом. Отказ не меняет ни корзину, ни выбранное раньше время."""

from datetime import datetime, timedelta

import pytest
from django.db import connection, connections
from django.utils import timezone, translation

from apps.catalog.tests.factories import ProductFactory
from apps.crm.models import Customer
from apps.orders import pickup_slots, public_views
from apps.orders.models import Order
from apps.orders.tests.test_fb34_theke_checkout import _call
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db
HOURS = {str(d): ["11:30", "14:30"] for d in range(5)}
SLOTS = {"on": True, "step": 15, "capacity": 1, "lead": 30, "days": 7}
WED = timezone.make_aware(datetime(2027, 1, 13, 12, 0))  # среда
THU = WED + timedelta(days=1)


@pytest.fixture(autouse=True)
def _setup(settings, monkeypatch):
    settings.ROOT_URLCONF = "config.urls_tenant"
    monkeypatch.setattr("django.utils.timezone.now", lambda: WED)
    with translation.override("de"):
        yield


@pytest.fixture
def cook(monkeypatch):
    def make(slots=SLOTS):
        tenant = TenantFactory(
            business_type="restaurant",
            opening_hours_structured=HOURS,
            site_config={"pickup_slots": slots} if slots else {},
        )
        tenant.schema_name = connection.schema_name
        monkeypatch.setattr(connections["default"], "tenant", tenant)
        return tenant

    return make


def _add(tenant, dish, slot=None, session=None):
    post = {"product": str(dish.pk)}
    if slot is not None:
        post["pickup_slot"] = slot if isinstance(slot, str) else slot.isoformat()
    req, _resp = _call(public_views.cart_add, tenant, session, post)
    said = " ".join(str(m) for m in req._messages)
    return req.session.get("cart") or {}, req.session.get("pickup_choice"), said


def test_dish_and_its_time_go_in_together_and_the_cart_shows_it(cook):
    tenant, dish = cook(), ProductFactory(available_weekdays=[2])
    at = WED.replace(hour=13)
    cart, choice, _said = _add(tenant, dish, at)
    assert cart == {f"{dish.pk}:": 1} and pickup_slots.parse(choice) == pickup_slots._utc(at)
    session = {"cart": cart, "pickup_choice": choice}
    html = _call(public_views.cart_view, tenant, session)[1].content.decode()
    assert f'value="{pickup_slots._utc(at).isoformat()}" selected' in html


def test_dish_of_another_day_is_refused_and_nothing_changes(cook):
    dish = ProductFactory(name={"de": "Korma"}, available_weekdays=[3])
    cart, choice, said = _add(cook(), dish, WED.replace(hour=13))
    assert cart == {} and choice is None
    assert "„Korma“ gibt es am Mi, 13.01. nicht" in said


def test_second_day_does_not_silently_move_the_first_dish(cook):
    tenant = cook()
    paneer = ProductFactory(name={"de": "Paneer"}, available_weekdays=[2])
    korma = ProductFactory(name={"de": "Korma"}, available_weekdays=[3])
    cart, choice, _said = _add(tenant, paneer, WED.replace(hour=13))
    after, kept, said = _add(
        tenant, korma, THU.replace(hour=13), {"cart": cart, "pickup_choice": choice}
    )
    assert after == cart and kept == choice
    assert "„Paneer“ gibt es am Do, 14.01. nicht" in said


@pytest.mark.parametrize("kind", ["full", "gone", "off_grid", "junk", "edge"])
def test_time_that_is_not_free_is_refused(cook, kind):
    tenant, dish = cook(), ProductFactory()
    at = WED.replace(hour=13)
    if kind == "full":
        Order.objects.create(
            reference_code="A1",
            customer=Customer.objects.create(name="Anna"),
            fulfillment=Order.FULFILLMENT_PICKUP,
            pickup_slot=at,
        )
    raw = {
        "full": at,
        "gone": WED.replace(hour=11, minute=45),
        "off_grid": at.replace(minute=7),
        "junk": "morgen\x00",
        "edge": "9999-12-31T23:30:00+00:00",
    }[kind]
    cart, choice, said = _add(tenant, dish, raw)
    assert cart == {} and choice is None and said


def test_lead_time_and_sold_out_are_respected(cook):
    tenant = cook()
    late = ProductFactory(order_lead_days=2)
    assert _add(tenant, late, THU.replace(hour=13))[0] == {}
    gone = ProductFactory(sold_out_until=THU.date())
    assert _add(tenant, gone, THU.replace(hour=13))[0] == {}
    friday = (THU + timedelta(days=1)).replace(hour=13)
    assert _add(tenant, gone, friday)[0] == {f"{gone.pk}:": 1}


def test_table_and_no_slots_ignore_the_field(cook):
    dish = ProductFactory()
    cart, choice, _said = _add(cook(slots=None), dish, WED.replace(hour=13))
    assert cart and choice is None
    cart, choice, _said = _add(cook(), dish, WED.replace(hour=13), {"table": "5"})
    assert cart and choice is None


def test_without_the_field_everything_is_as_before(cook):
    dish = ProductFactory(available_weekdays=[3])
    cart, choice, _said = _add(cook(), dish)
    assert cart == {f"{dish.pk}:": 1} and choice is None


def test_a_single_dish_is_refused_without_talk_of_a_second_one(cook):
    tenant = cook()
    said = str(_add(tenant, ProductFactory(available_weekdays=[2]), THU.replace(hour=13))[2])
    assert "gibt es am Do, 14.01. nicht" in said and "getrennt" not in said
    said = str(_add(tenant, ProductFactory(order_lead_days=3), THU.replace(hour=13))[2])
    assert "frühestens" in said and "getrennt" not in said


def test_a_new_day_moves_the_whole_order_and_says_so(cook):
    tenant, dal, korma = cook(), ProductFactory(), ProductFactory(available_weekdays=[3])
    session = {
        "cart": {f"{dal.pk}:": 1},
        "pickup_choice": WED.replace(hour=13).isoformat(),
    }
    said = str(_add(tenant, korma, THU.replace(hour=13), session)[2])
    assert "ganze Bestellung gilt jetzt für Do, 14.01." in said
    said = str(_add(tenant, dal, WED.replace(hour=13, minute=15), session)[2])
    assert "ganze Bestellung" not in said

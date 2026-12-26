"""FB-34.24: оформление и подтверждение дизайна «Theke»."""

from datetime import timedelta
from importlib import import_module
from random import randrange

import pytest
from django.conf import settings as dj_settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory

from apps.catalog.tests.factories import ProductFactory
from apps.crm.models import Customer
from apps.orders import pickup_slots, public_views
from apps.orders.models import Order
from apps.tenants.tests.test_fb34_theke_pages import SLOTS, _choice, _tenant

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _call(view, tenant, session=None, post=None, **kwargs):
    # свой адрес на вызов: подтверждение считает заходы, повторный прогон получил бы 429
    rf = RequestFactory(HTTP_X_FORWARDED_FOR=f"10.{randrange(256)}.{randrange(256)}.1")
    req = rf.get("/warenkorb/") if post is None else rf.post("/warenkorb/", post)
    req.tenant = tenant
    req.user = AnonymousUser()
    req.session = import_module(dj_settings.SESSION_ENGINE).SessionStore()
    req.session.update(session or {})
    req._messages = FallbackStorage(req)
    resp = view(req, **kwargs)
    return req, resp


def _cart(tenant, session=None, product=None, **extra):
    product = product or ProductFactory(name={"de": "Bauernbrot"}, base_price="5.40")
    session = {**(session or {}), "cart": {str(product.pk): 2}, **extra}
    return _call(public_views.cart_view, tenant, session)[1].content.decode()


def _checked(html):
    return [
        part.split('value="', 1)[1].split('"', 1)[0]
        for part in html.split('name="pickup_slot"')[1:]
        if " checked" in part.split(">", 1)[0]
    ]


def test_the_earlier_choice_is_already_marked():
    tenant = _tenant()
    slot, session = _choice(tenant)
    html = _cart(tenant, session)
    assert _checked(html) == [session["pickup_choice"]]
    assert "Wann kommen Sie?" in html and 'name="pickup_slot"><option' not in html
    assert _checked(_cart(tenant)) == []


def test_every_day_and_hour_of_the_grid_can_be_chosen():
    tenant = _tenant(slots={**SLOTS, "days": 10})
    html = _cart(tenant)
    grid = sum(len(row) for _d, row in pickup_slots.slots_for(tenant))
    assert html.count('type="radio" class="sr-only" name="pickup_slot"') == grid


def test_a_full_hour_is_shown_but_cannot_be_chosen():
    tenant = _tenant(slots={**SLOTS, "capacity": 1})
    slot, session = _choice(tenant)
    Order.objects.create(
        customer=Customer.objects.create(name="Anna"),
        fulfillment=Order.FULFILLMENT_PICKUP,
        pickup_slot=slot,
    )
    html = _cart(tenant, session)
    tag = html.split(f'value="{session["pickup_choice"]}"', 1)[1].split(">", 1)[0]
    assert " disabled" in tag and " checked" not in tag and "voll" in html


def test_after_a_refusal_the_sent_hour_wins_over_the_earlier_choice():
    tenant = _tenant()
    _slot, session = _choice(tenant)
    other = pickup_slots.slots_for(tenant)[3][1][2][0].isoformat()
    kept = {"pickup_slot": other, "name": "Miriam"}
    assert _checked(_cart(tenant, session, checkout_input=kept)) == [other]


def test_far_days_keep_two_lists_with_the_choice():
    tenant = _tenant()
    cake = ProductFactory(order_ahead_days=60)
    slot, session = _choice(tenant)
    html = _cart(tenant, session, product=cake)
    assert 'name="pickup_day"' in html and 'name="pickup_slot"' not in html
    assert f'value="{slot.date().isoformat()}" selected' in html
    assert f'value="{slot:%H:%M}" selected' in html


def test_bag_next_to_the_button_names_goods_amount_and_price():
    html = _cart(_tenant())
    aside = html.split("<aside", 1)[1].split("</aside>")[0]
    before = aside.split("Zahlungspflichtig bestellen")[0]
    for part in ("2 ×", "Bauernbrot", "10,80", "Entfernen: Bauernbrot"):
        assert part in before
    assert html.count("Entfernen: Bauernbrot") == 1


def test_table_order_asks_for_no_hour():
    html = _cart(_tenant(), table="7")
    assert 'name="pickup_slot"' not in html and "Wann kommen Sie?" not in html


def test_shop_without_slots_keeps_its_form():
    html = _cart(_tenant(slots=None))
    assert 'name="pickup_slot"' not in html and 'id="id_name"' in html


def _order(**kw):
    slot = pickup_slots.slots_for(_tenant())[2][1][3][0]
    kw.setdefault("pickup_slot", slot)
    customer = Customer.objects.create(name="Miriam Brandt", email="miriam@example.com")
    return Order.objects.create(
        customer=customer, fulfillment=kw.pop("fulfillment", Order.FULFILLMENT_PICKUP), **kw
    )


def _done(order, look="theke"):
    _r, resp = _call(public_views.order_confirmation, _tenant(look=look), code=order.reference_code)
    return resp.content.decode()


def test_confirmation_says_when_and_hides_the_guest():
    html = _done(_order())
    main = html.split("<main", 1)[1].split("</main>")[0]
    assert "Bis " in main and "Ihre Abholnummer" in main
    assert "Miriam" not in main and "miriam@" not in main


def test_cancelled_order_does_not_say_see_you():
    html = _done(_order(status="cancelled"))
    assert "Bestellung storniert" in html and "tk-lead" not in html


def test_delivery_is_not_called_pickup():
    html = _done(_order(fulfillment=Order.FULFILLMENT_DELIVERY, pickup_slot=None))
    assert "Ihre Abholnummer" not in html and "An der Kasse" not in html


@pytest.mark.parametrize("look", ["", "katalog"])
def test_other_designs_are_untouched(look):
    assert "tk-" not in _cart(_tenant(look=look)).split("<main", 1)[1].split("</main>")[0]
    assert "tk-" not in _done(_order(), look=look).split("<main", 1)[1].split("</main>")[0]


def test_unlisted_day_after_the_choice_expired():
    tenant = _tenant()
    slot, _s = _choice(tenant)
    old = {"pickup_choice": (slot - timedelta(days=9)).isoformat()}
    assert _checked(_cart(tenant, old)) == []


def test_after_a_refusal_without_an_hour_the_old_day_does_not_return():
    """Гость сменил день и забыл час: отметить прежний день — заказ ушёл бы на него."""
    tenant = _tenant()
    _slot, session = _choice(tenant)
    html = _cart(tenant, session, checkout_input={"name": "Miriam", "_err": ["pickup_slot"]})
    assert _checked(html) == []
    assert 'id="pickup-slot-err"' in html and 'aria-invalid="true"' in html


def test_a_lost_hour_is_not_shown_next_to_the_button():
    tenant = _tenant(slots={**SLOTS, "capacity": 1})
    slot, session = _choice(tenant)
    Order.objects.create(
        customer=Customer.objects.create(name="Anna"),
        fulfillment=Order.FULFILLMENT_PICKUP,
        pickup_slot=slot,
    )
    html = _cart(tenant, session)
    line = html.split("data-tk-when>", 1)[1].split("</p>")[0]
    assert line.strip() == "" and "nicht mehr frei" in html


@pytest.mark.parametrize("status", ["picked_up", "returned", "cancelled"])
def test_a_closed_order_neither_waits_nor_asks_for_money(status):
    main = _done(_order(status=status)).split("<main", 1)[1].split("</main>")[0]
    for text in ("Bis ", "An der Kasse", "Bezahlung im Gesch"):
        assert text not in main, text


def test_cancelled_transfer_shows_no_bank_details():
    order = _order(status="cancelled", payment_method="vorkasse")
    assert "IBAN" not in _done(order).split("<main", 1)[1].split("</main>")[0]

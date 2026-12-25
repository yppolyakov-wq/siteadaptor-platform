"""FB-34.25: короткий номер выдачи — у прилавка «Nr. 42», код остаётся в ссылке и оплате."""

from pathlib import Path
from uuid import uuid4

import pytest
from django.db import connection
from django.template.loader import render_to_string

from apps.catalog.tests.factories import ProductFactory
from apps.core import transactions
from apps.orders import pickup_number
from apps.orders.models import Order
from apps.orders.services import create_order

from .test_fb34_theke_checkout import _done, _order

pytestmark = pytest.mark.django_db
MAIL = ("order_created", "order_confirmed", "order_ready", "order_owner")


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _new(**kw):
    return create_order(items=[(ProductFactory(stock_quantity=None), 1)], name="Miriam", **kw)


def test_numbers_follow_each_other_and_go_round():
    first, second = _new(), _new()
    assert 1 <= first.pickup_number <= 999
    assert second.pickup_number == first.pickup_number % 999 + 1
    with connection.cursor() as cur:
        cur.execute("SELECT setval(%s, 999)", [pickup_number.SEQUENCE])
    assert _new().pickup_number == 1


@pytest.mark.parametrize(
    "kw", [{"source_channel": "quote"}, {"fulfillment": "delivery"}, {"table_number": "7"}]
)
def test_only_what_is_picked_up_gets_a_number(kw):
    assert _new(**kw).pickup_number is None


@pytest.mark.parametrize("look", ["", "katalog", "theke"])
def test_guest_sees_the_number_first(look):
    code = "O-7KQ2MX"
    html = _done(_order(pickup_number=42, reference_code=code), look)
    main = html.split("<main", 1)[1]
    assert "42</p>" in main and main.index("data-pickup-number") < main.index(code)


@pytest.mark.parametrize("look", ["", "theke"])
def test_delivery_and_old_orders_show_the_code(look):
    assert "data-pickup-number" not in _done(_order(), look)
    sent = _order(pickup_number=42, fulfillment="delivery", reference_code="O-SENT")
    assert "data-pickup-number" not in _done(sent, look)


@pytest.mark.parametrize("name", MAIL)
def test_mails_name_the_number(name):
    order = _order(pickup_number=42)
    ctx = {"order": order, "customer": order.customer, "items": []}
    text = render_to_string(f"emails/{name}.txt", ctx)
    assert " 42\n" in text and order.reference_code in text
    order.pickup_number = None
    assert " 42\n" not in render_to_string(f"emails/{name}.txt", ctx)


def test_cabinet_rows_carry_the_number_only_for_pickup():
    order = _order(pickup_number=42)
    assert transactions.transaction_for("order", order).pickup_number == 42
    order.fulfillment = Order.FULFILLMENT_DELIVERY
    assert transactions.transaction_for("order", order).pickup_number is None


@pytest.mark.parametrize("query", ["42", "Nr. 42", "nr.42", "#42", " 42 "])
def test_search_finds_the_number(query):
    order = _order(pickup_number=42, reference_code="O-AAAAAA")
    _order(pickup_number=142, reference_code="O-BBBBBB")
    assert list(transactions._managed_queryset("order", q=query)) == [order]


@pytest.mark.parametrize("query", ["O-42", "1042", "42 Brote", "", None, "\u0664\u0662"])
def test_other_queries_are_not_a_number(query):
    assert pickup_number.from_query(query) is None


def test_only_one_place_hands_out_numbers():
    root = Path(__file__).resolve().parents[2]
    users = [
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if "tests" not in p.parts and "pickup_number.take(" in p.read_text(encoding="utf-8")
    ]
    assert users == ["orders/services.py"]


def test_kitchen_shows_number_and_code():
    from types import SimpleNamespace

    base = {"pk": uuid4(), "status": "new", "reference_code": "O-7KQ2MX", "items": {"all": []}}
    for number, delivery in ((42, False), (None, False), (42, True)):
        order = SimpleNamespace(pickup_number=number, is_delivery=delivery, **base)
        html = render_to_string("orders/_kitchen_board.html", {"orders": [order]})
        assert "O-7KQ2MX" in html
        assert (" 42 <" in html) is (number is not None and not delivery)

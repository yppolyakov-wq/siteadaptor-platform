"""FB-34.14: надпись к позиции заказа — чистка, корзина, снимок, показ, стирание."""

import datetime
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.messages import get_messages
from django.template.loader import render_to_string
from django.utils import timezone

from apps.catalog.models import Product
from apps.catalog.tests.factories import ProductFactory
from apps.orders import inscription, production, public_views, refusal
from apps.orders.models import Order, OrderItem
from apps.orders.services import BadInscription, create_order
from apps.orders.tests.test_fb34_preorder import _checkout, _form
from apps.orders.tests.test_pickup_slots import ALL_DAY, _req, _tenant
from apps.promotions.models import Promotion

pytestmark = pytest.mark.django_db

TEXT = "Alles Gute, Anna: 50!"
PLAIN = "Rock 'n' Roll & Co"  # письмо — простой текст: знаки доходят дословно


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _cake(limit=30, **kw):
    kw.setdefault("name", {"de": "Torte"})
    return ProductFactory(base_price=Decimal("30"), inscription_max=limit, **kw)


def _add(product, session=None, **data):
    req = _req(data={"product": str(product.pk), **data}, session=session or {}, tenant=_tenant())
    public_views.cart_add(req)
    return req.session.get("cart", {}), [str(m) for m in get_messages(req)]


def _html(view, cart, **kw):
    req = _req("get", session={"cart": cart}, tenant=_tenant(hours=ALL_DAY, cfg=None), **kw)
    return view(req).content.decode()


@pytest.mark.parametrize(
    "raw,out",
    [
        ("  Alles \r\n Gute\t ", "Alles Gute"),
        ("a\x00b", "a b"),
        ("\u202eannA\u200b", "annA"),
        ("Geburts\u00adtag", "Geburtstag"),
        ("\u200d\u3164\u2800", ""),
        ("👨\u200d👩\u200d👧", "👨\u200d👩\u200d👧"),
        (None, ""),
        (["x"], ""),
    ],
)
def test_clean(raw, out):
    assert inscription.clean(raw) == out


def test_text_survives_the_cart_key():
    for text in (TEXT, "a,b:c", "Привет 🎂"):
        packed = inscription.pack(text)
        assert not set(packed) & {":", ",", "="}
        assert inscription.unpack(packed) == text
    for junk in ("%%%", "_w", "a"):
        assert inscription.unpack(junk) == ""


def test_two_texts_are_two_rows_and_plain_keys_stay():
    cake, bread = _cake(), _cake(0)
    cart, _m = _add(cake, inscription=TEXT)
    cart, _m = _add(cake, {"cart": cart}, inscription="Für Tom")
    cart, _m = _add(cake, {"cart": cart}, inscription=TEXT)
    cart, _m = _add(cake, {"cart": cart})
    cart, _m = _add(bread, {"cart": cart})
    assert sorted(cart.values()) == [1, 1, 1, 2]
    assert f"{cake.pk}:" in cart and f"{bread.pk}:" in cart
    html = _html(public_views.cart_view, cart)
    assert html.count("data-inscription") == 2
    key = next(k for k, n in cart.items() if n == 2)
    assert f'value="{key}"' in html
    req = _req(data={"item": key}, session={"cart": cart}, tenant=_tenant())
    public_views.cart_remove(req)
    assert len(req.session["cart"]) == 3


def test_too_long_text_is_refused_not_cut():
    cart, msgs = _add(_cake(10), inscription="x" * 11)
    assert not cart and "10" in msgs[0]


def test_text_for_a_cake_that_lost_it_is_refused_not_dropped():
    """Страница открыта, владелец выключил надпись: торт без текста молча не кладём."""
    cart, msgs = _add(_cake(0), inscription=TEXT)
    assert not cart and "nicht mehr" in msgs[0]


def test_old_cart_key_can_be_removed():
    cake = _cake(0)
    assert f'value="{cake.pk}:"' in _html(public_views.cart_view, {str(cake.pk): 1})
    req = _req(data={"item": f"{cake.pk}:"}, session={"cart": {str(cake.pk): 1}}, tenant=_tenant())
    public_views.cart_remove(req)
    assert req.session["cart"] == {}


def test_number_of_texts_in_a_cart_is_limited(monkeypatch):
    monkeypatch.setattr(inscription, "MAX_LINES", 1)
    cake = _cake()
    cart, _m = _add(cake, inscription="eins")
    again, msgs = _add(cake, {"cart": cart}, inscription="zwei")
    assert len(again) == 1 and msgs
    again, _m = _add(cake, {"cart": cart}, inscription="eins")
    assert list(again.values()) == [2]


def test_checkout_keeps_the_text_in_the_order():
    cake, bread = _cake(), _cake(0)
    cart = {public_views._cart_key(cake, None, [], TEXT): 2, f"{bread.pk}:": 1}
    _checkout(_tenant(hours=ALL_DAY, cfg=None), session={"cart": cart})
    got = {i.product_id: (i.qty, i.inscription) for i in OrderItem.objects.all()}
    assert got == {cake.pk: (2, TEXT), bread.pk: (1, "")}


@pytest.mark.parametrize("limit,said", [(0, "nicht mehr"), (5, "höchstens 5")])
def test_text_the_shop_no_longer_takes_stops_the_checkout(limit, said):
    cake = _cake(limit)
    cart = {public_views._cart_key(cake, None, [], TEXT): 1}
    req, msgs = _checkout(_tenant(hours=ALL_DAY, cfg=None), session={"cart": cart})
    assert not Order.objects.exists() and req.session["cart"] == cart
    assert "Torte" in msgs[0] and said in msgs[0]


def test_text_stays_with_its_cake_when_a_deal_splits_the_row():
    cake, other = _cake(), _cake()
    Promotion.objects.create(
        title={"de": "2. Stück"},
        status="active",
        starts_at=timezone.now(),
        product=other,
        discount_percent=50,
        metadata={"price_condition": {"kind": "nth", "n": 2}},
    )
    order = create_order(
        items=[(other, None, 3, [], "Andere"), (cake, None, 1, [], TEXT)], name="K"
    )
    got = [(i.product_id, i.qty, i.inscription) for i in order.items.all()]
    assert len(got) == 3, got
    assert {t for p, _q, t in got if p == other.pk} == {"Andere"}
    assert [t for p, _q, t in got if p == cake.pk] == [TEXT]


def test_service_refuses_a_text_too_long():
    with pytest.raises(BadInscription) as err:
        create_order(items=[(_cake(5), None, 1, [], TEXT)], name="K")
    assert err.value.text_limit == 5 and "5" in refusal.text(err.value)


def _order(**kw):
    slot = timezone.now() + timedelta(days=2)
    cake = _cake(name={"de": "Torte"}, **kw)
    order = create_order(
        items=[(cake, None, 1, [], TEXT)], name="K", email="k@example.com", pickup_slot=slot
    )
    return order, cake, timezone.localtime(slot).date()


def test_baking_list_shows_the_text_under_its_cake():
    order, cake, day = _order()
    create_order(items=[(cake, 4)], name="B", pickup_slot=order.pickup_slot)
    row = production.production_list(day)[0]
    assert (row.todo, len(row.texts)) == (5, 1)
    html = render_to_string(
        "orders/production.html",
        {"rows": [row], "day": day, "prev_day": day, "next_day": day, "today": day},
        request=_req("get"),
    )
    assert TEXT in html and order.reference_code in html
    assert production.production_list(day - datetime.timedelta(days=1)) == []


def test_text_reaches_every_place_of_the_order():
    from apps.notifications.models import Notification
    from apps.orders.pdf import build_delivery_note_pdf

    order, _cake_, _day = _order()
    for mail in Notification.objects.all():
        assert TEXT in mail.payload["body"], mail
    assert Notification.objects.exists()
    ctx = {"orders": [order]}
    for path in ("orders/_order_rows.html", "orders/_kitchen_board.html"):
        assert TEXT in render_to_string(path, ctx, request=_req("get")), path
    req = _req("get", tenant=_tenant())
    assert TEXT in public_views.order_confirmation(req, order.reference_code).content.decode()
    assert build_delivery_note_pdf(order, _tenant())[:4] == b"%PDF"


def test_mail_text_is_not_html_escaped():
    from apps.notifications.models import Notification

    create_order(items=[(_cake(), None, 1, [], PLAIN)], name="K", email="k@example.com")
    bodies = [m.payload["body"] for m in Notification.objects.all()]
    assert bodies and all(f"„{PLAIN}“\n" in body for body in bodies)


def test_huge_text_is_cut_before_the_costly_part():
    assert len(inscription.clean("x" * 3_000_000)) == inscription._MAX_RAW


def test_order_again_asks_for_the_text_anew():
    order, cake, _day = _order()
    req = _req(session={}, tenant=_tenant())
    public_views.reorder(req, order.reference_code)
    assert req.session["cart"] == {f"{cake.pk}:": 1}
    assert any("Aufschrift" in str(m) for m in get_messages(req))


def test_delivered_cake_is_on_the_baking_page():
    order = create_order(
        items=[(_cake(order_lead_days=3), None, 1, [], TEXT)],
        name="K",
        fulfillment=Order.FULFILLMENT_DELIVERY,
        shipping_address="A",
    )
    day = timezone.localdate()
    html = render_to_string(
        "orders/production.html",
        {
            "rows": [],
            "day": day,
            "prev_day": day,
            "next_day": day,
            "today": day,
            "unscheduled": 1,
            "unscheduled_texts": production.unscheduled_texts(),
        },
        request=_req("get"),
    )
    assert TEXT in html and order.reference_code in html and "Frühestens fertig" in html
    assert 'print:hidden" role="note' not in html


def test_promo_page_says_where_to_order_a_text():
    def html(style, limit, response="reserve"):
        promo = Promotion(title={"de": "A"}, product=_cake(limit), discount_style=style)
        ctx = {"buybox_mode": "reserve", "promotion": promo, "promo_response": response, "form": []}
        return render_to_string(
            "storefront/_buybox.html", ctx, request=_req("get", tenant=_tenant())
        )

    assert "data-inscription-hint" in html("", 30)
    assert "data-inscription-hint" in html("", 30, "buy")
    assert "data-inscription-hint" not in html("", 0)
    assert "data-inscription-hint" not in html("mystery", 30)


def test_erasing_a_customer_erases_the_text():
    from apps.crm.dsgvo import erase_customer

    order, _c, _d = _order()
    Order.objects.filter(pk=order.pk).update(status="picked_up")
    erase_customer(order.customer)
    assert OrderItem.objects.get().inscription == ""


def test_form_field_and_quick_choice_only_when_allowed():
    def form(p):
        return render_to_string(
            "storefront/_add_to_cart_form.html",
            {"product": p},
            request=_req("get", tenant=_tenant()),
        )

    assert 'name="inscription"' in form(_cake()) and 'pattern=".{0,30}"' in form(_cake())
    assert 'name="inscription"' not in form(_cake(0))
    for limit, quick in ((0, False), (30, True)):
        ctx = {"p": _cake(limit), "storefront_quick_add": True}
        html = render_to_string("storefront/cards/_add_button.html", ctx, request=_req("get"))
        assert ("data-quick-url" in html) is quick


def test_owner_sets_the_length():
    cake = _cake(0)
    form = _form(cake, preorder_present="1", inscription_max="40")
    assert form.is_valid(), form.errors
    form.save()
    assert Product.objects.get(pk=cake.pk).inscription_max == 40
    _form(cake).save()  # форма без блока «Vorbestellung» длину не стирает
    assert Product.objects.get(pk=cake.pk).inscription_max == 40
    assert not _form(cake, preorder_present="1", inscription_max="81").is_valid()

"""FB-34.12 (O3): срок заказа у товара и выдача дальше обычных дней магазина.

Без товаров со сроком корзина, окна и заказ прежние; срок проверяет сервер — и тогда, когда
страница его не показала."""

import re
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.messages import get_messages
from django.template.loader import render_to_string
from django.utils import timezone

from apps.catalog.forms import ProductForm
from apps.catalog.models import Combo, ComboGroup, ComboOption, Product
from apps.catalog.tests.factories import ProductFactory
from apps.orders import pickup_slots, preorder, public_views
from apps.orders.models import Order
from apps.orders.services import OutOfStock, TooEarly, create_order
from apps.orders.tests.test_ka12_pickup_promo_offer import _buy, _promo
from apps.orders.tests.test_pickup_slots import ALL_DAY, CFG, WEEKDAYS, _local, _req, _tenant
from apps.promotions.models import Promotion

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _cake(lead=3, ahead=None, **kw):
    kw.setdefault("name", {"de": "Torte"})
    return ProductFactory(
        base_price=Decimal("30"), order_lead_days=lead, order_ahead_days=ahead, **kw
    )


def _day(offset):
    return timezone.localdate() + timedelta(days=offset)


def _cart_of(*products):
    return {str(p.pk): 1 for p in products}


def _page(tenant, *products, **session):
    session = {"cart": _cart_of(*products), **session}
    req = _req("get", session=session, tenant=tenant, path="/warenkorb/")
    return public_views.cart_view(req).content.decode()


def _checkout(tenant, *products, session=None, **data):
    req = _req(
        data={"name": "K", **data},
        session={"cart": _cart_of(*products), **(session or {})},
        tenant=tenant,
    )
    public_views.checkout(req)
    return req, [str(m) for m in get_messages(req)]


# --- расчёт --------------------------------------------------------------------------


def test_the_strictest_product_decides():
    bread, roll, cake = _cake(0), _cake(1), _cake(3, ahead=30)
    assert preorder.need([bread]) is None
    got = preorder.need([bread, roll, cake])
    assert (got.lead, got.ahead, got.title) == (3, 30, "Torte")
    assert got.first_day() == _day(3)


def test_slot_config_without_need_is_the_same_object():
    assert preorder.slot_config(CFG, None) is CFG
    assert preorder.slot_config(None, None) is None
    # один горизонт выдачу времени не включает
    assert preorder.slot_config(None, preorder.need([_cake(0, ahead=30)])) is None


def test_grid_starts_after_the_lead_and_reaches_further():
    now = _local(2026, 10, 23, 10, 10)  # пятница
    tenant = _tenant(hours=WEEKDAYS)
    cfg = {**CFG, "first_day": now.date() + timedelta(days=3), "days": 10}
    days = [d.isoformat() for d, _row in pickup_slots.slots_for(tenant, now=now, cfg=cfg)]
    assert days[0] == "2026-10-26" and days[-1] == "2026-10-30"  # сб и вс закрыто
    cfg = preorder.slot_config(CFG, preorder.Need(lead=3))
    assert cfg["days"] == 10  # после срока — ещё обычные дни магазина
    assert preorder.slot_config(CFG, preorder.Need(lead=3, ahead=60))["days"] == 60


# --- корзина и касса -----------------------------------------------------------------


def test_cart_without_lead_products_is_unchanged():
    tenant = _tenant(hours=ALL_DAY)
    html = _page(tenant, _cake(0))
    assert "data-preorder-first-day" not in html and 'name="pickup_day"' not in html
    assert 'name="pickup_slot"' in html and "data-lead-days" not in html


def test_cart_names_the_first_day_and_offers_later_slots_only():
    tenant = _tenant(hours=ALL_DAY)
    html = _page(tenant, _cake(3))
    assert "„Torte“ ist frühestens am" in html
    values = re.findall(r'<option value="(\d{4}-\d\d-\d\d)T', html)
    assert values and min(values) >= _day(2).isoformat()  # UTC-запись начала суток
    slot = pickup_slots.context(tenant, products=[_cake(3)])["pickup_slot_days"][0]
    assert slot[0] == _day(3)


def test_early_slot_is_refused_and_a_later_one_accepted():
    tenant, cake = _tenant(hours=ALL_DAY), _cake(3)
    early = pickup_slots.slots_for(tenant)[1][1][0][0]
    _req_, msgs = _checkout(tenant, cake, pickup_slot=early.isoformat())
    assert not Order.objects.exists() and msgs
    late = pickup_slots.context(tenant, products=[cake])["pickup_slot_days"][0][1][0][0]
    _checkout(tenant, cake, pickup_slot=late.isoformat())
    order = Order.objects.get()
    assert order.pickup_slot == late and order.ready_from == _day(3)


def test_lead_product_turns_the_slots_on():
    """Магазин времени выдачи не спрашивает, но у торта день нужен — обычные окна."""
    tenant, cake = _tenant(hours=ALL_DAY, cfg=None), _cake(2)
    _r, msgs = _checkout(tenant, cake)
    assert msgs and not Order.objects.exists()
    assert 'name="pickup_slot"' in _page(tenant, cake)
    _checkout(tenant, _cake(0))  # хлеб — как прежде, без времени
    assert Order.objects.get().pickup_slot is None and Order.objects.get().ready_from is None


def test_far_horizon_uses_day_and_time_fields():
    tenant, cake = _tenant(hours=ALL_DAY), _cake(3, ahead=60)
    html = _page(tenant, cake)
    assert 'name="pickup_slot"' not in html
    days = re.findall(r'<option value="(\d{4}-\d\d-\d\d)"', html)
    assert days[0] == _day(3).isoformat() and days[-1] == _day(59).isoformat()
    _checkout(tenant, cake, pickup_day=_day(40).isoformat(), pickup_time="10:30")
    slot = timezone.localtime(Order.objects.get().pickup_slot)
    assert slot.date() == _day(40) and slot.strftime("%H:%M") == "10:30"


@pytest.mark.parametrize(
    "day,clock",
    [(1, "10:00"), (61, "10:00"), (40, "10:07"), (40, ""), (None, "10:00"), (40, "x' OR 1")],
)
def test_day_and_time_outside_the_grid_are_refused(day, clock):
    tenant, cake = _tenant(hours=ALL_DAY), _cake(3, ahead=60)
    raw = _day(day).isoformat() if day else ""
    req, msgs = _checkout(tenant, cake, pickup_day=raw, pickup_time=clock)
    assert not Order.objects.exists() and msgs
    assert req.session[public_views.CHECKOUT_INPUT_KEY]["name"] == "K"  # введённое не пропало


def test_wrong_time_names_what_is_possible_and_keeps_the_day():
    monday = next(d for d in (_day(i) for i in range(20, 27)) if d.weekday() == 0)
    tenant, cake = _tenant(hours=WEEKDAYS), _cake(3, ahead=60)
    req, msgs = _checkout(tenant, cake, pickup_day=monday.isoformat(), pickup_time="15:00")
    assert "09:00–11:30" in msgs[0]
    back = _page(tenant, cake, checkout_input=req.session[public_views.CHECKOUT_INPUT_KEY])
    assert re.search(rf'value="{monday.isoformat()}" selected', back)


def test_table_order_of_a_cake_is_refused_with_the_day():
    tenant, cake = _tenant(hours=ALL_DAY), _cake(2)
    _r, msgs = _checkout(tenant, cake, session={"table": "4"})
    assert "Torte" in msgs[0] and not Order.objects.exists()


# --- заказ: проверка до записи ---------------------------------------------------------


def test_create_order_refuses_before_any_write():
    cake = _cake(3, stock_quantity=5)
    for slot in (None, timezone.now() + timedelta(days=2)):
        with pytest.raises(TooEarly) as err:
            create_order(items=[(cake, 1)], name="K", pickup_slot=slot)
        assert isinstance(err.value, OutOfStock) and err.value.first_day == _day(3)
    cake.refresh_from_db()
    assert cake.stock_quantity == 5 and not Order.objects.exists()


def test_quote_offer_and_anprobe_do_not_wait():
    from apps.orders.anprobe import create_anprobe

    cake = _cake(3)
    for channel in ("quote", "offer"):
        order = create_order(items=[(cake, 1)], name="K", source_channel=channel)
        assert order.ready_from is None
    assert create_anprobe(product=cake, name="K").ready_from is None


def test_delivery_passes_and_remembers_the_first_day():
    order = create_order(
        items=[(_cake(3), 1)],
        name="K",
        fulfillment=Order.FULFILLMENT_DELIVERY,
        shipping_address="A",
    )
    assert order.pickup_slot is None and order.ready_from == _day(3)
    shown = order.ready_from.strftime("%d.%m.")
    for name in ("order_created", "order_owner", "order_confirmed"):
        assert shown in render_to_string(f"emails/{name}.txt", {"order": order})


def test_lead_inside_a_set_counts():
    cake = _cake(4)
    combo = Combo.objects.create(name={"de": "Set"}, price=Decimal("9"), is_active=True)
    group = ComboGroup.objects.create(combo=combo, label="G")
    option = ComboOption.objects.create(group=group, product=cake)
    with pytest.raises(TooEarly):
        create_order(items=[], combos=[(combo, [option], 1)], name="K")
    line = ("Set", Decimal("9"), 1, None, None, [])
    with pytest.raises(TooEarly):
        create_order(items=[], custom_lines=[line], composed_of=[cake], name="K")


# --- акция ---------------------------------------------------------------------------


def _cake_promo(**kw):
    promo = _promo()
    Promotion.objects.filter(pk=promo.pk).update(product=_cake(3), **kw)
    promo.refresh_from_db()
    return promo


def test_promo_purchase_respects_the_lead():
    promo, tenant = _cake_promo(), _tenant(hours=ALL_DAY)
    early = pickup_slots.slots_for(tenant)[1][1][0][0]
    assert _buy(promo, tenant, pickup_slot=early.isoformat()).status_code == 200
    assert not Order.objects.exists()
    days = pickup_slots.context(tenant, products=[promo.product])["pickup_slot_days"]
    assert _buy(promo, tenant, pickup_slot=days[0][1][0][0].isoformat()).status_code == 302
    assert Order.objects.get().ready_from == _day(3)


def test_mystery_promo_does_not_name_the_product():
    ctx = pickup_slots.context(_tenant(hours=ALL_DAY), products=[_cake(3)], secret=True)
    assert "Torte" not in ctx["preorder_text"] and "Frühestens am" in ctx["preorder_text"]


def test_order_refusal_in_a_promo_is_a_message_not_a_crash(monkeypatch):
    promo, tenant = _cake_promo(), _tenant(hours=ALL_DAY)

    def late(*a, **kw):
        raise TooEarly(title="Torte", day=_day(3))

    monkeypatch.setattr("apps.promotions.services.purchase", late)
    days = pickup_slots.context(tenant, products=[promo.product])["pickup_slot_days"]
    resp = _buy(promo, tenant, pickup_slot=days[0][1][0][0].isoformat())
    assert resp.status_code == 200


# --- форма товара и витрина ------------------------------------------------------------


def _form(product, **data):
    base = {"name_de": "Torte", "base_price": "30", "currency": "EUR", "vat_rate": "7.00"}
    return ProductForm({**base, **data}, instance=product, tenant=_tenant())


def test_form_writes_only_with_the_sentinel():
    cake = _cake(3, ahead=30)
    form = _form(cake)
    assert form.is_valid(), form.errors
    form.save()
    cake.refresh_from_db()
    assert (cake.order_lead_days, cake.order_ahead_days) == (3, 30)
    form = _form(cake, preorder_present="1", order_lead_days="", order_ahead_days="")
    assert form.is_valid(), form.errors
    form.save()
    cake.refresh_from_db()
    assert (cake.order_lead_days, cake.order_ahead_days) == (0, None)


@pytest.mark.parametrize("field,value", [("order_lead_days", "61"), ("order_ahead_days", "181")])
def test_form_limits(field, value):
    form = _form(_cake(0), preorder_present="1", **{field: value})
    assert not form.is_valid() and field in form.errors
    form = _form(_cake(0), preorder_present="1", **{field: "-1"})
    assert not form.is_valid()


def test_badge_only_for_lead_products():
    path = "storefront/_menu_days_badge.html"
    assert "data-lead-days" not in render_to_string(path, {"p": _cake(0)})
    assert "3 Tage vorher bestellen" in render_to_string(path, {"p": _cake(3)})


def test_new_products_have_no_lead():
    product = Product.objects.get(pk=ProductFactory().pk)
    assert product.order_lead_days == 0 and product.order_ahead_days is None

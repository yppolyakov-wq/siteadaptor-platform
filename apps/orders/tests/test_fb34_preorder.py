"""FB-34.12 (O3): срок заказа у товара и выдача дальше обычных дней магазина.

Без товаров со сроком корзина, окна и заказ прежние; срок проверяет сервер — и тогда, когда
страница его не показала."""

import re
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.messages import get_messages
from django.template.loader import render_to_string
from django.utils import timezone

from apps.catalog.forms import ProductForm
from apps.catalog.models import Combo, ComboGroup, ComboOption, Product
from apps.catalog.tests.factories import ProductFactory
from apps.orders import pickup_slots, preorder, public_views, refusal
from apps.orders.models import Order
from apps.orders.services import NotOnMenu, OutOfStock, TooEarly, create_order
from apps.orders.tests.test_ka12_pickup_promo_offer import _buy, _promo
from apps.orders.tests.test_pickup_slots import ALL_DAY, CFG, WEEKDAYS, _local, _req, _tenant
from apps.promotions.models import Promotion
from apps.tenants.tests.factories import TenantFactory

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
    ip = uuid.uuid4().int  # свой адрес: лимит частоты общий на прогон
    req.META["REMOTE_ADDR"] = f"10.{ip % 250}.{ip // 250 % 250}.{ip // 62500 % 250}"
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


def test_limit_is_a_limit_and_the_closest_one_wins():
    assert preorder.need([_cake(0, ahead=20), _cake(0, ahead=90), _cake(0)]).ahead == 20
    # «bis zu 3 Tagen» — и меньше обычных дней магазина, включительно
    assert preorder.slot_config(CFG, preorder.Need(ahead=3))["days"] == 4
    # предел без срока тоже спрашивает день, даже если магазин времени не спрашивал
    assert preorder.slot_config(None, preorder.Need(ahead=30))["days"] == 31
    # предел печенья раньше срока торта — действует срок
    assert preorder.slot_config(CFG, preorder.Need(lead=10, ahead=5))["days"] == 17


def test_numbers_past_the_form_do_not_blow_up_the_page():
    Product.objects.filter(pk=(cake := _cake(0)).pk).update(
        order_ahead_days=32767, order_lead_days=32767
    )
    cake.refresh_from_db()
    got = preorder.need([cake])
    assert (got.lead, got.ahead) == (preorder.MAX_LEAD_DAYS, preorder.MAX_AHEAD_DAYS)


def test_closed_first_day_moves_to_the_next_open_one():
    """Магазин с окнами на один день, срок попадает на субботу — первый день понедельник."""
    now = _local(2026, 10, 23, 8, 0)  # пятница
    cfg = {**CFG, "first_day": now.date() + timedelta(days=1), "days": 2}
    grid = pickup_slots.slots_for(_tenant(hours=WEEKDAYS), now=now, cfg=cfg)
    assert [d.isoformat() for d, _row in grid] == ["2026-10-26"]


def test_clock_times_are_the_same_as_slot_by_slot():
    now = _local(2026, 10, 23, 8, 0)  # внутри — перевод часов 25.10
    grid = pickup_slots.slots_for(_tenant(hours=ALL_DAY), now=now, cfg={**CFG, "days": 7})
    slow = {timezone.localtime(s).strftime("%H:%M") for _d, row in grid for s, _l in row}
    assert pickup_slots._clock_times(grid) == sorted(slow)


def test_grid_starts_after_the_lead_and_reaches_further():
    now = _local(2026, 10, 23, 10, 10)  # пятница
    tenant = _tenant(hours=WEEKDAYS)
    cfg = {**CFG, "first_day": now.date() + timedelta(days=3), "days": 10}
    days = [d.isoformat() for d, _row in pickup_slots.slots_for(tenant, now=now, cfg=cfg)]
    assert days[0] == "2026-10-26" and days[-1] == "2026-10-30"  # сб и вс закрыто
    cfg = preorder.slot_config(CFG, preorder.Need(lead=3))
    assert cfg["days"] == 10  # после срока — ещё обычные дни магазина
    assert preorder.slot_config(CFG, preorder.Need(lead=3, ahead=60))["days"] == 61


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
    assert days[0] == _day(3).isoformat() and days[-1] == _day(60).isoformat()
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
    assert "10:30, 11:00, 11:30" in msgs[0]
    back = _page(tenant, cake, checkout_input=req.session[public_views.CHECKOUT_INPUT_KEY])
    assert re.search(rf'value="{monday.isoformat()}" selected', back)


def test_day_without_pickup_names_the_nearest_one():
    sunday = next(d for d in (_day(i) for i in range(20, 27)) if d.weekday() == 6)
    tenant, cake = _tenant(hours=WEEKDAYS), _cake(3, ahead=60)
    _r, msgs = _checkout(tenant, cake, pickup_day=sunday.isoformat(), pickup_time="10:00")
    assert (sunday + timedelta(days=1)).strftime("%d.%m.") in msgs[0]


def test_impossible_date_is_a_refusal_not_an_error():
    tenant, cake = _tenant(hours=ALL_DAY), _cake(3, ahead=60)
    _r, msgs = _checkout(tenant, cake, pickup_day="0001-01-01", pickup_time="00:00")
    assert msgs and not Order.objects.exists()


def test_single_list_choice_comes_back_after_a_refusal():
    tenant, cake = _tenant(hours=ALL_DAY), _cake(1)
    slot = pickup_slots.context(tenant, products=[cake])["pickup_slot_days"][0][1][0][0]
    html = _page(tenant, cake, checkout_input={"pickup_slot": slot.isoformat()})
    assert f'value="{slot.isoformat()}" selected' in html


def test_table_order_of_a_cake_is_refused_with_the_day():
    tenant, cake = _tenant(hours=ALL_DAY), _cake(2)
    assert "data-preorder-first-day" in _page(tenant, cake, table="4")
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


def _set_with_cake(lead=4):
    combo = Combo.objects.create(name={"de": "Set"}, price=Decimal("9"), is_active=True)
    group = ComboGroup.objects.create(combo=combo, label="G")
    ComboOption.objects.create(group=group, product=_cake(lead))
    return combo


def test_promo_on_a_set_respects_the_lead_inside():
    promo, tenant = _promo(), _tenant(hours=ALL_DAY, cfg=None)
    Promotion.objects.filter(pk=promo.pk).update(combo=_set_with_cake(4))
    promo.refresh_from_db()
    assert _buy(promo, tenant).status_code == 200 and not Order.objects.exists()
    # и сервис отказывает сам, без вьюхи
    from apps.promotions import services

    with pytest.raises(TooEarly):
        services.purchase(promo, quantity=1, name="K", email="k@example.com")
    promo.refresh_from_db()
    assert promo.available_quantity == 5
    # в группе есть выбор без срока — набор можно собрать сразу
    ComboOption.objects.create(group=promo.combo.groups.get(), product=_cake(0))
    assert preorder.need(preorder.promo_products(promo)) is None


def test_reservation_lasts_until_the_product_is_ready():
    from apps.promotions.services import reserve

    promo = _cake_promo(auto_confirm=True, reservation_ttl_hours=2)
    kept = reserve(promo, name="K", email="k@example.com", phone="", quantity=1)
    assert timezone.localtime(kept.expires_at).date() == _day(4)  # полночь после дня готовности
    plain = _cake_promo(auto_confirm=True, reservation_ttl_hours=2)
    Product.objects.filter(pk=plain.product_id).update(order_lead_days=0)
    plain.refresh_from_db()
    kept = reserve(plain, name="K", email="k@example.com", phone="", quantity=1)
    assert kept.expires_at < timezone.now() + timedelta(hours=3)


def test_gift_with_a_lead_is_not_promised():
    from apps.promotions import gifts

    promo = _cake_promo(metadata={gifts.KEY: "5.00"})
    assert gifts.pick(Decimal("50"))[0] is None
    Product.objects.filter(pk=promo.product_id).update(order_lead_days=0)
    assert gifts.pick(Decimal("50"))[0] == promo


def test_broken_slots_are_logged_and_say_so(monkeypatch, caplog):
    from apps.promotions import public_views as promo_views

    promo = _cake_promo()
    monkeypatch.setattr(pickup_slots, "context", lambda *a, **k: 1 / 0)
    ctx = promo_views._pickup_ctx(_req("get", tenant=_tenant(hours=ALL_DAY)), promo)
    assert ctx == {"pickup_slot_enabled": True, "pickup_slot_days": []}
    assert str(promo.pk) in caplog.text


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


def test_mystery_promo_never_names_the_product():
    promo, tenant = _cake_promo(discount_style="mystery"), _tenant(hours=ALL_DAY)
    from apps.promotions import public_views as promo_views

    ctx = promo_views._pickup_ctx(_req("get", tenant=tenant), promo)
    assert "Torte" not in ctx["preorder_text"]
    assert "Torte" not in refusal.text(TooEarly(title="Torte", day=_day(3)), secret=True)
    assert "Torte" not in refusal.text(NotOnMenu(title="Torte", days="Mo"), secret=True)
    assert "Torte" not in refusal.text(OutOfStock(title="Torte"), secret=True)
    ctx = pickup_slots.context(_tenant(hours=ALL_DAY), products=[_cake(3)], secret=True)
    assert "Torte" not in ctx["preorder_text"] and "Frühestens am" in ctx["preorder_text"]


@pytest.mark.parametrize(
    "exc,shown",
    [
        (lambda: TooEarly(title="Torte", day=_day(3)), "ist frühestens am"),
        (lambda: NotOnMenu(title="Torte", days="Mo"), "gibt es nur Mo"),
        (lambda: OutOfStock(title="Torte"), "Torte"),
    ],
)
def test_order_refusal_in_a_promo_says_why(monkeypatch, exc, shown):
    promo, tenant = _cake_promo(), _tenant(hours=ALL_DAY)

    def late(*a, **kw):
        raise exc()

    monkeypatch.setattr("apps.promotions.services.purchase", late)
    days = pickup_slots.context(tenant, products=[promo.product])["pickup_slot_days"]
    raw = days[0][1][0][0].isoformat()
    html = _buy(promo, tenant, pickup_slot=raw).content.decode()
    assert shown in html
    assert f'value="{raw}" selected' in html  # выбранное время вернулось в форму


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


def test_form_refuses_a_limit_shorter_than_the_lead():
    form = _form(_cake(0), preorder_present="1", order_lead_days="10", order_ahead_days="5")
    assert not form.is_valid() and "order_ahead_days" in form.errors


def test_delivery_on_a_day_without_the_cake_is_accepted():
    """Торт «только по субботам» со сроком: доставка дня не выбирает — сегодня ни при чём."""
    other = [(timezone.localdate().weekday() + 1) % 7]
    order = create_order(
        items=[(_cake(3, available_weekdays=other), 1)],
        name="K",
        fulfillment=Order.FULFILLMENT_DELIVERY,
        shipping_address="A",
    )
    assert order.ready_from == _day(3)


def test_cart_reads_its_sets_once(monkeypatch):
    calls = []
    for name in ("_combo_items", "_pool_items"):
        real = getattr(public_views, name)
        spy = lambda r, name=name, real=real: (calls.append(name), real(r))[1]  # noqa: E731
        monkeypatch.setattr(public_views, name, spy)
    _page(_tenant(hours=ALL_DAY), _cake(0))
    assert sorted(calls) == ["_combo_items", "_pool_items"]


def _combo_session(combo):
    option = next(o for g in combo.groups.all() if not g.included for o in g.options.all())
    return {public_views.COMBO_SESSION_KEY: {public_views._combo_key(combo, [option]): 1}}


def test_cake_included_in_a_set_counts_at_the_checkout():
    """«Im Set enthalten»: гость торт не выбирает, но испечь его надо."""
    combo = _set_with_cake(4)
    combo.groups.update(included=True)
    side = ComboGroup.objects.create(combo=combo, label="Dazu")
    ComboOption.objects.create(group=side, product=_cake(0))
    tenant, bread = _tenant(hours=ALL_DAY, cfg=None), _cake(0)
    assert "data-preorder-first-day" in _page(tenant, bread, **_combo_session(combo))
    _r, msgs = _checkout(tenant, bread, session=_combo_session(combo))
    assert msgs and not Order.objects.exists()


def test_free_pool_with_a_cake_counts_at_the_checkout(monkeypatch):
    combo, cake = _set_with_cake(0), _cake(4)
    monkeypatch.setattr(public_views, "_pool_items", lambda r: [(combo, [cake], 1, True, "k")])
    tenant = _tenant(hours=ALL_DAY, cfg=None)
    _r, msgs = _checkout(tenant, _cake(0))
    assert msgs and not Order.objects.exists()
    # и состав доходит до самого заказа, даже если разбор времени промолчал
    monkeypatch.setattr(pickup_slots, "resolve_from_post", lambda *a, **k: (None, 0, ""))
    _r, msgs = _checkout(tenant, _cake(0))
    assert "Torte" in msgs[0] and not Order.objects.exists()


def test_two_fields_are_two_required_fields():
    ff = {}
    one, two = (public_views._checkout_req_count(ff, table=False, abholzeit=n) for n in (1, 2))
    assert two == one + 1


def test_quote_cart_does_not_lose_a_half_chosen_time():
    tenant = _tenant(hours=ALL_DAY)
    tenant.site_config["quote_cart"] = True
    cake = _cake(3, ahead=60)
    _r, msgs = _checkout(tenant, cake, pickup_day=_day(10).isoformat(), pickup_time="")
    assert msgs and not Order.objects.exists()


def test_owner_adding_a_cake_updates_the_first_day():
    from apps.orders.editing import add_item

    order = create_order(
        items=[(_cake(0), 1)],
        name="K",
        fulfillment=Order.FULFILLMENT_DELIVERY,
        shipping_address="A",
    )
    add_item(order, product=_cake(3))
    order.refresh_from_db()
    assert order.ready_from == _day(3)


def test_badge_only_for_lead_products():
    path = "storefront/_menu_days_badge.html"
    assert "data-lead-days" not in render_to_string(path, {"p": _cake(0)})
    assert "3 Tage vorher bestellen" in render_to_string(path, {"p": _cake(3)})


@pytest.mark.parametrize("hours,warned", [(ALL_DAY, False), ({}, True)])
def test_product_page_has_the_block_the_form_reads(hours, warned):
    """Метка и поля настоящего шаблона — те, что читает форма; без часов работы — предупреждение."""
    from django.contrib.auth.models import AnonymousUser

    from apps.catalog.views import _product_form_flags

    req = _req("get", tenant=_tenant(hours=hours))
    req.user = AnonymousUser()
    form = _form(_cake(3, ahead=30))
    form = ProductForm(instance=form.instance, tenant=req.tenant)
    ctx = {"form": form, "is_create": True, "nav": "catalog", **_product_form_flags(req)}
    html = render_to_string("catalog/product_form.html", ctx, request=req)
    for name in ("preorder_present", "order_lead_days", "order_ahead_days"):
        assert f'name="{name}"' in html
    assert ("Ohne Öffnungszeiten" in html) is warned


def test_far_orders_and_ready_days_are_named_in_the_order_book():
    from apps.orders.views import auftragsbuch_context

    def book(**get):
        html = render_to_string(
            "orders/_auftragsbuch_body.html", auftragsbuch_context(_req("get", **get))
        )
        return " ".join(html.split())

    assert "data-ab-later" not in book()
    for days, status in ((20, "new"), (40, "confirmed"), (30, "cancelled")):
        order = create_order(items=[(_cake(0), 1)], name="K")
        slot = timezone.now() + timedelta(days=days)
        Order.objects.filter(pk=order.pk).update(pickup_slot=slot, status=status)
    html = book()
    assert f"Später: 2 – der nächste am {_day(20):%d.%m.%Y}" in html
    assert f"von={_day(20):%Y-%m-%d}" in html
    assert "data-ready-from" not in html
    create_order(
        items=[(_cake(3), 1)],
        name="K",
        fulfillment=Order.FULFILLMENT_DELIVERY,
        shipping_address="A",
    )
    assert "data-ready-from" in book()


@pytest.mark.parametrize("path", ["orders/_order_rows.html", "orders/_kitchen_board.html"])
def test_ready_day_in_the_working_lists(path):
    order = create_order(
        items=[(_cake(3), 1)],
        name="K",
        fulfillment=Order.FULFILLMENT_DELIVERY,
        shipping_address="A",
    )
    order.refresh_from_db()
    html = render_to_string(path, {"orders": [order]}, request=_req("get"))
    assert "data-ready-from" in html
    order.ready_from = None
    assert "data-ready-from" not in render_to_string(path, {"orders": [order]}, request=_req("get"))


def test_delivery_day_is_shown_to_the_customer_and_the_owner():
    from pathlib import Path

    # карточка кабинета собирается из десятка контекстов — держим условие показа в шаблоне
    for path in (
        "templates/orders/order_detail.html",
        "templates/storefront/order_confirmation.html",
    ):
        assert "order.ready_from and not order.pickup_slot" in Path(path).read_text()


def test_new_products_have_no_lead():
    product = Product.objects.get(pk=ProductFactory().pk)
    assert product.order_lead_days == 0 and product.order_ahead_days is None


def test_delivery_date_waits_for_the_cake(monkeypatch):
    """Срок доставки датой (D7) не обещает торт раньше, чем он готов."""
    from apps.core import closures
    from apps.orders import delivery_choice, delivery_date
    from apps.orders.models import ShippingMethod

    monkeypatch.setattr(closures, "closed_days", lambda *a, **k: {})
    method = ShippingMethod(kind="courier", days_min=0, days_max=1, cutoff="23:59")
    cake = ProductFactory(order_lead_days=20)
    ready = preorder.ready_day([ProductFactory(), cake])
    assert ready == timezone.localdate() + timedelta(days=20)
    assert preorder.ready_day([ProductFactory()]) is None
    tenant = TenantFactory.build()
    assert delivery_date.window(method, tenant)[0] < ready
    first, _last = delivery_date.window(method, tenant, not_before=ready)
    assert first >= ready
    text = delivery_date.format_window(first, _last)
    monkeypatch.setattr(delivery_choice.shipping, "methods", lambda _t: [method])
    options = delivery_choice.context(tenant, 5000, ready=ready)["shipping_options"]
    assert [o["time"] for o in options] == [text]
    assert delivery_date.soonest(tenant, product=cake) == text
    prepaid = delivery_date.after_payment_text(method, tenant, not_before=ready)
    assert prepaid != delivery_date.after_payment_text(method, tenant)  # и при Vorkasse


@pytest.fixture
def ready_seen(monkeypatch):
    """Какой день готовности дошёл до выбора доставки."""
    from apps.orders import delivery_choice

    seen = []
    for name in ("context", "resolve"):
        real = getattr(delivery_choice, name)

        def spy(*a, _real=real, _name=name, **kw):
            seen.append((_name, kw.get("ready")))
            return _real(*a, **kw)

        monkeypatch.setattr(delivery_choice, name, spy)
    return seen


def test_cart_and_checkout_tell_the_delivery_when_the_cake_is_ready(ready_seen):
    cake, tenant = _cake(3), _tenant(hours=ALL_DAY)
    req = _req("get", session={"cart": _cart_of(cake)}, tenant=tenant)
    public_views.cart_view(req)
    _checkout(tenant, cake)
    assert ready_seen == [("context", _day(3)), ("resolve", _day(3))]


def test_offer_and_promo_tell_it_too(ready_seen):
    from apps.orders import offers
    from apps.orders.tests.test_offer_page import _offer

    offer = _offer()
    line = offer.lines.first()
    line.kind, line.ref_id = "product", str(_cake(5).pk)
    line.save()
    offer = type(offer).objects.get(pk=offer.pk)
    assert offers.ready_day_of(offer) == _day(5)
    line.ref_id = "kaputt"
    line.save()
    assert offers.ready_day_of(type(offer).objects.get(pk=offer.pk)) is None
    promo = _promo()
    promo.product = _cake(4)
    promo.save()
    _buy(promo, _tenant(hours=ALL_DAY))
    assert ("resolve", _day(4)) in ready_seen

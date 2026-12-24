"""FB-34 D6: скидка от количества — корзина, заказ, НДС, счёт, возврат, кабинет."""

from decimal import Decimal as D

import pytest
from django.utils import timezone

from apps.catalog import quantity_price as qp
from apps.catalog.models import ProductVariant
from apps.catalog.tests.factories import ProductFactory
from apps.orders import editing, public_views
from apps.orders import services as order_services
from apps.promotions.models import Promotion
from apps.promotions.price_layer import product_promo_map

pytestmark = pytest.mark.django_db

RULE = [{"n": 4, "pct": 10}, {"n": 6, "pct": 20}]


def _p(price="18.00", rule=RULE, **kw):
    return ProductFactory(base_price=D(price), quantity_discounts=rule, **kw)


def _promo(product, price=None, **kw):
    if price is not None:
        kw["price_override"] = D(price)
    return Promotion.objects.create(
        product=product, title={"de": "Woche"}, status="active", starts_at=timezone.now(), **kw
    )


def _both(items, **kw):
    """(сумма корзины, заказ) — обязаны совпадать во всех случаях."""
    rows = [(p, v, [], q) for p, v, q in items]
    pmap, deals = public_views._cart_promo_map(rows), public_views._cart_deals(rows)
    cart = sum((ln.total for ln in public_views._cart_lines(rows, pmap, deals)), D("0"))
    order = order_services.create_order(items=items, name="K", expected_promos=pmap, **kw)
    assert order.total == cart
    return order


@pytest.mark.parametrize(
    "qty,total", [(1, "18.00"), (3, "54.00"), (4, "64.80"), (5, "81.00"), (6, "86.40")]
)
def test_tiers(qty, total):
    assert _both([(_p(), None, qty)]).total == D(total)


def test_all_variants_count_together():
    p = _p()
    green = ProductVariant.objects.create(product=p, label="grün")
    big = ProductVariant.objects.create(product=p, label="groß", price=D("20.00"))
    order = _both([(p, green, 2), (p, big, 2)])
    assert sorted(i.unit_price for i in order.items.all()) == [D("16.20"), D("18.00")]


def test_other_product_does_not_count():
    assert _both([(_p(), None, 2), (_p(), None, 2)]).total == D("72.00")


def test_line_keeps_the_list_price_and_the_reason():
    item = _both([(_p(), None, 4)]).items.get()
    assert (item.list_price, item.unit_price) == (D("18.00"), D("16.20"))
    assert item.promo_label == "ab 4 Stück −10 %" and item.promotion_id is None
    assert item.is_quantity_discount and item.discount_total == D("7.20")
    assert not any("promo" in m for m in item.modifiers)


def test_better_promo_wins_and_spends_its_limit():
    p = _p()
    promo = _promo(p, "15.00", available_quantity=10)
    order = _both([(p, None, 4)])
    assert order.total == D("60.00") and order.items.get().promotion_id == promo.pk
    promo.refresh_from_db()
    assert promo.available_quantity == 6


def test_better_tier_wins_and_leaves_the_promo_limit_alone():
    p = _p()
    promo = _promo(p, "17.00", available_quantity=10)
    order = _both([(p, None, 6)])
    assert order.total == D("86.40") and order.items.get().promotion_id is None
    promo.refresh_from_db()
    assert promo.available_quantity == 10


def test_tier_against_a_conditional_promo():
    p = _p()
    _promo(p, discount_percent=50, metadata={"price_condition": {"kind": "nth", "n": 2}})
    assert _both([(p, None, 4)]).total == D("54.00")  # 2 × 18 + 2 × 9 — выгоднее 10 %
    p = _p(rule=[{"n": 2, "pct": 40}])
    _promo(p, discount_percent=50, metadata={"price_condition": {"kind": "nth", "n": 2}})
    assert _both([(p, None, 4)]).total == D("43.20")


def test_vanished_promo_is_no_error_when_the_tier_is_not_dearer():
    p = _p()
    promo = _promo(p, "17.00")
    seen = product_promo_map([p.pk])
    Promotion.objects.filter(pk=promo.pk).update(status="ended")
    order = order_services.create_order(items=[(p, 4)], name="K", expected_promos=seen)
    assert order.total == D("64.80")
    from apps.promotions.services import OutOfStock

    with pytest.raises(OutOfStock):
        order_services.create_order(items=[(p, 1)], name="K", expected_promos=seen)


def test_promo_code_does_not_stack():
    from apps.loyalty.models import Voucher

    Voucher.objects.create(code="ALL10", label="−10 %", discount_percent=10, max_uses=0)
    order = order_services.create_order(items=[(_p(), 4)], name="K", voucher_code="ALL10")
    assert order.discount_cents == 0 and order.total == D("64.80")


def test_vat_and_invoice_use_the_paid_price():
    from apps.finance.services import invoice_from_order

    order = _both([(_p(), None, 4)])
    invoice = invoice_from_order(order)
    assert invoice.gross == D("64.80")
    texts = [ln["text"] if isinstance(ln, dict) else str(ln) for ln in invoice.lines]
    assert any("ab 4 Stück" in t and "Aktion" not in t for t in texts)


def _ip():
    """Лимит оформлений считается по адресу — у каждой покупки теста свой."""
    import random

    return f"10.9.{random.randrange(250)}.{random.randrange(250)}"


def _buy(p, qty, change, code=""):
    """Корзина → что-то меняется → «Kaufen» с тем, что покупатель видел."""
    import re
    import uuid

    from apps.orders.models import Order
    from apps.promotions.tests.test_promo_cart import _req, _tenant

    tenant = _tenant(f"t{uuid.uuid4().hex[:8]}")
    req = _req(path="/warenkorb/", tenant=tenant)
    req.session["cart"] = {f"{p.pk}:": qty}
    if code:
        req.session["promo_code"] = code
    body = public_views.cart_view(req).content.decode()
    data = dict(re.findall(r'name="(promo_seen|price_seen)" value="([^"]*)"', body))
    assert data["price_seen"]
    change()
    post = _req("post", "/", {"name": "K", "email": "k@example.com", **data}, tenant)
    post.session = req.session
    post.META["REMOTE_ADDR"] = _ip()
    public_views.checkout(post)
    return Order.objects.first()


@pytest.mark.parametrize("conditional", [False, True])
def test_never_dearer_than_shown_when_the_promo_ends(settings, conditional):
    """Ревью D6 (HIGH): акция кончилась, а у товара есть ступень — заказ выходил дороже."""
    settings.ROOT_URLCONF = "config.urls_tenant"
    p = _p()
    if conditional:
        _promo(p, discount_percent=50, metadata={"price_condition": {"kind": "nth", "n": 2}})
    else:
        _promo(p, "15.00")
    assert _buy(p, 4, lambda: Promotion.objects.update(status="ended")) is None


def test_never_dearer_when_the_owner_changes_the_price_or_the_rule(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    p = _p()
    model = type(p).objects.filter(pk=p.pk)
    assert _buy(p, 4, lambda: model.update(quantity_discounts=[])) is None
    model.update(quantity_discounts=RULE)
    assert _buy(p, 4, lambda: model.update(base_price=D("20.00"))) is None
    model.update(base_price=D("18.00"))
    order = _buy(p, 4, lambda: model.update(base_price=D("10.00")))  # дешевле — продаём
    assert order.total == D("36.00")


def test_order_itself_refuses_a_dearer_sum():

    p = _p()
    with pytest.raises(order_services.PriceChanged):
        order_services.create_order(items=[(p, 4)], name="K", max_goods_cents={str(p.pk): 6479})
    order = order_services.create_order(items=[(p, 4)], name="K", max_goods_cents={str(p.pk): 6480})
    assert order.total == D("64.80")


def test_owner_learns_that_the_discount_no_longer_fits():
    order = order_services.create_order(items=[(_p(), 4)], name="K")
    pk = order.items.get().product_id
    assert editing.tier_mismatch(order, {pk}) == []
    editing.set_item_qty(order, order.items.get().pk, 1)
    assert editing.tier_mismatch(order, {pk}) == [order.items.get().title_snapshot]
    assert editing.tier_mismatch(order, set()) == []  # количество не трогали — молчим


def test_owner_totals_name_the_reason():
    from apps.orders.totals import order_totals

    rows = order_totals(_both([(_p(), None, 4)]))["promo_rows"]
    assert rows == [{"label": "ab 4 Stück −10 %", "amount": D("7.20"), "quantity": True}]


def test_goods_return_refunds_the_paid_price():
    """Вернули 2 из 4: назад — уплаченное за них, скидка на оставшиеся не пересчитывается."""
    from apps.orders.returns import GoodsResult, Line, return_goods

    order = _both([(_p(), None, 4)])
    type(order).objects.filter(pk=order.pk).update(status="picked_up", payment_state="paid")
    line = Line(item_pk=str(order.items.get().pk), qty=2, restock=False, expected_returned=0)
    assert return_goods(order, [line]) == (GoodsResult.RETURNED, 3240, 2)


def test_cart_page_and_checkout_agree(settings):
    """Два цвета по две штуки: страница показывает причину, «Kaufen» списывает то же."""
    settings.ROOT_URLCONF = "config.urls_tenant"
    from apps.orders.models import Order
    from apps.promotions.tests.test_promo_cart import _req, _tenant

    tenant, p = _tenant("fb34d6"), _p()
    a = ProductVariant.objects.create(product=p, label="grün")
    b = ProductVariant.objects.create(product=p, label="weiß")
    req = _req(path="/warenkorb/", tenant=tenant)
    req.session["cart"] = {f"{p.pk}:{a.pk}": 2, f"{p.pk}:{b.pk}": 2}
    body = public_views.cart_view(req).content.decode()
    assert body.count("data-quantity-tier") == 2 and "64,80" in body
    post = _req("post", "/", {"name": "K", "email": "k@example.com", "promo_seen": ""}, tenant)
    post.session = req.session
    post.META["REMOTE_ADDR"] = _ip()
    public_views.checkout(post)
    assert Order.objects.get().total == D("64.80")


def test_cabinet_adds_with_the_rule_and_counts_what_is_there():
    p = _p()
    order = order_services.create_order(items=[(p, 2)], name="K")
    editing.add_item(order, product=p, qty=2)
    added = order.items.order_by("-created_at").first()
    assert added.unit_price == D("16.20") and added.is_quantity_discount
    editing.add_item(order, product=p, qty=4, unit_price=D("5.00"))
    assert order.items.order_by("-created_at").first().unit_price == D("5.00")


def test_request_only_product_has_no_tiers():
    assert qp.tiers(_p(primary_action="request")) == []


@pytest.mark.parametrize(
    "text,want",
    [
        ("4 | 10\n6|20 %", RULE),
        ("", []),
        ("4 | 10\n6 | 5", None),
        ("1 | 10", None),
        ("4 | 100", None),
        ("vier | 10", None),
        ("4", None),
        ("2|1\n3|2\n4|3\n5|4", None),
        ("4 | 10\n4 | 20", None),
    ],
)
def test_owner_input(text, want):
    assert qp.parse(text) == want


def test_product_form_saves_shows_and_does_not_wipe():
    from apps.catalog.forms import ProductForm

    p = _p()
    base = {"name_de": "Becher", "base_price": "18,00", "currency": "EUR"}
    assert ProductForm(instance=p).initial["quantity_rules"] == "4 | 10\n6 | 20"
    form = ProductForm(base, instance=p)
    assert form.is_valid(), form.errors
    assert form.save().quantity_discounts == RULE  # форма без поля правило не стирает
    form = ProductForm({**base, "quantity_rules": "5 | 15"}, instance=p)
    assert form.is_valid() and form.save().quantity_discounts == [{"n": 5, "pct": 15}]
    assert "quantity_rules" in ProductForm({**base, "quantity_rules": "x"}, instance=p).errors


def test_garbage_in_the_database_gives_no_discount():
    for raw in (None, "x", [1], [{"n": "4", "pct": 10}], [{"n": 4, "pct": 100}], [{"n": True}]):
        assert qp.clean(raw) == []


def test_product_page_hides_a_tier_worse_than_the_running_promo():
    """Ревью D6: «ab 4 Stück −10 % · 16,20 €» рядом с акцией 15,00 € — не скидка."""
    p = _p()
    p.unit, p.content_amount = "kg", D("0.5")
    assert p.quantity_offers[0]["grundpreis"] == (D("32.40"), "kg")
    p.promo_price = D("15.00")
    assert [t["price"] for t in p.quantity_offers] == [D("14.40")]  # «ab 6 −20 %» выгоднее акции


def test_gift_is_not_counted_as_a_piece():
    p = _p()
    gift = _promo(p, metadata={"gift_min_order": "1.00"})
    order = order_services.create_order(items=[(p, 2)], name="K")
    order.items.create(product=p, title_snapshot="T", qty=1, unit_price=D("0"), promotion=gift)
    assert editing._units_of(order, p) == 2


def test_percent_like_promo_name_keeps_its_own_row():
    from apps.orders.totals import order_totals

    p = _p()
    order = order_services.create_order(items=[(p, 4)], name="K")
    row = order.items.get()
    order.items.create(
        product=p,
        title_snapshot="T",
        qty=1,
        unit_price=D("10"),
        list_price=D("18"),
        promo_label=row.promo_label,
        promotion=_promo(p, "10.00"),
    )
    assert sorted(r["quantity"] for r in order_totals(order)["promo_rows"]) == [False, True]


def test_a_voucher_that_ended_does_not_silently_vanish(settings):
    """Ревью D7 (HIGH): код истёк между корзиной и «Kaufen» — заказ уходил по полной цене."""
    from apps.loyalty.models import Voucher
    from apps.orders.models import Order

    settings.ROOT_URLCONF = "config.urls_tenant"
    voucher = Voucher.objects.create(code="ZEHN", discount_percent=10)

    def used_up():
        Voucher.objects.filter(pk=voucher.pk).update(is_active=False)

    assert _buy(_p(rule=[]), 1, used_up, code="ZEHN") is None
    assert not Order.objects.exists()
    Voucher.objects.filter(pk=voucher.pk).update(is_active=True)
    order = _buy(_p(rule=[]), 1, lambda: None, code="ZEHN")
    assert order.total == D("16.20") and order.voucher_code == "ZEHN"

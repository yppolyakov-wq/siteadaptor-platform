"""FB-34.21: пакет «Ihre Tüte» — та же сумма, что в корзине; счётчик у строки; скрытый дизайн."""

import json
from decimal import Decimal
from importlib import import_module

import pytest
from django.conf import settings as dj_settings
from django.contrib.messages.storage.fallback import FallbackStorage
from django.template.loader import render_to_string
from django.test import RequestFactory

from apps.catalog.models import ModifierGroup, ModifierOption, ProductVariant
from apps.catalog.tests.factories import ProductFactory
from apps.orders import bag, public_views
from apps.tenants import siteconfig, sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _req(cart=None, data=None, fetch=False, **session):
    rf = RequestFactory()
    extra = {"HTTP_X_REQUESTED_WITH": "fetch"} if fetch else {}
    req = rf.post("/", data, **extra) if data is not None else rf.get("/", **extra)
    req.tenant = TenantFactory.build(business_type="bakery")
    req.session = import_module(dj_settings.SESSION_ENGINE).SessionStore()
    if cart is not None:
        req.session["cart"] = cart
    for key, value in session.items():
        req.session[key] = value
    req._messages = FallbackStorage(req)
    return req


def _json(resp):
    return json.loads(resp.content)


def _bread():
    p = ProductFactory(name={"de": "Bauernbrot"}, base_price=Decimal("5.40"))
    half = ProductVariant.objects.create(product=p, label="Halb", price=Decimal("2.80"))
    whole = ProductVariant.objects.create(product=p, label="Ganz", price=Decimal("5.40"))
    group = ModifierGroup.objects.create(product=p, name={"de": "Schneiden"}, max_select=1)
    cut = ModifierOption.objects.create(
        group=group, label="geschnitten", price_delta=Decimal("0.30")
    )
    return p, half, whole, cut


def test_bag_shows_the_cart_total_with_variants_and_extras():
    p, half, whole, cut = _bread()
    roll = ProductFactory(name={"de": "Brötchen"}, base_price=Decimal("0.45"))
    cart = {f"{p.pk}:{half.pk}": 1, f"{p.pk}:{whole.pk}:{cut.pk}": 2, f"{roll.pk}:": 6}
    req = _req(cart)
    d = _json(public_views.cart_bag(req))
    # 2,80 + 2 × (5,40 + 0,30) + 6 × 0,45
    assert d["count"] == 9 and d["total"].replace(",", ".").startswith("16.90")
    page = public_views.cart_view(_req(cart)).content.decode()
    assert d["total"].split()[0] in page
    assert "Ganz, geschnitten" in d["bag"]


def test_bag_subtracts_the_code_like_the_cart():
    from apps.loyalty.models import Voucher

    p = ProductFactory(base_price=Decimal("10.00"))
    Voucher.objects.create(code="ZEHN", discount_percent=10)
    cart = {f"{p.pk}:": 2}
    ctx = bag.context(r := _req(cart, promo_code="ZEHN"), public_views.cart_sum(r))
    assert ctx["bag_discount"] == Decimal("2.00")
    assert ctx["bag_total_text"][:2] == "18"


def test_steps_know_when_minus_is_ambiguous():
    p, half, whole, _cut = _bread()
    roll = ProductFactory()
    cart = {f"{p.pk}:{half.pk}": 1, f"{p.pk}:{whole.pk}": 2, f"{roll.pk}:": 3}
    steps = _json(public_views.cart_bag(_req(cart)))["steps"]
    assert steps[str(p.pk)] == {"qty": 3, "key": "", "less": 0, "more": True}
    assert steps[str(roll.pk)] == {"qty": 3, "key": f"{roll.pk}:", "less": 2, "more": True}


def test_plus_stops_at_the_stock():
    roll = ProductFactory(stock_quantity=2)
    steps = _json(public_views.cart_bag(_req({f"{roll.pk}:": 2})))["steps"]
    assert steps[str(roll.pk)]["more"] is False


def test_minus_answers_with_the_new_bag_only_for_fetch():
    roll = ProductFactory(base_price=Decimal("0.45"))
    data = {"item": f"{roll.pk}:", "qty": "1"}
    d = _json(public_views.cart_qty(_req({f"{roll.pk}:": 2}, data, fetch=True)))
    assert d["ok"] and d["count"] == 1
    plain = public_views.cart_qty(_req({f"{roll.pk}:": 2}, data))
    assert plain.status_code == 302 and plain.url == "/warenkorb/"
    bad = public_views.cart_qty(_req({f"{roll.pk}:": 2}, {**data, "qty": "x"}, fetch=True))
    assert bad.status_code == 400 and _json(bad)["error"]


def test_cart_add_json_is_unchanged():
    roll = ProductFactory()
    d = _json(public_views.cart_add(_req({}, {"product": roll.pk, "qty": "1"}, fetch=True)))
    assert d == {"ok": True, "count": 1}


def test_bag_answer_is_private_and_get_writes_no_session():
    req = _req()
    resp = public_views.cart_bag(req)
    assert resp["Cache-Control"] == "private, no-store"
    assert req.session.is_empty() and not req.session.modified
    assert _json(resp)["count"] == 0


def test_names_are_escaped():
    p = ProductFactory(name={"de": "<script>x</script>"})
    d = _json(public_views.cart_bag(_req({f"{p.pk}:": 1})))
    assert "<script>x" not in d["bag"] and "&lt;script&gt;" in d["bag"]


@pytest.mark.parametrize("in_bag", [False, True])
def test_stepper_works_as_plain_forms(in_bag):
    roll = ProductFactory(name={"de": "Brötchen"})
    step = {"qty": 3, "key": f"{roll.pk}:", "less": 2, "more": True} if in_bag else None
    html = render_to_string("storefront/theke/_stepper.html", {"p": roll, "step": step}, _req())
    assert 'action="/warenkorb/add/"' in html and f'value="{roll.pk}"' in html
    assert ('name="qty" value="2"' in html) is in_bag


def test_product_with_choice_opens_the_window_instead():
    p, *_rest = _bread()
    html = render_to_string("storefront/theke/_stepper.html", {"p": p, "step": None}, _req())
    assert f"/warenkorb/quick/{p.pk}/" in html and 'action="/warenkorb/add/"' not in html


def test_prepared_look_is_kept_but_not_offered():
    clean = siteconfig.normalize({"design": {"look": "theke"}})
    assert clean["design"]["look"] == "theke"
    assert "theke" not in {f["key"] for f in sitetemplates.looks_for("bakery")}
    assert sitetemplates.look_accent("bakery", "theke") == "#20307a"
    assert sitetemplates.look_accent("bakery", "katalog") != "#20307a"

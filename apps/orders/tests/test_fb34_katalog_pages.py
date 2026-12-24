"""FB-34 D8: страница товара и корзина дизайна «Katalog» — сумма на кнопке, «−/+», остальным прежнее."""

import json
import re
import uuid
from decimal import Decimal as D

import pytest
from django.utils import timezone

from apps.catalog.models import Category, Combo, ProductVariant
from apps.catalog.tests.factories import ProductFactory
from apps.orders import public_views
from apps.orders.models import ShippingMethod
from apps.promotions import public_views as storefront
from apps.promotions.tests.test_promo_cart import _req, _tenant
from apps.tenants.templatetags import siteui

pytestmark = pytest.mark.django_db
KATALOG = {"design": {"look": "katalog"}}


@pytest.fixture(autouse=True)
def _urls(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _t(**kw):
    tenant = _tenant(f"k{uuid.uuid4().hex[:8]}")
    tenant.site_config = kw.get("config", KATALOG)
    tenant.save()
    return tenant


def _price(**query):
    req = _req(path="/warenkorb/preis/", tenant=_t())
    req.GET = req.GET.copy()
    for k, v in query.items():
        req.GET[k] = str(v)
    return json.loads(public_views.cart_price(req).content)["total"]


def test_button_shows_what_the_cart_will_charge():
    p = ProductFactory(base_price=D("18.00"), quantity_discounts=[{"n": 4, "pct": 10}])
    assert _price(product=p.pk, qty=2).replace(".", ",").startswith("36,00")
    assert _price(product=p.pk, qty=4).replace(".", ",").startswith("64,80")


def test_button_says_nothing_about_an_incomplete_or_broken_choice():
    p = ProductFactory(base_price=D("18.00"))
    v = ProductVariant.objects.create(product=p, label="groß", price=D("20.00"))
    other = ProductVariant.objects.create(product=ProductFactory(), label="x")
    assert _price(product=p.pk, variant=v.pk).replace(".", ",").startswith("20,00")
    for bad in (
        {"product": p.pk},
        {"product": p.pk, "variant": other.pk},
        {"product": p.pk, "variant": "kaputt"},
        {"product": "kaputt"},
        {"product": p.pk, "variant": v.pk, "qty": "0"},
        {"product": p.pk, "variant": v.pk, "qty": "x"},
    ):
        assert _price(**bad) == "", bad


@pytest.mark.parametrize("qty,want", [("3", 3), ("0", None), ("x", 2), ("99999", "max")])
def test_step_in_the_cart(qty, want):
    p = ProductFactory()
    key = f"{p.pk}:"
    req = _req("post", "/warenkorb/menge/", {"item": key, "qty": qty}, _t())
    req.session["cart"] = {key: 2}
    assert public_views.cart_qty(req).status_code == 302
    left = req.session["cart"].get(key)
    assert left == (public_views.MAX_QTY if want == "max" else want)


def test_step_ignores_a_foreign_key():
    req = _req("post", "/warenkorb/menge/", {"item": "fremd", "qty": "3"}, _t())
    req.session["cart"] = {}
    public_views.cart_qty(req)
    assert req.session["cart"] == {}


def _detail(product, config):
    req = _req(path=product.get_absolute_url(), tenant=_t(config=config))
    return storefront.product_detail(
        req, pslug=product.slug, cslug=product.category.slug if product.category else None
    ).content.decode()


def _shelf(n=1):
    top = Category.objects.create(name={"de": "Küche"}, slug="kueche")
    a = Category.objects.create(name={"de": "Becher"}, slug="becher", parent=top)
    b = Category.objects.create(name={"de": "Töpfe"}, slug="toepfe", parent=top)
    p = ProductFactory(category=a, base_price=D("18.00"))
    for _i in range(n):
        ProductFactory(category=b)
    return p


def test_only_the_katalog_design_gets_the_new_page():
    p = _shelf()
    html = _detail(p, KATALOG)
    for mark in ("data-kt-crumbs", "data-kt-qty", "data-kt-info", "Passt dazu"):
        assert mark in html, mark
    plain = _detail(p, {})
    assert "data-kt-" not in plain and "Passt dazu" not in plain


def test_a_short_shelf_is_filled_from_its_neighbours():
    p = _shelf(9)
    found = storefront._fill_related(p, [])
    assert len(found) == storefront._RELATED_ROW and p not in found


def test_cart_rows_of_the_katalog_design():
    p = ProductFactory(base_price=D("18.00"))
    for config, has in ((KATALOG, True), ({}, False)):
        req = _req(path="/warenkorb/", tenant=_t(config=config))
        req.session["cart"] = {f"{p.pk}:": 2}
        assert ("data-kt-row" in public_views.cart_view(req).content.decode()) is has


def test_set_teaser_compares_only_when_it_is_cheaper():
    a, b = ProductFactory(base_price=D("18.00")), ProductFactory(base_price=D("59.00"))
    combo = Combo.objects.create(name="Set", price=D("72.00"), is_active=True)
    for p in (a, b):
        combo.groups.create(label="x", included=True).options.create(product=p)
    assert siteui.combo_with(a)["single"] == D("77.00")
    combo.price = D("80.00")
    combo.save()
    assert siteui.combo_with(a)["single"] is None
    assert siteui.combo_with(ProductFactory()) is None


def test_set_teaser_is_silent_when_the_set_cannot_be_bought():
    """Ревью D8: выключенный, удалённый или распроданный товар набора — ни имени, ни «statt einzeln»."""
    a = ProductFactory(base_price=D("18.00"))
    others = [ProductFactory(base_price=D("59.00")) for _ in range(3)]
    combo = Combo.objects.create(name="Set", price=D("72.00"), is_active=True)
    for p in (a, others[0]):
        combo.groups.create(label="x", included=True).options.create(product=p)
    option = combo.groups.last().options.get()
    assert siteui.combo_with(a) is not None
    type(a).objects.filter(pk=others[0].pk).update(is_active=False)
    type(a).objects.filter(pk=others[1].pk).update(stock_quantity=0)
    type(a).all_objects.filter(pk=others[2].pk).update(deleted_at=timezone.now())
    for p in others:
        type(option).objects.filter(pk=option.pk).update(product=p)
        assert siteui.combo_with(a) is None


def _facts(tenant, product, **ctx):
    req = _req(path="/", tenant=tenant)
    return siteui.buy_facts({"request": req, "storefront_orders_enabled": True, **ctx}, product)


def test_pickup_is_promised_only_when_the_checkout_offers_it(monkeypatch):
    from apps.orders import pickup_slots

    tenant, p = _t(), ProductFactory(base_price=D("18.00"))
    tenant.address = "Ackerstraße 12"
    monkeypatch.setattr(type(tenant), "open_status", lambda self: {"open": True})
    row = _facts(tenant, p)[-1]
    assert (row["strong"], row["address"]) == ("Heute abholen", "Ackerstraße 12")
    assert "address" not in _facts(tenant, p, product_detail_hidden=["instore"])[-1]
    monkeypatch.setattr(pickup_slots, "config", lambda t: {"lead": 60})
    monkeypatch.setattr(pickup_slots, "slots_for", lambda t: [])
    assert _facts(tenant, p)[-1]["strong"] == "Abholung im Laden"
    p.primary_action = "request"
    assert _facts(tenant, p) == []
    p.primary_action = "cart"
    ShippingMethod.objects.create(kind="carrier", name="DHL", active=True)
    assert [f for f in _facts(_t(), p) if f["icon"] == "local"] == []


def test_parcel_size_and_dead_links_stay_off_the_page():
    p = _shelf()
    type(p).objects.filter(pk=p.pk).update(length_cm=40, width_cm=30, height_cm=20)
    Category.objects.filter(slug="kueche").update(is_active=False)
    p = type(p).objects.get(pk=p.pk)
    html = _detail(p, KATALOG)
    assert "40 × 30" not in html
    assert 'href="/sortiment/kueche/"' not in html
    browse = {**KATALOG, "modules": {"orders": False}}
    html = _detail(p, browse)
    if "data-kt-qty" not in html:  # заказы выключены — страницы доставки нет
        assert "/versand/" not in html.split("data-kt-story")[-1].split("</section>")[0]


def test_owner_limit_beats_the_row():
    p = _shelf(9)
    assert len(storefront._fill_related(p, [], 4)) == 4


def test_steps_name_the_variant_and_stop_at_the_stock():
    p = ProductFactory(base_price=D("18.00"))
    v = ProductVariant.objects.create(product=p, label="Salbei", price=D("18.00"), stock_quantity=1)
    req = _req(path="/warenkorb/", tenant=_t())
    req.session["cart"] = {public_views._cart_key(p, v, []): 1}
    row = public_views.cart_view(req).content.decode().split('"listitem" data-kt-row')[1]
    labels = re.findall(r'data-kt-act="\w+"[^>]*aria-label="([^"]+)"', row)
    assert len(labels) == 3 and all("Salbei" in x for x in labels)
    assert labels[0].startswith("Entfernen")  # «−» с последней штуки убирает строку
    assert public_views._step_up(p, v, 1) == 1 and public_views._step_up(p, None, 1) == 2


def test_an_empty_new_kit_field_does_not_reseed_every_demo():
    from apps.tenants import demo_fingerprint
    from apps.tenants.demo_kits import KITS

    assert "featured" not in demo_fingerprint._payload(KITS["online_shop"])
    assert "featured" in demo_fingerprint._payload(KITS["home_shop"])


def test_home_demo_is_built_from_real_products():
    from apps.tenants import demo_home
    from apps.tenants.demo_kits import KITS

    kit = KITS["home_shop"]
    items = [i for c in kit.categories for i in demo_home._walk(c)]
    names = [i["name"] for i in items]
    assert len(names) == len(set(names)) > 40
    assert set(demo_home._PRODUCTS) <= set(names) and set(kit.featured) <= set(names)
    assert KITS["online_shop"].categories is not kit.categories
    becher = next(
        i
        for c in KITS["online_shop"].categories
        for i in demo_home._walk(c)
        if i["name"] == demo_home._BECHER
    )
    assert "facts" not in becher  # исходный кит не тронут
    assert all(m["days_max"] for m in kit.shipping if m["kind"] in ("carrier", "courier"))

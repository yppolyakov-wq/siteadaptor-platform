"""FB-34, дизайн «Outlet»: вход по цене, товар недели, «мало осталось», экономия — только правда."""

import re
from datetime import timedelta
from decimal import Decimal as D
from types import SimpleNamespace

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.catalog import bargains
from apps.catalog.models import ProductVariant
from apps.catalog.tests.factories import CategoryFactory, ProductFactory
from apps.orders.tests.test_fb34_katalog_pages import _detail, _t
from apps.promotions import public_views as storefront
from apps.promotions.tests.factories import PromotionFactory
from apps.promotions.tests.test_promo_cart import _req
from apps.tenants import menu, sitetemplates

pytestmark = pytest.mark.django_db
OUTLET = {"design": {"look": "outlet"}}
OTHER = {"design": {"look": "katalog"}}


@pytest.fixture(autouse=True)
def _urls(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    cache.clear()


def _sale(product, price, **kw):
    now = timezone.now()
    data = {
        "product": product,
        "price_override": D(price),
        "discount_percent": None,
        "status": "active",
        "starts_at": now - timedelta(days=1),
        "ends_at": now + timedelta(days=5),
    }
    return PromotionFactory(**{**data, **kw})


def _good(price="39.90", **kw):
    return ProductFactory(base_price=D(price), images=[{"url": "/static/x.webp"}], **kw)


def test_registered():
    assert sitetemplates.is_shop_page(OUTLET)
    bundle = next(b for b in sitetemplates.BUNDLES if b["key"] == "outlet")
    assert bundle["look"] == bundle["composition"] == "outlet"


def test_price_steps_count_the_paid_price_and_skip_empty_ones():
    _good("4.00")
    _sale(_good("39.90"), "19.90")
    _good("45.00")
    _good("0.00", primary_action="request")
    assert [(s["limit"], s["count"]) for s in bargains.price_steps()] == [(5, 1), (20, 2), (50, 3)]


def test_step_count_equals_the_page_behind_the_link():
    _sale(_good("39.90"), "19.90")
    _good("8.00")
    for step in bargains.price_steps():
        req = _req(path="/sortiment/", tenant=_t(config=OUTLET))
        req.GET = req.GET.copy()
        req.GET["preis_bis"] = str(step["limit"])
        body = storefront.product_list(req).content.decode()
        shown = re.search(r"data-result-count>(\d+)", body).group(1)
        assert int(shown) == step["count"]


def test_find_of_the_week_needs_a_real_discount_and_stock():
    assert bargains.find_of_the_week() is None
    _sale(_good("39.90", stock_quantity=0), "9.90")
    _sale(_good("20.00", stock_quantity=5), "25.00")  # не скидка
    assert bargains.find_of_the_week() is None
    good = _good("39.90", stock_quantity=5)
    _sale(good, "19.90")
    find = bargains.find_of_the_week()
    assert find["product"].pk == good.pk
    assert find["product"].promo_price == D("19.90") and find["product"].promo_old == D("39.90")


def test_few_left_shows_real_stock_or_nothing():
    for n in (3, 7):
        _good(stock_quantity=n)
    _good(stock_quantity=None)
    _good(stock_quantity=0)
    assert bargains.few_left() == []
    _good(stock_quantity=12)
    _good(stock_quantity=13)
    assert [p.stock_quantity for p in bargains.few_left()] == [3, 7, 12]


def test_menu_shows_the_lowest_paid_price_with_children():
    top = CategoryFactory(slug="schuhe")
    child = CategoryFactory(slug="stiefel", parent=top)
    _good("30.00", category=top)
    _sale(_good("39.90", category=child), "9.90")
    items = [{"slug": "schuhe", "children": []}, {"label": "Kontakt", "children": []}]
    rows = menu.with_low_prices(SimpleNamespace(), items)
    assert rows[0]["low_price"] == D("9.90") and rows[1]["low_price"] is None


def test_savings_only_against_a_lawful_reference_price():
    sale = _sale(_good("39.90"), "19.90")
    higher = _sale(_good("20.00"), "25.00")
    rows = [
        {"promo": sale, "is_promo": True, "qty": 2},
        {"promo": sale, "is_promo": False, "qty": 1},
        {"promo": higher, "is_promo": True, "qty": 1},
        {"promo": None, "is_promo": False, "qty": 1},
    ]
    assert bargains.savings(rows) == D("40.00")
    assert bargains.savings([]) == 0


def test_product_page_shows_one_price_with_reference_only_here():
    shoe = _good("39.90")
    ProductVariant.objects.create(product=shoe, size="31", price=None, stock_quantity=4)
    _sale(shoe, "19.90")
    body = _detail(shoe, OUTLET)
    block = body[body.index("data-ou-pay") :][:900]
    assert "19,90" in block and "39,90" in block and re.search("statt|instead", block)
    assert "data-ou-pay" not in _detail(shoe, OTHER)


def test_catalog_price_chips_only_here_and_keep_the_section():
    cat = CategoryFactory(slug="schuhe")
    _good("4.00", category=cat)
    _good("30.00", category=cat)
    for look, there in ((OUTLET, True), (OTHER, False)):
        req = _req(path="/sortiment/", tenant=_t(config=look))
        body = storefront.product_list(req).content.decode()
        assert ('href="?preis_bis=5' in body) is there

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


# --- находки ревью 2026-12-26: «показано = можно купить за эти деньги» ---


def _sized(base, *prices, **kw):
    product = _good(base, **kw)
    for n, price in enumerate(prices):
        ProductVariant.objects.create(
            product=product, size=str(30 + n), price=price and D(price), stock_quantity=4
        )
    return product


def _bis(limit, look=OUTLET, **extra):
    req = _req(path="/sortiment/", tenant=_t(config=look))
    req.GET = req.GET.copy()
    req.GET.update({"preis_bis": str(limit), **extra})
    return storefront.product_list(req)


def _low(slug):
    rows = menu.with_low_prices(SimpleNamespace(), [{"slug": slug, "children": []}])
    return rows[0]["low_price"]


def test_sizes_with_their_own_price_decide_steps_menu_and_filter():
    cat = CategoryFactory(slug="schuhe")
    dear = _sized("4.90", "24.90", "34.90", category=cat)
    assert _low("schuhe") == D("24.90") == dear.price_from
    assert [s["limit"] for s in bargains.price_steps()] == [50]
    assert str(dear) not in _bis(5).content.decode()
    assert str(dear) in _bis(30).content.decode()


def test_promo_on_one_size_reaches_steps_and_menu():
    cat = CategoryFactory(slug="schuhe")
    shoe = _sized("39.90", None, "44.90", category=cat)
    _sale(shoe, "19.90")
    assert _low("schuhe") == D("19.90")
    assert [s["limit"] for s in bargains.price_steps()] == [20]
    assert str(shoe) in _bis(20).content.decode()


def test_sold_out_goods_do_not_promise_a_price():
    cat = CategoryFactory(slug="kram")
    _good("3.00", stock_quantity=0, category=cat)
    _good("30.00", stock_quantity=2, category=cat)
    assert _low("kram") == D("30.00")
    assert [(s["limit"], s["count"]) for s in bargains.price_steps()] == [(50, 1)]


def test_deleted_or_disabled_product_is_never_the_find():
    for change in ("delete", "off"):
        product = _good("39.90", stock_quantity=5)
        _sale(product, "19.90")
        if change == "delete":
            product.delete()
        else:
            type(product).objects.filter(pk=product.pk).update(is_active=False)
    assert bargains.find_of_the_week() is None


def test_find_skips_a_promo_with_a_time_window():
    product = _good("39.90", stock_quantity=5)
    _sale(product, "19.90", target_rules={"weekdays": list(range(7))})
    assert bargains.find_of_the_week() is None


def test_few_left_never_exceeds_the_promo_stock():
    for n in (9, 10):
        _good(stock_quantity=n)
    limited = _good("39.90", stock_quantity=8)
    _sale(limited, "19.90", available_quantity=2)
    assert {p.pk: p.few_left for p in bargains.few_left()}[limited.pk] == 2


@pytest.mark.parametrize("raw", ["NaN", "sNaN", "Infinity", "-Infinity", "1e999999", "9" * 40])
def test_strange_price_in_the_address_is_ignored(raw):
    _sale(_good("39.90"), "19.90")
    assert _bis(raw).status_code == 200


def test_hidden_prices_stay_hidden_in_the_menu():
    _good("9.00", category=CategoryFactory(slug="kram"))
    items = [{"slug": "kram", "children": []}]
    assert menu.with_low_prices(SimpleNamespace(), items, prices=False)[0]["low_price"] is None


def test_broken_query_leaves_the_page_without_the_ornament(monkeypatch, caplog):
    from django.db import DatabaseError

    def boom():
        raise DatabaseError("x")

    assert bargains.quietly(boom, []) == []
    assert "boom" in caplog.text


def test_overview_is_cached_for_a_page_lifetime(settings, django_assert_num_queries):
    _good("4.00", category=CategoryFactory(slug="kram"))
    settings.PUBLIC_PAGE_CACHE_TTL = 60
    first = bargains.price_steps()
    with django_assert_num_queries(0):
        assert bargains.price_steps() == first
        assert bargains.menu_extras()["kram"]["low_price"] == D("4.00")


@pytest.mark.parametrize("look", [OUTLET, {}])
def test_cart_strikes_the_lawful_reference_price_only(look):
    """§ 11 PAngV: зачёркнута цена сравнения, а не обычная; нет снижения — нет и зачёркнутой."""
    from apps.catalog.models import PriceLog
    from apps.orders import public_views as orders_public

    def row(lowest):
        tenant, shoe = _t(config=look), _good("39.90")
        PriceLog.objects.all().delete()
        PriceLog.objects.create(product=shoe, price=D(lowest))
        PriceLog.objects.update(created_at=timezone.now() - timedelta(days=5))
        _sale(shoe, "19.90")
        added = _req("post", "/warenkorb/add/", {"product": str(shoe.pk), "qty": "1"}, tenant)
        orders_public.cart_add(added)
        page = _req(path="/warenkorb/", tenant=tenant)
        page.session = added.session
        body = orders_public.cart_view(page).content.decode()
        struck = re.search(r'line-through">([\d.,]+)', body)
        return struck and struck.group(1).replace(",", ".")

    assert row("25.00") == "25.00"
    assert row("18.00") is None


def test_rows_survive_many_unfit_neighbours():
    today = timezone.localdate()
    for _n in range(12):
        _good(stock_quantity=1, sold_out_until=today)
        _sale(_good("39.90", stock_quantity=0), "9.90", ends_at=timezone.now() + timedelta(days=1))
    assert bargains.few_left() == [] and bargains.find_of_the_week() is None
    fit = _good("39.90", stock_quantity=5)
    _sale(fit, "19.90")
    for n in (6, 7):
        _good(stock_quantity=n)
    assert bargains.find_of_the_week()["product"].pk == fit.pk
    assert len(bargains.few_left()) == 3


def test_last_day_is_the_day_before_midnight():
    midnight = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    promo = SimpleNamespace(ends_at=midnight)
    assert bargains.last_day(promo) == midnight.date() - timedelta(days=1)
    assert bargains.last_day(SimpleNamespace(ends_at=None)) is None


def test_mixed_sizes_show_the_price_the_cart_takes():
    shoe = _sized("39.90", None, "44.90")
    _sale(shoe, "19.90")
    body = _detail(shoe, OUTLET)
    picker = body[body.index("js-add-form") :]
    assert "19,90" in picker and "44,90" in picker and "39,90 €" not in picker.split("</form>")[0]


def test_chips_in_a_section_start_at_its_cheapest_good():
    cheap, dear = CategoryFactory(slug="kram"), CategoryFactory(slug="schuhe")
    _good("4.00", category=cheap)
    _good("18.00", category=dear)
    _good("45.00", category=dear)
    assert [s["limit"] for s in bargains.price_steps("schuhe")] == [20, 50]
    req = _req(path="/sortiment/", tenant=_t(config=OUTLET))
    req.GET = req.GET.copy()
    req.GET["kategorie"] = "schuhe"
    body = storefront.product_list(req).content.decode()
    assert 'href="?preis_bis=20' in body and 'href="?preis_bis=5&' not in body


def test_home_shows_find_steps_and_few_left():
    cat = CategoryFactory(slug="schuhe")
    _sale(_good("39.90", stock_quantity=5, category=cat), "19.90")
    for n, price in ((3, "4.00"), (7, "45.00")):
        _good(price, stock_quantity=n, category=cat)
    tenant = _t(
        config={
            **OUTLET,
            "hero_title": "Schuhe, die blinken",
            "process": [{"title": "Restposten", "text": "Aus Auflösungen."}],
            "sections": [{"key": k, "enabled": True} for k in ("hero", "products", "process")],
        }
    )
    body = storefront.storefront_home(_req(path="/", tenant=tenant)).content.decode()
    hero = body[body.index("data-ou-hero") :].split("</section>")[0]
    assert "19,90" in hero and "39,90" in hero and "−50 %" in hero
    assert "preis_bis=5&amp;nur_verfuegbar=1" in body
    assert body.count("data-ou-left") == 3 and "data-ou-why" in body


def test_cart_queries_do_not_grow_with_promo_rows():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from apps.orders import public_views as orders_public

    def count(rows):
        tenant, session = _t(config=OTHER), None
        for _n in range(rows):
            shoe = _good("39.90")
            _sale(shoe, "19.90")
            add = _req("post", "/warenkorb/add/", {"product": str(shoe.pk), "qty": "1"}, tenant)
            add.session = session or add.session
            orders_public.cart_add(add)
            session = add.session
        page = _req(path="/warenkorb/", tenant=tenant)
        page.session = session
        with CaptureQueriesContext(
            connection,
        ) as queries:
            orders_public.cart_view(page)
        return len(queries)

    count(1)  # прогрев
    assert count(4) == count(1)


def test_shop_wide_promo_reads_prices_without_a_query_per_good():
    """Акция на весь магазин: фильтр и снимок цен — одно число запросов при любом каталоге."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from apps.catalog.facets import lowest_paid
    from apps.catalog.models import Product
    from apps.promotions.price_layer import product_promo_map

    _sale(None, "0.00", price_override=None, discount_percent=50, whole_shop=True)

    def queries():
        with CaptureQueriesContext(connection) as seen:
            prices = lowest_paid(Product.objects.all())
        return len(seen), prices

    one = _good("10.00")
    first, prices = queries()
    assert prices == {one.pk: D("5.00")}
    for _n in range(5):
        _good("10.00")
    assert queries()[0] == first
    pks = list(Product.objects.values_list("pk", flat=True))
    full, light = product_promo_map(pks), product_promo_map(pks, light=True)
    assert {k: v.new_price for k, v in full.items()} == {k: v.new_price for k, v in light.items()}

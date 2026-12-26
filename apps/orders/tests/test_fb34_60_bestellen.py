"""FB-34.60.6c: «Bestellen» — разделы плитками, корзина рядом с той же суммой, что в корзине."""

from decimal import Decimal

import pytest

from apps.catalog import menu_card
from apps.catalog.models import ProductVariant
from apps.catalog.tests.test_fb34_20_menu_card import _category, _dish, _wine
from apps.orders import bag, public_views
from apps.orders.models import ShippingMethod
from apps.orders.tests.test_fb34_theke_bag import _json
from apps.orders.tests.test_fb34_theke_bag import _req as _cart_req
from apps.promotions import public_views as storefront
from apps.tenants import sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db
PHOTO = [{"url": "/m/pizza.webp"}]


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _page(cart=None, bundle="lieferung"):
    request = _cart_req(cart)
    request.tenant = TenantFactory(business_type="restaurant")
    sitetemplates.apply_bundle(request.tenant, bundle)
    request.tenant.refresh_from_db()
    return storefront.product_list(request).content.decode()


def _menu():
    pizza, drinks = _category("Pizza", 1), _category("Wein", 2)
    plain = [_dish(f"Pizza {n}", pizza, images=PHOTO) for n in ("A", "B", "C")]
    sized = _dish("Margherita", pizza, "8.50", images=PHOTO)
    ProductVariant.objects.create(product=sized, label="26 cm", price=Decimal("8.50"))
    ProductVariant.objects.create(product=sized, label="32 cm", price=Decimal("10.50"))
    return plain, sized, _wine("Riesling", drinks)


def test_menu_is_tiles_with_the_cart_beside():
    plain, sized, _w = _menu()
    page = _page({f"{plain[0].pk}:": 2})
    assert "data-lf-order" in page and page.count('class="lf-dish"') == 5
    assert page.count("lf-tiles-big") == 1 and page.count('class="lf-rows"') == 1
    side = page[page.index("data-tk-bag") :].split("</section>")[0]
    assert "Pizza A" in side and "19,60" in side and 'data-goods="1960"' in side
    assert 'data-tk-bar data-buybar><a href="/warenkorb/"' in page
    # с выбором — ссылка на блюдо (работает и без скрипта), без выбора — форма корзины
    assert f'<a href="{sized.get_absolute_url()}" data-quick-url=' in page
    assert "6,80" in page and "34,00" in page and "30,00" in page  # напиток: цена за литр у объёма
    # «+» идёт через очередь корзины; второй обработчик положил бы блюдо дважды
    assert 'class="js-add-form"' not in page
    assert page.count('action="/warenkorb/add/" data-tk-form') == 3
    assert 'id="tk-steps"' in page


def test_rows_for_drinks_few_dishes_and_no_photos():
    cat = _category("Nachtisch")
    group = {"name": "x", "items": [_dish("A", cat, images=PHOTO), _dish("B", cat, images=PHOTO)]}
    assert menu_card.tiles([group])[0]["rows_only"]
    group["items"].append(_dish("C", cat))
    first, second = menu_card.tiles([group, group])
    assert not first["rows_only"] and first["big"] and not second["big"]
    group["items"] += [_dish("D", cat), _dish("E", cat)]
    assert menu_card.tiles([group])[0]["rows_only"]
    assert menu_card.tiles([{"name": "leer", "items": []}]) == []


@pytest.mark.parametrize(
    "header,ours", [("lieferung", True), ("1", False), ("", False), ("../x", False)]
)
def test_answer_is_the_bag_of_the_asking_page(header, ours):
    dish = _dish("Pizza", _category("Pizza"))
    request = _cart_req({f"{dish.pk}:": 1}, fetch=True)
    request.META["HTTP_X_TK_BAG"] = header
    response = public_views.cart_bag(request)
    data = _json(response)
    assert ("lf-bag" in data["bag"]) is ours and ("Ihre Tüte" in data["say"]) is not ours
    assert response["Cache-Control"] == "private, no-store"
    assert data["total"] in data["bag"]


def test_minus_at_one_removes_and_plus_stops_at_stock():
    dish = _dish("Pizza", _category("Pizza"), stock_quantity=1)
    request = _cart_req({f"{dish.pk}:": 1})
    line = bag.context(request, public_views.cart_sum(request))["bag_lines"][0]
    assert line["key"] == f"{dish.pk}:" and line["less"] == 0 and line["more"] == 0


def test_way_is_a_hint_and_only_when_there_is_a_way(monkeypatch):
    _menu()
    ShippingMethod.objects.create(kind="courier", fee_cents=390, zones=[])
    assert "data-lf-way " in _page()
    from apps.core import modules

    active = modules.is_module_active
    monkeypatch.setattr(
        modules, "is_module_active", lambda t, k, **kw: k != "orders" and active(t, k, **kw)
    )
    page = _page()
    assert "data-lf-order" in page and "data-tk-bag" not in page and "data-lf-way" not in page


def test_speisekarte_keeps_the_printed_card():
    _menu()
    page = _page(bundle="speisekarte")
    assert "data-speisekarte" in page and "lf-" not in page


def test_delivery_hint_counts_before_the_code():
    dish = _dish("Pizza", _category("Pizza"), "52.00")
    request = _cart_req({f"{dish.pk}:": 1})
    summed = {**public_views.cart_sum(request), "discount": Decimal("5.00")}
    ctx = bag.context(request, summed, look="lieferung")
    assert ctx["bag_goods_cents"] == 5200 and ctx["bag_total_text"].startswith("47,00")

"""FB-34.60.7a: страница блюда «Lieferung» — кольца размеров, выбор плитками, сумма = корзина."""

import re
from decimal import Decimal

import pytest

from apps.catalog import menu_card
from apps.catalog.models import ModifierGroup, ModifierOption, ProductVariant
from apps.catalog.tests.test_fb34_20_menu_card import _category, _dish
from apps.orders import public_views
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


def _pizza(sizes=("26 cm", "32 cm, für eine Person", "40 cm"), images=PHOTO):
    pizza = _dish("Margherita", _category("Pizza", 1), "8.50", images=images)
    for at, label in enumerate(sizes):
        ProductVariant.objects.create(
            product=pizza, label=label, price=Decimal("8.50") + at, sort_order=at
        )
    return pizza


def _page(product, bundle="lieferung"):
    request = _cart_req({})
    request.tenant = TenantFactory(business_type="restaurant")
    sitetemplates.apply_bundle(request.tenant, bundle)
    request.tenant.refresh_from_db()
    response = storefront.product_detail(request, pslug=product.slug, cslug=product.category.slug)
    return response.content.decode()


def test_rings_follow_the_centimetres():
    got = menu_card.rings(_pizza())
    assert [(r["label"], r["pct"], r["chosen"]) for r in got] == [
        ("26 cm", 65, True),
        ("32 cm", 80, False),
        ("40 cm", 100, False),
    ]


@pytest.mark.parametrize(
    "sizes,images",
    [
        (("26 cm",), PHOTO),
        (("klein", "32 cm"), PHOTO),
        (("32 cm dünn", "32 cm dick"), PHOTO),
        (("1 cm", "2 cm", "3 cm", "4 cm", "5 cm"), PHOTO),
        (("26 cm", "32 cm"), []),
    ],
)
def test_no_rings_when_there_is_nothing_to_compare(sizes, images):
    assert menu_card.rings(_pizza(sizes, images)) == []


def test_form_sends_what_the_cart_understands_and_the_sum_is_the_carts():
    pizza = _pizza()
    many = ModifierGroup.objects.create(product=pizza, name="Dazu", max_select=5)
    olive = ModifierOption.objects.create(group=many, label="Oliven", price_delta=Decimal("1.20"))
    one = ModifierGroup.objects.create(product=pizza, name="Rand", max_select=1)
    thick = ModifierOption.objects.create(group=one, label="dick", price_delta=Decimal("0.50"))
    page = _page(pizza)
    assert page.count("data-lf-ring=") == 3 and "data-tk-buy" in page
    form = page[page.index("data-tk-buy") :].split("</form>")[0]
    assert (
        form.count('name="variant"') == 3
        and len(re.findall(r'name="variant"[^>]*checked', form)) == 1
    )
    assert f'type="checkbox" name="mod" value="{olive.pk}"' in form
    assert f'type="radio" name="mod-{one.pk}" value="{thick.pk}"' in form
    variant = pizza.variants.get(label="40 cm")
    data = {
        "product": str(pizza.pk),
        "variant": str(variant.pk),
        "mod": [str(olive.pk)],
        f"mod-{one.pk}": str(thick.pk),
        "qty": "2",
    }
    request = _cart_req({})
    request.GET = _cart_req(data=data).POST
    shown = _json(public_views.cart_price(request))["total"]
    add = _cart_req(data=data)
    public_views.cart_add(add)
    assert public_views.cart_sum(add)["total"] == Decimal("24.40") and shown.startswith("24,40")


def test_goes_with_takes_other_sections_in_turn():
    pizza = _pizza()
    drinks, sweets = _category("Drinks", 2), _category("Sweets", 3)
    cola, _water = _dish("Cola", drinks), _dish("Wasser", drinks)
    cake = _dish("Kuchen", sweets)
    _dish("Aus", sweets, stock_quantity=0)
    got = menu_card.goes_with(pizza, 3)
    assert got[:2] == [cola, cake] and len(got) == 3
    page = _page(pizza)
    assert "lf-tiles-six" in page and "Kuchen" in page


def test_crowded_section_leaves_room_for_the_others():
    pizza, pasta, drinks = _pizza(), _category("Pasta", 2), _category("Drinks", 3)
    for number in range(30):
        _dish(f"Pasta {number}", pasta)
    cola = _dish("Cola", drinks)
    hidden = _category("Alt", 4)
    old = _dish("Altes", hidden)
    type(hidden).objects.filter(pk=hidden.pk).update(is_active=False)
    got = menu_card.goes_with(pizza, 2)
    assert cola in got and old not in menu_card.goes_with(pizza, 40)


def test_sold_out_pizza_keeps_its_photo():
    pizza = _pizza()
    pizza.variants.update(stock_quantity=0)
    assert [r["chosen"] for r in menu_card.rings(pizza)] == [True, False, False]


@pytest.mark.parametrize("old", [None, Decimal("7.50")])
def test_struck_price_is_only_what_the_promotion_may_announce(monkeypatch, old):
    """SF-7, § 11 PAngV: размер без своей цены берёт акцию; старая цена — та, что разрешена."""
    pizza = _dish("Margherita", _category("Pizza"), "8.50", images=PHOTO)
    ProductVariant.objects.create(product=pizza, label="26 cm")
    monkeypatch.setattr(menu_card, "_price", lambda product, variant=None: Decimal("6.00"))
    pizza.promo, pizza.promo_old = None, old
    [size] = menu_card.size_choices(pizza)
    assert (size["price"], size["old"]) == (Decimal("6.00"), old)


def test_other_designs_keep_the_common_form():
    page = _page(_pizza(), bundle="speisekarte")
    assert "lf-" not in page and "data-variant-select" in page


def _cart_page(cart, bundle="lieferung"):
    request = _cart_req(cart)
    request.tenant = TenantFactory(business_type="restaurant")
    sitetemplates.apply_bundle(request.tenant, bundle)
    request.tenant.refresh_from_db()
    return public_views.cart_view(request).content.decode()


def test_checkout_names_the_order_right_above_the_button():
    dish = _dish("Lasagne", _category("Pasta"), "12.90", images=PHOTO)
    page = _cart_page({f"{dish.pk}:": 2})
    assert "Fast geschafft" in page and page.count('data-sf-section="items"') == 1
    summary = page[page.index('data-sf-section="summary"') :]
    items, button = summary.index('data-sf-section="items"'), summary.index('form="checkout-form"')
    assert items < summary.index("25,80") < summary.index("data-grand-total") < button
    # § 312j: между суммой с налогом и кнопкой — ничего
    tail = summary[summary.index("data-shipping-note") if "data-shipping-note" in summary else 0 :]
    assert "lf-" not in tail[: tail.index('form="checkout-form"')].split("data-grand-total")[-1]
    head = page[: page.index("<main")]
    assert 'class="lf-cart"' in head and "25,80" in head
    assert page.count("X-Tk-Bag") == 1  # скрипт корзины один


def test_empty_cart_is_not_almost_done():
    page = _cart_page({})
    assert "Fast geschafft" not in page


def test_checkout_of_other_designs_is_untouched():
    dish = _dish("Lasagne", _category("Pasta"), "12.90")
    page = _cart_page({f"{dish.pk}:": 1}, bundle="speisekarte")
    assert "Fast geschafft" not in page and "lf-" not in page and "X-Tk-Bag" not in page


def test_first_screen_photo_is_not_fetched_on_other_pages():
    """Круглое фото первого экрана само просит высокий приоритет; на блюде его нет вовсе."""
    pizza = _pizza()
    request = _cart_req({})
    request.tenant = TenantFactory(business_type="restaurant")
    sitetemplates.apply_bundle(request.tenant, "lieferung")
    request.tenant.site_config["hero_image"] = "/m/hero.webp"
    request.tenant.save(update_fields=["site_config"])
    response = storefront.product_detail(request, pslug=pizza.slug, cslug=pizza.category.slug)
    assert "/m/hero.webp" not in response.content.decode()

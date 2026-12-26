"""FB-34.C1: «Preis bis» сравнивает цену, которую платят, а не цену без акции.

Товар по акции за 19,90 € (обычно 39,90 €) обязан попадать в «bis 20 €» и не попадать в «ab 30 €».
Размеры без своей цены продаются по той же цене акции — карточка и фильтр говорят это же."""

from decimal import Decimal as D

import pytest

from apps.catalog.facets import CatalogFacets
from apps.catalog.models import Product, ProductVariant
from apps.promotions.models import Promotion
from apps.promotions.price_layer import attach_promos

pytestmark = pytest.mark.django_db


def _product(name, price, **kw):
    return Product.objects.create(name={"de": name}, base_price=price, is_active=True, **kw)


def _sale(product, price, **kw):
    return Promotion.objects.create(
        title={"de": "Fund"},
        product=product,
        price_override=D(price),
        compare_at_price=product.base_price,
        status="active",
        **kw,
    )


def _names(**params):
    found = CatalogFacets().apply(Product.objects.filter(is_active=True), params)
    return {p.name["de"] for p in found}


def test_price_filter_uses_the_price_the_customer_pays():
    _sale(_product("Schuh", "39.90"), "19.90")
    _product("Becher", "8.90")
    _product("Mantel", "49.90")
    assert _names(preis_bis="20") == {"Schuh", "Becher"}
    assert _names(preis_von="30") == {"Mantel"}
    assert _names(preis_von="10", preis_bis="45") == {"Schuh"}


def test_sizes_without_an_own_price_share_the_sale_price():
    shoe = _product("Schuh", "39.90")
    for size in ("30", "31"):
        ProductVariant.objects.create(product=shoe, label="", size=size)
    _sale(shoe, "19.90")
    assert _names(preis_bis="20") == {"Schuh"}
    (card,) = attach_promos([Product.objects.get(pk=shoe.pk)])
    assert card.promo_price == D("19.90")


def test_a_size_with_an_own_price_keeps_the_regular_price():
    """Корзина не снижает вариант со своей ценой — ни карточка, ни фильтр не обещают скидку."""
    shoe = _product("Schuh", "39.90")
    ProductVariant.objects.create(product=shoe, label="", size="30", price=D("44.90"))
    _sale(shoe, "19.90")
    assert _names(preis_bis="20") == set()
    (card,) = attach_promos([Product.objects.get(pk=shoe.pk)])
    assert card.promo_price is None


def test_base_price_per_litre_follows_the_shown_price():
    """PAngV: Grundpreis — от цены, что стоит рядом."""
    oil = _product("Öl", "10.00", unit="ml", content_amount=D("500"))
    _sale(oil, "5.00")
    (card,) = attach_promos([Product.objects.get(pk=oil.pk)])
    assert card.grundpreis[0] == D("10.00") and oil.grundpreis[0] == D("20.00")


def test_price_filter_without_promotions_costs_no_variant_query(django_assert_max_num_queries):
    _product("Becher", "8.90")
    with django_assert_max_num_queries(3):
        assert _names(preis_bis="20") == {"Becher"}

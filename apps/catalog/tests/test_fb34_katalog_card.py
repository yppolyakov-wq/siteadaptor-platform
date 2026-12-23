"""FB-34 срез D2: форма карточки `katalog` — фото без рамки, «+», оценка, цвета вариантов.

Макет — `docs/design/fb34-online-shop/A-katalog/1-startseite.jpg`; всё обязательное по закону
(базовая цена, наименьшая цена за 30 дней, UVP) — как у обычной карточки.
"""

from decimal import Decimal

import pytest
from django.template.loader import render_to_string

from apps.catalog.models import ProductVariant
from apps.catalog.prefetch import prefetch_cards
from apps.catalog.tests.factories import ProductFactory
from apps.core import card_forms
from apps.tenants import sitetemplates

pytestmark = pytest.mark.django_db


def _card(p, **ctx):
    return render_to_string(
        "storefront/_product_card.html",
        {"p": p, "storefront_card_style": "katalog", "storefront_quick_add": True, **ctx},
    )


def _variants(p, *colors):
    for i, color in enumerate(colors):
        ProductVariant.objects.create(product=p, color=color, label=f"{color}-{i}", sort_order=i)


def test_form_is_registered_for_products_and_set_by_the_bundle():
    assert "katalog" in card_forms.keys_for("product")
    assert "katalog" not in card_forms.keys_for("promo")
    # форма — ось сборки: у Look'а она стёрла бы выбор владельца (`look_family_sd_keys`)
    assert "card_style" not in sitetemplates.get_look_family("katalog")["site_defaults"]
    bundle = next(b for b in sitetemplates.BUNDLES if b["key"] == "katalog")
    assert bundle["config"]["card_style"] == "katalog" and bundle["look"] == "katalog"


def test_colors_are_distinct_known_first_and_never_guessed():
    p = ProductFactory()
    _variants(p, "Schwarz", "schwarz", "Beige", "Sonnenstaub")
    assert [c["hex"] for c in p.card_colors] == ["#111827", "#e7dcc7"]
    assert [c["name"] for c in p.card_colors] == ["Schwarz", "Beige"]
    assert ProductFactory().card_colors == []


def test_colors_cost_no_query_per_card(django_assert_num_queries):
    items = [ProductFactory() for _ in range(3)]
    for p in items:
        _variants(p, "Schwarz", "Beige")
    items = prefetch_cards(items)
    with django_assert_num_queries(0):
        assert all(len(p.card_colors) == 2 for p in items)


def test_card_shows_rating_colors_and_one_plus():
    p = ProductFactory()
    _variants(p, "Schwarz", "Beige")
    p.review_avg, p.review_count = 4.9, 128
    html = _card(p)
    assert 'data-card-form="katalog"' in html
    assert "4,9" in html or "4.9" in html
    assert "128" in html
    assert html.count("data-card-color") == 2 and "Schwarz, Beige" in html
    assert html.count("js-add-btn") == 1


def test_card_keeps_the_price_facts_the_law_asks_for():
    p = ProductFactory(base_price=Decimal("20.00"))
    p.promo_price, p.promo_old, p.promo_lowest = (
        Decimal("16.00"),
        Decimal("20.00"),
        Decimal("18.00"),
    )
    p.promo_badge = "−20 %"
    html = _card(p)
    assert "line-through" in html and "18" in html and "−20 %" in html
    full = open("templates/storefront/cards/_product_katalog.html", encoding="utf-8").read()
    for needed in ("p.grundpreis", "_price_uvp.html", "p.allergen_labels", "p.diet_badges"):
        assert needed in full, needed


def test_plus_button_names_the_product():
    p = ProductFactory()
    assert f"{p}" in _card(p).split("js-add-btn", 1)[1].split("</button>", 1)[0]

"""FB-34, дизайн «Hofladen»: вес и цена за кг на карточке, «In den Korb» → «− n +», правда о доставке."""

import re
from decimal import Decimal as D
from types import SimpleNamespace

import pytest
from django.core.cache import cache
from django.template.loader import render_to_string

from apps.catalog import farm_shop
from apps.catalog.models import ProductVariant
from apps.catalog.tests.factories import CategoryFactory, ProductFactory
from apps.orders import public_views as shop
from apps.orders.models import ShippingMethod
from apps.orders.tests.test_fb34_katalog_pages import _detail, _t
from apps.promotions import public_views as storefront
from apps.promotions.price_layer import attach_promos
from apps.promotions.tests.factories import PromotionFactory
from apps.promotions.tests.test_promo_cart import _req
from apps.tenants import sitetemplates

pytestmark = pytest.mark.django_db
HOF = {
    "nav": {"style": "panel"},
    "design": {"look": "hofladen"},
    "site_defaults": {"card_style": "katalog"},
}
OTHER = {**HOF, "design": {"look": "outlet"}}


@pytest.fixture(autouse=True)
def _urls(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    cache.clear()


def _good(price="2.45", unit="g", content="500", **kw):
    return ProductFactory(
        base_price=D(price),
        unit=unit,
        content_amount=D(content) if content else None,
        images=[{"url": "/static/x.webp"}],
        **kw,
    )


def _list(config=HOF, cart=None, tenant=None):
    req = _req(path="/sortiment/", tenant=tenant or _t(config=config))
    if cart:
        req.session["cart"] = cart
    return storefront.product_list(req).content.decode()


def test_registered():
    assert sitetemplates.is_shop_page(HOF)
    bundle = next(b for b in sitetemplates.BUNDLES if b["key"] == "hofladen")
    assert bundle["look"] == bundle["composition"] == "hofladen"


@pytest.mark.parametrize(
    ("unit", "content", "text", "base"),
    [
        ("g", "500", "500 g", (D("4.90"), "kg")),
        ("kg", "1", "1 kg", None),  # та же цена второй раз не нужна
        ("ml", "750", "750 ml", (D("3.27"), "l")),
        ("", None, "", None),
    ],
)
def test_weight_and_base_price(unit, content, text, base):
    got = farm_shop.weight(_good(unit=unit, content=content))
    assert (got["size"], got["base"]) == (text, base)


def test_a_thousand_grams_is_a_kilo():
    got = farm_shop.weight(_good(price="4.60", content="1000"))
    assert got == {"size": "1 kg", "base": None}
    assert farm_shop.amount_text("g", D(1500)).replace(".", ",") == "1,5 kg"


def test_variant_goods_show_the_weight_of_the_shown_price():
    good = _good(price="3.90", unit="kg", content="1")
    ProductVariant.objects.create(product=good, label="2 kg", price=D("7.60"), content_amount=D(2))
    ProductVariant.objects.create(
        product=good, label="500 g", price=D("2.00"), content_amount=D("0.5")
    )
    got = farm_shop.weight(good)
    assert got["size"] == "500 g" and got["base"] == (D("4.00"), "kg")


def test_card_has_price_weight_and_button_only_here():
    good = _good(description={"de": "Süß und knackig."})
    body = _list()
    card = body[body.index('class="hl-card') :]
    assert "2,45" in card and "/ 500 g" in card and "4,90 €/kg" in card
    assert f'data-tk-step="{good.pk}"' in card and "data-on" not in card[: card.index("</form>")]
    assert "hl-desc" in card  # показывают его только широкие карточки списка
    assert "hl-card" not in _list(OTHER) and "hl-step" not in _list(OTHER)


def test_card_shows_what_is_already_in_the_basket():
    good = _good()
    _good()
    body = _list(cart={str(good.pk): 3})
    box = body[body.index(f'data-tk-step="{good.pk}"') :][:1500]
    assert "data-on" in box[:120] and ">3</span>" in box


def test_empty_basket_costs_no_query(django_assert_num_queries):
    req = _req(path="/", tenant=_t(config=HOF))
    with django_assert_num_queries(0):
        assert farm_shop.steps(req) == {}


def test_goods_with_a_choice_lead_to_the_choice():
    good = _good()
    ProductVariant.objects.create(product=good, label="1 kg", price=D("4.00"))
    body = _list()
    box = body[body.index(f'data-tk-step="{good.pk}"') :][:2500]
    assert "data-quick-url" in box and 'name="product"' not in box


def test_sold_out_has_no_button():
    good = _good(stock_quantity=0)
    assert f'data-tk-step="{good.pk}"' not in _list()


def test_plus_answers_with_the_new_number():
    good = _good()
    req = _req("post", "/warenkorb/add/", {"product": str(good.pk), "qty": "1"}, tenant=_t())
    req.META.update(HTTP_X_REQUESTED_WITH="fetch", HTTP_X_TK_BAG="hofladen")
    import json

    data = json.loads(shop.cart_add(req).content)
    assert data["ok"] and data["steps"][str(good.pk)]["qty"] == 1 and "Korb" in data["say"]


def test_header_says_only_the_time_the_owner_wrote():
    tenant = _t(config=HOF)
    assert 'class="hl-way"' not in _list(tenant=tenant)
    ShippingMethod.objects.create(
        kind="courier", fee_cents=350, delivery_time="Di und Fr, 16–20 Uhr"
    )
    body = _list(tenant=_t(config=HOF))
    assert 'class="hl-way"' in body and "Di und Fr, 16–20 Uhr" in body


def test_catalog_shows_sections_as_round_photos():
    cat = CategoryFactory(slug="gemuese")
    _good(category=cat)
    assert "data-hl-rounds" in _list() and "data-hl-rounds" not in _list(OTHER)


def test_every_weight_to_choose_names_its_base_price():
    good = _good(price="3.90", unit="kg", content="1", variant_style="list")
    for label, price, kg in (("500 g", "2.00", "0.5"), ("2 kg", "7.60", "2")):
        ProductVariant.objects.create(
            product=good, label=label, price=D(price), content_amount=D(kg)
        )
    body = _detail(good, HOF)
    picks = body[body.index("data-pick-rows") :]
    assert "4,00 €/kg" in picks and "3,80 €/kg" in picks
    other = _detail(good, OTHER)
    assert "4,00 €/kg" not in other[other.index("data-pick-rows") :].split("</div>")[0]


def test_cart_row_says_the_weight_and_the_paid_base_price():
    good = _good()
    for look, words in ((HOF, "/ 500 g · 4,90 €/kg"), (OTHER, "/ Stück")):
        req = _req(path="/warenkorb/", tenant=_t(config=look))
        req.session["cart"] = {str(good.pk): 2}
        assert words in shop.cart_view(req).content.decode()


def test_delivery_line_uses_the_owners_words_when_there_is_no_date():
    ShippingMethod.objects.create(kind="courier", fee_cents=350, delivery_time="Freitag ab 16 Uhr")
    tenant = _t(config=HOF)
    tenant.delivery_enabled = True
    tenant.save()
    good = _good()
    req = _req(path=good.get_absolute_url(), tenant=tenant)
    body = storefront.product_detail(req, pslug=good.slug, cslug=None).content.decode()
    assert "Freitag ab 16 Uhr" in body[body.index("data-kt-info") :][:900]


def test_scripts_never_take_the_field_called_item_from_elements():
    """`form.elements.item` — метод коллекции, а не поле: «−» слал пустой ключ и ничего не убирал."""
    from pathlib import Path

    for root in ("templates", "static/js"):
        for path in Path(root).rglob("*"):
            if path.suffix in (".html", ".js"):
                text = path.read_text(encoding="utf-8")
                assert not re.search(r"\belements\.item\b(?!\()", text), path


@pytest.mark.parametrize("lang", ["de", "en", "ru", "tr", "uk"])
def test_the_visible_word_is_in_the_name_of_the_button(lang):
    """Голосом говорят то, что видно (WCAG 2.5.3): слово с кнопки входит в её имя."""
    from django.utils import translation

    _good()
    chosen = _good(sku="ABC-2")
    ProductVariant.objects.create(product=chosen, label="1 kg", price=D("4.90"))
    with translation.override(lang):
        for p in (chosen, _good(sku="ABC-3")):
            html = render_to_string("storefront/hofladen/_step.html", {"p": p, "step": None})
            plus = html[html.rindex("data-tk-plus") :]
            name = plus.split('aria-label="')[1].split('"')[0]
            word = plus.split('class="hl-word" aria-hidden="true">')[1].split("<")[0]
            assert word.lower() in name.lower(), (lang, word, name)


def test_goods_added_on_the_basket_page_change_its_rows_and_total():
    """Иначе рядом с «Zahlungspflichtig bestellen» стояла бы прежняя сумма."""
    from pathlib import Path

    step = Path("templates/storefront/theke/_script.html").read_text(encoding="utf-8")
    page = Path("templates/storefront/katalog/_cart_script.html").read_text(encoding="utf-8")
    assert 'CustomEvent("kt-cart-added"' in step
    assert 'addEventListener("kt-cart-added"' in page
    assert "location.reload()" in page


def test_choice_window_takes_and_returns_the_focus():
    body = _list()
    assert "opener.focus()" in body and '[role="dialog"]' in body


def _price_line(product):
    from django.utils.html import strip_tags

    attach_promos([product])
    card = render_to_string("storefront/hofladen/_card.html", {"p": product})
    return " ".join(strip_tags(card.split('class="hl-price">')[1].split("</p>")[0]).split())


@pytest.mark.parametrize(
    "other, line",
    [
        # цена, вес и цена за кг — об одном и том же весе, с акцией тоже (§ 4 PAngV)
        (("250 g", "3.00", "250"), "ab 3,00 € / 250 g · 12,00 €/kg"),
        (("2 kg", "14.00", "2000"), "ab 4,00 € / 500 g · 8,00 €/kg"),
        # цена одна на все веса: вес — меньший, цена за кг — большая
        (("400 g", None, "400"), "Aktionspreis 2,00 € / 400 g · 5,00 €/kg"),
    ],
)
def test_price_and_weight_are_of_the_same_choice_under_a_promo(other, line):
    good = _good("4.00", sku="ABC-9")
    label, price, content = other
    ProductVariant.objects.create(product=good, label="500 g", price=None)
    ProductVariant.objects.create(
        product=good, label=label, price=D(price) if price else None, content_amount=D(content)
    )
    PromotionFactory(product=good, status="active", discount_percent=50)
    assert line in _price_line(good)


def test_basket_base_price_leaves_out_the_extras():
    good = _good("4.00", sku="ABC-8")
    option = SimpleNamespace(price_delta=D("1.00"))
    row = {"product": good, "variant": None, "options": [option], "unit_price": D("5.00")}
    assert farm_shop.row_weight(row)["base"][0] == D("8.00")


@pytest.mark.parametrize("why", ["quote", "vorkasse", "days", "lead", "other_look"])
def test_delivery_words_keep_quiet_when_the_date_does(why, monkeypatch):
    """Слова владельца — только когда дней не задавали; у других причин молчания — молчим и мы."""
    from apps.orders import delivery_date

    good = _good(sku="ABC-7", order_lead_days=3 if why == "lead" else 0)
    days = {"days_min": 1, "days_max": 3} if why == "days" else {}
    ShippingMethod.objects.create(
        name="Wir liefern", kind="courier", delivery_time="Freitag, 16–20 Uhr", **days
    )
    if why == "quote":
        monkeypatch.setattr(delivery_date, "binding", lambda t: False)
    if why == "vorkasse":
        monkeypatch.setattr("apps.core.payment_methods.available", lambda *a, **k: ["vorkasse"])
    if why == "days":
        monkeypatch.setattr(delivery_date, "closed_ahead", lambda *a: None)
    tenant = _t(config=OTHER if why == "other_look" else HOF)
    tenant.delivery_enabled = True
    tenant.save()
    req = _req(path=good.get_absolute_url(), tenant=tenant)
    body = storefront.product_detail(req, pslug=good.slug, cslug=None).content.decode()
    line = body[body.index("data-kt-info") :][:900]
    assert "Lieferung" in line
    assert "16–20 Uhr" not in line

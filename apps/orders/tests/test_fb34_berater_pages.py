"""FB-34, дизайн «Berater»: вопросы из товаров, предложения с честными причинами, шкалы и советы."""

from decimal import Decimal as D

import pytest
from django.core.cache import cache
from django.http import Http404

from apps.catalog import advisor
from apps.catalog.forms import ProductForm
from apps.catalog.models import ModifierGroup, ModifierOption, ProductVariant
from apps.catalog.tests.factories import CategoryFactory, ProductFactory
from apps.collections.models import Collection
from apps.orders import public_views as shop
from apps.orders.tests.test_fb34_katalog_pages import _detail, _t
from apps.promotions import public_views as storefront
from apps.promotions.tests.test_promo_cart import _req
from apps.tenants import sitetemplates

pytestmark = pytest.mark.django_db
BERATER = {
    "primary_module": "catalog",
    "nav": {"style": "panel"},
    "design": {"look": "berater"},
    "hero_style": "split",
    "site_defaults": {"card_style": "katalog"},
    "finder": {"enabled": True},
    "sections": [{"key": k, "enabled": True} for k in ("hero", "products", "process")],
    "process": [{"title": "Handfilter", "text": "Kaffee: 15 g · Wasser: 94 °C"}],
}
OFF = {**BERATER, "finder": {}}
OTHER = {**BERATER, "design": {"look": "hofladen"}}
SCALES = "2 von 5 | Kräftig\n1 von 5 | Fruchtig"


@pytest.fixture(autouse=True)
def _urls(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    cache.clear()


def _brew(product, *ways, required=True):
    group = ModifierGroup.objects.create(
        product=product, name="Womit kochen Sie?", min_select=int(required), max_select=1
    )
    for way in ways:
        ModifierOption.objects.create(group=group, label=way)
    return group


@pytest.fixture
def shop_goods():
    """Три кофе и чай: разные способы, вкусы и цены."""
    coffee = CategoryFactory(slug="kaffee", name={"de": "Kaffee"})
    tea = CategoryFactory(slug="tee", name={"de": "Tee"})
    nut = Collection.objects.create(name="Nussig", slug="nussig")
    fruit = Collection.objects.create(name="Fruchtig", slug="fruchtig", sort_order=1)

    def good(name, price, cat, facts="", **kw):
        return ProductFactory(
            name={"de": name}, base_price=D(price), category=cat, facts=facts, **kw
        )

    out = {
        "mild": good("Morgenlicht", "8.90", coffee, SCALES, unit="g", content_amount=D(250)),
        "dark": good("Werkbank", "9.50", coffee, "5 von 5 | Kräftig\n1 von 5 | Fruchtig"),
        "light": good("Hell", "11.90", coffee, "2 von 5 | Kräftig\n4 von 5 | Fruchtig"),
        "tea": good("Sencha", "7.50", tea),
        "tea2": good("Feldrand", "4.90", tea),
    }
    _brew(out["mild"], "Handfilter", "Vollautomat")
    _brew(out["dark"], "Herdkanne", "Vollautomat")
    _brew(out["light"], "Handfilter")
    nut.products.add(out["mild"], out["dark"])
    fruit.products.add(out["light"])
    return out


def _finder(a="", config=BERATER):
    path = "/finder/" + (f"?a={a}" if a else "")
    return storefront.finder_page(_req(path=path, tenant=_t(config=config))).content.decode()


def _state(**answers):
    return advisor.resolve(_t(config=BERATER), answers)


def _home(config=BERATER):
    return storefront.storefront_home(_req(path="/", tenant=_t(config=config))).content.decode()


# --- шкалы и совет ----------------------------------------------------------


def test_registered():
    assert sitetemplates.is_shop_page(BERATER)
    assert sitetemplates.LOOK_FAMILIES[-1]["key"] == "berater"
    bundle = next(b for b in sitetemplates.BUNDLES if b["key"] == "berater")
    assert bundle["look"] == bundle["composition"] == "berater"


@pytest.mark.parametrize("text", ["2 von 5", "2/5", "2 / 5", "2 of 5", "2 из 5", "2 з 5"])
def test_scale_line_in_every_language(text):
    scale = advisor.parts(f"{text} | Kräftig")["scales"][0]
    assert (scale["label"], scale["value"], scale["max"]) == ("Kräftig", 2, 5)


@pytest.mark.parametrize("text", ["6 von 5 | x", "2 von 50 | x", "2 von 5", "2 von 1 | x", "0 | x"])
def test_what_is_not_a_scale_stays_a_plain_line(text):
    got = advisor.parts(text)
    assert got["scales"] == [] and len(got["plain"]) == 1


def test_tip_is_taken_out_of_the_lines():
    got = advisor.parts("15 g | je Becher\nTipp | Wasser kurz abkühlen lassen")
    assert got["tip"] == "Wasser kurz abkühlen lassen" and len(got["plain"]) == 1


def test_four_lines_three_scales_and_a_tip_fit_into_the_form():
    plain = "\n".join(f"{i} g | Zeile" for i in range(1, 5))
    scales = "\n".join(f"{i} von 5 | Skala {i}" for i in range(1, 4))
    for facts, ok in (
        (f"{plain}\n{scales}\nTipp | kurz", True),
        (f"{plain}\n5 g | fünfte", False),
        (f"{scales}\n4 von 5 | vierte", False),
        ("Tipp | eins\nTipp | zwei", False),
    ):
        form = ProductForm({"name": "X", "base_price": "1", "facts": facts})
        form.is_valid()
        assert ("facts" not in form.errors) is ok, facts


def test_other_designs_keep_their_tiles():
    good = ProductFactory(facts=SCALES)
    assert [t["value"] for t in good.fact_tiles] == ["2 von 5", "1 von 5"]
    good.facts = "\n".join([SCALES, *(f"{i} g | Zeile" for i in range(1, 5))])
    assert [t["value"] for t in good.fact_tiles] == ["1 g", "2 g", "3 g", "4 g"]


# --- вопросы ----------------------------------------------------------------


def test_questions_come_from_the_goods(shop_goods):
    first = _state()
    assert first["question"]["key"] == "art" and first["step"] == 1 and first["total"] == 4
    assert {c["label"] for c in first["question"]["chips"]} == {"Kaffee", "Tee"}
    second = _state(art="kaffee")
    assert second["question"]["label"] == "Womit kochen Sie?"
    labels = [c["label"] for c in second["question"]["chips"]]
    assert set(labels[:-1]) == {"Handfilter", "Vollautomat", "Herdkanne"} and labels[-1] == "Egal"


def test_tea_is_not_asked_about_the_coffee_maker(shop_goods):
    state = _state(art="tee")
    assert state["total"] == 2 and state["question"]["key"] == "preis"


def test_section_of_one_product_is_no_answer(shop_goods):
    """В разделе из одного товара подбирать нечего; но если других нет — он остаётся ответом."""
    box = CategoryFactory(slug="probieren", name={"de": "Zum Probieren"})
    ProductFactory(name={"de": "Probierpaket"}, base_price=D("12.50"), category=box)
    assert [c["key"] for c in _state()["question"]["chips"]] == ["kaffee", "tee"]
    shop_goods["tea2"].delete()
    shop_goods["dark"].delete()
    shop_goods["light"].delete()
    assert len(_state()["question"]["chips"]) == 3


def test_optional_extras_are_not_a_question(shop_goods):
    for good in (shop_goods["tea"], shop_goods["tea2"]):
        _brew(good, "Mit Karte", "Ohne Karte", required=False)
    assert _state(art="tee")["question"]["key"] == "preis"


def test_unknown_answers_are_ignored(shop_goods):
    assert _state(art="kaputt", preis="x")["step"] == 1
    assert _finder("art.kaputt,preis.%3Cscript%3E").count("<script>alert") == 0


def test_one_section_and_one_price_is_no_advice():
    ProductFactory(category=CategoryFactory(slug="a"))
    assert advisor.resolve(_t(config=BERATER), {}) is None


def test_own_questions_of_the_owner_win(shop_goods):
    own = {
        "key": "wofuer",
        "label": "Für wen?",
        "chips": [
            {"key": "ich", "label": "Für mich", "match": {"category": "kaffee"}},
            {"key": "oma", "label": "Für Oma", "match": {"words": ["Sencha"]}},
        ],
    }
    config = {**BERATER, "finder": {"enabled": True, "questions": [own]}}
    assert advisor.resolve(_t(config=config), {})["question"]["label"] == "Für wen?"
    got = advisor.resolve(_t(config=config), {"wofuer": "oma"})
    assert str(got["picks"][0]["product"]) == "Sencha"


# --- предложения ------------------------------------------------------------


def test_best_first_with_true_reasons(shop_goods):
    got = _state(art="kaffee", wahl="handfilter", kollektion="nussig", preis="10")
    names = [str(p["product"]) for p in got["picks"]]
    assert names == ["Morgenlicht", "Werkbank", "Hell"]
    best, _second, last = got["picks"]
    assert best["fits"] and best["good"] == ["Handfilter", "Nussig", "Bis 10 €"]
    assert best["bad"] == []
    assert not last["fits"] and any("1,90 €" in b for b in last["bad"])
    assert "Sencha" not in names  # на «Kaffee» чай не предлагаем


def test_any_answer_gives_something(shop_goods):
    got = _state(art="tee", preis="egal")
    assert {str(p["product"]) for p in got["picks"]} == {"Sencha", "Feldrand"}


def test_sold_out_is_not_suggested(shop_goods):
    shop_goods["mild"].stock_quantity = 0
    shop_goods["mild"].save()
    got = _state(art="kaffee", wahl="egal", kollektion="egal", preis="egal")
    assert "Morgenlicht" not in [str(p["product"]) for p in got["picks"] + got["rest_goods"]]


def test_page_has_answers_as_links_and_base_price(shop_goods):
    html = _finder("art.kaffee,wahl.handfilter,kollektion.nussig,preis.10")
    assert "Passt am besten" in html and "Kostet 1,90" in html
    assert 'href="/finder/?a=art.kaffee,kollektion.nussig,preis.10"' in html  # изменить один ответ
    assert "35,60 €/kg" in html and 'content="noindex' in html


def test_page_of_another_design_and_switched_off(shop_goods):
    assert "data-be-question" not in _finder(config=OTHER)
    with pytest.raises(Http404):
        _finder(config=OFF)


def test_questions_cost_a_fixed_number_of_queries(shop_goods, django_assert_max_num_queries):
    for i in range(12):
        good = ProductFactory(category=shop_goods["mild"].category, base_price=D(9 + i))
        _brew(good, "Handfilter", "Vollautomat")
    tenant = _t(config=BERATER)
    with django_assert_max_num_queries(14):
        advisor.resolve(tenant, {})


# --- страницы ---------------------------------------------------------------


def test_home_opens_with_the_first_question(shop_goods):
    html = _home()
    assert "data-be-question" in html and "/finder/?a=art.kaffee" in html
    how = html[html.index('class="be-how"') :]
    assert "<span>Wasser</span> <b>94 °C</b>" in how
    assert "data-be-question" not in _home(OFF) and "data-be-question" not in _home(OTHER)


def test_card_is_a_row_with_scales_only_here(shop_goods):
    html = storefront.product_list(_req(path="/sortiment/", tenant=_t(config=BERATER)))
    body = html.content.decode()
    assert "be-card" in body and "be-scales" in body and "2 von 5" in body
    other = storefront.product_list(_req(path="/sortiment/", tenant=_t(config=OTHER)))
    assert "be-card" not in other.content.decode() and "be-scales" not in other.content.decode()


def test_menu_offers_the_advice_only_when_it_exists(shop_goods):
    def menu(config):
        req = _req(path="/sortiment/", tenant=_t(config=config))
        return storefront.product_list(req).content.decode()

    assert "Beratung starten" in menu(BERATER)
    assert "Beratung starten" not in menu(OFF) and "Beratung starten" not in menu(OTHER)


def test_product_says_what_to_take_instead(shop_goods):
    html = _detail(shop_goods["mild"], BERATER)
    box = html[html.index("data-be-instead") :][:4000]
    assert "Werkbank" in box and "Hell" in box and "5 statt 2" in box
    assert "data-be-instead" not in _detail(shop_goods["mild"], OTHER)


def test_product_repeats_only_the_answers_it_fits(shop_goods):
    good = shop_goods["light"]
    req = _req(path=good.get_absolute_url(), tenant=_t(config=BERATER))
    assert advisor.fit_line(req, good) == []
    a = "art.kaffee,wahl.handfilter,kollektion.nussig,preis.10"
    req = _req(path=f"{good.get_absolute_url()}?a={a}", tenant=_t(config=BERATER))
    assert advisor.fit_line(req, good) == ["Handfilter"]


def test_cart_row_has_the_tip_only_here(shop_goods):
    good = shop_goods["mild"]
    good.facts += "\nTipp | Wasser kurz abkühlen lassen"
    good.save()
    for config, want in ((BERATER, True), (OTHER, False)):
        req = _req(path="/warenkorb/", tenant=_t(config=config))
        req.session["cart"] = {str(good.pk): 1}
        assert ("Wasser kurz abkühlen" in shop.cart_view(req).content.decode()) is want


def test_price_is_what_the_basket_takes(shop_goods):
    """Товар с вариантами: для ответа о цене берём самую низкую цену, за которую его можно купить."""
    good = shop_goods["light"]
    ProductVariant.objects.create(product=good, label="125 g", price=D("6.50"))
    ProductVariant.objects.create(product=good, label="250 g", price=D("11.90"))
    got = _state(art="kaffee", wahl="handfilter", kollektion="fruchtig", preis="10")
    assert str(got["picks"][0]["product"]) == "Hell" and got["picks"][0]["fits"]

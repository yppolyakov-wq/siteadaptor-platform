"""FB-34.60.9a: «Was sollen wir ausblenden?» — показ, а не обещание: заказ остаётся, «frei von» не пишем."""

import re

import pytest

from apps.catalog import lunch_week
from apps.catalog.tests.factories import CategoryFactory, ProductFactory
from apps.catalog.tests.test_fb34_60_lunch_week import _dish
from apps.catalog.tests.test_fb34_60_mittag_pages import _page, _setup, shop  # noqa: F401
from apps.promotions import public_views
from apps.tenants import siteconfig

pytestmark = pytest.mark.django_db
V = ["vegan"]


def _home(tenant, query=""):
    return _page(public_views.storefront_home, tenant, "/" + query)


def _menu():
    _dish("Suppe", 2, diets=V, allergens=["sellerie"])
    _dish("Pfanne", 3, diets=V, allergens=["soja", "gluten"])
    _dish("Paprika", 4, diets=V)


def test_only_allergens_of_the_menu_and_known_codes():
    _menu()
    off = lunch_week.without("soja,milch,<b>,sellerie", "/")
    assert [o["letter"] for o in off["options"]] == ["A", "F", "I"]
    assert off["codes"] == ["soja", "sellerie"]
    urls = [o["url"] for o in off["options"]]
    assert urls == ["/?ohne=gluten,soja,sellerie#ohne", "/?ohne=sellerie#ohne", "/?ohne=soja#ohne"]
    assert lunch_week.without("soja", "/")["options"][1]["url"] == "/#ohne"
    assert lunch_week.without("x" * 9000, "/")["codes"] == []


def test_hidden_dish_says_why_and_can_still_be_ordered(shop):  # noqa: F811
    _menu()
    page = _home(shop(menu_labels=True), "?ohne=sellerie,soja")
    main = page.split("<main", 1)[1].split("</main>")[0]
    assert "enthält Sellerie" in main and "enthält Soja" in main
    assert len(re.findall(r'class="mi-(?:card )?(?:mi-)?off"', main)) == 2
    assert "data-mi-form" in main, "скрытие — показ, заказ не отменяет"
    assert main.count("Allergene: keine Angabe") == 1
    assert "frei von" not in main and page.count('id="ohne"') == 1


def test_no_row_when_the_menu_is_not_all_vegan_or_has_no_marks(shop):  # noqa: F811
    _menu()
    ProductFactory(name={"de": "Huhn"}, allergens=["milch"])
    page = _home(shop(menu_labels=True), "?ohne=soja")
    assert "Was sollen wir ausblenden?" not in page and "mi-off" not in page
    assert "enthält Soja" not in page


def test_without_marks_there_is_nothing_to_hide():
    _dish("Paprika", 4, diets=V)
    assert lunch_week.without("", "/") is None


def test_the_second_dish_of_the_day_is_checked_too(shop):  # noqa: F811
    _menu()
    _dish("Tofu", 2, diets=V, allergens=["soja"], base_price="1")
    main = _home(shop(menu_labels=True), "?ohne=soja").split('class="mi-open"', 1)[1]
    assert "enthält Soja" in main.split("</li>", 1)[0]


def test_hidden_prices_are_hidden_for_the_second_dish(shop):  # noqa: F811
    _dish("Suppe", 2, base_price="8.88")
    _dish("Tofu", 2, base_price="7.77")
    tenant = shop(menu_show_prices=False)
    assert "7,77" in _home(tenant)
    tenant.disabled_modules = ["orders"]
    page = _home(tenant)
    assert "Tofu" in page and "7,77" not in page and "8,88" not in page


def test_the_section_shows_what_the_owner_has_chosen(shop):  # noqa: F811
    _menu()
    for name, slug in (("Brot", "brot"), ("Kuchen", "kuchen")):
        ProductFactory(name={"de": name}, category=CategoryFactory(slug=slug))
    tenant = shop()
    rows = siteconfig.normalize(tenant.site_config)["sections"]
    next(r for r in rows if r["key"] == "products")["data"] = {"category": "kuchen"}
    tenant.site_config = {**tenant.site_config, "sections": rows}
    box = _home(tenant).split('id="immer-da"', 1)[1].split("</section>")[0]
    assert "Kuchen" in box and "Brot" not in box

"""FB-34.60.9a: «Was sollen wir ausblenden?» — показ, а не обещание: заказ остаётся, «frei von» не пишем."""

import re

import pytest

from apps.catalog import lunch_week
from apps.catalog.tests.factories import ProductFactory
from apps.catalog.tests.test_fb34_60_lunch_week import _dish
from apps.catalog.tests.test_fb34_60_mittag_pages import _page, _setup, shop  # noqa: F401
from apps.promotions import public_views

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
    assert off["codes"] == ["soja", "sellerie"] and off["vegan"]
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
    assert "Hier ist alles vegan" not in page and "mi-off" not in page
    assert "enthält Soja" not in page


def test_without_marks_there_is_nothing_to_hide():
    _dish("Paprika", 4, diets=V)
    assert lunch_week.without("", "/") is None

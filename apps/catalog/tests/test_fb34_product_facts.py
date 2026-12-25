"""FB-34 D4: цифры о товаре плитками — поле, переводы, форма, страница товара."""

import pytest
from django.template.loader import render_to_string
from django.utils import translation

from apps.catalog.forms import ProductForm
from apps.catalog.models import Product


def _tiles(p):
    return [(t["value"], t["text"]) for t in p.fact_tiles]


def test_lines_become_tiles():
    p = Product(facts="320 ml | genug für einen großen Kaffee\n\nHandgemacht\n | nur Text")
    assert _tiles(p) == [("320 ml", "genug für einen großen Kaffee"), ("Handgemacht", "")]


def test_no_more_than_four_tiles():
    assert len(Product(facts="\n".join(f"{n} | x" for n in range(9))).fact_tiles) == 4


def test_translation_wins_and_missing_one_falls_back():
    p = Product(facts="320 ml | Kaffee", facts_i18n={"ru": "320 мл | кофе"})
    with translation.override("ru"):
        assert _tiles(p) == [("320 мл", "кофе")]
    with translation.override("tr"):
        assert _tiles(p) == [("320 ml", "Kaffee")]


def test_page_part_escapes_and_hides_when_empty():
    html = render_to_string(
        "storefront/_product_facts.html", {"product": Product(facts="<b>1</b> | <i>x</i>")}
    )
    assert "data-product-facts" in html and "<b>1" not in html and "<i>" not in html
    empty = render_to_string("storefront/_product_facts.html", {"product": Product()})
    assert "data-product-facts" not in empty


@pytest.mark.django_db
def test_form_limits_the_number_of_lines():
    form = ProductForm({"facts": "\n".join(f"{n} | x" for n in range(5))})
    form.is_valid()
    assert "facts" in form.errors
    for bad in (" | nur Text", "1 | " + "x" * 200):  # страница молча пропустила бы или порвалась
        form = ProductForm({"facts": bad})
        form.is_valid()
        assert "facts" in form.errors
    form = ProductForm({"facts": " 1 | a \n\n2 | b"})
    form.is_valid()
    assert "facts" not in form.errors and form.cleaned_data["facts"] == "1 | a\n2 | b"


@pytest.mark.django_db
def test_form_limits_the_translation_too(monkeypatch):
    """Лишняя строка перевода иначе молча пропала бы на странице; ошибка — у видимого поля."""
    monkeypatch.setattr("apps.core.i18n_input.extra_locales", lambda tenant: ["ru"])
    form = ProductForm({"facts": "1 | a", "facts_ru": "\n".join(f"{n} | x" for n in range(5))})
    form.is_valid()
    assert "(RU)" in str(form.errors["facts"])
    form = ProductForm({"facts": "1 | a", "facts_ru": "1 | б"})
    form.is_valid()
    assert "facts" not in form.errors and form.instance.facts_i18n == {"ru": "1 | б"}


def test_tiles_stand_right_under_the_photo_before_the_reviews():
    from django.template.loader import get_template

    src = get_template("storefront/product_detail.html").template.source
    assert src.index("_product_facts.html") < src.index("_product_reviews.html")
    assert (
        "'info' not in product_detail_hidden %}{% include \"storefront/_product_facts.html" in src
    )

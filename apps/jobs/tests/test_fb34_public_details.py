"""FB-34 (слово владельца 2026-12-23): мелочи страниц сметы, заказа и заявки."""

from decimal import Decimal

import pytest
from django.template import Context, Template
from django.utils import translation


@pytest.mark.parametrize("lang,want", [("de", "1.011,50"), ("en", "1,011.50")])
def test_quote_sums_group_thousands_by_language(lang, want):
    source = open("templates/storefront/angebot.html", encoding="utf-8").read()
    assert "floatformat:2 }}" not in source and '{{ deposit_eur|floatformat:"2g" }}' in source
    with translation.override(lang):
        got = Template('{{ v|floatformat:"2g" }}').render(Context({"v": Decimal("1011.5")}))
    assert got == want


def test_order_confirmation_names_the_shop_above_its_address_and_hours():
    source = open("templates/storefront/order_confirmation.html", encoding="utf-8").read()
    block = source.split("data-shop-contact", 1)[1].split("</div>", 1)[0]
    assert block.index("tenant.name") < block.index("tenant.address") < block.index("opening_hours")


def test_request_form_explains_the_asterisk():
    source = open("templates/storefront/_anfrage_form.html", encoding="utf-8").read()
    assert source.index("_required_legend.html") < source.index('id="id_title"')

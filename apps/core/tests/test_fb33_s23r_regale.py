"""FB-33 стопка 23, срезы 23r и 23r2: подсказка «Regale» ведёт к форме карточки в Design.

23r (замечание 1.10, ловушка Л16): блок «Liste» с источником «Kategorien» и видом «Regale»
показывает товары в полках так же, как секция «Kategorien» с этим видом, — своих карточек у
полок нет; подсказка приходит и к нему (`regale_link` смотрит и `list_data`).

23r2 (решение владельца 2026-12-11, вариант б): полки рисуют товары формой карточки сайта
(`site_defaults.card_style` — настройка «Design» `product_card_form`), а не формой строки
«Produkte». Подсказка говорит об этом и ведёт в Design — на любой странице, есть ли на ней
блок «Produkte» или нет; ссылки на блок «Produkte» больше нет.
"""

import pytest
from django.template.loader import render_to_string
from django.utils import translation

from apps.core import block_views, page_settings
from apps.core.tests.test_fb33_m3_1b_window_cancel import _post
from apps.core.tests.test_fb33_m3_3_wie import CFG, _browser, _get
from apps.core.tests.test_fb33_m3_window_before import _panel

pytestmark = pytest.mark.django_db

NEW_TEXT = "Die Produkte in den Regalen haben die Kartenform aus dem Design."
OLD_TEXT = "sehen aus wie im Block"


def _design():
    return page_settings.design_url("product_card_form")


def _liste(data):
    return {"key": "list", "ref": "l2", "list_data": data}


@pytest.mark.parametrize(
    "selected",
    [
        _liste({"source": "categories", "style": "regale"}),
        {"key": "categories", "builtin_data": {"style": "regale"}},
        {"key": "categories", "catview": {"value": "regale", "tiles": []}},
    ],
    ids=["liste", "home-categories", "catalog-view"],
)
def test_regale_hint_points_to_the_card_form_in_design(selected):
    assert _design().endswith("?tab=karten#dd-product_card_form")
    assert block_views.regale_link(selected) == _design()
    block_views.decorate(selected, [])  # блоков страницы нет — ссылка всё равно есть
    assert selected["regale_link"] == _design()


@pytest.mark.parametrize(
    "selected",
    [
        _liste({"source": "categories"}),  # вид «Standard»
        _liste({"source": "categories", "style": "index"}),
        _liste({"source": "products", "style": "regale"}),  # «Regale» — только у категорий
        _liste({}),
        {"key": "categories", "catview": {"value": "auto"}},
        {"key": "categories", "builtin_data": {"style": "index"}},
    ],
)
def test_other_blocks_get_no_regale_hint(selected):
    assert block_views.regale_link(selected) is None


def test_hint_partial_says_design_and_links_there():
    with translation.override("de"):
        html = render_to_string(
            "tenant/_schema_regale_hint.html", {"link": _design(), "code": "home"}
        )
    assert NEW_TEXT in html and OLD_TEXT not in html
    assert f'href="{_design()}"' in html
    assert "tab=wie" not in html and "Block „Produkte“" not in html
    # подпись ссылки называет цель для читалки экрана; цель нажатия ≥ 44 px
    assert "Kartenform der Produkte und Leistungen" in html and "min-h-[44px]" in html


def test_regale_hint_in_the_window_of_a_liste_block():
    cfg = {
        **CFG,
        "sections": [
            *CFG["sections"],
            {"key": "list", "id": "l2", "enabled": True, "data": {"source": "categories"}},
        ],
    }
    b = _browser(cfg)
    assert "data-schema-regale-hint" not in _panel(_get(b, "?seite=home&block=l2"))
    _post(b, seite="home", ref="l2", op="update", panel_present="1", f_style="regale")
    html = _panel(_get(b, "?seite=home&block=l2"))
    assert "data-schema-regale-hint" in html and NEW_TEXT in html
    assert "#dd-product_card_form" in html and "block=products&amp;tab=wie" not in html


def test_promo_groups_in_shelves_point_to_the_promo_card_form():
    """HIGH ревью 23r2: строка «Angebotsgruppen» страницы акций с видом «Regale» — полки
    акций рисует `_promo_card.html` формой `promo_card_form`, не формой товаров."""
    promo = page_settings.design_url("promo_card_form")
    selected = {"key": "groups", "catview": {"value": "regale", "tiles": []}}
    assert block_views.regale_link(selected, "promos") == promo
    # «Gruppen» листинга услуг — полки карточками товаров (`sellable_card`), форма товаров
    assert block_views.regale_link(selected, "services") == _design()
    block_views.decorate(selected, [], None, "promos")
    assert selected["regale_link"] == promo and selected["regale_promo"] is True
    with translation.override("de"):
        html = render_to_string(
            "tenant/_schema_regale_hint.html", {"link": promo, "selected": selected}
        )
    assert "Die Aktionen in den Regalen haben die Kartenform aus dem Design." in html
    assert "Kartenform der Angebote" in html and "Produkte" not in html
    assert block_views.regale_link({**selected, "catview": {"value": "auto"}}, "promos") is None

"""FB-33 стопка 23, срез 23r (замечание 1.10, ловушка Л16): подсказка «Regale» у блока «Liste».

Блок «Liste» с источником «Kategorien» и видом «Regale» показывает товары в полках так же, как
секция «Kategorien» с этим видом, — своих карточек у полок нет. Подсказка «Regale hat keine
eigenen Karten …» и ссылка на блок «Produkte» этой страницы приходят и к нему: `regale_link`
смотрит и `list_data` открытого блока, а не только вид каталога и данные встроенной секции.
"""

import pytest

from apps.core import block_views
from apps.core.tests.test_fb33_m3_1b_window_cancel import _post
from apps.core.tests.test_fb33_m3_3_wie import CFG, _browser, _get
from apps.core.tests.test_fb33_m3_window_before import _panel

pytestmark = pytest.mark.django_db

BLOCKS = [
    {"ref": "l2", "key": "list", "cblock": True, "main": False},
    {"ref": "products", "key": "products", "cblock": False, "main": False},
]


def _liste(data):
    return {"key": "list", "ref": "l2", "list_data": data}


def test_liste_with_categories_in_shelves_points_to_the_products_block():
    selected = _liste({"source": "categories", "style": "regale"})
    assert block_views.regale_link(BLOCKS, selected) == "products"
    # блока «Produkte» на странице нет — подсказка есть, ссылки нет
    assert block_views.regale_link(BLOCKS[:1], selected) == ""
    block_views.decorate(selected, BLOCKS)
    assert selected["regale_link"] == "products"


@pytest.mark.parametrize(
    "data",
    [
        {"source": "categories"},  # вид «Standard»
        {"source": "categories", "style": "index"},
        {"source": "products", "style": "regale"},  # «Regale» — только вид каталога
        {},
    ],
)
def test_other_lists_get_no_regale_hint(data):
    assert block_views.regale_link(BLOCKS, _liste(data)) is None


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
    assert "data-schema-regale-hint" in html and "Regale hat keine eigenen Karten" in html
    assert "block=products&amp;tab=wie" in html

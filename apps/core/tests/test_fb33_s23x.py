"""FB-33 ст.23 23x (7.1, решение владельца №3: A — без UI): охват «Den ganzen Typ» по осям.

Ось вида, не заданная в блоке, настройку ТИПА акции не трогает (Л8): блок только с карточкой
не стирает раскладку типа, блок только с раскладкой — карточку типа; битая карточка блока
своей осью не считается. Повторный охват и полный путь через `normalize` — тип прежний.
"""

import pytest

from apps.core import card_forms, list_blocks
from apps.tenants import siteconfig

LAYOUT = {"preset": "cols4", "cols": 4, "scroll": True, "speed": 6}


def _cfg(entry):
    return {"sections": [], "promo_groups": {"woche": dict(entry)}}


def _item(**data):
    return {"key": "list", "id": "x1", "enabled": True,
            "data": {"source": "promotions", "type": "woche", "scope": "type", **data}}  # fmt: skip


def _promo_form():
    return next(k for k in card_forms.keys_for(card_forms.PROMO) if k != "ring")


def test_card_only_block_keeps_the_type_layout():
    form = _promo_form()
    cfg = _cfg({"card": "ring", "layout": dict(LAYOUT)})
    items = [_item(card=form)]
    types = list_blocks._scope_items(cfg, items, {}, None)
    assert types["woche"]["card"] == form
    assert types["woche"]["layout"] == LAYOUT
    assert "card" not in items[0]["data"] and "scope" not in items[0]["data"]


def test_layout_only_block_keeps_the_type_card():
    cfg = _cfg({"card": "ring", "layout": dict(LAYOUT)})
    items = [_item(cols="3")]
    types = list_blocks._scope_items(cfg, items, {}, None)
    assert types["woche"]["card"] == "ring"
    assert types["woche"]["layout"]["cols"] == 3
    assert "cols" not in items[0]["data"]


def test_broken_card_is_no_own_axis():
    cfg = _cfg({"card": "ring", "layout": dict(LAYOUT)})
    items = [_item(card="kaputt", rows="2")]
    types = list_blocks._scope_items(cfg, items, {}, None)
    assert types["woche"]["card"] == "ring"
    assert types["woche"]["layout"]["rows"] == 2
    assert "card" not in items[0]["data"]


def test_type_without_settings_gets_only_the_given_axis():
    form = _promo_form()
    cfg = {"sections": []}
    types = list_blocks._scope_items(cfg, [_item(card=form)], {}, None)
    assert types["woche"] == {"card": form}


@pytest.mark.parametrize("data", [{"card": "__form__"}, {"cols": "2"}])
def test_full_path_through_normalize_and_repeat(data):
    data = {k: (_promo_form() if v == "__form__" else v) for k, v in data.items()}
    cfg = {
        "promo_groups": {"woche": {"card": "ring", "layout": dict(LAYOUT)}},
        "sections": [_item(**data)],
    }
    list_blocks.apply_type_scope(cfg, {"x1": "woche"}, cfg["sections"])
    entry = siteconfig.normalize(cfg)["promo_groups"]["woche"]
    if "card" in data:
        assert entry["card"] == data["card"] and entry["layout"]["cols"] == 4
        assert entry["layout"]["speed"] == 6
    else:
        assert entry["card"] == "ring" and entry["layout"]["cols"] == 2
    before = dict(cfg["promo_groups"]["woche"])
    cfg["sections"][0]["data"]["scope"] = "type"
    list_blocks.apply_type_scope(cfg, {"x1": "woche"}, cfg["sections"])
    assert cfg["promo_groups"]["woche"] == before


_RED = pytest.mark.xfail(strict=True, reason="23x ревью HIGH: раскладка собирается от страницы")


@_RED
def test_one_layout_axis_keeps_the_other_axes_of_the_type():
    """Ревью HIGH: редактор показывает раскладку типа (`layout_from="type"`) — ось, не
    заданная в блоке, остаётся типовой, а не страничной."""
    cfg = _cfg({"card": "ring", "layout": dict(LAYOUT)})
    types = list_blocks._scope_items(cfg, [_item(rows="2")], {}, None)
    got = types["woche"]["layout"]
    assert got["rows"] == 2 and got["cols"] == 4 and got["preset"] == "cols4"
    assert got["scroll"] is True and got["speed"] == 6


@_RED
@pytest.mark.parametrize("data", [{"cols": "99"}, {"speed": "1"}, {"out": "kaputt"}])
def test_broken_layout_axis_leaves_the_type_layout(data):
    cfg = _cfg({"card": "ring", "layout": dict(LAYOUT)})
    items = [_item(**data)]
    types = list_blocks._scope_items(cfg, items, {}, None)
    assert types["woche"]["layout"] == LAYOUT
    assert not set(data) & set(items[0]["data"])


def test_type_without_layout_still_starts_from_the_page():
    cfg = {
        "promo_index_layout": {"preset": "cols4", "cols": 4},
        "promo_groups": {"woche": {"card": "ring"}},
    }
    types = list_blocks._scope_items(cfg, [_item(rows="2")], {}, None)
    assert types["woche"]["layout"]["cols"] == 4 and types["woche"]["layout"]["rows"] == 2

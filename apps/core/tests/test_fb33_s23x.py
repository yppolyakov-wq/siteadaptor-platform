"""FB-33 ст.23 23x (7.1, решение владельца №3: A — без UI): охват «Den ganzen Typ» по осям.

Ось вида, не заданная в блоке, настройку ТИПА акции не трогает (Л8): блок только с карточкой
не стирает раскладку типа, блок только с раскладкой — карточку типа; битая карточка блока
своей осью не считается. Повторный охват и полный путь через `normalize` — тип прежний.
"""

import pytest

from apps.core import card_forms, list_blocks
from apps.tenants import siteconfig

_RED = pytest.mark.xfail(
    strict=True, reason="23x: поведения ещё нет — ось блока не задана, тип стирается"
)


LAYOUT = {"preset": "cols4", "cols": 4, "scroll": True, "speed": 6}


def _cfg(entry):
    return {"sections": [], "promo_groups": {"woche": dict(entry)}}


def _item(**data):
    return {"key": "list", "id": "x1", "enabled": True,
            "data": {"source": "promotions", "type": "woche", "scope": "type", **data}}  # fmt: skip


def _promo_form():
    return next(k for k in card_forms.keys_for(card_forms.PROMO) if k != "ring")


@_RED
def test_card_only_block_keeps_the_type_layout():
    form = _promo_form()
    cfg = _cfg({"card": "ring", "layout": dict(LAYOUT)})
    items = [_item(card=form)]
    types = list_blocks._scope_items(cfg, items, {}, None)
    assert types["woche"]["card"] == form
    assert types["woche"]["layout"] == LAYOUT
    assert "card" not in items[0]["data"] and "scope" not in items[0]["data"]


@_RED
def test_layout_only_block_keeps_the_type_card():
    cfg = _cfg({"card": "ring", "layout": dict(LAYOUT)})
    items = [_item(cols="3")]
    types = list_blocks._scope_items(cfg, items, {}, None)
    assert types["woche"]["card"] == "ring"
    assert types["woche"]["layout"]["cols"] == 3
    assert "cols" not in items[0]["data"]


@_RED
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


@_RED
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

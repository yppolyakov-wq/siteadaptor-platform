"""FB-33 стопка 24, волна C (сессия 24-C) — уборка кода и инструментов, 24m–24q.

План — `docs/fb33-stack24-plan-2026-12-13.md` §1 (волна C).
"""

from __future__ import annotations

from apps.core import card_forms, list_blocks

# ───────── 24n: LOW 23w/23x/M7d-pg ─────────


def _promo_list(**data) -> dict:
    return {"key": "list", "id": "b1", "enabled": True, "data": {"source": "promotions", **data}}


def test_24n_broken_card_is_not_a_type_axis():
    """S23x-broken-card-scope: битая `card` — не своя ось; «Standard» и форма реестра — своя."""
    assert list_blocks.type_scope_kind(_promo_list(type="brot", card="kaputt")) == ""
    assert list_blocks.type_scope_kind(_promo_list(type="brot", card=" ")) == ""
    assert list_blocks.type_scope_kind(_promo_list(type="brot", card=card_forms.STANDARD)) == "brot"
    assert list_blocks.type_scope_kind(_promo_list(type="brot", card="preis")) == "brot"
    assert list_blocks.type_scope_kind(_promo_list(type="brot", cols=3)) == "brot"
    assert list_blocks.type_scope_kind(_promo_list(card="preis")) == ""  # без типа


def test_24n_overview_has_no_dead_ends_key():
    """20d-m7dpg-low: ключ `ends` никто не читал."""
    plan = list_blocks.overview_blocks({"page_blocks": {"promos": []}})
    assert "ends" not in plan
    assert {"active", "types", "ending", "upcoming"} <= set(plan)

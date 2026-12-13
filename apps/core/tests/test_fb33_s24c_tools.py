"""FB-33 стопка 24, волна C (сессия 24-C) — уборка кода и инструментов, 24m–24q.

План — `docs/fb33-stack24-plan-2026-12-13.md` §1 (волна C).
"""

from __future__ import annotations

from pathlib import Path

from apps.core import card_forms, list_blocks

ROOT = Path(__file__).resolve().parents[3]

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
    # ревью 24n HIGH: ref не нашёлся (None), блок без `data` — не падать
    assert list_blocks.type_scope_kind(None) == ""
    assert list_blocks.type_scope_kind({"key": "text"}) == ""
    # битая ось раскладки — своя: `_scope_items` снимает её с блока (замок 23x), тип не трогает
    assert list_blocks.type_scope_kind(_promo_list(type="brot", cols="kaputt")) == "brot"


def test_24n_overview_has_no_dead_ends_key():
    """20d-m7dpg-low: ключ `ends` никто не читал."""
    plan = list_blocks.overview_blocks({"page_blocks": {"promos": []}})
    assert "ends" not in plan
    assert {"active", "types", "ending", "upcoming"} <= set(plan)


# ───────── 24p: пересъёмка эталонов при устаревшем `.mo` ─────────


def test_24p_regen_vars_are_recognised():
    import conftest

    env = {
        "FB33_M3_REGEN": "1",
        "S15_M5E1A_REGEN": "yes",
        "FB33_E3_REGEN": "0",
        "FB33M2H_GOLDEN": "update",
        "FB3016_GOLDEN": "",
        "LB4C_WRITE": "1",
        "PATH": "/bin",
    }
    assert conftest.regen_vars(env) == [
        "FB33M2H_GOLDEN",
        "FB33_E3_REGEN",  # "0" — тоже пересъёмка: часть тестов читает истинность строки
        "FB33_M3_REGEN",
        "LB4C_WRITE",
        "S15_M5E1A_REGEN",
    ]


def test_24p_stale_mo_is_found(tmp_path):
    import os

    import conftest

    lc = tmp_path / "locale" / "de" / "LC_MESSAGES"
    lc.mkdir(parents=True)
    po = lc / "django.po"
    po.write_text("", encoding="utf-8")
    assert conftest.stale_mo(tmp_path) == ["locale/de/LC_MESSAGES/django.po"]  # .mo нет
    mo = lc / "django.mo"
    mo.write_bytes(b"")
    os.utime(po, (1_000, 1_000))
    os.utime(mo, (2_000, 2_000))
    assert conftest.stale_mo(tmp_path) == []
    os.utime(po, (3_000, 3_000))  # .po правили после сборки
    assert conftest.stale_mo(tmp_path) == ["locale/de/LC_MESSAGES/django.po"]


def test_24p_regen_with_stale_mo_stops_the_run(monkeypatch):
    import os

    import pytest

    import conftest

    monkeypatch.setattr(conftest, "stale_mo", lambda: ["locale/ru/LC_MESSAGES/django.po"])
    monkeypatch.setenv("FB33_M3_REGEN", "1")
    with pytest.raises(pytest.exit.Exception) as err:
        conftest.pytest_configure(None)
    assert "locale/ru" in str(err.value) and "FB33_M3_REGEN" in str(err.value)
    for name in conftest.regen_vars(dict(os.environ)):
        monkeypatch.delenv(name)
    conftest.pytest_configure(None)  # без пересъёмки — устаревший .mo не мешает


# ───────── 24q: условные замки и литералы ─────────


def test_24q_faq_links_template_has_no_literal_count():
    """23l-low: восемь — `object_faq.LINKS_SHOWN`, делит модуль; литерала в шаблоне нет."""
    import re

    text = (ROOT / "templates" / "tenant" / "_bw_faq_links.html").read_text(encoding="utf-8")
    assert not re.search(r'slice:"[:\d]+"|length > \d', text)
    assert "faq.links_first" in text and "faq.links_more" in text


def test_24q_block_views_decorate_takes_no_blocks():
    """23r2-low: `blocks` у `block_views.decorate` не читался — вход снят."""
    import inspect

    from apps.core import block_views

    assert "blocks" not in inspect.signature(block_views.decorate).parameters

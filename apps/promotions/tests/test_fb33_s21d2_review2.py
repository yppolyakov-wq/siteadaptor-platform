"""FB-33 стопка 21, срез 21d2 — правка MEDIUM ревью (django M2/M3/M6, a11y M1/M3/M5).

Замки написаны ДО правок (strict xfail снят вместе с правкой)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from apps.promotions.tests.test_fb33_s21d2_strips import (
    ENDING,
    FEATURED,
    MAIN,
    UPCOMING,
    _page,
    _promo,
    _row,
    _strip,
    _tenant,
)
from apps.tenants import siteconfig

# «Schaufenster» (герой) — старый код шаблона страницы, см. conftest
LEGACY_CODES = True

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[3]


def _grid(body):
    """Основная сетка страницы (без полос): от `data-grid="promo_list"` и до конца."""
    at = body.find('data-grid="promo_list"')
    return body[at:] if at >= 0 else ""


# ───────────── django M2 / a11y M5: одна акция — одна полоса, и не в сетке ─────────────


def test_featured_is_not_repeated_in_the_flat_grid():
    """Магазин без рубрик: отмеченная акция — в «Empfohlen», в плоской сетке её нет."""
    t = _tenant()
    _promo("S21-Empf", empfohlen=True)
    _promo("S21-Andere")
    body = _page(t)
    assert "S21-Empf" in _strip(body, "featured")
    grid = _grid(body)
    assert "S21-Andere" in grid and "S21-Empf" not in grid


def test_featured_promo_is_not_repeated_in_ending():
    """Акция с флагом и сроком ≤ 3 дней — в «Empfohlen», не в двух полосах подряд."""
    t = _tenant()
    _promo("S21-Empf", empfohlen=True, ends_in=2)
    _promo("S21-Bald", ends_in=2)
    _promo("S21-Lang", ends_in=30)
    body = _page(t)
    assert "S21-Empf" in _strip(body, "featured")
    ending = _strip(body, "ending")
    assert "S21-Bald" in ending and "S21-Empf" not in ending


def test_featured_that_is_the_whole_list_still_shows():
    """«Empfohlen» не пустеет ради сетки: все акции отмечены — полоса есть, пустой
    страницы («No current offers») нет."""
    t = _tenant()
    _promo("S21-E1", empfohlen=True)
    _promo("S21-E2", empfohlen=True)
    body = _page(t)
    strip = _strip(body, "featured")
    assert "S21-E1" in strip and "S21-E2" in strip
    assert "data-promo-empty" not in body


def test_hero_is_not_repeated_in_featured():
    """«Schaufenster»: герой — первая акция выдачи, в «Empfohlen» её нет (герой главнее)."""
    t = _tenant(promo_page_style="schaufenster")
    _promo("S21-Alt", empfohlen=True)
    _promo("S21-Hero", empfohlen=True)  # новейшая = герой
    body = _page(t)
    assert "data-promo-hero" in body
    hero = body[body.index("data-promo-hero") :][:3000]
    assert "S21-Hero" in hero
    featured = _strip(body, "featured")
    assert "S21-Alt" in featured and "S21-Hero" not in featured


def test_ending_is_unchanged_when_nothing_is_featured():
    """Правило «полоса не повторяет весь список» (фидбэк 2026-10-10) живо."""
    t = _tenant()
    _promo("S21-Bald", ends_in=2)
    assert "data-ending-soon" not in _page(t)


# ───────────── django M3: полосы-блоки не стоят на странице группы акций ─────────────


def test_strip_blocks_are_banned_on_promo_group_pages():
    for key in (FEATURED, ENDING, UPCOMING):
        assert key in siteconfig.banned_blocks("promo_group")
        assert key in siteconfig.banned_blocks(siteconfig.promo_group_host("Woche"))


def test_strip_block_is_not_drawn_on_a_group_page():
    """LB-3: на `/aktionen/?gruppe=X` композиция обзора дублировала бы выдачу."""
    block = {"key": ENDING, "id": "x1", "enabled": True}
    t = _tenant(page_blocks={"promo_group": [block]})
    _promo("S21-Bald", ends_in=2, group="Woche")
    _promo("S21-Lang", ends_in=30, group="Woche")
    assert "data-ending-soon" not in _page(t, gruppe="Woche")


# ───────────── django M6: один набор ключей ─────────────


def test_strip_keys_have_one_source():
    from apps.core import confirmation_page
    from apps.promotions import promo_parts

    keys = set(siteconfig.PROMO_STRIP_KEYS)
    assert keys == {FEATURED, ENDING, UPCOMING}
    assert set(promo_parts.STRIP_KEYS) == keys
    assert set(siteconfig.PROMO_STRIP_DEFAULT_ORDER) == keys
    assert keys <= set(confirmation_page.SAFE_POST_BLOCKS)
    assert set(promo_parts.STRIP_KIND) == keys


# ───────────── a11y M1: заголовок «Demnächst» ─────────────


def _upcoming_page(**cfg):
    t = _tenant(**cfg)
    _promo("S21-Naechste", status="scheduled", starts_in=3)
    _promo("S21-Weit", status="scheduled", starts_in=30)
    return _page(t)


def test_upcoming_strip_has_its_own_h2_and_buckets_are_h3():
    body = _upcoming_page()
    h2 = re.search(r"<h2[^>]*>(?:(?!</h2>).)*Demnächst(?:(?!</h2>).)*</h2>", body, re.S)
    assert h2, "у полосы «Demnächst» нет своего <h2>"
    after = body[h2.end() :]
    first_bucket = after[after.index("data-upcoming=") :]
    assert re.search(r"<h3[^>]*>(?:(?!</h3>).)*(Später|Ab )", first_bucket, re.S)


def test_upcoming_cards_are_one_level_below_the_buckets():
    body = _upcoming_page()
    seg = body[body.index("data-upcoming-strip") :]
    assert re.search(r"<h4[^>]*>S21-Naechste</h4>", seg)
    assert not re.search(r"<h3[^>]*>S21-Naechste</h3>", seg)


def test_jump_chip_demnaechst_leads_to_the_h2():
    lb = {
        "key": "list",
        "id": "lb1",
        "enabled": True,
        "data": {"source": "promotions", "sort": "rabatt", "title": "Top"},
    }
    body = _upcoming_page(page_blocks={"promos": [lb, MAIN, _row(UPCOMING)]})
    assert 'data-jump="aktionen-vorschau"' in body
    assert re.search(r'<h2[^>]*id="aktionen-vorschau"', body)
    assert body.count('id="aktionen-vorschau"') == 1


def test_c_block_upcoming_has_the_h2_and_no_anchor():
    from apps.promotions.tests.test_fb33_s21d2_strips import _render_block

    t = _tenant()
    _promo("S21-Naechste", status="scheduled", starts_in=3)
    out = _render_block(t, UPCOMING)
    assert re.search(r"<h2[^>]*>(?:(?!</h2>).)*Demnächst", out, re.S)
    assert "aktionen-vorschau" not in out


# ───────────── a11y M3: кнопки «+ Block» — цель не меньше 44 px ─────────────


def test_schema_add_buttons_are_at_least_44px_tall():
    """Высоту даёт `.schema-add-type` (app.css), у обеих форм «+ Block» класс стоит."""
    tpl = (ROOT / "templates/tenant/_schema_add.html").read_text()
    assert tpl.count('class="schema-add-type ') == 2
    for css in ("static/src/app.css", "static/css/app.css"):
        m = re.search(
            r"\.schema-add-type\s*\{\s*min-height:\s*([\d.]+)rem", (ROOT / css).read_text()
        )
        assert m and float(m.group(1)) >= 2.75, css


# ───────── проверочный круг: схема держит полосы вплотную к ★, стрелки по факту ─────────


def _seq(cfg):
    from apps.core import site_schema

    return [i.get("id") or i["key"] for i in site_schema.load_items(cfg, False, "promos")]


def _text(title="S21-Text"):
    return {"key": "text", "id": "tx1", "enabled": True, "data": {"title": title, "body": "x"}}


def test_schema_puts_strips_next_to_the_star_after_a_block():
    """M1: «+ Block» после «Demnächst» — в схеме полосы там же, где на витрине (вплотную к ★):
    текст над ними, навигация групп сразу над полосами."""
    from apps.core import site_schema

    cfg = siteconfig.normalize({})
    items = site_schema.load_items(cfg, False, "promos")
    new_id = site_schema.mutate(items, "promos", "add", block_type="text", after=UPCOMING)
    site_schema.store_items(cfg, False, "promos", items)
    seq = _seq(cfg)
    assert seq.index(new_id) < seq.index(FEATURED) < seq.index(ENDING) < seq.index(UPCOMING)
    assert seq.index(UPCOMING) + 1 == seq.index("main")
    assert seq.index("groups") + 1 == seq.index(FEATURED)


def test_storefront_draws_the_text_above_the_strips():
    t = _tenant(page_blocks={"promos": [_row(FEATURED), _row(ENDING), _text(), MAIN]})
    _promo("S21-Empf", empfohlen=True)
    body = _page(t)
    assert body.index("S21-Text") < body.index('data-promo-strip="featured"')


def test_below_strips_stand_right_under_the_star():
    cfg = siteconfig.normalize({"page_blocks": {"promos": [MAIN, _text(), _row(ENDING)]}})
    seq = _seq(cfg)
    assert seq.index("main") + 1 == seq.index(ENDING) and seq.index(ENDING) < seq.index("tx1")


def _arrow_cases():
    return {
        "default": {},
        "text_above": {"page_blocks": {"promos": [_row(FEATURED), _text(), MAIN]}},
        "below": {"page_blocks": {"promos": [_row(FEATURED), MAIN, _text(), _row(ENDING)]}},
        "hidden_strip": {
            "page_blocks": {"promos": [_row(FEATURED), _row(ENDING, False), _row(UPCOMING), MAIN]}
        },
    }


@pytest.mark.parametrize("case", sorted(_arrow_cases()))
def test_schema_arrows_agree_with_mutate_and_reload(case):
    """Стрелка активна ⇔ шаг после сохранения и повторной загрузки меняет порядок (django
    MEDIUM-2: «Nach oben» у верхней полосы был пустым нажатием)."""
    import copy

    from apps.core import site_schema
    from apps.core.site_schema import SchemaError

    t = _tenant()
    cfg = siteconfig.normalize(_arrow_cases()[case])
    rows = site_schema.blocks_for(cfg, "promos", summaries=False, tenant=t)
    base = _seq(cfg)
    seen_active = 0
    for b in rows:
        if not b["enabled"]:
            continue  # скрытая строка стрелок не несёт (общее правило схемы)
        for op in ("up", "down"):
            trial = copy.deepcopy(cfg)
            items = site_schema.load_items(trial, False, "promos")
            try:
                site_schema.mutate(items, "promos", op, ref=b["ref"])
                site_schema.store_items(trial, False, "promos", items)
                changed = _seq(siteconfig.normalize(trial)) != base
            except SchemaError:
                changed = False
            assert changed == bool(b[f"can_{op}"]), (case, b["ref"], op)
            seen_active += changed
    assert seen_active  # хотя бы одна стрелка работает


def test_axis_rows_are_not_movable_around_strips():
    from apps.core import site_schema

    rows = site_schema.blocks_for(
        siteconfig.normalize({}), "promos", summaries=False, tenant=_tenant()
    )
    first = next(b for b in rows if b["key"] == FEATURED)
    assert not first["can_up"]
    for b in rows:
        if b["key"] in ("groups", "page_head"):
            assert not b["can_up"] and not b["can_down"]


# ───────── LOW-1: SP-15 — только полосы над списком ─────────


def test_strip_under_the_list_subtracts_nothing_from_the_rest():
    from apps.promotions.tests.test_fb33_s21d2_strips import _shop_groups

    t = _tenant(page_blocks={"promos": [MAIN, _row(ENDING)]})
    _shop_groups()
    _promo("S21-Bald", ends_in=2)
    body = _page(t)
    at = body.index("data-ending-soon")
    assert "S21-Bald" in body[:at]  # в остатке «Weitere Angebote» — над полосой
    assert "S21-Bald" in _strip(body, "ending")


def test_strip_above_the_list_still_subtracts_from_the_rest():
    from apps.promotions.tests.test_fb33_s21d2_strips import _after, _shop_groups

    t = _tenant()
    _shop_groups()
    _promo("S21-Bald", ends_in=2)
    body = _page(t)
    assert "S21-Bald" not in _after(body, "ending")

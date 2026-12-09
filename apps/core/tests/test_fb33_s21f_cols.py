"""FB-33 стопка 21, срез 21f — число колонок плиток вида параметром вызова `_view_tiles.html`.

План — `docs/fb33-stack21-plan-2026-12-07.md` §5 «21f», §7, §11 ответ 14, Л25. Три колонки у видов
Team / Galerie / FAQ (поле «Darstellung» блока), у «Karte» и у остальных — две; общий
`grid-cols-2` не меняется. Без параметра — две колонки, как сегодня. Доступность плиток та же:
цель ≥ 44 px, имя и пояснение внутри подписи, текущий вид — не только цветом.
"""

import re
from pathlib import Path

import pytest
from django.template.loader import render_to_string

from apps.core.tests.test_fb33_m3_3_wie import _browser, _get
from apps.core.tests.test_fb33_m3_window_before import _panel

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[3]
TILES = [
    {"value": "a", "label": "Aa", "hint": "", "checked": True},
    {"value": "b", "label": "Bb", "hint": "hint", "checked": False},
]
GRID = re.compile(r'<div class="grid (grid-cols-\S+) gap-2[^"]*">')
#: 21f (a11y HIGH): «три там, где влезает» — колонки по ширине сетки, плитка не уже 6.5rem
#: (схема w-20 + рамка и padding), потолок три; подписи переносятся внутри плитки
THREE = "grid-cols-[repeat(auto-fill,minmax(max(6.5rem,calc((100%-1rem)/3)),1fr))]"
THREE_DIV = f'<div class="grid {THREE} gap-2 [overflow-wrap:anywhere]">'


def _tiles(**extra):
    ctx = {"tiles": TILES, "legend": "Ansicht", "src": "team", "name": "style", **extra}
    return render_to_string("tenant/_view_tiles.html", ctx)


def _view_tiles(html):
    at = html.index('data-schema-view-tiles="style"')
    return html[at : html.index("</fieldset>", at)]


def test_default_is_two_columns_and_cols_two_is_the_same_markup():
    assert GRID.search(_tiles()).group(1) == "grid-cols-2"
    assert _tiles(cols=2) == _tiles()


def test_other_cols_value_falls_back_to_two():
    assert GRID.search(_tiles(cols=5)).group(1) == "grid-cols-2"
    assert GRID.search(_tiles(cols="x")).group(1) == "grid-cols-2"


def test_cols_three_gives_three_columns_and_nothing_else_changes():
    three = _tiles(cols=3)
    assert GRID.search(three).group(1) == THREE
    assert THREE_DIV in three
    assert three.replace(THREE_DIV, '<div class="grid grid-cols-2 gap-2">') == _tiles()


def test_three_columns_fit_the_width_and_never_exceed_three():
    """Не жёсткие три колонки: auto-fill по ширине, минимум плитки ≥ схемы w-20 (5rem) + рамка
    и padding, а доля — треть ширины без двух зазоров gap-2 (потолок три)."""
    assert "grid-cols-3" not in GRID.search(_tiles(cols=3)).group(0)
    assert "auto-fill" in THREE and "calc((100%-1rem)/3)" in THREE
    rem = float(re.search(r"max\(([\d.]+)rem", THREE).group(1))
    assert rem >= 5 + 2 * 0.5 + 2 * 0.125  # w-20 + p-2 × 2 + border-2 × 2 = 6.25rem


def test_three_column_class_is_built_into_app_css():
    css = (ROOT / "static/css/app.css").read_text()
    assert "grid-template-columns:repeat(auto-fill,minmax(max(6.5rem," in css
    assert ".\\[overflow-wrap\\:anywhere\\]{overflow-wrap:anywhere}" in css


@pytest.mark.parametrize(
    "query",
    [
        "?seite=home&block=team&tab=wie",
        "?seite=home&block=gallery&tab=wie",
        "?seite=home&block=faq&tab=wie",
        "?seite=text&block=tr1&tab=wie",
        "?seite=text&block=gr1&tab=wie",
    ],
)
def test_team_gallery_faq_views_are_three_columns(query):
    assert GRID.search(_view_tiles(_panel(_get(_browser(), query)))).group(1) == THREE


def test_lists_and_karte_stay_two_columns():
    """Блок l1: сетка вида списка + две группы «Karte» = ровно три, и каждая — две колонки
    (пустой набор не должен проходить вхолостую)."""
    grids = GRID.findall(_panel(_get(_browser(), "?seite=home&block=l1&tab=wie")))
    assert grids == ["grid-cols-2"] * 3


def test_family_switch_tiles_stay_two_columns():
    """`_bw_switch.html`: плитки смены вида внутри семьи (Text / Foto+Text / Von einer Seite)."""
    html = _panel(_get(_browser(), "?seite=home&block=t1&tab=wie"))
    assert "data-schema-switch" in html
    grids = GRID.findall(html)
    assert grids
    assert set(grids) == {"grid-cols-2"}


def test_karte_names_its_columns_explicitly():
    karte = (ROOT / "templates/tenant/_bw_karte.html").read_text()
    assert re.search(r'_view_tiles\.html" with [^%]*\bcols=2\b', karte)


def test_three_column_tiles_keep_their_accessibility():
    html = _view_tiles(_panel(_get(_browser(), "?seite=home&block=team&tab=wie")))
    assert GRID.search(html)
    labels = re.findall(r'<label class="([^"]*)" data-schema-view-tile=', html)
    assert labels and all("min-h-[44px]" in c for c in labels)
    assert html.count('type="radio"') == len(labels)
    assert html.count(" checked") == 1
    assert "<legend" in html

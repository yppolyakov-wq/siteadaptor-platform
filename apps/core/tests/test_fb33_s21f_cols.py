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
GRID = re.compile(r'<div class="grid (grid-cols-\d) gap-2">')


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


@pytest.mark.xfail(strict=True, reason="21f: параметр cols ещё не принят шаблоном")
def test_cols_three_gives_three_columns_and_nothing_else_changes():
    three = _tiles(cols=3)
    assert GRID.search(three).group(1) == "grid-cols-3"
    assert three.replace("grid-cols-3", "grid-cols-2") == _tiles()


@pytest.mark.xfail(strict=True, reason="21f: вызовы ещё не передают cols=3")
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
    assert GRID.search(_view_tiles(_panel(_get(_browser(), query)))).group(1) == "grid-cols-3"


@pytest.mark.parametrize(
    "query",
    [
        "?seite=home&block=l1&tab=wie",  # вид списка товаров
        "?seite=home&block=l1&tab=karte",  # «Karte»
    ],
)
def test_lists_and_karte_stay_two_columns(query):
    html = _panel(_get(_browser(), query))
    grids = GRID.findall(html)
    assert set(grids) <= {"grid-cols-2"}


@pytest.mark.xfail(strict=True, reason="21f: «Karte» ещё не называет колонки явно")
def test_karte_names_its_columns_explicitly():
    karte = (ROOT / "templates/tenant/_bw_karte.html").read_text()
    assert re.search(r'_view_tiles\.html" with [^%]*\bcols=2\b', karte)


def test_three_column_tiles_keep_their_accessibility():
    html = _view_tiles(_panel(_get(_browser(), "?seite=home&block=team&tab=wie")))
    labels = re.findall(r'<label class="([^"]*)" data-schema-view-tile=', html)
    assert labels and all("min-h-[44px]" in c for c in labels)
    assert html.count('type="radio"') == len(labels)
    assert html.count(" checked") == 1
    assert "<legend" in html

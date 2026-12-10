"""FB-33 стопка 23, срез 23t (пункт 1.8, ответ владельца №4: A, макет `S23Plitki`).

Вид семи простых секций (about, process, cta, testimonials, trust, reviews, contact) выбирается
плитками со схемой 80×48, как у Team / Galerie / FAQ; первая плитка — «Standard» (пустой ключ,
Л5). Замок синхронности «стиль ↔ схема» (Л4): у каждой секции `TILE_SECTIONS` на каждый вид из
`siteconfig.SECTION_STYLES` и на пустой ключ — своя схема с `aria-hidden`.
"""

import re

import pytest
from django.template.loader import render_to_string

from apps.core import block_views
from apps.core.tests.test_fb33_m3_3_wie import _browser, _get
from apps.core.tests.test_fb33_m3_window_before import _panel
from apps.tenants import siteconfig

pytestmark = pytest.mark.django_db

SEVEN = ("about", "process", "cta", "testimonials", "trust", "reviews", "contact")


def test_seven_sections_have_view_tiles():
    assert set(SEVEN) <= block_views.TILE_SECTIONS


@pytest.mark.parametrize("base", sorted(block_views.TILE_SECTIONS))
def test_every_view_of_a_tile_section_has_a_hidden_scheme(base):
    """Л4 + Л5: схема на каждый вид и на пустой ключ, своя у каждого, без доступного имени."""
    seen = {}
    for key in ("", *siteconfig.SECTION_STYLES[base]):
        html = render_to_string("tenant/_style_thumb.html", {"key": key, "src": base})
        spans = re.findall(r"<span [^>]*data-style-thumb=\"[^\"]+\"[^>]*>", html)
        assert len(spans) == 1, (base, key, html)
        assert 'aria-hidden="true"' in spans[0], (base, key)
        seen[key] = re.search(r'data-style-thumb="([^"]+)"', spans[0]).group(1)
    assert all(v.startswith(f"{base}-") for v in seen.values()), seen
    assert len(set(seen.values())) == len(seen), seen


CFG7 = {
    "sections": [
        {"key": "hero"},
        *({"key": k, "enabled": True} for k in SEVEN),
    ],
}


@pytest.mark.parametrize("base", SEVEN)
def test_window_shows_tiles_with_standard_first(base):
    html = _panel(_get(_browser(CFG7), f"?seite=home&block={base}"))
    tiles = html[html.index('data-schema-view-tiles="style"') :]
    tiles = tiles[: tiles.index("</fieldset>")]
    radios = re.findall(r'<input type="radio" name="f_style" value="([^"]*)"', tiles)
    assert radios == ["", *siteconfig.SECTION_STYLES[base]]
    assert tiles.count(f'data-style-thumb="{base}-') == len(radios)
    assert "<select" not in tiles


def test_tile_sections_come_from_the_style_registry():
    """Ревью 23t (MEDIUM, А2): плитки вида — у тех же секций, что выбирают вид в панели
    (`site_schema.STYLE_SECTIONS`), без второго списка: новая секция там — сразу плитки здесь,
    а замок «вид ↔ схема» выше потребует её схему."""
    import ast
    import inspect

    from apps.core import site_schema

    assert block_views.TILE_SECTIONS == frozenset(site_schema.STYLE_SECTIONS)
    tree = ast.parse(inspect.getsource(block_views))
    literal = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Assign)
        and any(getattr(t, "id", "") == "TILE_SECTIONS" for t in n.targets)
        and any(isinstance(c, (ast.Set, ast.Tuple, ast.List)) for c in ast.walk(n.value))
    ]
    assert not literal, "TILE_SECTIONS — второй список рядом со STYLE_SECTIONS"


def test_ref_block_on_a_text_page_gets_tiles_too():
    """Ревью 23t (LOW): ссылочный `testimonials_ref` на странице — те же плитки, что у секции."""
    cfg = {
        "sections": [{"key": "hero"}],
        "page_blocks": {"info": [{"key": "testimonials_ref", "id": "tm1", "enabled": True}]},
    }
    html = _panel(_get(_browser(cfg), "?seite=text&block=tm1"))
    tiles = html[html.index('data-schema-view-tiles="style"') :]
    tiles = tiles[: tiles.index("</fieldset>")]
    radios = re.findall(r'<input type="radio" name="f_style" value="([^"]*)"', tiles)
    assert radios == ["", *siteconfig.SECTION_STYLES["testimonials"]]
    assert tiles.count('data-style-thumb="testimonials-') == len(radios)

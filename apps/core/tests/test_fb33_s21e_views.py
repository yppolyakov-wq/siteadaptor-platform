"""FB-33 стопка 21, срез 21e — виды Team «Karussell» и Galerie «Mosaik», «Fotos zeigen», «Abstand».

План — `docs/fb33-stack21-plan-2026-12-07.md` §5 «21e», §7 замок 21e, §11 ответы 11–13.
Замки: карусель команды — тот же слайдер `data-sf-slider`, без автохода, без фокусируемого внутри
слайдов; мозаика — первое фото 2×2; «Fotos zeigen» режет число фото во всех видах (секция главной и
ссылочный блок); «Abstand» — класс зазора из `siteconfig` (не литерал); нет ключа — как сегодня;
пустой ключ галереи — сетка с переключателем посетителя «Raster ↔ Groß» (Л24).
"""

import re

import pytest
from django.template import Context, Template

from apps.tenants import siteconfig

pytestmark = pytest.mark.django_db

TEAM = [{"name": f"Person{i}", "role": f"Rolle{i}", "photo": ""} for i in range(1, 5)]
GALLERY = [{"url": f"/media/g{i}.jpg"} for i in range(1, 9)]
TPL = Template("{% load siteui %}{% render_block b %}")
GAP_CLASS = {k: siteconfig._GRID_GAP[k] for k in siteconfig.LAYOUT_GAPS}
RED = pytest.mark.xfail(strict=True, reason="21e: рендер новых видов ещё не написан")


def _site(section, **row_extra):
    row = {"key": section, "enabled": True, **row_extra}
    return siteconfig.normalize({"team": TEAM, "gallery": GALLERY, "sections": [row]})


def _html(rf, site, block):
    req = rf.get("/")
    return TPL.render(Context({"request": req, "site": site, "b": block}))


def _gallery(rf, row=None, ref=None, site_row=None):
    """Галерея: строка секции главной (`row`) или ссылочный блок страницы (`ref` — его `data`)."""
    site = _site("gallery", **(site_row or {}))
    if ref is not None:
        return _html(rf, site, {"key": "gallery_ref", "id": "g1", "data": ref})
    return _html(rf, site, {"key": "gallery", "enabled": True, **(row or {})})


def _team(rf, style):
    site = _site("team")
    return _html(rf, site, {"key": "team", "enabled": True, **({"style": style} if style else {})})


def _buttons(html):
    return len(re.findall(r"data-lightbox=", html))


# ── Team «Karussell» ──


@RED
def test_team_karussell_is_the_shared_slider_without_autoplay_and_focusables(rf):
    html = _team(rf, "karussell")
    assert "data-sf-slider" in html
    assert "data-sf-speed" not in html  # без автохода (ответ 13)
    assert "snap-x" in html and "overflow-x-auto" in html  # без JS — горизонтальная прокрутка
    strip = html[html.index("data-sf-slider") :]
    strip = strip[: strip.index("</section>")]
    for i in range(1, 5):
        assert f"Person{i}" in strip and f"Rolle{i}" in strip
    # слайды — не интерактивны: скрытые слайды не попадают в порядок Tab
    assert "<a " not in strip and "<button" not in strip and "tabindex" not in strip


def test_team_karussell_does_not_add_a_second_slider_script(rf):
    assert "<script" not in _team(rf, "karussell")  # единый слайдер витрины — в `_base.html`


def test_team_old_views_are_not_sliders(rf):
    for style in ("", "circles", "list", "compact", "duo"):
        assert "data-sf-slider" not in _team(rf, style)


# ── Galerie «Mosaik» ──


@RED
def test_gallery_mosaik_first_photo_is_big(rf):
    html = _gallery(rf, {"style": "mosaik"})
    assert _buttons(html) == 8
    assert "data-sf-slider" not in html and "data-galv" not in html
    parts = html.split("data-lightbox=")
    assert "col-span-full" in parts[1] and "sm:col-span-2" in parts[1]
    assert "sm:row-span-2" in parts[1]
    assert html.count("sm:row-span-2") == 1  # крупное — только первое


# ── «Fotos zeigen» ──


@RED
@pytest.mark.parametrize("style", ["", "mosaik", "strip", "large", "polaroid", "soft"])
def test_photos_cut_the_count_in_every_view_on_the_home_section(rf, style):
    row = {"style": style} if style else {}
    assert _buttons(_gallery(rf, row)) == 8  # нет ключа — все
    assert _buttons(_gallery(rf, {**row, "photos": 3})) == 3


@RED
@pytest.mark.parametrize("style", ["", "mosaik", "strip"])
def test_photos_cut_the_count_in_the_ref_block(rf, style):
    data = {"style": style} if style else {}
    assert _buttons(_gallery(rf, ref=data)) == 8
    assert _buttons(_gallery(rf, ref={**data, "photos": 4})) == 4


def test_photos_more_than_there_are_keeps_all(rf):
    assert _buttons(_gallery(rf, {"style": "strip", "photos": 12})) == 8


def test_photos_keep_the_all_photos_link(rf):
    assert "Alle Fotos" in _gallery(rf, {"photos": 3})


# ── «Abstand» ──


@RED
def test_gap_of_the_ref_block_sets_the_grid_gap_class(rf):
    for gap, css in GAP_CLASS.items():
        assert css in _gallery(rf, ref={"style": "polaroid", "gap": gap}), gap
    plain = _gallery(rf, ref={"style": "polaroid"})
    assert _gallery(rf, ref={"style": "polaroid", "gap": ""}) == plain


@RED
def test_ref_block_without_gap_follows_the_home_section_gap(rf):
    layout = {"layout": {"gap": "lg"}}
    html = _gallery(rf, ref={"style": "polaroid"}, site_row=layout)
    assert GAP_CLASS["lg"] in html
    own = _gallery(rf, ref={"style": "polaroid", "gap": "sm"}, site_row=layout)
    assert GAP_CLASS["sm"] in own and GAP_CLASS["lg"] not in own


def test_home_section_gap_is_the_layout_gap(rf):
    html = _gallery(rf, {"style": "polaroid"}, site_row={"layout": {"gap": "sm"}})
    assert GAP_CLASS["sm"] in html


@RED
@pytest.mark.parametrize("style", ["", "mosaik", "soft"])
def test_gap_reaches_every_grid_view(rf, style):
    data = {"style": style} if style else {}
    assert GAP_CLASS["lg"] in _gallery(rf, ref={**data, "gap": "lg"})


# ── сохранённый старый вид и Л24 ──


def test_empty_gallery_key_keeps_the_visitor_toggle(rf):
    """Л24: пустой ключ галереи не занят — сетка с «Raster ↔ Groß»."""
    html = _gallery(rf, {})
    assert 'data-galv="raster"' in html and 'data-cls-gross="grid gap-4 sm:grid-cols-2"' in html
    assert "data-sf-slider" not in html


def test_saved_old_views_render_as_before(rf):
    strip = _gallery(rf, {"style": "strip"})
    assert "data-sf-slider" in strip and "data-galv" not in strip
    assert _buttons(strip) == 8
    assert "aspect-[3/2]" in _gallery(rf, {"style": "large"})

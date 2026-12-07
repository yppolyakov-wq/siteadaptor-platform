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


def test_gallery_mosaik_first_photo_is_big(rf):
    html = _gallery(rf, {"style": "mosaik"})
    assert _buttons(html) == 8
    assert "data-sf-slider" not in html and "data-galv" not in html
    parts = html.split("data-lightbox=")
    assert "col-span-full" in parts[1] and "sm:col-span-2" in parts[1]
    assert "sm:row-span-2" in parts[1]
    assert html.count("sm:row-span-2") == 1  # крупное — только первое


# ── «Fotos zeigen» ──


@pytest.mark.parametrize("style", ["", "mosaik", "strip", "large", "polaroid", "soft"])
def test_photos_cut_the_count_in_every_view_on_the_home_section(rf, style):
    row = {"style": style} if style else {}
    assert _buttons(_gallery(rf, row)) == 8  # нет ключа — все
    assert _buttons(_gallery(rf, {**row, "photos": 3})) == 3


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


def test_gap_of_the_ref_block_sets_the_grid_gap_class(rf):
    for gap, css in GAP_CLASS.items():
        assert css in _gallery(rf, ref={"style": "polaroid", "gap": gap}), gap
    plain = _gallery(rf, ref={"style": "polaroid"})
    assert _gallery(rf, ref={"style": "polaroid", "gap": ""}) == plain


def test_ref_block_without_gap_follows_the_home_section_gap(rf):
    layout = {"layout": {"gap": "lg"}}
    html = _gallery(rf, ref={"style": "polaroid"}, site_row=layout)
    assert GAP_CLASS["lg"] in html
    own = _gallery(rf, ref={"style": "polaroid", "gap": "sm"}, site_row=layout)
    assert GAP_CLASS["sm"] in own and GAP_CLASS["lg"] not in own


def test_home_section_gap_is_the_layout_gap(rf):
    html = _gallery(rf, {"style": "polaroid"}, site_row={"layout": {"gap": "sm"}})
    assert GAP_CLASS["sm"] in html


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


# ── ревью 21e (HIGH): своя страница /galerie/ и имя кнопки лайтбокса ──

ALL_STYLES = ["", "mosaik", "strip", "large", "polaroid", "soft"]


def _page_req(rf, config):
    from django.contrib.messages.middleware import MessageMiddleware
    from django.contrib.sessions.middleware import SessionMiddleware

    from apps.tenants.tests.factories import TenantFactory

    req = rf.get("/galerie/")
    SessionMiddleware(lambda r: None).process_request(req)
    MessageMiddleware(lambda r: None).process_request(req)
    req.tenant = TenantFactory.build(name="Hofladen", address="Feldweg 1", site_config=config)
    return req


def test_photos_of_the_home_section_do_not_cut_the_gallery_page(rf, settings):
    """«Fotos zeigen» секции главной режет тизер, а не саму страницу /galerie/ (ревью django HIGH)."""
    from apps.promotions import public_views

    settings.ROOT_URLCONF = "config.urls_tenant"
    cfg = {"gallery": GALLERY, "sections": [{"key": "gallery", "enabled": True, "photos": 3}]}
    page = public_views.gallery_page(_page_req(rf, cfg)).content.decode()
    home = public_views.storefront_home(_page_req(rf, cfg)).content.decode()
    assert _buttons(page) == 8
    assert _buttons(home) == 3


def _lightbox_tags(html):
    return re.findall(r"<button[^>]*data-lightbox=[^>]*>", html)


@pytest.mark.parametrize("style", ALL_STYLES)
def test_every_lightbox_button_has_a_name_without_alt(rf, style):
    """Пустой `alt` — кнопка всё равно названа («Foto N vergrößern»), во всех 6 видах (ревью a11y HIGH)."""
    tags = _lightbox_tags(_gallery(rf, {"style": style} if style else {}))
    assert len(tags) == 8
    for i, tag in enumerate(tags, 1):
        m = re.search(r'aria-label="([^"]*)"', tag)
        assert m and m.group(1).strip(), tag
        assert m.group(1) == f"Foto {i} vergrößern"


@pytest.mark.parametrize("style", ALL_STYLES)
def test_lightbox_button_name_is_the_alt_when_set(rf, style):
    site = siteconfig.normalize(
        {
            "gallery": [{"url": "/media/a.jpg", "alt": {"de": "Theke"}}],
            "sections": [{"key": "gallery", "enabled": True}],
        }
    )
    row = {"key": "gallery", "enabled": True, **({"style": style} if style else {})}
    tags = _lightbox_tags(_html(rf, site, row))
    assert len(tags) == 1 and 'aria-label="Theke"' in tags[0]


# ── ревью 21e (MEDIUM): «Mosaik» без лишней колонки, «Abstand» во всех видах, «Karussell» с именем ──

NARROW = {"layout": {"cols": 1, "tablet": 1, "mobile": 1}}


def test_mosaik_big_tile_only_when_the_tablet_grid_has_two_columns(rf):
    """Крупная плитка 2×2 при одной колонке дала бы неявную колонку — её нет."""
    wide = _gallery(rf, {"style": "mosaik"})
    assert "sm:col-span-2" in wide
    narrow = _gallery(rf, {"style": "mosaik"}, site_row=NARROW)
    assert "sm:col-span-2" not in narrow and "sm:row-span-2" not in narrow
    assert _buttons(narrow) == 8


@pytest.mark.parametrize("mode", ["scroll", "balance"])
def test_mosaik_ignores_scroll_and_balance_of_the_section(rf, mode):
    html = _gallery(rf, {"style": "mosaik"}, site_row={"layout": {mode: True}})
    assert "sf-scroll-grid" not in html and "sf-balance-grid" not in html
    assert 'class="grid ' in html and "sm:col-span-2" in html


@pytest.mark.parametrize("style", ["strip", "large"])
def test_gap_reaches_strip_and_large(rf, style):
    assert GAP_CLASS["lg"] in _gallery(rf, ref={"style": style, "gap": "lg"})
    assert GAP_CLASS["sm"] in _gallery(rf, {"style": style, "gap": "sm"})


def test_gap_reaches_the_visitor_big_view(rf):
    html = _gallery(rf, ref={"gap": "lg"})
    assert f'data-cls-gross="grid {GAP_CLASS["lg"]} sm:grid-cols-2"' in html


def test_strip_and_large_without_gap_keep_their_literals(rf):
    assert 'class="flex gap-3 overflow-x-auto pb-2"' in _gallery(rf, {"style": "strip"})
    assert 'class="grid gap-4 sm:grid-cols-2"' in _gallery(rf, {"style": "large"})


def test_team_karussell_is_a_named_focusable_region(rf):
    html = _team(rf, "karussell")
    head = html[html.index("snap-x") - 120 : html.index("data-sf-slider")]
    assert 'role="region"' in head and 'tabindex="0"' in head
    assert 'aria-label="Team"' in head or 'aria-label="Unser Team"' in head or "aria-label=" in head

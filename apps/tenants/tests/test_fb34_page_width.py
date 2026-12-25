"""FB-34 A1–A2: весь сайт одной ширины — её даёт только `site_defaults.page_width`.

Решение владельца 2026-12-23: 1536 px по умолчанию, ещё 1280 и 1760; на весь экран не
растягиваем (кроме баннеров главной). Внешний контейнер страницы и блока своего предела
не несёт — иначе края прыгают от страницы к странице."""

import re
from pathlib import Path

import pytest

from apps.tenants import siteconfig

ROOT = Path(__file__).resolve().parents[3]
STOREFRONT = ROOT / "templates/storefront"
CLASS = re.compile(r'class="([^"]*)"')

#: файл → почему своя ширина допустима (поля формы, окно, текст внутри баннера, чужой сайт)
ALLOWED = {
    "_embed_base.html": "виджет живёт на чужом сайте",
    "_booking_slots_box.html": "календарь и время по центру — слово владельца («Только центрируй»)",
    "_combo_cta.html": "текст внутри баннера",
    "coupon.html": "короткая карточка-сообщение по центру",
    "unsubscribed.html": "короткая карточка-сообщение по центру",
    "assistant_confirm.html": "короткая карточка-сообщение по центру",
    "not_found.html": "короткое сообщение по центру",
    "promotion_ended.html": "короткое сообщение по центру",
    "promo_group/_header.html": "текст внутри баннера",
    "sections/_hero.html": "текст внутри баннера",
    "sections/_hero_tiles.html": "плитки внутри баннера",
    "sections/_hero_widget.html": "плитки внутри баннера",
    "lookbook/_hero.html": "короткий текст по центру под заголовком баннера",
    "sections/_about.html": "короткий текст по центру",
    "sections/_reviews.html": "цитата по центру",
    "sections/_testimonials.html": "цитата по центру",
    "sections/_gallery.html": "видео",
    "sections/_block_site_search.html": "поле поиска",
}


def _narrow_containers():
    found = set()
    for path in STOREFRONT.rglob("*.html"):
        for cls in CLASS.findall(path.read_text(encoding="utf-8")):
            tokens = cls.split()
            if "mx-auto" in tokens and any(re.match(r"max-w-(?!none|screen)", t) for t in tokens):
                found.add(path.relative_to(STOREFRONT).as_posix())
    return found


def test_no_page_or_block_carries_its_own_width():
    assert _narrow_containers() - set(ALLOWED) == set()


def test_allowed_list_has_no_dead_rows():
    assert set(ALLOWED) - _narrow_containers() == set()


@pytest.mark.parametrize(
    "value, px", [("", 1536), ("wide", 1536), ("normal", 1280), ("xwide", 1760), ("full", 1760)]
)
def test_every_value_is_a_limited_width(value, px):
    sizes = {"max-w-screen-2xl": 1536, "max-w-7xl": 1280, "max-w-[1760px]": 1760}
    assert sizes[siteconfig.PAGE_WIDTH_CLASSES[value]] == px


def test_old_full_and_new_xwide_survive_normalize():
    for value in ("full", "xwide", "wide", "normal"):
        out = siteconfig.normalize_site_defaults({"page_width": value})
        assert out["page_width"] == value


def test_css_carries_every_width_class():
    config = (ROOT / "tailwind.config.js").read_text(encoding="utf-8")
    for cls in set(siteconfig.PAGE_WIDTH_CLASSES.values()):
        assert f'"{cls}"' in config, cls


def test_templates_do_not_fall_back_to_full_screen():
    for path in STOREFRONT.rglob("*.html"):
        assert "default:'max-w-none'" not in path.read_text(encoding="utf-8"), path.name


def test_service_day_row_is_as_wide_as_its_calendar():
    """Строка дня шире календаря выезжала за его правый край (слово владельца, показ 07)."""
    calendar = (STOREFRONT / "_booking_calendar.html").read_text(encoding="utf-8")
    box = (STOREFRONT / "_service_slots_box.html").read_text(encoding="utf-8")
    row = box[: box.index("data-day-label")].rsplit('<div class="', 1)[1].split('"')[0]
    assert "max-w-sm" in calendar and "max-w-sm" in row.split()


def test_scrolling_steps_leave_room_for_the_current_ring():
    """overflow-x-auto режет и по вертикали: кольцу шага (4 px) нужны поля."""
    steps = (STOREFRONT / "_funnel_steps.html").read_text(encoding="utf-8")
    nav = steps.split('<nav class="', 1)[1].split('"')[0].split()
    assert "overflow-x-auto" in nav and "p-1" in nav


def test_table_times_are_a_grid_beside_an_equally_wide_calendar():
    """Слово владельца: календарь был мал, а время тянулось одной строкой во всю ширину."""
    box = (STOREFRONT / "_booking_slots_box.html").read_text(encoding="utf-8")
    assert "lg:grid-cols-[minmax(0,32rem)_minmax(0,32rem)]" in box
    assert "with cal_wide=True" in box and "lg:justify-center" in box
    column = box[: box.index("data-slots-calendar")].rsplit('<div class="', 1)[1]
    assert "w-full" in column  # mx-auto в сетке без w-full сжимает календарь до текста
    times = box[: box.index("data-slot-grid")].rsplit('<div class="', 1)[1]
    assert times.startswith("grid ") and "flex-wrap" not in times


@pytest.mark.parametrize("name", ["_entity_reviews.html", "_product_reviews.html"])
def test_reviews_stand_two_in_a_row_when_there_are_several(name):
    """Слово владельца (показ 08): карточка отзыва во всю ширину сайта почти пуста."""
    html = (STOREFRONT / name).read_text(encoding="utf-8")
    assert "{% if reviews|length > 1 %} md:grid-cols-2{% endif %}" in html


def _section(b, **ctx):
    from django.template.loader import render_to_string

    ctx.setdefault("storefront_page_width", "max-w-7xl")
    return render_to_string("storefront/_section_block.html", {"b": b, **ctx})


@pytest.mark.parametrize("key", ["text", "list", "image", "stats", "rueckruf", "reviews"])
def test_full_width_section_keeps_its_content_in_the_site_width(key):
    """Ревью FB-34.1: предел ставит обёртка, а не каждый блок, — «Liste» тянулась на весь экран."""
    html = _section({"key": key, "id": "a1b2c3d4", "width": "full"})
    outer, inner = re.findall(r'<div[^>]*class="([^"]*)"', html)[:2]
    assert "w-screen" in outer and "px-4" not in outer
    assert inner.split() == ["max-w-7xl", "mx-auto", "px-4"]


def test_full_width_background_is_a_band_and_the_banner_stays_full_bleed():
    band = _section(
        {"key": "text", "id": "a1", "width": "full", "visual": {"background": "#f9fafb"}}
    )
    assert "sf-band" in band
    assert "sf-band" not in _section({"key": "text", "id": "a1", "width": "full"})
    assert "max-w-7xl" not in _section({"key": "banner", "id": "a1", "width": "full"})
    assert "max-w-7xl" not in _section({"key": "text", "id": "a1", "width": "contained"})


def test_block_partials_do_not_repeat_the_wrapper_width():
    for path in (STOREFRONT / "sections").glob("_block_*.html"):
        assert "storefront_page_width" not in path.read_text(encoding="utf-8"), path.name


#: клиентские страницы на том же каркасе; короткие сообщения и вход — по центру
CLIENT_CENTERED = {"konto/login.html", "konto/check_inbox.html", "konto/link_invalid.html"}


def test_client_pages_start_at_the_header_edge():
    found = set()
    for folder in ("konto", "community"):
        for path in (ROOT / "templates" / folder).rglob("*.html"):
            for cls in CLASS.findall(path.read_text(encoding="utf-8")):
                if "mx-auto" in cls.split() and re.search(r"max-w-(?!none|screen)", cls):
                    found.add(path.relative_to(ROOT / "templates").as_posix())
    assert found == CLIENT_CENTERED

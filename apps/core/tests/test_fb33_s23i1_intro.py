"""FB-33 стопка 23, срез 23i1 (S15-intro-nl, ловушка Л41).

Вводный текст страницы витрины (`page_titles.<страница>.intro`) владелец пишет в несколько
строк, а витрина сливала их в одну: у `<p>` интро не было `whitespace-pre-line`. Замок —
скан восьми шаблонов среза: у `<p>` с `data-edit="page_titles.*.intro"` класс
`whitespace-pre-line`, а текст стоит вплотную к тегам (`>{% if …` / `>{{` и `</p>`) — иначе
перенос строк самого шаблона стал бы видимым пустым отступом.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3] / "templates" / "storefront"

TEMPLATES = (
    "service_index.html",
    "gallery.html",
    "event_index.html",
    "team.html",
    "booking_index.html",
    "stay_index.html",
    "tour_index.html",
    "blog_index.html",
)

INTRO_P = re.compile(
    r'<p class="([^"]*)"\{% if is_preview %\} data-edit="page_titles\.\w+\.intro"\{% endif %\}>(.*?)</p>',
    re.S,
)


@pytest.mark.parametrize("name", TEMPLATES)
def test_intro_keeps_line_breaks(name):
    source = (ROOT / name).read_text(encoding="utf-8")
    found = INTRO_P.findall(source)
    assert len(found) == 1, f"{name}: интро страницы не найдено одним <p>"
    classes, body = found[0]
    assert re.search(r"(^|\s)whitespace-pre-line(\s|\{|$)", classes), (
        f"{name}: интро без whitespace-pre-line"
    )
    assert body == body.strip(), f"{name}: пробелы шаблона внутри <p> интро станут видимыми"
    assert "\n" not in body, f"{name}: перенос строки шаблона внутри <p> интро"


ANY_INTRO_P = re.compile(r"<p\b([^>]*)>([^<]*\{\{ pt\.intro \}\}[^<]*)</p>")


@pytest.mark.parametrize("name", TEMPLATES)
def test_every_intro_paragraph_keeps_line_breaks(name):
    """Ревью 23i1 (MEDIUM): запасное интро без `data-edit` (`booking_index` без ресурсов)
    тоже держит переносы — на одной странице интро не бывает то многострочным, то нет."""
    source = (ROOT / name).read_text(encoding="utf-8")
    found = ANY_INTRO_P.findall(source)
    assert found, f"{name}: нет <p> с pt.intro"
    for attrs, body in found:
        assert "whitespace-pre-line" in attrs, f"{name}: <p{attrs}> без whitespace-pre-line"
        assert body == body.strip() and "\n" not in body, name


# ── ответ владельца №15 (сессия 23-7): переносы хранятся у всех хостов шапки ──

#: страницы среза 23i1 — их шаблоны рисуют интро `whitespace-pre-line`
SLICE_HOSTS = ("services", "gallery", "events", "team", "stay_rooms", "tours", "blog")


def test_keeps_breaks_is_every_head_host():
    from apps.core import page_title

    assert page_title.KEEPS_BREAKS == frozenset({page_title.CATALOG, *page_title.HEAD_HOSTS})


@pytest.mark.parametrize("host", SLICE_HOSTS)
def test_intro_keeps_newlines_in_data(host):
    """Писатель (`clean_head`) и читатель (`clean_one`/`get`) держат `\\n` у intro:
    CRLF → LF, пробелы схлопываются только внутри строки; заголовок — одной строкой."""
    from apps.core import page_title

    raw = {"title": "A\nB", "intro": "  Zeile  1 \r\n\r\nZeile\t2  "}
    assert page_title.clean_head(host, raw) == {"title": "A B", "intro": "Zeile 1\n\nZeile 2"}
    saved = {"page_titles": {host: {"intro": "Zeile 1\r\nZeile   2"}}}
    assert page_title.head(saved, host)["intro"] == "Zeile 1\nZeile 2"
    got = page_title.get(saved, host)
    assert got["intro"] == "Zeile 1\nZeile 2"
    assert got["seo_desc"] == "Zeile 1 Zeile 2", "meta description — одной строкой"
    assert page_title.normalize({host: {"intro": "a\nb"}}) == {host: {"intro": "a\nb"}}


def test_seo_desc_collapses_before_clamp():
    """`seo_desc` схлопывается ДО `clamp`: перенос не съедает место обрезки по слову."""
    from apps.core import page_title
    from apps.core.seo_meta import DESC_MAX

    intro = ("Wort " * 20 + "\n") * 5
    desc = page_title.get({"page_titles": {"team": {"intro": intro}}}, "team")["seo_desc"]
    assert "\n" not in desc and "  " not in desc and len(desc) <= DESC_MAX + 1


@pytest.mark.django_db
@pytest.mark.parametrize("host", SLICE_HOSTS)
def test_intro_newline_reaches_the_page(host, settings, monkeypatch):
    """Рендер: перенос из данных доходит до `<p class="… whitespace-pre-line">` страницы,
    а в `<meta name="description">` — одной строкой."""
    from apps.core.tests.test_fb33_m2d_page_title_before import _render

    settings.ROOT_URLCONF = "config.urls_tenant"
    cfg = {"page_titles": {host: {"intro": "Zeile eins\nZeile zwei"}}}
    html = _render(host, cfg, monkeypatch=monkeypatch)
    assert html, host
    p = re.search(r'<p class="[^"]*whitespace-pre-line[^"]*"[^>]*>([^<]*)</p>', html)
    assert p and p.group(1) == "Zeile eins\nZeile zwei", host
    desc = re.search(r'<meta name="description" content="([^"]*)"', html).group(1)
    assert desc == "Zeile eins Zeile zwei", host


def test_blank_lines_capped_at_one():
    """Ревью 23i1 (a11y MEDIUM, django/security LOW): подряд не больше одной пустой строки —
    иначе `whitespace-pre-line` рисует дыру между H1 и списком, а `\\n` съедают `INTRO_MAX`."""
    from apps.core import page_title

    raw = {"intro": "a\n\n\n\n  \n\nb" + "\n" * 500 + "c"}
    assert page_title.clean_one(raw)["intro"] == "a\n\nb\n\nc"
    assert page_title.clean_head("team", raw)["intro"] == "a\n\nb\n\nc"


# ── срез 23i2: те же правила у восьми страниц второй пачки ──

TEMPLATES_I2 = (
    "promotions_list.html",
    "gift_voucher.html",
    "reviews.html",
    "combos.html",
    "loyalty.html",
    "event_calendar.html",
    "anfrage.html",
    "wishlist.html",
)
I2_HOSTS = (
    "promos",
    "gift",
    "reviews",
    "combos",
    "loyalty",
    "event_calendar",
    "anfrage",
    "wishlist",
)
_I2_TODO = pytest.mark.xfail(strict=True, reason="23i2: интро без whitespace-pre-line")


@_I2_TODO
@pytest.mark.parametrize("name", TEMPLATES_I2)
def test_i2_intro_keeps_line_breaks(name):
    test_intro_keeps_line_breaks(name)
    test_every_intro_paragraph_keeps_line_breaks(name)


@_I2_TODO
@pytest.mark.django_db
@pytest.mark.parametrize("host", I2_HOSTS)
def test_i2_intro_newline_reaches_the_page(host, settings, monkeypatch):
    test_intro_newline_reaches_the_page(host, settings, monkeypatch)

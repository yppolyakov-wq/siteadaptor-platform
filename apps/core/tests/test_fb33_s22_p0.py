"""FB-33 стопка 22, P0 — строки стопки, снимок баннера до правок и замки срезов.

План — `docs/fb33-stack22-plan-2026-12-08.md` §5a (P0), §6, §7. Замки срезов — strict xfail:
исполнитель среза снимает свою пометку в первом коммите (красный тест) и делает его зелёным.
* все msgid стопки — во всех пяти `.po`, дублей пар (msgctxt, msgid) нет (Л7);
* снимок `golden_s22_banner` — рендер слайдера баннеров до правок (Л10, чеклист №40): после 22a/22b
  расходиться может только оговорённое (классы точек §11 №1, полоса под текстом §11 №11);
  пересъёмка — `S22BANNER_GOLDEN=update`;
* замки 22a…22g — сканы шаблонов по §7 (поведение — стенд 22s).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import polib
import pytest
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.utils import translation

ROOT = Path(__file__).resolve().parents[3]
TPL = ROOT / "templates"
SF = TPL / "storefront"
GOLDEN = Path(__file__).with_name("golden_s22_banner")
UPDATE = os.environ.get("S22BANNER_GOLDEN") == "update"
ANCHOR = "fb33-stack-anchor-s22-p0"
LANGS = ("de", "en", "tr", "ru", "uk")

#: msgid срезов стопки 22, которых до стопки не было в `.po` (§5a P0); исполнитель берёт их дословно.
S22_MSGIDS = (
    "Bild %(n)s von %(total)s",  # 22a, ответ №4
    "Bild wählen",  # 22a
    "Automatisches Blättern anhalten",  # 22b
    "Automatisches Blättern fortsetzen",  # 22b
    "Mit * markierte Felder sind Pflichtfelder.",  # 22f, ответ №10
    "Lässt sich nicht ausblenden oder entfernen.",  # 22g, ответ №5
    "(mind. %(n)s)",  # 22f2, ревью: минимум обязательной группы
)


def _po(lang):
    return ROOT / f"locale/{lang}/LC_MESSAGES/django.po"


def test_every_stack_msgid_is_in_all_five_catalogs():
    for lang in LANGS:
        entries = [e for e in polib.pofile(str(_po(lang))) if not e.obsolete]
        pairs = [(e.msgctxt, e.msgid) for e in entries]
        assert len(pairs) == len(set(pairs)), lang
        have = {e.msgid: e for e in entries if e.msgctxt is None}
        for msgid in S22_MSGIDS:
            assert msgid in have, (lang, msgid)
            if lang != "de":
                assert have[msgid].msgstr and have[msgid].msgstr != msgid, (lang, msgid)
        assert "python-format" in have["Bild %(n)s von %(total)s"].flags
        text = _po(lang).read_text(encoding="utf-8")
        start = text.index(f'msgid "{ANCHOR}"')
        # блок стопки — до якоря следующей стопки (она дописывается ниже), иначе до конца
        nxt = text.find('msgid "fb33-stack-anchor-', start + 1)
        block = text[start : nxt if nxt != -1 else len(text)]
        own = set(re.findall(r'^msgid "(.+)"$', block, re.M))
        assert own == {*S22_MSGIDS, ANCHOR}, lang


# ───────── снимок слайдера баннеров (Л10) ─────────

SLIDES = [
    {
        "title": "Herbst",
        "text": "Neue Ernte",
        "image": "/media/hero/a.jpg",
        "overlay": "",
        "tone": "",
        "align": "",
        "button_label": "Ansehen",
        "href": "/p/1/",
    },
    {
        "title": "Winter",
        "text": "",
        "image": "/media/hero/b.jpg",
        "overlay": "none",
        "tone": "",
        "align": "left",
        "button_label": "",
        "href": "",
    },
    {
        "title": "Frühling",
        "text": "Hell",
        "image": "/media/hero/c.jpg",
        "overlay": "light",
        "tone": "dark",
        "align": "right",
        "button_label": "Los",
        "href": "/x/",
        "click_all": True,
    },
]
CASES = {
    "hero-3-arrows": {"slides": SLIDES, "site": {"hero_banners": {"arrows": True, "interval": 8}}},
    "hero-3-plain": {"slides": SLIDES, "site": {"hero_banners": {"auto": False}}},
    "hero-1": {"slides": SLIDES[:1], "site": {"hero_banners": {}}},
    # ревью P0 (HIGH, 2026-12-09): план §5a и чеклист №40 требуют и блок «Banner» — слайды
    # из библиотеки подставляются вместо `hero_slides` (без БД, детерминированно)
    "block-3-arrows": {"block": {"pick": ["a", "b", "c"], "arrows": True, "interval": 8}},
    "block-3-plain": {"block": {"pick": ["a", "b", "c"], "auto": False}},
}
BLOCK_TEMPLATE = "storefront/sections/_block_banner.html"


def _render(case):
    request = RequestFactory().get("/")
    request.tenant = SimpleNamespace(name="Bäckerei Test")
    ctx = dict(CASES[case], request=request)
    # ревью P0 (MEDIUM): снимок не зависит от языка, оставленного соседним тестом
    with translation.override("de"):
        if case.startswith("block-"):
            with mock.patch("apps.tenants.templatetags.siteui.hero_slides", return_value=SLIDES):
                html = render_to_string(BLOCK_TEMPLATE, ctx)
        else:
            html = render_to_string("storefront/sections/_hero_slider.html", ctx)
    return re.sub(r"\n\s*\n+", "\n", html).strip() + "\n"


def test_registry_lists_the_cases():
    registry = json.loads((GOLDEN / "registry.json").read_text(encoding="utf-8"))
    assert registry == sorted(CASES)


@pytest.mark.parametrize("case", sorted(CASES))
def test_banner_slider_snapshot(case):
    path = GOLDEN / f"{case}.html"
    html = _render(case)
    if UPDATE:
        GOLDEN.mkdir(exist_ok=True)
        path.write_text(html, encoding="utf-8")
        (GOLDEN / "registry.json").write_text(json.dumps(sorted(CASES)) + "\n", encoding="utf-8")
    assert html == path.read_text(encoding="utf-8"), f"{case}: пересъёмка — S22BANNER_GOLDEN=update"


# ───────── замки срезов (§7), strict xfail до среза ─────────


def _read(rel):
    return (TPL / rel).read_text(encoding="utf-8")


def _storefront_files():
    return sorted(p for p in SF.rglob("*.html"))


def test_22a_cover_uses_the_shared_slider_without_autoplay():
    cover = _read("storefront/_archetype_cover.html")
    assert "<script" not in cover and "data-cover-dot" not in cover
    assert "data-hero-slider" in cover and "_banner_slider_controls.html" in cover
    assert 'data-hero-auto="0"' in cover
    assert "trans 'Slide'" not in cover and 'trans "Slide"' not in cover
    assert "bg-black/40" not in cover  # затемнение под текстом ≥ black/55 (1.4.3)
    controls = _read("storefront/sections/_banner_slider_controls.html")
    assert "Bild {{ n }} von {{ total }}" in controls and "Bild wählen" in controls
    script = _read("storefront/sections/_banner_slider_script.html")
    assert "toggle.classList.add('hidden')" not in script  # §11 №9: клик — пауза, кнопка остаётся


def test_22a_category_header_hides_controls_without_js():
    """Стрелки и ряд точек скрыты классом до скрипта; CTA «Request a quote» (попап MEN-11) —
    не элемент слайдера, замок его не касается (отчёт 22a)."""
    head = _read("storefront/_category_header.html")
    arrows = re.findall(r"<button[^>]*data-cat-(?:prev|next)[^>]*>", head)
    assert len(arrows) == 2
    # `.sf-slider-arrow` вне слоя utilities — только `!hidden` бьёт его display:flex
    for tag in arrows:
        assert re.search(r'class="[^"]*!hidden\b', tag), tag
    row = re.search(r"<div[^>]*data-cat-dots[^>]*>", head)
    assert row and re.search(r'class="[^"]*\bhidden\b', row.group(0)), row
    assert "trans 'Foto' %} {{ forloop.counter" not in head
    html = render_to_string(
        "storefront/_category_header.html",
        {"category_photos": ["/a.jpg", "/b.jpg", "/c.jpg"], "current_category": "Brot"},
    )
    imgs = re.findall(r"<img[^>]*data-cat-slide[^>]*>", html)
    assert len(imgs) == 3
    assert "aria-hidden" not in imgs[0] and " inert" not in imgs[0]
    assert all('aria-hidden="true"' in t and " inert" in t for t in imgs[1:]), imgs


#: кольцо фокуса точки — внутри кнопки (не выходит за «таблетку», видно на светлом фото)
DOT_RING = (
    "focus-visible:outline-none",
    "focus-visible:ring-2",
    "focus-visible:ring-inset",
    "focus-visible:ring-white",
)


def test_22a_review_focus_is_kept_and_visible():
    """Ревью 22a: уход мыши не листает слайд с фокусом внутри (фокус не уходит в `inert`);
    фокус ушёл наружу — автоход снова (пауза посетителя держится); кольца фокуса видны."""
    script = _read("storefront/sections/_banner_slider_script.html")
    start = script[script.index("function start()") :].split("\n", 1)[0]
    assert "s.contains(document.activeElement)" in start and "!paused" in start
    assert "addEventListener('focusout'" in script and "s.contains(e.relatedTarget)" in script
    controls = _read("storefront/sections/_banner_slider_controls.html")
    dot = re.search(r"<button[^>]*data-hero-dot\b[^>]*>", controls).group(0)
    assert all(c in dot for c in DOT_RING) and "outline-offset" not in dot, dot
    for attr in ("data-hero-toggle", "data-hero-prev", "data-hero-next"):
        tag = re.search(rf"<button[^>]*{attr}\b[^>]*>", controls).group(0)
        # белая обводка снаружи + тёмное кольцо вплотную — видно на любом фоне
        assert "focus-visible:outline-white" in tag and "focus-visible:ring-black/70" in tag, attr
        assert "outline-indigo-600" not in tag, attr
    head = _read("storefront/_category_header.html")
    cat_dot = re.search(r"<button[^>]*data-cat-dot[^>]*>", head).group(0)
    assert all(c in cat_dot for c in DOT_RING), cat_dot


def test_22b_banner_fades_respect_reduced_motion():
    for rel in ("storefront/sections/_hero_slider.html", "storefront/sections/_block_banner.html"):
        matches = list(re.finditer(r"transition-opacity", _read(rel)))
        assert matches, f"{rel}: фейда нет — замок не холостой (ревью P0, MEDIUM)"
        for m in matches:
            line = _read(rel)[max(0, m.start() - 300) : m.end() + 80]
            assert "motion-reduce:transition-none" in line, rel


BANNERS = ("storefront/sections/_hero_slider.html", "storefront/sections/_block_banner.html")


def test_22b_inactive_slides_hidden_without_js():
    """Ревью 22a: без скрипта слайды 2..n скрыты только `opacity-0` — их ссылки фокусируются и
    читаются; на сервере `aria-hidden`+`inert`, `show()` переключает оба (как шапка категории)."""
    for rel in BANNERS:
        assert '{% if not forloop.first %} aria-hidden="true" inert{% endif %}' in _read(rel), rel
    html = _render("hero-3-plain")
    slides = re.findall(r"<div[^>]*data-hero-slide\b[^>]*>", html)
    assert len(slides) == 3
    assert "aria-hidden" not in slides[0] and " inert" not in slides[0]
    assert all('aria-hidden="true"' in t and " inert" in t for t in slides[1:]), slides
    script = _read("storefront/sections/_banner_slider_script.html")
    show = script[script.index("function show(n)") : script.index("dots.forEach")]
    assert "toggleAttribute('inert'" in show
    assert (
        "removeAttribute('aria-hidden')" in show and "setAttribute('aria-hidden', 'true')" in show
    )


#: §11 №11 + ревью 22b (H1, H2, M4): полоса под ЛЮБЫМ белым текстом (вуаль black/45 на светлом
#: фото — ~3,4:1), black/60; под тёмным текстом — white/75, кроме вуали «hell» (там уже светло)
STRIP = (
    "{% if h.tone != 'dark' %} rounded-2xl bg-black/60"
    "{% elif h.overlay != 'light' %} rounded-2xl bg-white/75{% endif %}"
)
PARA = "{% if h.tone == 'dark' %}text-gray-900{% else %}text-white drop-shadow{% endif %}"


def test_22b_banner_text_gets_a_contrast_strip():
    for rel, n in (("_hero_slider.html", 1), ("_block_banner.html", 2)):
        src = _read(f"storefront/sections/{rel}")
        assert src.count(STRIP) == n and src.count(PARA) == n, rel
        assert "text-white/90" not in src and "bg-black/55" not in src, rel
    html = _render("hero-3-plain")
    boxes = re.findall(r'<div class="relative z-\[2\][^"]*"', html)
    assert len(boxes) == 3
    # «Herbst»: вуаль по умолчанию + белый; «Winter»: «kein» + белый; «Frühling»: «hell» + тёмный
    assert ["bg-black/60" in b for b in boxes] == [True, True, False], boxes
    assert not any("bg-white/75" in b for b in boxes), boxes
    assert "text-white drop-shadow" in html and "text-gray-900" in html


def _autoplay():
    js = _read("storefront/_slider_script.html")
    return js[js.index("function autoplay(") : js.index("function init()")]


def test_22b_strip_pause_button_is_built_by_js_only_when_autoplay_runs():
    """Лента: кнопку паузы создаёт JS в `autoplay()` после проверок `data-sf-speed` и `reduce`
    (серверная разметка и эталоны `sf-slider` не меняются, Л9); видна без наведения
    (не `sf-slider-arrow`), первой в порядке фокуса (ревью M1: перед лентой); ручная навигация —
    стрелки, точка, ←/→, касание — ставит паузу (§11 №9), «fortsetzen» снимает обе паузы,
    `visibilitychange` паузу посетителя не снимает."""
    js = _autoplay()
    build = js.index('createElement("button")')
    assert js.index("data-sf-speed") < build and js.index("prefers-reduced-motion") < build
    assert "sf-slider-pause" in js and "sf-slider-arrow" not in js
    assert "wrap.insertBefore(btn, strip)" in js
    assert 'wrap.classList.add("sf-slider-has-pause")' in js
    assert "Automatisches Blättern anhalten" in js and "Automatisches Blättern fortsetzen" in js
    assert "aria-pressed" not in js  # имя меняется вместе с действием — без двойного состояния
    for el in ("prev", "next"):
        assert f'{el}.addEventListener("click", hold)' in js, el
    # точка — только по кнопке точки, не по пустому месту ряда (ревью L)
    assert 'if (e.target.closest(".sf-slider-dot")) hold();' in js
    assert 'e.key === "ArrowRight" || e.key === "ArrowLeft"' in js  # ←/→ — ручная навигация
    assert 'strip.addEventListener("touchstart", hold' in js
    assert '"touchstart"].forEach' not in js  # касание больше не «вечная» скрытая пауза
    assert "held = false; paused = false;" in js  # «fortsetzen» действительно возобновляет
    assert "Math.min(12, Math.max(4," in js  # интервал зажат, как у баннера (ревью L3)
    step = js[js.index("function step()") : js.index("function start()")]
    assert "!strip.isConnected" in step and 'removeEventListener("visibilitychange", onVis)' in step
    assert 'document.addEventListener("visibilitychange", onVis)' in js
    vis = js[js.index("function onVis()") :].split("\n", 1)[0]
    assert "held" in vis
    assert "next.click()" not in js  # шаг автохода не изображает клик посетителя


def test_22b_play_pause_glyphs_use_text_presentation():
    """Ревью L1: ▶ без U+FE0E на части систем рисуется цветным эмодзи — в обоих скриптах."""
    for rel in ("storefront/_slider_script.html", "storefront/sections/_banner_slider_script.html"):
        src = _read(rel)
        assert "\\u25B6\\uFE0E" in src and "\\u275A\\uFE0E\\u275A\\uFE0E" in src, rel
        assert not re.search(r"\\u25B6(?!\\uFE0E)", src), rel


def test_22b_strip_dots_and_pause_contrast():
    css = (ROOT / "static" / "src" / "app.css").read_text(encoding="utf-8")
    assert (
        '.sf-slider-dot::before { content: ""; width: .5rem; height: .5rem; border-radius: 9999px;'
        " background: #6b7280; }"
    ) in css
    # активная — пилюля с тёмным контуром (форма и контур, не только цвет `--accent`, ревью M3)
    assert (
        ".sf-slider-dot.is-on::before { width: 1rem; background: var(--accent, #111827);"
        " box-shadow: 0 0 0 1px #111827; }"
    ) in css
    assert ".dark .sf-slider-dot.is-on::before { box-shadow: 0 0 0 1px #f9fafb; }" in css
    # фокус — двойное кольцо (белое + тёмное), как у `[data-cat-dot]`, не акцентом
    ring = "outline: 2px solid #fff; outline-offset: 0; box-shadow: 0 0 0 4px rgba(0,0,0,.55); }"
    assert f".sf-slider-dot:focus-visible, .sf-slider-pause:focus-visible {{ {ring}" in css
    # кнопка паузы не наезжает на первую точку на 320 px (ревью M2)
    assert ".sf-slider-has-pause .sf-slider-dots { padding-inline: 2rem; }" in css
    assert ".dark .sf-slider-dot:not(.is-on)::before { background: #9ca3af; }" in css
    pause = re.search(r"\.sf-slider-pause \{[^}]*\}", css).group(0)
    assert "width: 1.5rem" in pause and "height: 1.5rem" in pause
    assert ".sf-slider-single .sf-slider-pause" in css
    assert "[data-cover-dot]" not in css  # обложка с 22a — на общем слайдере


AMBER = re.compile(r"\b(?:text|bg)-amber-(?:500|600)\b")


def _amber_hits():
    hits = []
    for p in _storefront_files():
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if AMBER.search(line):
                hits.append(f"{p.relative_to(TPL)}:{n}")
    return hits


def test_22c_no_low_contrast_amber_in_storefront():
    assert _amber_hits() == []


C1_FILES = (
    "storefront/event_detail.html",
    "storefront/_detail_buybar.html",
    "storefront/_event_card.html",
    "storefront/sections/_hero_tiles.html",
    "storefront/sections/_hero_widget.html",
    "storefront/cart.html",
    "storefront/_stay_calendar.html",
)


def test_22c1_amber_in_slice_files_is_700():
    """22c1: файлы среза без amber-500/600; белый текст на янтаре — только на amber-700."""
    for rel in C1_FILES:
        text = _read(rel)
        assert not AMBER.search(text), rel
        for line in text.splitlines():
            if re.search(r"\bbg-amber-\d+\b", line) and "text-white" in line:
                assert re.search(r"\bbg-amber-700\b", line), f"{rel}: {line.strip()}"
            assert "hover:bg-amber-700" not in line, f"{rel}: hover должен быть amber-800"


def test_22c1_stay_calendar_scarcity_label_is_amber_800():
    """Ревью 22c1 M1: «noch N» (9px) лежит и на выбранном диапазоне bg-emerald-100 —
    amber-700 там 4,43:1, нужен amber-800 (≥ 4,5:1, WCAG 1.4.3)."""
    text = _read("storefront/_stay_calendar.html")
    assert "text-[9px] text-amber-800" in text


C3_FILES = (
    "storefront/reviews.html",
    "storefront/sections/_trust.html",
    "storefront/sections/_reviews.html",
    "storefront/sections/_testimonials.html",
)


# 26j (стопка 26): отзывы стоят на кремовом фоне Look (`#f6f2e7`), там amber-700 — 4,49:1;
# звёзды и средняя в файлах отзывов подняты до amber-800 (в тёмной теме .text-amber-800 -> #fde68a)
STARS_800 = {
    "storefront/reviews.html",
    "storefront/sections/_reviews.html",
    "storefront/_review_card.html",
}


def _star_shade(rel):
    return "text-amber-800" if rel in STARS_800 else "text-amber-700"


def test_22c3_rating_stars_in_slice_files_are_amber_700():
    """22c3: звёзды рейтинга — графика с информацией (WCAG 1.4.11, >= 3:1): amber-700
    (5,0:1 на белом, 3,5:1 на тёмной карточке; в тёмной теме .text-amber-700 -> #fcd34d);
    26j: файлы отзывов (STARS_800) — amber-800, amber-700 там больше нет."""
    for rel in C3_FILES:
        text = _read(rel)
        shade = _star_shade(rel)
        assert not AMBER.search(text), rel
        assert shade in text, rel
        if rel in STARS_800:
            assert "text-amber-700" not in text, rel
        for line in text.splitlines():
            if 'aria-label="{{ r.rating }}/5"' in line:
                assert shade in line, f"{rel}: {line.strip()}"


C4_FILES = (
    "storefront/stay_detail.html",
    "storefront/product_detail.html",
    "storefront/category/_hero_product.html",
    "storefront/_review_card.html",
    "storefront/_product_reviews.html",
    "storefront/_entity_reviews.html",
    "storefront/_event_thematic.html",
    "storefront/_product_card.html",
)


def test_22c4_rating_stars_in_slice_files_are_amber_700():
    """22c4: звёзды рейтинга в детальных страницах — amber-700 (WCAG 1.4.11, §11 №3);
    26j: карточка отзыва — amber-800."""
    for rel in C4_FILES:
        text = _read(rel)
        assert not AMBER.search(text), rel
        assert _star_shade(rel) in text, rel


# ревью 22c3 (MEDIUM): строка со звездой — любой «★» или `.stars` (в т.ч. `{{ t.stars|stars }}`,
# `★ {{ rating.0 }}`); жёлтый оттенок — и amber, и yellow
STAR_LINE = re.compile(r"★|\.stars\b")
TEXT_AMBER = re.compile(r"(?<![\w-])text-(?:amber|yellow)-(\d+)")


def test_22c_every_star_line_on_storefront_is_amber_700():
    """22c3/22c4 (ревью): построчно — каждая строка витрины со звездой рейтинга и янтарным
    текстом несёт text-amber-700; бейджи `bg-amber-400 text-amber-950` (тёмный на светлом) — ок.
    26j: в файлах отзывов (STARS_800) — только amber-800."""
    bad = []
    for path in sorted((TPL / "storefront").rglob("*.html")):
        rel = f"storefront/{path.relative_to(TPL / 'storefront').as_posix()}"
        want = {"800"} if rel in STARS_800 else {"700"}
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not STAR_LINE.search(line):
                continue
            shades = set(TEXT_AMBER.findall(line)) - {"950"}
            if shades and shades != want:
                bad.append(f"{path.relative_to(TPL)}:{n}")
    assert not bad, bad


def test_22c2_footer_has_no_gray_400():
    """Ревью 22c2 (LOW): весь `<footer>` целиком; бледнее gray-500 — и 300, и 400."""
    base = _read("storefront/_base.html")
    footer = base[base.index("<footer") : base.index("</footer>")]
    pale = re.compile(r"(?<![\w-])text-gray-[34]00")
    assert not pale.search(footer)
    assert not pale.search(_read("storefront/_social_icons.html"))


def test_22d_reduced_motion_block_and_finite_ping():
    css = (ROOT / "static/src/app.css").read_text(encoding="utf-8")
    m = re.search(r"@media \(prefers-reduced-motion: reduce\)\s*\{(.*?)\n\}", css, re.S)
    block = m.group(1) if m else ""
    assert "transition-duration" in block and "scroll-behavior" in block
    # animate-spin не останавливаем (Л5): исключение после общего правила `*`
    assert re.search(r"\.animate-spin\s*\{[^}]*animation-iteration-count:\s*infinite", block)
    assert block.index(".animate-spin") > block.index("*, *::before")
    assert "animate-ping" not in _read("storefront/_presence_fab.html")
    call = re.compile(r"scroll(?:IntoView|To|By)\(")
    calm = re.compile(r"matchMedia|prefers-reduced-motion|reduce|calm", re.I)
    files = list(_storefront_files()) + sorted((ROOT / "static/js").rglob("*.js"))
    for p in files:
        lines = p.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            if call.search(line) and "smooth" in line:
                ctx = "\n".join(lines[max(0, i - 6) : i + 4])
                assert calm.search(ctx), f"{p.relative_to(ROOT)}:{i + 1}: {line.strip()}"


SMALL_LINKS = (
    ("storefront/_fulfillment_choice.html", 72),
    ("storefront/lookbook.html", 35),
    ("storefront/wishlist.html", 30),
    ("storefront/wishlist.html", 76),
    ("storefront/menu/_panel_columns.html", 15),
    ("storefront/products.html", 147),
    ("storefront/finder.html", 43),
    ("storefront/termin_manage.html", 32),
    ("storefront/booking_index.html", 39),
    ("storefront/sections/_cta.html", 19),
    ("storefront/menu/_panel_mega.html", 35),
)


def test_small_link_lines_still_point_at_links():
    """Сверка до среза: строки §3 — ссылки (сдвиг строк срезом ловит замок 22e)."""
    for rel, n in SMALL_LINKS:
        assert "<a " in _read(rel).splitlines()[n - 1], (rel, n)


def _assert_24px(links):
    for rel, n in links:
        line = _read(rel).splitlines()[n - 1]
        assert "min-h-[24px]" in line and re.search(r"\binline-(?:flex|block)\b", line), (rel, n)


def test_22e1_standalone_links_are_24px():
    _assert_24px(SMALL_LINKS[:6])


def test_22e2_standalone_links_are_24px():
    _assert_24px(SMALL_LINKS[6:])


def test_22e_standalone_links_are_24px():
    _assert_24px(SMALL_LINKS)


#: вне стопки, roadmap 22-anfrage-star (пара «*» + sr-only в анкете верна)
OUT_OF_STACK_STAR = ("storefront/_anfrage_form.html",)
BARE_STAR = re.compile(r" \*(?:\{% endif %\})?</(?:label|span)>|text-red-500\">\*</span>")


def test_22f_required_marks_go_through_one_include():
    bare = [
        f"{p.relative_to(TPL)}:{n}"
        for p in _storefront_files()
        if str(p.relative_to(TPL)) not in OUT_OF_STACK_STAR
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if BARE_STAR.search(line)
    ]
    assert bare == []
    assert (SF / "_required_mark.html").exists()


def test_22g_cabinet_hauptliste_and_menu_tabs():
    schema = _read("tenant/site_schema.html")
    assert "Die Hauptliste lässt sich nicht ausblenden oder entfernen." not in schema
    assert "Lässt sich nicht ausblenden oder entfernen." in schema
    menu = _read("tenant/site_menu.html")
    # 22g: у полосы вкладок нет `<noscript>` (без JS вкладки — ссылки); 28f кладёт подсказку в форму редактора
    assert "<noscript>" not in menu[: menu.index('<form method="post" id="menu-form">')]
    assert "ArrowRight" in menu and "Home" in menu and "End" in menu


F1_FILES = (
    "storefront/gift_voucher.html",
    "storefront/sections/_block_rueckruf.html",
    "storefront/stay_checkin.html",
    "storefront/_booking_slots_box.html",
    "storefront/cart.html",
)


def test_22f1_marks_go_through_include_and_legend_where_many():
    """22f1 (§11 №10): «*» — только include, без дубля «(Pflichtfeld)» для диктора; легенда там, где полей > 1."""
    mark = _read("storefront/_required_mark.html")
    assert 'aria-hidden="true"' in mark and "sr-only" not in mark and "Pflichtfeld" not in mark
    assert "Mit * markierte Felder sind Pflichtfelder." in _read("storefront/_required_legend.html")
    for rel in F1_FILES:
        text = _read(rel)
        assert "_required_mark.html" in text, rel
        assert "(Pflichtfeld)" not in text and 'trans "Pflichtfeld"' not in text, rel
        assert not any(BARE_STAR.search(line) for line in text.splitlines()), rel
        assert "_required_legend.html" in text, rel


# --- 22f1, ревью: рендерный замок «число звёздочек == число обязательных полей» ---------------
STAR = re.compile(r'aria-hidden="true">\*<')
FIELD_TAG = re.compile(r"<(?:input|select|textarea)\b[^>]*>")


def _marked(form_html):
    """(отмеченных «*», полей с required/aria-required)."""
    stars = len(STAR.findall(form_html))
    required = sum(
        1
        for tag in FIELD_TAG.findall(form_html)
        if re.search(r'\srequired\b|aria-required="true"', tag) and 'type="hidden"' not in tag
    )
    return stars, required


def _check_marks(form_html):
    stars, required = _marked(form_html)
    assert stars == required, (stars, required)
    assert ("data-required-legend" in form_html) == (stars > 1), stars
    if "data-required-legend" in form_html:
        assert form_html.index("data-required-legend") < form_html.index('aria-hidden="true">*<')


@pytest.mark.parametrize("terms", [True, False])
def test_22f1_slots_box_marks_match_required_fields(terms):
    html = render_to_string(
        "storefront/_booking_slots_box.html",
        {
            "selected": ("2026-12-10T10:00:00", "2026-12-10T11:00:00"),
            "resource": SimpleNamespace(pk=1),
            "book_url": "/x/",
            "no_show_terms": terms,
            "day": "2026-12-10",
            "party": 2,
        },
    )
    start = html.index("<form")
    _check_marks(html[start : html.index("</form>", start)])


CART_CASES = {
    "plain": {},
    "email-req": {"mode": {"email": "req"}},
    "all-optional": {"mode": {"email": "opt", "phone": "opt", "note": "opt"}, "custom": []},
    "custom-req": {"mode": {"email": "opt", "phone": "opt", "note": "opt"}},
    "table-note-and-custom": {"mode": {"note": "req"}, "table": "7"},
    "table-custom-only": {"table": "7", "mode": {"note": "opt"}},
}


@pytest.mark.django_db
@pytest.mark.parametrize("case", sorted(CART_CASES))
def test_22f1_cart_marks_match_required_fields(case, settings):
    from apps.orders.tests import test_fb33_m2i34_checkout as m

    settings.ROOT_URLCONF = "config.urls_tenant"
    spec = dict(CART_CASES[case])
    table = spec.pop("table", "")
    cfg = {} if case == "plain" else m._ff(spec.get("mode"), custom=spec.get("custom", m.QUESTIONS))
    html = m._cart(m._tenant(cfg), {"table": table} if table else None)
    _check_marks(m._checkout_form(html))


@pytest.mark.django_db
def test_22f1_cart_abholzeit_counts_toward_legend(settings):
    from apps.orders.tests import test_fb33_m2i34_checkout as m
    from apps.orders.tests.test_pickup_slots import _tenant as pickup_tenant

    settings.ROOT_URLCONF = "config.urls_tenant"
    form = m._checkout_form(m._cart(pickup_tenant()))
    assert 'for="id_pickup_slot"' in form
    _check_marks(form)
    assert form.index("data-required-legend") < form.index('id="pickup-slot"')


def test_22f1_anfrage_form_is_outside_the_stack_scan():
    assert "storefront/_anfrage_form.html" in OUT_OF_STACK_STAR  # roadmap 22-anfrage-star


def test_22f1_amount_and_checkin_confirm_are_marked():
    voucher = _read("storefront/gift_voucher.html")
    label = voucher[voucher.index('for="id_amount"') :]
    assert "_required_mark.html" in label[: label.index("</label>")]
    checkin = _read("storefront/stay_checkin.html")
    confirm = checkin[checkin.index('name="confirm"') :]
    assert "_required_mark.html" in confirm[: confirm.index("</label>")]


F2_FILES = (
    "storefront/_message_form.html",
    "storefront/withdrawal_form.html",
    "storefront/newsletter.html",
    "storefront/_buybox_contact_fields.html",
    "storefront/_pickup_slot_choice.html",
    "storefront/sections/_anfrage.html",
    "storefront/_combo_groups.html",
    "storefront/_modifier_group.html",
)


def test_22f2_files_use_include_and_pickup_is_aria_required():
    for rel in F2_FILES:
        text = _read(rel)
        assert "_required_mark.html" in text, rel
        assert not any(BARE_STAR.search(line) for line in text.splitlines()), rel
    pickup = _read("storefront/_pickup_slot_choice.html")
    assert 'aria-required="true"' in pickup
    assert not re.search(r"<select[^>]*\srequired\b", pickup)  # X6-6: required не добавлять
    assert "_required_legend.html" in _read("storefront/withdrawal_form.html")
    assert "_required_legend.html" in _read("storefront/_buybox_contact_fields.html")


# --- 22f2, ревью: fieldset/legend у групп, «*» в полосе, Abholzeit без слотов, единственный «*» ---
def test_22f2_group_is_fieldset_with_legend_and_min_hint():
    def group(**kw):
        base = dict(
            pk=1, name_localized="Sauce", label_localized="Sauce", included=False, max_select=1
        )
        return SimpleNamespace(**{**base, "active_options": [], "options_active": [], **kw})

    cases = {
        "single": dict(is_required=True, is_multi=False, min_select=1),
        "multi": dict(is_required=True, is_multi=True, min_select=2, max_select=3),
    }
    for key, kw in cases.items():
        mod = render_to_string(
            "storefront/_modifier_group.html",
            {"g": group(display_style="", **kw), "product": SimpleNamespace(currency="EUR")},
        )
        assert "<fieldset" in mod and "<legend" in mod, key
        combo = render_to_string(
            "storefront/_combo_groups.html",
            {
                "combo": SimpleNamespace(groups_active=[group(**kw)], currency="EUR"),
                "show_inputs": True,
            },
        )
        assert "<fieldset" in combo and "<legend" in combo, key
        assert ('role="radiogroup"' in combo and 'aria-required="true"' in combo) == (
            key == "single"
        ), key
        assert ("mind. 2" in mod and "mind. 2" in combo) == (key == "multi"), key
    browse = render_to_string(
        "storefront/_combo_groups.html",
        {
            "combo": SimpleNamespace(
                groups_active=[group(is_required=True, is_multi=False, min_select=1)],
                currency="EUR",
            ),
            "show_inputs": False,
        },
    )
    assert "<fieldset" not in browse


def test_22f2_band_marks_all_required_fields_and_legend_is_recolorable():
    band = _read("storefront/sections/_anfrage.html")
    assert band.count("_required_mark.html") >= 7  # name, email, phone-extra, custom, event-поля
    assert "_required_legend.html" in band and "legend_cls" in band
    assert "legend_cls" in _read("storefront/_required_legend.html")


def test_22f2_pickup_without_days_has_no_star_and_no_count():
    html = render_to_string(
        "storefront/_pickup_slot_choice.html", {"pickup_slot_enabled": True, "pickup_slot_days": []}
    )
    assert not STAR.search(html) and "aria-required" not in html
    src = (Path(__file__).resolve().parents[2] / "orders" / "public_views.py").read_text(
        encoding="utf-8"
    )
    assert 'ctx.get("pickup_slot_days")' in src


def test_22f2_star_markup_lives_only_in_the_include():
    owners = [
        str(p.relative_to(TPL))
        for p in _storefront_files()
        if 'aria-hidden="true">*<' in p.read_text(encoding="utf-8")
    ]
    assert owners == ["storefront/_required_mark.html"]


def _css():
    return (ROOT / "static" / "src" / "app.css").read_text(encoding="utf-8")


def test_22s_storefront_summary_has_two_tone_focus_ring():
    """22s (стенд): у <summary> шапки/подвала витрины — двухцветное кольцо, не только браузерное."""
    css = _css()
    i = css.index("[data-sf-section] summary:focus-visible")
    rule = css[i : css.index("}", i)]
    assert "outline: 2px solid #111827" in rule and "box-shadow: 0 0 0 4px #fff" in rule


def test_22s_slider_dots_visible_in_forced_colors():
    """22s (стенд): в forced-colors метки точек — CanvasText, активная — Highlight (было 1:1)."""
    css = _css()
    i = css.index("@media (forced-colors: active) {\n  .sf-slider-dot::before")
    block = css[i : css.index("\n}\n", i)]
    for sel in (
        ".sf-slider-dot::before",
        ".dark .sf-slider-dot:not(.is-on)::before",  # ревью 22s M1: тёмная тема (0,3,1) перебивала
        "[data-hero-dot] > span",
        "[data-cat-dot] > span",
    ):
        assert sel in block, sel
    assert "forced-color-adjust: none" in block and "CanvasText" in block and "Highlight" in block

"""FB-33 стопка 24, волна A — витрина: a11y и работа без JS (24a…24e).

План — `docs/fb33-stack24-plan-2026-12-13.md` §1 (волна A), §3.1. Охраняемые эталоны
(`GUARD_DIGEST`: `golden_fb31p5`/`fb3016`/`fb31p3`) волна не переснимает, поэтому деталь тура и
секции FAQ получают своё правилом `static/src/app.css` по уже существующей разметке; замок держит
и исходник, и собранный `static/css/app.css`. Поведение (прокрутка к якорю, видимость кольца,
размеры целей) — стенд `scripts/fb33_s24a_stand.py`.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SF = ROOT / "templates" / "storefront"
CSS_SRC = ROOT / "static" / "src" / "app.css"
CSS_OUT = ROOT / "static" / "css" / "app.css"


def _css(path: Path) -> str:
    text = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
    return re.sub(r"\s+", "", text)


def _rule_bodies(css: str, selector: str) -> list[str]:
    """Тела правил, в списке селекторов которых есть `selector` (CSS без пробелов)."""
    out = []
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        if selector in m.group(1).split(","):
            out.append(m.group(2))
    return out


# ───────── 24a: якоря тура не уходят под липкую шапку (WCAG 2.4.11) ─────────


def test_24a_tour_anchors_have_scroll_margin():
    """`#termine` детали тура и `land-*` листинга туров — отступ прокрутки как у `#buchen` (6rem)."""
    for path in (CSS_SRC, CSS_OUT):
        css = _css(path)
        for sels in (("section#termine",), ('section[id^="land-"]', "section[id^=land-]")):
            bodies = [b for s in sels for b in _rule_bodies(css, s)]
            assert any("scroll-margin-top:6rem" in b for b in bodies), (path.name, sels)
    # разметка якорей прежняя (охраняемые эталоны деталей тура)
    assert '<section id="termine" class="mb-8">' in (SF / "tour_detail.html").read_text()
    assert 'id="land-{{ g.anchor }}"' in (SF / "tour_index.html").read_text()


# ───────── 24b: видимое кольцо фокуса у <summary> FAQ ─────────

FAQ_TEMPLATES = (
    SF / "sections" / "_faq.html",
    SF / "sections" / "_faq_own.html",
    SF / "sections" / "detail" / "_service_faq.html",
)


def test_24b_faq_summary_focus_ring():
    """Двухцветное кольцо (тёмный контур + белая подложка, как у Wegweiser) — прямо по списку FAQ,
    а не только через обёртку секции: FAQ без `data-sf-section` (превью, вставка) тоже с кольцом."""
    for path in (CSS_SRC, CSS_OUT):
        css = _css(path)
        for sel in (
            "[data-faq-list]summary:focus-visible",
            "[data-sf-section]summary:focus-visible",
        ):
            bodies = _rule_bodies(css, sel)
            assert bodies, (path.name, sel)
            body = bodies[0]
            assert "outline:2pxsolid#111827" in body, (path.name, sel)
            assert "box-shadow:0004px#fff" in body, (path.name, sel)


def test_24b_every_faq_summary_is_covered():
    """Каждый `<summary>` FAQ внутри `data-faq-list` или `data-sf-section` и без `outline-none`."""
    for path in FAQ_TEMPLATES:
        text = path.read_text(encoding="utf-8")
        assert "<summary" in text, path.name
        assert "data-faq-list" in text or "data-sf-section" in text, path.name
        assert "outline-none" not in text, path.name


# ───────── 24c: полоса «Anfrage» ─────────

ANFRAGE = SF / "sections" / "_anfrage.html"


def _band() -> str:
    text = ANFRAGE.read_text(encoding="utf-8")
    start = text.index("data-anfrage-band")
    return text[text.rfind("<section", 0, start) : text.index("</section>", start)]


def test_24c_band_background_caught_by_ink_rule():
    """Фон полосы без запасного цвета — его ловит правило DL-5 `_base.html` (`--accent-ink`);
    подписи наследуют чернила, а не жёсткий белый."""
    band = _band()
    assert 'style="background: var(--accent);"' in band
    assert "var(--accent, #" not in band
    assert not re.search(r"text-white/\d+", band), "подписи полосы — чернилами акцента"
    base = (SF / "_base.html").read_text(encoding="utf-8")
    assert '[style*="background: var(--accent)"]' in base


def test_24c_band_link_and_submit_readable_and_44px():
    """Ссылка и кнопка полосы: текст — `--accent-text` (≥ 4,5:1 на белом), цель ≥ 44 px, кольцо фокуса."""
    band = _band()
    assert "color: var(--accent-text, var(--accent));" in band
    assert "color: var(--accent" + ", #" not in band
    m = re.search(r'<button type="submit"[^>]*>', band)
    assert m, "кнопка полосы"
    btn = m.group(0)
    for cls in ("min-h-[44px]", "focus-visible:outline-2", "focus-visible:ring-4"):
        assert cls in btn, cls


def test_24c_accent_text_variable(rf):
    """`--accent-text` — `colors.readable_on_white(акцент)` из контекста витрины."""
    from apps.core import colors

    base = (SF / "_base.html").read_text(encoding="utf-8")
    assert "--accent-text: {{ storefront_accent_text" in base
    for accent in ("#a3e635", "#fbbf24", "#4f46e5"):
        text = colors.readable_on_white(accent)
        assert colors.contrast(text, "#ffffff") >= 4.5, accent
    ctx = (ROOT / "apps" / "core" / "context.py").read_text(encoding="utf-8")
    assert '"storefront_accent_text": ' in ctx


def test_24c_section_intro_contrast():
    """Вступление секции «Anfrage» — `text-gray-600` (на кремовом фоне Look gray-500 ≈ 4,2:1)."""
    text = ANFRAGE.read_text(encoding="utf-8")
    m = re.search(r'<p class="([^"]*)" data-edit="section_intros\.anfrage"', text)
    assert m
    assert "text-gray-600" in m.group(1).split()


# ───────── 24d: форма брони и листа ожидания события ─────────


def test_24d_event_contact_fields_labelled_and_capped():
    """Имя, e-mail, телефон — внутри `<label>` с подписью, с `autocomplete` и `maxlength`
    (S13-event-form сделан раньше; замок держит, разметку охраняют эталоны fb31p5)."""
    text = (SF / "event_detail.html").read_text(encoding="utf-8")
    want = {"name": ("name", "200"), "email": ("email", "254"), "phone": ("tel", "40")}
    for field, (auto, cap) in want.items():
        tags = re.findall(rf'<input autocomplete="{auto}"[^>]*name="{field}"[^>]*>', text)
        assert len(tags) == 2, field  # бронь и лист ожидания
        for tag in tags:
            assert f'maxlength="{cap}"' in tag, field
    for m in re.finditer(r'<input autocomplete="(?:name|email|tel)"', text):
        before = text[: m.start()]
        assert before.rfind("<label") > before.rfind("</label>"), "поле вне <label>"


def test_24d_required_contact_field_is_marked():
    """24d-required-mark: обязательные имя брони и e-mail листа ожидания несут «*» (правило 22f,
    одно обязательное поле в форме — без строки-легенды)."""
    text = (SF / "event_detail.html").read_text(encoding="utf-8")
    mark = '{% include "storefront/_required_mark.html" %}'
    for label in re.findall(r"<label[^>]*>(.*?)</label>", text, re.S):
        tag = re.search(r'<input autocomplete="(?:name|email)"[^>]*>', label)
        if tag and " required" in tag.group(0):
            assert mark in label, tag.group(0)
    assert text.count(mark) >= 2


# ───────── 24e: корзина ─────────

CART = SF / "cart.html"


def test_24e_cart_no_faint_gray():
    """Серые `text-gray-400/300` корзины — токены DL стопки 22 (`text-gray-600`/`500`)."""
    text = CART.read_text(encoding="utf-8")
    assert not re.search(r"text-gray-(300|400)\b", text)


def test_24e_cart_targets_44px():
    """✕, «Remove», «Apply» — цель ≥ 44 px."""
    text = CART.read_text(encoding="utf-8")
    # 24A-cart-names: у ✕ — имя позиции («Entfernen: …»), а не общее «Remove»
    removes = re.findall(r"<button[^>]*aria-label=\"[^\"]*Entfernen: [^>]*>", text)
    assert len(removes) == 2
    for tag in removes:
        assert "min-h-[44px]" in tag and "min-w-[44px]" in tag, tag
    for label in ("Remove", "Apply"):
        m = re.search(r"<button([^>]*)>\{% trans \"" + label + r"\" %\}</button>", text)
        assert m, label
        assert "min-h-[44px]" in m.group(1), label
    # 24e-guarded (сессия 24-C, слово владельца): «+ Add more» — 44 px и чернила `--accent-text`
    m = re.search(r'<a [^>]*>\+ \{% trans "Add more" %\}</a>', text)
    assert m and "min-h-[44px]" in m.group(0)
    assert "color: var(--accent-text, var(--accent))" in m.group(0)


def test_24e_cart_emoji_hidden():
    """Эмодзи-украшения корзины скрыты от скринридера."""
    text = CART.read_text(encoding="utf-8")
    for emoji in ("🪑", "🍔", "📍"):
        for m in re.finditer(emoji, text):
            head = text[max(0, m.start() - 40) : m.start()]
            assert head.endswith('<span aria-hidden="true">'), (emoji, head)
    # 24e-guarded: 🛒 пустой корзины
    assert '<div class="text-5xl mb-3" aria-hidden="true">🛒</div>' in text


def test_24e_cart_summary_cut_is_reported():
    """Обрезанный по потолку текст итога корзины — с пометкой `cap_note`, не молча (как `title_op`)."""
    from apps.core import detail_parts, site_schema
    from apps.tenants import siteconfig

    draft: dict = {}
    notes: list = []
    long_title = "A" * (detail_parts.CART_SUMMARY_MAX["title"] + 5)
    site_schema.cart_summary_op("cart", draft, "update", {"title": long_title}, notes)
    assert len(draft["csum"]["title"]) == detail_parts.CART_SUMMARY_MAX["title"]
    assert notes == [siteconfig.cap_note()]
    notes = []
    site_schema.cart_summary_op("cart", draft, "update", {"title": "  Kurz  "}, notes)
    assert notes == []


def test_24c_band_buttons_stay_white_in_dark_theme():
    """Ревью 24-A HIGH: `.dark .bg-white` красит кнопку полосы в #111827 — затемнённый акцент на нём
    < 3:1. Кнопка и ссылка полосы остаются белыми и в тёмной теме."""
    for path in (CSS_SRC, CSS_OUT):
        bodies = _rule_bodies(_css(path), ".dark[data-anfrage-band].bg-white")
        assert any("background-color:#fff" in b for b in bodies), path.name


def test_24c_accent_text_is_wired_to_readable_on_white():
    """Ревью 24-A M1: значение контекста — `readable_on_white(акцент)`, а не другой цвет."""
    from apps.core import colors, context

    for accent in ("#a3e635", "#fbbf24", "#4f46e5"):
        assert context._accent_text(accent) == colors.readable_on_white(accent)
    src = (ROOT / "apps" / "core" / "context.py").read_text(encoding="utf-8")
    assert '"storefront_accent_text": _accent_text(storefront_accent or "#4f46e5")' in src

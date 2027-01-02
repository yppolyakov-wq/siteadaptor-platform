"""FB-33 стопка 23, срез 23v (вне 27 срезов плана; решения владельца 2026-12-12, §11 №20).

План — `docs/fb33-stack23-plan-2026-12-09.md` §5 (23v). Три пункта roadmap:
* `23i2-contrast` — серое вступление страниц витрины `text-gray-500` на светлых фонах Look
  давало 4,2–4,49:1; все вступления — `text-gray-600` (≥ 6,5:1);
* `23i3-promo-head` — шапка «Titelbild» страницы акций: белый текст над фото без затемнения;
  между фото и текстом — слой `bg-gradient-to-t from-black/70` (только при фото, для глаз);
* `S23k-legal-note` — «Hinweis» итога корзины (текст бизнеса) стоит над «Subtotal»: между
  «inkl. MwSt.» и кнопкой § 312j BGB текста бизнеса нет; подсказка поля окна говорит,
  что туда не пишут цены и обязательные сведения.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from apps.core.tests.test_fb33_s23i1_intro import CLASS_ATTR, ROOT, _intro_paragraphs

LOCALES = ("de", "en", "tr", "ru", "uk")
HINT = "erscheint über der Zwischensumme – keine Preis- oder Pflichtangaben"
PO = Path(__file__).resolve().parents[3] / "locale"


# ───────────── 23i2-contrast ─────────────


def _intro_classes():
    for path in sorted(ROOT.rglob("*.html")):
        for attrs, _body in _intro_paragraphs(path.read_text(encoding="utf-8")):
            yield str(path.relative_to(ROOT)), CLASS_ATTR.search(attrs).group(1)


def test_no_intro_is_faint_grey():
    faint = [
        name for name, cls in _intro_classes() if re.search(r"(^|\s)text-gray-500(\s|\{|$)", cls)
    ]
    assert not faint, faint


def test_light_intros_are_gray_600():
    """Все вступления на фоне страницы — `text-gray-600`; шапка акций (белый на фото) и афиша
    «Spielplan» (`sp-intro`, основной цвет текста дизайна — темнее) — свои."""
    own = ("promo_page/_head.html", "spielplan/monat.html")
    light = [(n, c) for n, c in _intro_classes() if n not in own]
    assert len(light) == 20
    for name, cls in light:
        assert re.search(r"(^|\s)text-gray-600(\s|\{|$)", cls), (name, cls)


# ───────────── 23i3-promo-head ─────────────


def _head(photo):
    from django.template.loader import render_to_string

    return render_to_string(
        "storefront/promo_page/_head.html",
        {"promo_head_photo": photo, "promo_total": 2, "promo_group_count": 0},
    )


def test_promo_head_photo_has_dark_gradient_between_photo_and_text():
    html = _head("/media/hero.jpg")
    img = html.index("<img")
    shade = re.search(r"<div[^>]*data-promo-head-shade[^>]*>\s*</div>", html)
    assert shade, html
    tag = shade.group(0)
    assert "bg-gradient-to-t" in tag and "from-black/70" in tag and "absolute inset-0" in tag
    assert 'aria-hidden="true"' in tag
    assert img < shade.start() < html.index("<h1")


def test_promo_head_without_photo_has_no_gradient():
    assert "data-promo-head-shade" not in _head("")


# ───────────── S23k-legal-note ─────────────


@pytest.mark.django_db
def test_cart_note_sits_above_subtotal_not_between_vat_and_button(settings):
    from django.utils import translation

    from apps.core.tests.test_fb33_s23k import NOTE_KEY, TITLE_KEY, _cart

    body = _cart({TITLE_KEY: "Ihre Bestellung", NOTE_KEY: "Abholung ab 7 Uhr."}, settings)
    with translation.override("de"):  # подписи — как их видит сайт (с `.mo` и без)
        words = [
            translation.gettext(w)
            for w in ("Subtotal", "inkl. MwSt.", "Zahlungspflichtig bestellen")
        ]
    summary_start = body.index('<div id="order-summary"')
    note = body.index("data-cart-summary-note", summary_start)
    subtotal, vat, button = (body.index(w, summary_start) for w in words)
    assert body.index("data-cart-summary-title", summary_start) < note < subtotal
    assert "Abholung ab 7 Uhr." not in body[vat:button]


@pytest.mark.django_db
def test_window_hint_says_no_price_or_mandatory_info():
    from apps.core.tests.test_fb27_r2_draft import Browser
    from apps.core.tests.test_fb33_m3_window_before import _panel
    from apps.core.tests.test_fb33_s23k import _shop

    html = _panel(Browser(_shop()).get("?seite=cart&block=summary&tab=texte"))
    assert HINT in html
    assert "erscheint unter dem Betrag" not in html


@pytest.mark.parametrize("lang", LOCALES)
def test_hint_msgid_is_in_every_catalog(lang):
    import polib

    po = polib.pofile(str(PO / lang / "LC_MESSAGES" / "django.po"))
    entry = po.find(HINT)
    assert entry and entry.msgstr.strip(), lang
    assert po.find("erscheint unter dem Betrag") is None, lang


def test_promo_head_intro_is_full_white():
    """Ревью a11y 23v (MEDIUM): мелкое вступление шапки при длинном тексте уходит в светлую
    часть градиента — полностью белое (не `text-white/85`), ≥ 4,5:1."""
    from django.template.loader import render_to_string

    html = render_to_string(
        "storefront/promo_page/_head.html",
        {"storefront_page_titles": {"promos": {"intro": "Lang\nlang"}}, "promo_head_photo": "/h.jpg",
         "promo_total": 1, "promo_group_count": 0},
    )  # fmt: skip
    p = re.search(r'<p class="([^"]*whitespace-pre-line[^"]*)"', html)
    assert p and re.search(r"(^|\s)text-white(\s|$)", p.group(1)), html

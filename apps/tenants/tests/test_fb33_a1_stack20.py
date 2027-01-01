"""FB-33 стопка 20, срез A1: замки шаблонов витрины — роль сообщения об ошибке (S13-base-role),
«Pflichtfeld» у «Name *» в корзине (5.6), плавная прокрутка слайдера и prefers-reduced-motion
(8.12), подпись точки фото категории (9.3).

S13-base-role и 9.3 — рендером (дерево `apps/core/tests/dom.py`), 8.12 — по собранному
`static/css/app.css` (CSS `scroll-behavior` ленты наследует `scrollBy({behavior:"auto"})`) и по телу
`motion()` в скрипте слайдера; поведение в браузере — Playwright с `reduced_motion="reduce"`.
"""

import re
from pathlib import Path

from django.contrib.messages import constants
from django.contrib.messages.storage.base import Message
from django.template import Context, Template
from django.template.loader import render_to_string

from apps.core.tests.dom import parse

REPO = Path(__file__).resolve().parents[3]
ROOT = REPO / "templates"


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _messages_html(*messages) -> str:
    """Рендер ровно того цикла сообщений, что стоит в `storefront/_base.html`."""
    src = _src("storefront/_base.html")
    frag = re.search(r"\{% if messages %\}.*?\{% endfor %\}\s*\{% endif %\}", src, re.S).group(0)
    return Template(frag).render(Context({"messages": list(messages)}))


def test_base_error_message_has_alert_role():
    root = parse(
        _messages_html(
            Message(constants.ERROR, "Fehler-Text"),
            Message(constants.SUCCESS, "Erfolg-Text"),
            Message(constants.INFO, "Info-Text"),
        )
    )
    roles = {n.text: n.attrs.get("role") for n in root.find_all("div", role=True)}
    assert roles == {"Fehler-Text": "alert", "Erfolg-Text": "status", "Info-Text": "status"}


def test_cart_name_label_announces_required():
    src = _src("storefront/_checkout_fields.html")
    label = re.search(r'<label[^>]*for="id_name"[^>]*>(.*?)</label>', src, re.S).group(1)
    # 22f1: «*» — общий _required_mark (aria-hidden), вслух обязательность даёт атрибут required
    assert "_required_mark.html" in label and "sr-only" not in label
    assert re.search(r'<input[^>]*id="id_name"[^>]*\srequired', src)


def _strip_media(css: str, query: str) -> str:
    """CSS без блоков `@media <query>{…}` (скобки считаем — внутри вложенные правила)."""
    out, i, head = [], 0, f"@media {query}{{"
    while True:
        j = css.find(head, i)
        if j < 0:
            return "".join(out) + css[i:]
        out.append(css[i:j])
        depth, k = 0, j + len(head) - 1
        while True:
            depth += {"{": 1, "}": -1}.get(css[k], 0)
            k += 1
            if depth == 0:
                break
        i = k


def test_slider_strip_css_smooth_only_without_reduced_motion():
    """8.12: `scrollBy({behavior:"auto"})` берёт CSS `scroll-behavior` ленты — безусловный `smooth`
    у `.sf-slider-strip` при reduced-motion всё равно анимирует. `smooth` — только под
    `prefers-reduced-motion: no-preference`."""
    css = (REPO / "static" / "css" / "app.css").read_text(encoding="utf-8")
    assert ".sf-slider-strip" in css
    rest = _strip_media(css, "(prefers-reduced-motion:no-preference)")
    rules = re.findall(r"([^{}]*\.sf-slider-strip[^{}]*)\{([^{}]*)\}", rest)
    assert rules
    smooth = [sel for sel, body in rules if "scroll-behavior:smooth" in body.replace(" ", "")]
    assert not smooth, smooth
    kept = re.search(
        r"@media \(prefers-reduced-motion:no-preference\)\{[^@]*?\.sf-slider-strip\{"
        r"scroll-behavior:smooth\}",
        css,
    )
    assert kept, "плавность для тех, кто её не выключал, сохранена"


def _js_code(src: str) -> str:
    """Скрипт без `{% comment %}` и строчных `//`-комментариев."""
    src = re.sub(r"\{% comment %\}.*?\{% endcomment %\}", "", src, flags=re.S)
    return re.sub(r"^\s*//.*$", "", src, flags=re.M)


def test_slider_smooth_scroll_respects_reduced_motion():
    js = _js_code(_src("storefront/_slider_script.html"))
    body = re.search(r"function motion\(\) \{(.*?)\n  \}", js, re.S).group(1)
    assert 'matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"' in body
    assert '"instant"' not in js  # незнакомое значение в старых браузерах — TypeError
    calls = re.findall(r"\.scroll(?:By|To)\(\{[^}]*\}\)", js)
    assert calls and all("behavior: motion()" in c for c in calls), calls


def test_category_header_dot_label_is_photo_not_banner_slide():
    html = render_to_string(
        "storefront/_category_header.html",
        {"category_photos": ["/a.jpg", "/b.jpg", "/c.jpg"], "current_category": "Brot"},
    )
    labels = [n.attrs.get("aria-label") for n in parse(html).find_all("button", data_cat_dot=True)]
    assert labels == ["Bild 1 von 3", "Bild 2 von 3", "Bild 3 von 3"]  # FB-33 22a, §11 №4
    assert "Slide" not in html

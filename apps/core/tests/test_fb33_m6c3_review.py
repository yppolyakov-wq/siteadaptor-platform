"""FB-33 M6c3: замки ревью среза (django-reviewer UI, a11y-architect) — окно сброса, вопрос
«Gemeinsame Struktur bearbeiten», одна речь живой области, «nur hier» в описании строки, `lang`
имён объекта, мелочи окна сброса.

План `docs/fb33-m6-plan-2026-11-27.md` §9.2 (Y-1, Y-10, Y-16, Y-17), находки ревью сессии 18c.
JS-замки — подстроки `static/js/aufbau.js` (стенд поведения — следующая сессия).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from apps.core.tests.test_fb33_m6a2_support import full_rights, product
from apps.core.tests.test_fb33_m6c2_draft import (  # noqa: F401 — фикстуры
    Owner,
    _code,
    _german,
    _shared,
    _urlconf,
)
from apps.core.tests.test_fb33_m6c3_ui import _rowbox, _screen, _user, site  # noqa: F401

AUFBAU_JS = Path("static/js/aufbau.js")
APP_SRC = Path("static/src/app.css")
APP_CSS = Path("static/css/app.css")
OWN_PARTIAL = Path("templates/tenant/_schema_own.html")
RESET_PAGE = Path("templates/tenant/schema_reset.html")
RESET_TEXT = Path("templates/tenant/_schema_reset_text.html")
SCHEMA_PAGE = Path("templates/tenant/site_schema.html")

XF = pytest.mark.xfail(strict=True, reason="M6c3 ревью: правка ещё не сделана")


def _js() -> str:
    return AUFBAU_JS.read_text()


def _fn(name: str) -> str:
    js = _js()
    at = js.index(f"function {name}(")
    end = js.find("\n  }\n", at)
    top = js.find("\n}\n", at)
    if end < 0 or (0 <= top < end):
        end = top
    return js[at:end]


def _rule(css: str, selector: str) -> str:
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    return m.group(1) if m else ""


# HIGH-1 ───────────────────────────────────────────────────────────────────────────────────


@XF
def test_reset_dialog_body_scrolls_and_footer_sticks():
    """Y-17: `.ui-bwin` — flex/overflow:hidden; тело окна сброса прокручивается само, подвал
    с кнопками липкий, у тела запас снизу (фокус не под подвалом), правило есть в сборке."""
    src = APP_SRC.read_text()
    body = _rule(src, ".ui-bwin [data-schema-reset-box]")
    for need in ("flex: 1 1 auto", "min-height: 0", "overflow-y: auto", "scroll-padding-bottom"):
        assert need in body, need
    foot = _rule(src, ".ui-bwin [data-schema-reset-confirm]")
    assert "position: sticky" in foot and "bottom: 0" in foot and "background" in foot
    built = APP_CSS.read_text()
    assert "[data-schema-reset-box]" in built and "[data-schema-reset-confirm]" in built


# MEDIUM-2 ─────────────────────────────────────────────────────────────────────────────────


@XF
def test_shared_edit_question_is_delegated_not_inline():
    """Инлайн-`<script>` плашки после подмены (DOMParser) не выполняется — вопрос задаёт
    `aufbau.js` делегированно в момент клика; формы объекта (`_object_structure.html`) — свои."""
    assert "<script" not in OWN_PARTIAL.read_text()
    js = _js()
    at = js.index("[data-schema-own] [data-ps-leave]")
    chunk = js[at - 400 : at + 600]
    assert 'document.addEventListener("click"' in chunk
    assert 'window.confirm(link.getAttribute("data-ps-leave"))' in chunk
    assert "<script" in Path("templates/tenant/_object_structure.html").read_text()


# MEDIUM-3, 4, 5 ───────────────────────────────────────────────────────────────────────────


@XF
def test_relay_copy_without_window_speaks_say_once():
    """Правка без окна (★, «Wie», шторка): A2 из ответа — в речь, `role` у плашки снят."""
    fn = _fn("relayCopy")
    at = fn.index("if (!box)")
    branch = fn[at : at + 700]
    assert "[data-schema-say]" in branch and 'removeAttribute("role")' in branch
    assert "msgText(" in branch


@XF
def test_settled_speaks_only_say_without_hidden_glyph():
    fn = _fn("settled")
    assert "> :last-child" not in fn
    assert "[data-schema-messages] [data-schema-say]" in fn
    assert "[aria-hidden]" in fn
    assert "aufbauSay(" in fn, "одна точка речи (LOW-6)"


@XF
def test_aufbau_say_joins_texts_of_one_load():
    fn = _fn("aufbauSay")
    assert "aufbauSay.queue" in fn
    # одна загрузка — один текст; тот же текст дважды не повторяется
    assert "indexOf(text)" in fn


# MEDIUM-6 ─────────────────────────────────────────────────────────────────────────────────


@XF
def test_only_here_badge_inside_row_description(site, monkeypatch):  # noqa: F811
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    code = _code("product", product(name="Roggenbrot"))
    o.op(code, "add", block_type="text")
    draft = o.own(code)
    own = [r["id"] for r in draft["copy"]["rows"] if r.get("id") not in ("pb-a", "pb-b", None)]
    html = _screen(o, {"seite": code})
    hit = None
    for ref in own:
        box = _rowbox(html, ref)
        if "data-schema-only" in box:
            hit = (ref, box)
            break
    assert hit, "строка «nur hier» есть"
    ref, box = hit
    desc = re.search(rf'<span id="schema-desc-{re.escape(ref)}">(.*?)\n</span>', box, re.S)
    assert desc and "nur hier" in desc.group(1), box


# MEDIUM-7 ─────────────────────────────────────────────────────────────────────────────────


@XF
def test_object_name_lang_in_title_scope_and_reset():
    """`lang` имени объекта — по `names_lang` (ключ `own_plate.lang`, A3b): заголовок схемы,
    шапка окна, крошки и первая фраза сброса; в `<title>` атрибута нет."""
    page = SCHEMA_PAGE.read_text()
    h2 = re.search(r'<h2 id="schema-title".*?</h2>', page, re.S).group(0)
    assert "own_plate.lang" in h2
    scope = re.search(r"data-schema-scope>.*?</p>", page, re.S).group(0)
    assert "own_plate.lang" in scope
    crumbs = re.search(r"<nav .*?</nav>", RESET_PAGE.read_text(), re.S).group(0)
    assert "own_plate.lang" in crumbs
    assert "own_plate.lang" in RESET_TEXT.read_text()


# LOW-8 ────────────────────────────────────────────────────────────────────────────────────


@XF
def test_reset_dialog_low_findings():
    js = _js()
    at = js.index("FB-33 M6c3 (§9.2, Y-5")
    chunk = js[at : js.index("FB-33 M5c-5 (a11y A3)", at)]
    # (а) окно закрыли во время запроса — фокус всё равно на заголовок схемы
    settled = _fn("settled")
    assert "focusTitle()" in settled and "function focusTitle()" in chunk
    # (б) не-200 на GET окна — страница сброса без скриптов
    assert "err.status" in chunk and "location.assign(link.href)" in chunk
    # (в) POST прошёл, сбой отрисовки — не «nicht gespeichert», а перезагрузка
    assert "posted = true" in chunk and "if (posted)" in chunk
    # (г) таймаут POST — состояние неизвестно: перезагрузка показывает черновик
    assert '"AbortError"' in chunk
    # (е) кольцо фокуса у заголовка окна
    assert "focus-visible:ring-2" in chunk


@XF
def test_reset_link_haspopup_and_keep_fields():
    assert 'aria-haspopup="dialog"' in re.search(
        r"<a [^>]*data-schema-reset[^>]*>", OWN_PARTIAL.read_text()
    ).group(0)
    form = re.search(r"<form .*?</form>", RESET_PAGE.read_text(), re.S).group(0)
    assert '{% include "tenant/_schema_keep.html" with row_form=True %}' in form


@XF
def test_apply_speaks_relayed_on_refused_and_quiet():
    """Регрессия против прежнего `relay()`: заметки сервера звучат и при отказе и в тихом режиме."""
    js = _js()
    at = js.index("var relayed = relayCopy();")
    chunk = js[at : at + 6000]
    assert "if (relayed && (refused || quiet))" in chunk

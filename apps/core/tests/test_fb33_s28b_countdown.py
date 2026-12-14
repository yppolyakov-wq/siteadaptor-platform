"""FB-33 стопка 28, срез 28b: обратный отсчёт по WCAG 2.2.2 (`22-countdown`, решение владельца 4 — A).

План `docs/fb33-stack28-plan-2026-12-14.md` §1.1, §6:
- отсчёт не озвучивается каждую секунду: без `aria-live` и без `role="timer"`;
- одна кнопка «Zeitanzeige anhalten / fortsetzen» на страницу, вне ссылок — её выводит скрипт `_base.html`, если
  на странице есть `[data-cd]` или `[data-countdown]`; общий флаг `window.__sfCdPaused` читают оба тикера;
- `prefers-reduced-motion: reduce` — старт на паузе, секунды не показываются;
- без JS отсчёт показывает срок «bis 20.12. 18:00», скрипт заменяет;
- fetch-своп листинга: кнопка не дублируется (ищется по `[data-cd-pause]`), новые отсчёты на паузе
  дорисовываются один раз (`data-cd-done`).
Поведение в браузере — стенд `scripts/fb33_s28b_countdown_stand.py`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
TPL = ROOT / "templates" / "storefront"
BASE = TPL / "_base.html"
SEGMENTS = TPL / "_countdown_script.html"

#: Замки до кода (снимается коммитом 28b).
pytestmark = pytest.mark.xfail(strict=True, reason="28b: код ещё не написан")


def _scripts(path: Path) -> list[str]:
    return re.findall(r"<script\b[^>]*>(.*?)</script>", path.read_text(encoding="utf-8"), re.S)


def _base_countdown_script() -> str:
    return next(s for s in _scripts(BASE) if "[data-countdown]" in s)


def test_countdown_markup_has_no_live_region_or_timer_role():
    for path in (TPL / "_discount_display.html", TPL / "lists" / "_promo_composition.html"):
        text = path.read_text(encoding="utf-8")
        for tag in re.findall(r"<[^>]*data-countdown[^>]*>", text):
            assert "aria-live" not in tag and 'role="timer"' not in tag, (path.name, tag)


def test_both_tickers_read_one_shared_pause_flag():
    assert "window.__sfCdPaused" in _base_countdown_script()
    assert "window.__sfCdPaused" in "".join(_scripts(SEGMENTS))


def test_one_pause_button_per_page_from_base_script():
    js = _base_countdown_script()
    # одна кнопка: ищется по своему атрибуту перед созданием (своп листинга не дублирует)
    assert 'querySelector("[data-cd-pause]")' in js
    assert 'createElement("button")' in js and 'type = "button"' in js
    # кнопка — в начале <main>, вне ссылок карточек
    assert 'querySelector("main")' in js
    assert "aria-pressed" not in js
    # подписи — из перевода, не литералом в JS
    labels = re.search(r'<span id="sf-cd-labels"[^>]*>', BASE.read_text(encoding="utf-8"))
    assert labels
    assert "{% trans 'Zeitanzeige anhalten' %}" in labels.group(0)
    assert "{% trans 'Zeitanzeige fortsetzen' %}" in labels.group(0)


def test_reduced_motion_starts_paused_without_seconds():
    for js in (_base_countdown_script(), "".join(_scripts(SEGMENTS))):
        assert "prefers-reduced-motion: reduce" in js


def test_paused_ticker_paints_new_countdowns_once():
    for js in (_base_countdown_script(), "".join(_scripts(SEGMENTS))):
        assert "data-cd-done" in js


def test_no_js_countdown_shows_deadline_text():
    """Без JS в отсчёте — срок датой (msgid «bis %(date)s» уже в каталоге), «Ends in» видим только со скриптом."""
    for path in (TPL / "_discount_display.html", TPL / "lists" / "_promo_composition.html"):
        text = path.read_text(encoding="utf-8")
        spans = re.findall(r"<span[^>]*data-countdown[^>]*>(.*?)</span>", text, re.S)
        assert spans, path.name
        for body in spans:
            assert re.fullmatch(
                r'\{% blocktrans with date=\w+\.ends_at\|date:"d\.m\. H:i" %\}bis \{\{ date \}\}\{% endblocktrans %\}',
                body.strip(),
            ), (path.name, body)
    lead = (TPL / "_discount_display.html").read_text(encoding="utf-8")
    assert lead.count('<span data-cd-js hidden>{% trans "Ends in" %}</span>') == 2
    assert "[data-cd-js]" in _base_countdown_script()

"""FB-33 стопка 29, срез 29e: хвосты отсчёта 28b (`28b-a11y-low` (1)–(6), `28b-review-low` (1), (2), (4)).

План `docs/fb33-stack29-plan-2026-12-15.md` §1.4, §3 (вопросы 3, 7, 7б, 8), §6:
- подпись кнопки паузы называет отсчёты акций (новые msgid ниже якоря 29);
- пауза переживает переход — `sessionStorage` (недоступен — без памяти, отсчёт не ломается);
- после fetch-свопа без `[data-cd], [data-countdown]` кнопка прячется;
- reduced-motion — колонка «sec» сегментов скрыта; смена настройки на лету (`matchMedia` change) подхватывается;
- печать — кнопки нет (`@media print`);
- единицы при reduced-motion — с множественным числом (`Intl.PluralRules` + формы `ngettext` с сервера);
- срок без JS — с годом, только если год не текущий;
- на паузе истёкший отсчёт показывает «abgelaufen», новый срок (правка в Студии) перерисовывается.
Поведение в браузере — стенд ревью-сессии 29-DR.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from django.template import Context, Template
from django.utils import timezone, translation

ROOT = Path(__file__).resolve().parents[3]
TPL = ROOT / "templates" / "storefront"
BASE = TPL / "_base.html"
SEGMENTS = TPL / "_countdown_script.html"
DEADLINE_TEMPLATES = (
    TPL / "_discount_display.html",
    TPL / "lists" / "_promo_composition.html",
    TPL / "promotion_detail.html",
    TPL / "promo_group" / "_header.html",
)


def _scripts(path: Path) -> list[str]:
    return re.findall(r"<script\b[^>]*>(.*?)</script>", path.read_text(encoding="utf-8"), re.S)


def _base_js() -> str:
    return next(s for s in _scripts(BASE) if "[data-countdown]" in s)


def _seg_js() -> str:
    return "".join(_scripts(SEGMENTS))


def _labels() -> str:
    return re.search(r'<span id="sf-cd-labels"[^>]*>', BASE.read_text(encoding="utf-8")).group(0)


def test_pause_label_names_offer_countdowns():
    labels = _labels()
    assert "data-pause=\"{% trans 'Countdowns der Angebote anhalten' %}\"" in labels
    assert "data-resume=\"{% trans 'Countdowns der Angebote fortsetzen' %}\"" in labels


def test_pause_survives_navigation_via_session_storage():
    js = _base_js()
    assert 'sessionStorage.getItem("sf-cd-paused")' in js
    assert 'sessionStorage.setItem("sf-cd-paused"' in js
    # недоступное хранилище не роняет скрипт отсчёта
    assert js.count("try {") >= 2 and "catch" in js


def test_button_hides_when_swap_removed_all_countdowns():
    js = _base_js()
    assert re.search(r"\.hidden = !any", js), (
        "кнопка прячется, если отсчётов на странице не осталось"
    )


def test_reduced_motion_hides_seconds_column_and_follows_live_change():
    js = _base_js()
    assert "window.__sfCdReduce" in js
    # колонку «sec» сегментов прячет скрипт `_base.html`: текст `_countdown_script.html` вшит в 54 эталона
    assert re.search(r"s\.parentNode\.hidden = reduce", js), (
        "колонка «sec» скрыта при reduced-motion"
    )
    assert 'addEventListener("change"' in js and "addListener" in js


def test_segment_script_untouched():
    """Сегментный тикер не правим (54 эталона); общий флаг паузы он читает каждый тик."""
    seg = _seg_js()
    assert "var paused = window.__sfCdPaused;" in seg
    assert 'if (paused && box.hasAttribute("data-cd-done")) return;' in seg


def test_print_hides_pause_button():
    for css in (ROOT / "static" / "src" / "app.css", ROOT / "static" / "css" / "app.css"):
        text = css.read_text(encoding="utf-8")
        assert re.search(r"@media print\s*\{[^}]*\.sf-cd-pause\s*\{\s*display:\s*none", text), (
            css.name
        )


def test_paused_countdown_repaints_on_expiry_and_new_deadline():
    js = _base_js()
    # [data-countdown]: метка «нарисовано» хранит срок — новый срок (Студия) и истёкший перерисовываются
    assert 'setAttribute("data-cd-done", el.getAttribute("data-countdown"))' in js
    assert "end > Date.now()" in js
    # сегменты [data-cd]: на паузе новый или истёкший срок снимает метку — тикер сегментов перерисует раз
    assert 'getAttribute("data-cd-seen") !== iso' in js
    assert 'hasAttribute("data-cd-over")' in js
    assert 'box.removeAttribute("data-cd-done")' in js


def test_reduced_motion_units_use_plural_rules():
    js = _base_js()
    assert "Intl.PluralRules" in js
    assert 'getElementById("sf-cd-plural")' in js
    text = BASE.read_text(encoding="utf-8")
    assert '{% cd_plural_labels as cd_plural %}{{ cd_plural|json_script:"sf-cd-plural" }}' in text


def test_plural_labels_tag_gives_ngettext_forms_per_sample():
    with translation.override("de"):
        out = Template(
            "{% load countdown %}{% cd_plural_labels as p %}{{ p|json_script:'x' }}"
        ).render(Context())
    data = json.loads(re.search(r">(.*)</script>", out).group(1))
    assert data == {
        "d": {"1": "%(n)s Tag", "2": "%(n)s Tage", "5": "%(n)s Tage"},
        "h": {"1": "%(n)s Stunde", "2": "%(n)s Stunden", "5": "%(n)s Stunden"},
        "m": {"1": "%(n)s Minute", "2": "%(n)s Minuten", "5": "%(n)s Minuten"},
    }


def test_no_js_deadline_shows_year_only_when_not_current(monkeypatch):
    tz = timezone.get_current_timezone()
    monkeypatch.setattr(timezone, "now", lambda: datetime(2026, 12, 17, 10, 0, tzinfo=tz))
    tpl = Template("{% load countdown %}{{ d|cd_deadline }}")
    assert tpl.render(Context({"d": datetime(2026, 12, 20, 18, 0, tzinfo=tz)})) == "20.12. 18:00"
    assert tpl.render(Context({"d": datetime(2027, 1, 3, 9, 30, tzinfo=tz)})) == "03.01.2027 09:30"
    assert tpl.render(Context({"d": None})) == ""


def test_deadline_templates_use_the_filter():
    for path in DEADLINE_TEMPLATES:
        text = path.read_text(encoding="utf-8")
        assert 'ends_at|date:"d.m. H:i"' not in text, path.name
        assert "|cd_deadline %}bis {{ date }}" in text, path.name

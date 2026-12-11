"""FB-33 стопка 23, срез 23l (3.8, ответ владельца №5: B; ловушка Л3).

Подсказка общего хоста детали («Jede … zeigt ihre eigenen Fragen.») ведёт ссылками на формы
объектов. Раньше `object_faq._links` резал общий список до восьми: на `event_detail` (события и
туры) восемь событий вытесняли все туры, а девятый объект пропадал без следа. Теперь выборка по
каждому виду ограничена именованным потолком, первые восемь ссылок берутся по видам поровну,
остальные — в `<details>` «Alle N zeigen» (без JS); `<summary>` вне списка, цель 44 px.
"""

from __future__ import annotations

import pathlib
import re
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string
from django.utils import translation

from apps.core import object_faq


class _Rows(list):
    """Подмена выборки модели: `order_by` и срез, срез запоминается."""

    sliced: list = []

    def all(self):
        return self

    def order_by(self, *a):
        return self

    def __getitem__(self, key):
        if isinstance(key, slice):
            _Rows.sliced.append(key.stop)
            return list(self)[key]
        return list.__getitem__(self, key)


def _fake(monkeypatch, counts):
    rows = {
        kind: _Rows(SimpleNamespace(pk=i, name=f"{kind}-{i}") for i in range(n))
        for kind, n in counts.items()
    }
    _Rows.sliced = []
    monkeypatch.setattr(object_faq, "model", lambda kind: SimpleNamespace(objects=rows[kind]))
    monkeypatch.setattr(object_faq, "_allowed", lambda user, kind: True)
    monkeypatch.setattr(object_faq, "items", lambda obj, kind: [])
    monkeypatch.setattr(object_faq, "display_name", lambda obj: obj.name)
    monkeypatch.setattr(
        "django.urls.reverse",
        lambda name, args=(): f"/edit/{name}/{args[0]}/" if args else f"/list/{name}/",
    )


def test_second_kind_is_not_crowded_out(monkeypatch):
    _fake(monkeypatch, {"event": 12, "tour": 2})
    links = object_faq._links("event_detail", user=object())
    labels = [link["label"] for link in links]
    shown = labels[: object_faq.LINKS_SHOWN]
    assert "tour-0" in shown and "tour-1" in shown, shown
    assert len(labels) == 14 and len(set(labels)) == 14


def test_fetch_per_kind_is_capped_by_a_named_constant(monkeypatch):
    big = object_faq.LINKS_PER_KIND + 5
    _fake(monkeypatch, {"event": big, "tour": 1})
    links = object_faq._links("event_detail", user=object())
    # №16: на один объект больше потолка — узнать, что вид переполнен; в ссылки он не идёт
    assert _Rows.sliced and max(_Rows.sliced) == object_faq.LINKS_PER_KIND + 1
    assert len(links) == object_faq.LINKS_PER_KIND + 1


def _render(n, full=(), lang="de"):
    links = [{"label": f"Objekt {i}", "url": f"/e/{i}/", "count": 0} for i in range(n)]
    faq = {"links": links, "links_full": list(full)}
    with translation.override(lang):
        return render_to_string("tenant/_bw_faq_links.html", {"faq": faq})


def test_more_than_eight_links_fold_into_details():
    html = _render(11)
    first = re.search(r"<ul[^>]*data-faq-links[^>]*>(.*?)</ul>", html, re.S).group(1)
    assert first.count("<li") == object_faq.LINKS_SHOWN
    details = re.search(r"<details[^>]*data-faq-links-more[^>]*>(.*?)</details>", html, re.S)
    assert details, html
    summary = re.search(r"<summary([^>]*)>(.*?)</summary>", details.group(1), re.S)
    assert "Alle 11 zeigen" in summary.group(2)
    assert "min-h-[44px]" in summary.group(1) and "focus-visible:outline" in summary.group(1)
    # `<summary>` — прямой потомок `<details>`, не внутри списка
    assert details.group(1).lstrip().startswith("<summary")
    assert details.group(1).count("<li") == 3
    for i in range(11):
        assert f'href="/e/{i}/"' in html


def test_eight_links_have_no_details():
    html = _render(8)
    assert "<details" not in html and html.count("<li") == 8


def test_open_state_is_visible_not_only_announced():
    """Ревью 23l (a11y MEDIUM): `<summary>` с `display:flex` теряет треугольник браузера —
    своё «▸» (`aria-hidden`) поворачивается у открытого `<details class="group">`."""
    html = _render(11)
    details = re.search(r"<details([^>]*)>", html).group(1)
    assert re.search(r'class="[^"]*\bgroup\b', details), details
    summary = re.search(r"<summary[^>]*>(.*?)</summary>", html, re.S).group(1)
    assert re.search(
        r'<span aria-hidden="true" class="[^"]*group-open:rotate-90[^"]*">▸</span>', summary
    )


# --- №16 (ответ владельца, MEDIUM ревью 23l): вид больше потолка — «Alle N+» и ссылка на список ---


def test_overflowing_kind_gets_its_cabinet_list(monkeypatch):
    big = object_faq.LINKS_PER_KIND + 5
    _fake(monkeypatch, {"event": big, "tour": 3})
    links, full = object_faq._links_and_full("event_detail", user=object())
    assert len(links) == object_faq.LINKS_PER_KIND + 3
    # только переполненный вид; адрес — экран списка вида, подпись — его имя в навигации
    assert [f["url"] for f in full] == ["/list/events:list/"]
    assert str(full[0]["label"]) == "Veranstaltungen"


def test_no_overflow_no_list_line(monkeypatch):
    _fake(monkeypatch, {"event": object_faq.LINKS_PER_KIND, "tour": 2})
    assert object_faq._links_and_full("event_detail", user=object())[1] == []


def test_every_kind_has_a_cabinet_list_screen():
    from apps.core import nav_registry

    for kind, k in object_faq.KINDS.items():
        assert nav_registry.entry_by_url(k.list_url), kind


def test_panel_passes_the_list_line():
    src = (pathlib.Path(object_faq.__file__)).read_text()
    assert '"links_full": full' in src


def test_overflow_summary_and_list_link():
    full = [{"label": "Veranstaltungen", "url": "/dashboard/events/"}]
    html = _render(12, full)
    summary = re.search(r"<summary[^>]*>(.*?)</summary>", html, re.S).group(1)
    assert "Alle 12+ zeigen" in summary
    line = re.search(r"<p[^>]*data-faq-links-list[^>]*>(.*?)</p>", html, re.S)
    assert line, html
    assert '<a href="/dashboard/events/"' in line.group(1) and "Veranstaltungen</a>" in line.group(
        1
    )
    # без переполнения — прежняя подпись, строки нет
    plain = _render(12)
    assert "Alle 12 zeigen" in plain and "data-faq-links-list" not in plain


def test_overflow_strings_are_translated():
    full = [{"label": "Veranstaltungen", "url": "/dashboard/events/"}]
    de = _render(12, full)
    for lang in ("en", "tr", "ru", "uk"):
        html = _render(12, full, lang)
        de_line = re.search(r"<p[^>]*data-faq-links-list[^>]*>(.*?)<a", de, re.S).group(1)
        line = re.search(r"<p[^>]*data-faq-links-list[^>]*>(.*?)<a", html, re.S).group(1)
        assert line.strip() and line != de_line, lang


def test_list_line_comes_first_inside_details():
    """Ревью 23l №16 (a11y MEDIUM): «здесь не все» — сразу за `<summary>`, до ~100 ссылок,
    а не последней строкой после них."""
    full = [{"label": "Veranstaltungen", "url": "/dashboard/events/"}]
    details = re.search(r"<details[^>]*>(.*?)</details>", _render(12, full), re.S).group(1)
    after_summary = details.split("</summary>", 1)[1]
    assert after_summary.index("data-faq-links-list") < after_summary.index("<ul")


# --- решение владельца 2026-12-11 (вопрос сессии 23-9, вариант B): «+» скринридер может не прочитать ---

HIDDEN_NOT_ALL = "(nicht alle)"


def _summary(html):
    return re.search(r"<summary[^>]*>(.*?)</summary>", html, re.S).group(1)


@pytest.mark.xfail(strict=True, reason="23l: «(nicht alle)» для программ чтения — ещё нет")
def test_overflow_summary_says_not_all_to_screen_readers():
    full = [{"label": "Veranstaltungen", "url": "/dashboard/events/"}]
    summary = _summary(_render(12, full))
    hidden = re.search(r'<span class="sr-only">\s*(.*?)</span>', summary, re.S)
    assert hidden, summary
    assert hidden.group(1).strip() == HIDDEN_NOT_ALL
    # видимый текст не меняется: «Alle 12+ zeigen» остаётся как был
    assert "Alle 12+ zeigen" in summary
    # без переполнения «все» — правда, скрытой приписки нет
    assert "sr-only" not in _summary(_render(12))


@pytest.mark.xfail(strict=True, reason="23l: «(nicht alle)» для программ чтения — ещё нет")
def test_not_all_is_translated():
    full = [{"label": "Veranstaltungen", "url": "/dashboard/events/"}]
    seen = set()
    for lang in ("de", "en", "tr", "ru", "uk"):
        summary = _summary(_render(12, full, lang))
        hidden = re.search(r'<span class="sr-only">\s*(.*?)</span>', summary, re.S).group(1).strip()
        assert hidden, lang
        seen.add(hidden)
    assert len(seen) == 5, seen


@pytest.mark.xfail(strict=True, reason="23l: строка «(nicht alle)» — ещё не в реестре стопки")
def test_not_all_is_in_stack_registry():
    from apps.core.tests import test_fb33_s23_p0 as p0

    assert (None, HIDDEN_NOT_ALL) in p0.S23_MSGIDS

"""FB-33 стопка 23, срез 23l (3.8, ответ владельца №5: B; ловушка Л3).

Подсказка общего хоста детали («Jede … zeigt ihre eigenen Fragen.») ведёт ссылками на формы
объектов. Раньше `object_faq._links` резал общий список до восьми: на `event_detail` (события и
туры) восемь событий вытесняли все туры, а девятый объект пропадал без следа. Теперь выборка по
каждому виду ограничена именованным потолком, первые восемь ссылок берутся по видам поровну,
остальные — в `<details>` «Alle N zeigen» (без JS); `<summary>` вне списка, цель 44 px.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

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
    monkeypatch.setattr("django.urls.reverse", lambda name, args=(): f"/edit/{name}/{args[0]}/")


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
    assert _Rows.sliced and max(_Rows.sliced) == object_faq.LINKS_PER_KIND
    assert len(links) == object_faq.LINKS_PER_KIND + 1


def _render(n):
    links = [{"label": f"Objekt {i}", "url": f"/e/{i}/", "count": 0} for i in range(n)]
    with translation.override("de"):
        return render_to_string("tenant/_bw_faq_links.html", {"faq": {"links": links}})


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

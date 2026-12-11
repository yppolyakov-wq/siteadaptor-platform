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

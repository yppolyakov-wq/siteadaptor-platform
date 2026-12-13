"""FB-33 стопка 23, срез 23dr — вопрос об уходе из формы объекта (хвосты стопки 19).

19-dirty-rte: правки редактора текста не набором (фото, выравнивание — `sync()` в
`catalog/_richtext_editor.html`) событий `input`/`change` не шлют — скрипт строки «Seite im Shop»
(`tenant/_object_page_row.html`) снимает состояние полей при загрузке и сверяет его при клике.
19-dirty-combo: у Kombi на одной странице главная форма и формы групп и опций — общая колонка
помечена `data-ps-scope` (новое имя, Л44), скрипт следит за всеми формами в ней.
Поведение в браузере — стенд среза (передача §42); здесь — разметка и контракт скрипта.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from apps.core.tests import dom
from apps.core.tests.test_fb33_m6f1_form_rows import (  # noqa: F401 — фикстуры
    _combo,
    _get,
    _urlconf,
    site,
    user,
)

ROW_TPL = Path(__file__).resolve().parents[3] / "templates" / "tenant" / "_object_page_row.html"


def _script() -> str:
    src = ROW_TPL.read_text(encoding="utf-8")
    m = re.search(r"<script>(.*?)</script>", src, re.S)
    assert m, "скрипта строки нет"
    return m.group(1)


@pytest.mark.xfail(strict=True, reason="23dr: до кода")
def test_23dr_row_script_snapshots_fields():
    """19-dirty-rte: снимок полей при загрузке и сверка при клике — правка без `input`/`change`
    (фото, выравнивание в редакторе текста) тоже «грязная»."""
    js = _script()
    assert "new FormData(" in js
    assert "snapshot" in js and "DOMContentLoaded" in js
    # сверка — в обработчике клика по ссылке
    click = js[js.index('addEventListener("click"') :]
    assert "snapshot" in click


@pytest.mark.xfail(strict=True, reason="23dr: до кода")
def test_23dr_row_script_watches_scope():
    """19-dirty-combo: область — ближайший `[data-ps-scope]`, иначе форма строки."""
    js = _script()
    assert 'closest("[data-ps-scope]")' in js
    assert 'querySelectorAll("form")' in js


@pytest.mark.xfail(strict=True, reason="23dr: до кода")
@pytest.mark.django_db
def test_23dr_combo_scope_covers_group_forms(user, site):  # noqa: F811
    """Общая колонка Kombi с `data-ps-scope` содержит и главную форму со строкой, и формы групп."""
    combo = _combo()
    combo.groups.create(label="Hauptgang")
    tree = dom.parse(_get("combo", combo, user, site))
    scopes = tree.find_all(data_ps_scope=True)
    assert len(scopes) == 1, "одна область на странице"
    scope = scopes[0]
    assert scope.find("fieldset", data_object_page_row=True), "строка «Seite im Shop» в области"
    actions = [f.attrs.get("action") or "" for f in scope.find_all("form")]
    assert any("/groups/add/" in a for a in actions), "форма «+ Group» в области"
    assert any(re.search(r"/groups/[0-9a-f-]+/", a) for a in actions), "форма группы в области"
    # галерея (рейл) — вне области: её формы — мгновенные действия, не несохранённые правки
    assert not any("/images/" in a for a in actions)

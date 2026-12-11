"""FB-33 стопка 23, срез 23e — слова окна блока (12.4, 12.5, остаток 3.6; ловушки Л9, Л10, Л18).

- 12.4 (ответ владельца №12): галочка («Video-Beratung möglich») в «Woher» — «— aktiviert.» /
  «— nicht aktiviert.», а не «— ausgefüllt.» / «— leer.»; остальные поля — прежние слова (Л10:
  `_FILLED/_EMPTY` не меняются, «0 = leer» у чисел прежний).
- 12.5: у закреплённой строки фраза `note` («Hierhin führt …» у «Versandkosten») идёт ПОСЛЕ
  «Er gehört fest zur Seite…»; у прочих строк — прежнее место (сразу за «Dieser Block zeigt»).
- 3.6 (Л18): подсказка окна FAQ своих вопросов объекта — «Felder für Übersetzungen erscheinen nach
  „Speichern“.» вместо неверного «im Formular des Angebots».
"""

from __future__ import annotations

import pathlib
import re
from types import SimpleNamespace

import pytest
from django.conf import settings as dj_settings
from django.template.loader import render_to_string
from django.utils import translation
from django.utils.translation import pgettext

from apps.core import window_parts
from apps.core.tests.test_fb33_m5d2_core import EMPTY, FILLED

ON = "— aktiviert."
OFF = "— nicht aktiviert."
NEW_HINT = (
    "Hier steht der Text der Hauptsprache. Felder für Übersetzungen erscheinen nach „Speichern“."
)
OLD_HINT = "Übersetzungen ändern Sie im Formular des Angebots."
FIXED = "Er gehört fest zur Seite und lässt sich nicht ausblenden oder verschieben."
NOTE = "Hierhin führt „zzgl. Versandkosten“ bei jedem Preis."


class _Field:
    is_relation = False

    def __init__(self, name):
        self.attname = name


class _Meta:
    def get_field(self, name):
        return _Field(name)


def _obj(**values):
    return SimpleNamespace(_meta=_Meta(), **values)


# --- 12.4: слово для галочки -------------------------------------------------------------------


@pytest.mark.parametrize("value, word", [(True, ON), (False, OFF)])
def test_checkbox_field_says_aktiviert(value, word):
    with translation.override("de"):
        assert window_parts._filled(_obj(is_video=value), ("is_video",), "service", "video") == word


@pytest.mark.parametrize(
    "value, word",
    [("Waschen", FILLED), ("  ", EMPTY), (0, EMPTY), (3, FILLED), (None, EMPTY), ([], EMPTY)],
)
def test_other_fields_keep_their_words(value, word):
    """Л10: прежние слова и «0 = leer» у чисел не меняются."""
    with translation.override("de"):
        assert window_parts._filled(_obj(f=value), ("f",), "h", "k") == word


def test_checkbox_words_translated():
    with translation.override("ru"):
        on = window_parts._filled(_obj(v=True), ("v",), "h", "k")
        off = window_parts._filled(_obj(v=False), ("v",), "h", "k")
        assert on == f"— {pgettext('checkbox', 'aktiviert')}."
        assert off == f"— {pgettext('checkbox', 'nicht aktiviert')}."
    assert "aktiviert" not in on + off


# --- 12.5: порядок абзацев закреплённой строки ---------------------------------------------------


def _inhalt(fixed: bool) -> str:
    content = {"summary": "Ihre Versandarten mit Preisen", "note": NOTE, "fixed": fixed}
    with translation.override("de"):
        return render_to_string("tenant/_bw_inhalt.html", {"selected": {"content": content}})


def test_fixed_row_note_after_fest_sentence():
    html = _inhalt(fixed=True)
    assert html.count(NOTE) == 1
    assert html.index(FIXED) < html.index(NOTE)
    summary = re.search(r"<p[^>]*data-inhalt-summary>.*?</p>", html, re.S).group(0)
    assert NOTE not in summary


def test_unfixed_row_note_stays_in_summary():
    html = _inhalt(fixed=False)
    summary = re.search(r"<p[^>]*data-inhalt-summary>.*?</p>", html, re.S).group(0)
    assert summary.endswith(f"{NOTE}</p>") and FIXED not in html


# --- 3.6: подсказка окна FAQ своих вопросов -------------------------------------------------------


def test_object_faq_hint_text():
    src = (pathlib.Path(dj_settings.BASE_DIR) / "templates/tenant/_bw_faq.html").read_text()
    assert OLD_HINT not in src
    assert f'{{% trans "{NEW_HINT}" %}}' in src
    # общий FAQ — прежняя подсказка
    assert "Übersetzungen ändern Sie direkt auf der Seite." in src


def test_old_object_faq_hint_gone_from_catalogs():
    """23e-po: мёртвый msgid прежней подсказки убран из всех пяти каталогов."""
    old = f"Hier steht der Text der Hauptsprache. {OLD_HINT}"
    for loc in ("de", "en", "tr", "ru", "uk"):
        po = pathlib.Path(dj_settings.BASE_DIR) / "locale" / loc / "LC_MESSAGES" / "django.po"
        assert f'msgid "{old}"' not in po.read_text(), loc

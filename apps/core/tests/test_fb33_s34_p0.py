"""FB-33 стопка 34 — строки стопки в пяти `.po` (план `docs/fb33-stack34-plan-2026-12-24.md` §3).

Новые msgid стопки лежат после якоря `fb33-stack-anchor-s34` (в конце каталога): чужая строка в блоке
красит замок (грабля `d69b0c1`, `0148eb5`).
"""

from __future__ import annotations

import re
from pathlib import Path

import polib
import pytest

ROOT = Path(__file__).resolve().parents[3]
ANCHOR = "fb33-stack-anchor-s34"
LANGS = ("de", "en", "tr", "ru", "uk")

LAGS = "Bei %(n)s Artikel wurde der deutsche Text geändert, die Übersetzungen sind noch die alten."
PAUSED = "Beworben – pausiert, noch %(n)s Tag"
#: msgid стопки 34: 34f — новый текст отказа; 34e — отставший перевод; 34c2 — дни на паузе.
S34_MSGIDS = (
    "Die Änderung wurde nicht gespeichert. Bitte den Wert prüfen und noch einmal speichern.",
    LAGS,
    PAUSED,
    "Die bezahlten Tage laufen weiter, sobald das Angebot wieder im Stadtportal steht.",
)
PLURALS = {
    LAGS: "Bei %(n)s Artikeln wurde der deutsche Text geändert, die Übersetzungen sind noch die alten.",
    PAUSED: "Beworben – pausiert, noch %(n)s Tage",
}
#: форм множественного числа в каталоге (`Plural-Forms`)
FORMS = {"de": 2, "en": 2, "tr": 2, "ru": 4, "uk": 4}


def _po(lang: str) -> Path:
    return ROOT / "locale" / lang / "LC_MESSAGES" / "django.po"


@pytest.mark.parametrize("lang", LANGS)
def test_every_stack_msgid_is_translated_after_own_anchor(lang):
    entries = [e for e in polib.pofile(str(_po(lang))) if not e.obsolete and e.msgctxt is None]
    have = {e.msgid: e for e in entries}
    for msgid in S34_MSGIDS:
        assert msgid in have, msgid
        entry = have[msgid]
        assert "fuzzy" not in entry.flags, msgid
        if msgid in PLURALS:
            assert entry.msgid_plural == PLURALS[msgid]
            forms = [v for _, v in sorted(entry.msgstr_plural.items())]
            assert len(forms) == FORMS[lang] and all("%(n)s" in v for v in forms), msgid
            assert "python-format" in entry.flags, msgid
        else:
            forms = [entry.msgstr]
        assert all(forms), msgid
        if lang == "de":
            assert forms[0] == msgid
        else:
            assert not {msgid, PLURALS.get(msgid)} & set(forms), (
                f"немецкий вместо перевода: {msgid}"
            )
    assert [e.msgid for e in entries].count(ANCHOR) == 1


@pytest.mark.parametrize("lang", LANGS)
def test_the_block_holds_only_lines_of_the_stack(lang):
    text = _po(lang).read_text(encoding="utf-8")
    start = text.index(f'msgid "{ANCHOR}"')
    nxt = text.find('msgid "fb33-stack-anchor-', start + 1)
    block = text[start : nxt if nxt != -1 else len(text)]
    own = set(re.findall(r'^msgid "(.+)"$', block, re.M))
    assert own == {*S34_MSGIDS, ANCHOR}, sorted(own ^ {*S34_MSGIDS, ANCHOR})

"""FB-33 стопка 29 — строки стопки в пяти `.po` (план `docs/fb33-stack29-plan-2026-12-15.md` §2a, §3).

Новые msgid стопки лежат после якоря `fb33-stack-anchor-s29` (в конце каталога): блок стопки 28
кончается на этом якоре, и чужая строка в нём красит его замок (грабля `d69b0c1`, `0148eb5`).
"""

from __future__ import annotations

import re
from pathlib import Path

import polib

ROOT = Path(__file__).resolve().parents[3]
ANCHOR = "fb33-stack-anchor-s29"
LANGS = ("de", "en", "tr", "ru", "uk")

#: msgid стопки 29 (волна A: 29b — флажок фона C-блока; волна D: 29e — подписи паузы отсчёта).
S29_MSGIDS = (
    "Kartenhintergrund verwenden",
    "Countdowns der Angebote anhalten",
    "Countdowns der Angebote fortsetzen",
    "%(n)s Stunde",
    "%(n)s Minute",
)
#: msgid → msgid_plural (`blocktrans count` / `ngettext`); «%(n)s Tag» уже в каталоге (не строка стопки).
PLURALS: dict[str, str] = {"%(n)s Stunde": "%(n)s Stunden", "%(n)s Minute": "%(n)s Minuten"}
PY_FORMAT = tuple(m for m in S29_MSGIDS if "%(" in m)


def _po(lang: str) -> Path:
    return ROOT / "locale" / lang / "LC_MESSAGES" / "django.po"


def test_every_stack_msgid_is_in_all_five_catalogs_after_own_anchor():
    for lang in LANGS:
        entries = [e for e in polib.pofile(str(_po(lang))) if not e.obsolete]
        have = {e.msgid: e for e in entries if e.msgctxt is None}
        for msgid in S29_MSGIDS:
            assert msgid in have, (lang, msgid)
            entry = have[msgid]
            if msgid in PLURALS:
                assert entry.msgid_plural == PLURALS[msgid], (lang, msgid)
                forms = [v for _, v in sorted(entry.msgstr_plural.items())]
                assert forms and all(forms), (lang, msgid)
                if lang != "de":
                    assert forms[0] != msgid, (lang, msgid)
            elif lang != "de":
                assert entry.msgstr and entry.msgstr != msgid, (lang, msgid)
        for msgid in PY_FORMAT:
            assert "python-format" in have[msgid].flags, (lang, msgid)
        text = _po(lang).read_text(encoding="utf-8")
        start = text.index(f'msgid "{ANCHOR}"')
        nxt = text.find('msgid "fb33-stack-anchor-', start + 1)
        block = text[start : nxt if nxt != -1 else len(text)]
        own = set(re.findall(r'^msgid "(.+)"$', block, re.M))
        assert own == {*S29_MSGIDS, ANCHOR}, (lang, sorted(own ^ {*S29_MSGIDS, ANCHOR}))

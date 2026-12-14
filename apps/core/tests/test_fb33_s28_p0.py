"""FB-33 стопка 28 — строки стопки в пяти `.po` (план `docs/fb33-stack28-plan-2026-12-14.md` §5.2).

Новые msgid стопки лежат после якоря `fb33-stack-anchor-s28` (в конце каталога): блок стопки 26
кончается на этом якоре, и чужая строка в нём красит его замок (грабля `d69b0c1`, `0148eb5`).
"""

from __future__ import annotations

import re
from pathlib import Path

import polib

ROOT = Path(__file__).resolve().parents[3]
ANCHOR = "fb33-stack-anchor-s28"
LANGS = ("de", "en", "tr", "ru", "uk")

#: msgid стопки 28 (волна A: 28b — кнопка паузы отсчёта; «bis %(date)s» уже в каталоге; волна B: 28f — меню
#: без JS; волна C: 28h — патч фото Студии).
S28_MSGIDS = (
    "Zeitanzeige anhalten",
    "Zeitanzeige fortsetzen",
    "Zum Bearbeiten des Menüs wird JavaScript benötigt.",
    "Kein Bild ausgewählt.",
    "Block nicht mehr vorhanden — Seite neu laden.",
)
#: msgid → msgid_plural (`blocktrans count`).
PLURALS: dict[str, str] = {}
PY_FORMAT = tuple(m for m in S28_MSGIDS if "%(" in m)


def _po(lang: str) -> Path:
    return ROOT / "locale" / lang / "LC_MESSAGES" / "django.po"


def test_every_stack_msgid_is_in_all_five_catalogs_after_own_anchor():
    for lang in LANGS:
        entries = [e for e in polib.pofile(str(_po(lang))) if not e.obsolete]
        have = {e.msgid: e for e in entries if e.msgctxt is None}
        for msgid in S28_MSGIDS:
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
        assert own == {*S28_MSGIDS, ANCHOR}, (lang, sorted(own ^ {*S28_MSGIDS, ANCHOR}))

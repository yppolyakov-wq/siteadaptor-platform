"""FB-33 стопка 24 — строки стопки в пяти `.po` (план `docs/fb33-stack24-plan-2026-12-13.md` §4).

Новые msgid стопки лежат после якоря `fb33-stack-anchor-s24` (в конце каталога): блоки стопок 22 и 23
кончаются на следующем якоре, и чужая строка в них красит их замки (красный CI `d69b0c1`, сессия 24-C).
"""

from __future__ import annotations

import re
from pathlib import Path

import polib

ROOT = Path(__file__).resolve().parents[3]
ANCHOR = "fb33-stack-anchor-s24"
LANGS = ("de", "en", "tr", "ru", "uk")

#: msgid стопки 24 (волна B: 24A-cart-names, правки ревью 24f/24j).
S24_MSGIDS = (
    "Entfernen: %(name)s",
    "Entfernen: %(name)s · %(v)s",
    "Vorschau nicht gespeichert — bitte erneut versuchen.",
    "Hinweis schließen",
)
PY_FORMAT = ("Entfernen: %(name)s", "Entfernen: %(name)s · %(v)s")


def _po(lang: str) -> Path:
    return ROOT / "locale" / lang / "LC_MESSAGES" / "django.po"


def test_every_stack_msgid_is_in_all_five_catalogs_after_own_anchor():
    for lang in LANGS:
        entries = [e for e in polib.pofile(str(_po(lang))) if not e.obsolete]
        have = {e.msgid: e for e in entries if e.msgctxt is None}
        for msgid in S24_MSGIDS:
            assert msgid in have, (lang, msgid)
            if lang != "de":
                assert have[msgid].msgstr and have[msgid].msgstr != msgid, (lang, msgid)
        for msgid in PY_FORMAT:
            assert "python-format" in have[msgid].flags, (lang, msgid)
        text = _po(lang).read_text(encoding="utf-8")
        start = text.index(f'msgid "{ANCHOR}"')
        nxt = text.find('msgid "fb33-stack-anchor-', start + 1)
        block = text[start : nxt if nxt != -1 else len(text)]
        own = set(re.findall(r'^msgid "(.+)"$', block, re.M))
        assert own == {*S24_MSGIDS, ANCHOR}, lang

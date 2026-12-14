"""FB-33 стопка 27 — строки стопки в пяти `.po` (план `docs/fb33-stack27-plan-2026-12-14.md` §5.2).

Новые msgid стопки лежат после якоря `fb33-stack-anchor-s27` (в конце каталога): блок стопки 26
кончается на этом якоре, и чужая строка в нём красит его замок (грабля `d69b0c1`, `0148eb5`).
"""

from __future__ import annotations

import re
from pathlib import Path

import polib

ROOT = Path(__file__).resolve().parents[3]
ANCHOR = "fb33-stack-anchor-s27"
LANGS = ("de", "en", "tr", "ru", "uk")

#: msgid стопки 27 (волна A: 27b — письмо «Stripe не отвечает»; волна B: 27e/27f — ошибка формы суммы; волна C: 27g — блокер стирания).
S27_MSGIDS = (
    "Ratenzahlung: Stripe antwortet nicht",
    "Die Rate %(amount)s für das Ticket %(ticket)s konnte seit %(days)s Tagen nicht eingezogen "
    "werden, weil Stripe nicht antwortet. Bitte prüfen Sie die Zahlung im Stripe-Dashboard.",
    "Offenes Angebot vom %(date)s über %(amount)s ohne Kundenkarte — bitte zuerst zurückziehen "
    "oder abschließen.",
    "Das Angebot hat kein Ablaufdatum — bitte im Gespräch zurückziehen.",
    # волна B: 27e/27f — ошибка формы суммы (`money.FORM_ERROR`, ответ владельца 11)
    "Bitte einen gültigen Betrag angeben (z. B. 25,00, höchstens 2 Nachkommastellen).",
)
#: msgid → msgid_plural (`blocktrans count`).
PLURALS: dict[str, str] = {}
PY_FORMAT = tuple(m for m in S27_MSGIDS if "%(" in m)


def _po(lang: str) -> Path:
    return ROOT / "locale" / lang / "LC_MESSAGES" / "django.po"


def test_every_stack_msgid_is_in_all_five_catalogs_after_own_anchor():
    for lang in LANGS:
        entries = [e for e in polib.pofile(str(_po(lang))) if not e.obsolete]
        have = {e.msgid: e for e in entries if e.msgctxt is None}
        for msgid in S27_MSGIDS:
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
        assert own == {*S27_MSGIDS, ANCHOR}, (lang, sorted(own ^ {*S27_MSGIDS, ANCHOR}))

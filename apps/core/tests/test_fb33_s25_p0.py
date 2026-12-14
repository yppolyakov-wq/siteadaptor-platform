"""FB-33 стопка 25 — строки стопки в пяти `.po` (план `docs/fb33-stack25-plan-2026-12-13.md`).

Новые msgid стопки лежат после якоря `fb33-stack-anchor-s25` (в конце каталога): блок стопки 24
кончается на следующем якоре, и чужая строка в нём красит его замок (красный CI `0148eb5`, сессия 25-B —
грабля повторилась после `d69b0c1`).
"""

from __future__ import annotations

import re
from pathlib import Path

import polib

ROOT = Path(__file__).resolve().parents[3]
ANCHOR = "fb33-stack-anchor-s25"
LANGS = ("de", "en", "tr", "ru", "uk")

#: msgid стопки 25 (волна A: письма 25d/25h; волна B: 25e–25g).
S25_MSGIDS = (
    "Bestellung automatisch storniert: %(code)s",
    "Die Bestellung %(code)s wurde automatisch storniert: Die Online-Zahlung wurde nicht "
    "abgeschlossen, und für eine Zahlungserinnerung fehlt die E-Mail-Adresse. Reservierte Ware "
    "und Aktionskontingent sind wieder frei.",
    "Verspätete Zahlung erstattet: %(code)s",
    "Zur bereits stornierten Bestellung %(code)s ist eine Online-Zahlung eingegangen. Sie wurde "
    "automatisch an den Kunden erstattet — Sie müssen nichts tun.",
    "Zahlung nicht erstattet: %(code)s",
    "Zu %(code)s ist eine Zahlung eingegangen, obwohl der Vorgang bereits storniert ist. "
    "Automatisch erstatten lässt sie sich nicht (keine Stripe-Zahlung über Ihr verbundenes "
    "Konto) — bitte erstatten Sie den Betrag manuell an den Kunden.",
    # 25e: рассрочка билета без e-mail (§3.1 п.8)
    "Für die Ratenzahlung brauchen wir Ihre E-Mail-Adresse.",
    # хвосты стопки (§50): письмо-догонялка не ушло, адрес есть
    "Bezahlt — Bestätigung nicht gesendet",
)
PY_FORMAT = tuple(m for m in S25_MSGIDS if "%(" in m)


def _po(lang: str) -> Path:
    return ROOT / "locale" / lang / "LC_MESSAGES" / "django.po"


def test_every_stack_msgid_is_in_all_five_catalogs_after_own_anchor():
    for lang in LANGS:
        entries = [e for e in polib.pofile(str(_po(lang))) if not e.obsolete]
        have = {e.msgid: e for e in entries if e.msgctxt is None}
        for msgid in S25_MSGIDS:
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
        assert own == {*S25_MSGIDS, ANCHOR}, (lang, sorted(own ^ {*S25_MSGIDS, ANCHOR}))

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
    # 34b4: письма и плашка о неоплате подписки
    "Ihr Abo ist beendet. Möchten Sie Ihre Website behalten? Dann starten Sie bitte vor dem %(day)s ein neues Abo, sonst schalten wir sie ab.",
    "Ihr Abo ist beendet. Möchten Sie Ihre Website behalten? Dann starten Sie bitte jetzt ein neues Abo, sonst schalten wir sie ab.",
    "Die Zahlung für Ihr Abo ist nicht eingegangen. Bitte bezahlen Sie vor dem %(day)s, sonst schalten wir Ihre Website ab.",
    "Die Zahlung für Ihr Abo ist nicht eingegangen. Bitte bezahlen Sie jetzt, sonst schalten wir Ihre Website ab.",
    "Neues Abo starten",
    "Erinnerung: Bitte bezahlen Sie Ihr Abo vor dem %(day)s",
    "Die Zahlung für Ihr Abo ist nicht eingegangen",
    "Die Zahlung für das Abo von %(business)s ist noch offen.",
    "Die Zahlung für das Abo von %(business)s ist nicht eingegangen.",
    "Bitte bezahlen Sie vor dem %(day)s. Bis dahin läuft Ihre Website weiter. Ohne Zahlung schalten wir sie danach ab. Ihre Daten löschen wir dabei nicht.",
    "Zur Zahlung: Melden Sie sich an und öffnen Sie „Abo & Rechnung“.",
    "Haben Sie inzwischen bezahlt? Dann brauchen Sie nichts mehr zu tun.",
    # 34-BR: кнопка оплаты подписки
    "Stripe antwortet gerade nicht. Bitte versuchen Sie es in ein paar Minuten noch einmal.",
    "Ihr Abo ist bezahlt. Sie müssen nichts weiter tun.",
    "Ihr Abo ist bezahlt, aber Ihre Website ist noch abgeschaltet. Bitte schreiben Sie uns.",
    "Die Zahlung lässt sich gerade nicht öffnen. Bitte schreiben Sie uns.",
    # 34g: быстрая акция — первая отправка не ответила; сбой импорта
    "Das Speichern dauert länger als sonst. Bitte prüfen Sie die Liste: Fehlt Ihre Aktion, senden Sie sie bitte noch einmal ab.",
    "Der Import wurde abgebrochen. Ein Teil der Zeilen ist vielleicht schon gespeichert. Bitte prüfen Sie Ihre Liste, bevor Sie die Datei erneut hochladen.",
    "Die Datei lässt sich nicht lesen. Bitte speichern Sie sie in Excel als „CSV UTF-8“ oder als .xlsx und laden Sie sie erneut hoch.",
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

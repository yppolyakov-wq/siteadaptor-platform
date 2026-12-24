"""FB-34 «основа» (34.10–34.14): строки линии в пяти `.po`.

Блок лежит между своим якорем и якорем дизайнов FB-34 — так две ветки не спорят за конец каталога."""

import re
from pathlib import Path

import polib

ROOT = Path(__file__).resolve().parents[3]
ANCHOR = "fb33-stack-anchor-fb34o"
LANGS = ("de", "en", "tr", "ru", "uk")

#: msgid линии по срезам
MSGIDS = (
    # 34.11 — мастер в команде сайта
    "Frei ab %(d)s, %(t)s Uhr",
    "+ %(n)s weitere Leistung",
    "Auf der Website im Team",
    "Nicht verknüpft",
    "jetzt: %(name)s",
    "Im Block „Team“ stehen dann die Leistungen dieser Person und ihr nächster freier Termin.",
    "Das Team der Website ändern nur Personen mit dem Recht „Website gestalten“.",
    "Das Team der Website wurde inzwischen geändert — bitte neu auswählen.",
    # 34.12 — срок заказа у товара
    "Frühestens am %(day)s fertig.",
    "„%(item)s“ ist frühestens am %(day)s fertig.",
    "Abholtag",
    "Uhrzeit wählen",
    "%(n)s Tag vorher bestellen",
    "Frühestens fertig",
    "Ohne Öffnungszeiten gibt es keine Abholtage — bitte zuerst die Öffnungszeiten eintragen.",
    "Vorlauf in Tagen",
    "So viele Tage vor der Abholung muss bestellt werden. Leer = kein Vorlauf.",
    "Vorbestellbar bis zu … Tagen",
    "Der späteste Abholtag, gezählt ab heute. Leer = wie im Geschäft eingestellt.",
    "Muss mindestens so groß sein wie der Vorlauf.",
    "Am %(day)s ist %(time)s Uhr nicht frei. Frei ist zum Beispiel: %(times)s.",
    "Am %(day)s ist keine Abholung möglich. Nächster möglicher Tag: %(next)s.",
    "Das gibt es nur %(days)s.",
    "Später: %(n)s – der nächste am %(day)s",
    # 34.13 — «Wochenplan»
    "Wochenplan",
    "Welches Produkt es an welchem Wochentag gibt",
    "Welche Produkte",
    "Nur Produkte mit festen Tagen",
    "Auch was es jeden Tag gibt",
    "Was es wann gibt",
    "Sortiment nach Wochentagen",
    "Zum ganzen Sortiment",
    "Wochenplan: Noch kein Produkt mit festen Wochentagen — im Produkt unter „Nur an diesen Tagen“ eintragen.",
)


def test_groundwork_strings_are_translated_in_all_five_catalogs():
    for lang in LANGS:
        path = ROOT / "locale" / lang / "LC_MESSAGES" / "django.po"
        have = {e.msgid: e for e in polib.pofile(str(path)) if not e.obsolete and not e.msgctxt}
        for msgid in MSGIDS:
            entry = have.get(msgid)
            assert entry is not None, (lang, msgid)
            forms = list(entry.msgstr_plural.values()) if entry.msgid_plural else [entry.msgstr]
            assert all(forms), (lang, msgid)
            if lang != "de":
                assert forms[0] != msgid, (lang, msgid)
            if "%(" in msgid:
                assert "python-format" in entry.flags, (lang, msgid)
        text = path.read_text(encoding="utf-8")
        start = text.index(f'msgid "{ANCHOR}"')
        block = text[start : text.index('msgid "fb33-stack-anchor-', start + 1)]
        own = set(re.findall(r'^msgid "(.+)"$', block, re.M)) - {ANCHOR}
        assert own - {"fb33-stack-anchor-fb34"} == set(MSGIDS), (lang, own ^ set(MSGIDS))

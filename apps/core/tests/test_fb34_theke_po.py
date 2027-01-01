"""FB-34 «Theke» (34.20–34.26): строки дизайна пекарни в пяти `.po` — свой блок со своим якорем."""

from apps.core.tests.test_fb34_groundwork_po import check_block

ANCHOR = "fb33-stack-anchor-fb34t"

MSGIDS = (
    # 34.21 — пакет «Ihre Tüte»
    "Tüte",
    "Erst Tag und Uhrzeit, dann die Tüte füllen: für Vorbestellungen.",
    "Diese Menge geht nicht.",
    "%(n)s Teil",
    "Ihre Tüte",
    "Ihre Tüte ist leer.",
    "und %(n)s weitere Position",
    "Weiter zur Abholung",
    "Noch leer. Tippen Sie auf „+“, um etwas hineinzulegen.",
    "%(name)s: eins weniger",
    "%(name)s: in der Tüte ändern",
    "%(name)s: auswählen",
    "%(name)s: in die Tüte",
    "%(t)s Uhr abholen",
    "Zur Tüte",
    # 34.22 — главная и витрина на день
    "Was darf es sein?",
    "Tüte fertig.",
    "Wann holen Sie ab?",
    "Tag und Uhrzeit wählen, Tüte füllen, abholen. Ohne Schlange.",
    "Reserviert ist die Zeit erst mit der Bestellung.",
    "Sie sehen, was es an diesem Tag gibt.",
    "Weitere Produkte",
    "Alle Produkte als Liste",
    "Das gibt es am %(day)s.",
    "voll",
    "später",
    "Allergene: bitte im Laden erfragen",
    "an diesem Tag nicht",
    "wieder am %(day)s",
    "%(n)s weiteres Produkt",
    # 34.23 — страница хлеба
    "Was drin ist",
    "Bestellen bis %(day)s, %(t)s Uhr.",
    "Wie viel?",
    "eins weniger",
    "eins mehr",
    "In die Tüte",
    # 34.24 — оформление и подтверждение
    "Wann kommen Sie?",
    "Auf welchen Namen?",
    "Kein Konto nötig.",
    "Etwas ändern? Rufen Sie an: %(tel)s.",
    "Bis %(day)s!",
    "Ihre Bestellung ist da. Abholung: %(day)s, %(t)s Uhr.",
    "An der Kasse",
    "Nummer oder Namen sagen.",
    "Bezahlen",
    "Etwas ändern?",
    "Kurz anrufen:",
    "Ihre Abholnummer",
    # 34.26 — меню, отказы, сборка
    "Hier ist gerade nichts.",
    "Mehr ansehen",
    "Uhrzeit aufgehoben. Bitte neu wählen.",
    "%(day)s, %(t)s Uhr ist nicht mehr frei. Bitte neu wählen.",
    "Das hat nicht geklappt. Bitte prüfen Sie Ihre Tüte.",
    "Mehr ist gerade nicht da.",
    "Diese Zeit ist nicht mehr frei. Bitte wählen Sie eine andere.",
    "Tag und Uhrzeit → Theke → Tüte",
    "Abholnummer",
    "Bis später!",
    "„%(item)s“ ist heute ausverkauft.",
)


def test_theke_strings_are_translated_in_all_five_catalogs():
    check_block(ANCHOR, MSGIDS)

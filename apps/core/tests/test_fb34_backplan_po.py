"""FB-34 «Backplan» (34.30–34.35): строки дизайна пекарни B в пяти `.po` — свой блок со своим якорем."""

from apps.core.tests.test_fb34_groundwork_po import check_block

ANCHOR = "fb33-stack-anchor-fb34b"

MSGIDS = (
    "Backplan",
    "Brot und Tag auf einen Blick: Mehlweiß, Mohnrot und Roggengrün.",
    "Brot des Tages → Woche → morgen → Laden",
    "zu",
    "und",
    "Brot",
    "Wann gibt es was?",
    "%(day)s gibt es %(bread)s",
    "Jedes Brot hat seine Tage. Suchen Sie Ihres, wir legen es zurück.",
    "Jedes Brot hat seine Tage.",
    "Gebacken: %(days)s",
    "Für heute zurücklegen",
    "Für %(day)s zurücklegen",
    "Brot ansehen",
    "Zurzeit nicht zum Zurücklegen",
    "Morgen aus dem Ofen",
    "%(day)s aus dem Ofen",
    "Zum ganzen Backplan",
    "Für %(day)s: ansehen",
    "Zurückgelegtes ansehen",
    "Brotsorten",
    "Woche ab %(day)s",
    "Der Plan gilt jede Woche.",
    "Immer da, ohne Plan",
    "nicht mehr möglich",
    "%(day)s liegt daneben",
    "An keinem Tag gibt es alles",
    "%(day)s gibt es alles",
    "Diese Brote backen wir nicht am selben Tag. Nehmen Sie bitte eines heraus oder bestellen Sie zweimal.",
    "Wann gibt es …?",
    "Keine Abholzeit frei",
    "%(day)s: Das geht nicht. Bitte wählen Sie einen anderen Tag.",
    "Für diese Auswahl ist gerade keine Abholzeit frei. Versuchen Sie es bitte später noch einmal oder rufen Sie uns an.",
    "Für diesen Tag können wir es nicht mehr zurücklegen. Bitte neu wählen.",
    "Nicht alles ist noch da",
    "Davon ist nicht mehr genug da: %(names)s. Bitte nehmen Sie es heraus oder verringern Sie die Menge.",
)


def test_backplan_strings_are_translated_in_all_five_catalogs():
    check_block(ANCHOR, MSGIDS)

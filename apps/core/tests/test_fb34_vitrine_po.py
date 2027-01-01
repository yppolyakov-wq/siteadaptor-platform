"""FB-34 «Tortenvitrine» (34.40–34.45): строки дизайна пекарни C в пяти `.po` — свой блок со своим якорем."""

from apps.core.tests.test_fb34_groundwork_po import check_block

ANCHOR = "fb33-stack-anchor-fb34c"

MSGIDS = (
    "Torten",
    "Tortenvitrine",
    "Erst die Gäste, dann die Torte: Pistazie, Rosé und Himbeerrot.",
    "Gäste und Tag → Torten → Kosten → Laden",
    "Diese Torte bestellen",
    "%(n)s Gäste, eine Torte",
    "Ihre Gäste, eine Torte",
    "Sagen Sie uns, wie viele kommen. Größe und Preis stehen sofort fest.",
    "Alle ansehen",
    "Anlass",
    "Außerdem bei uns",
    "Beschreiben Sie uns Ihre Torte",
    "Das gibt es nicht am selben Tag. Nehmen Sie bitte eines heraus oder bestellen Sie zweimal.",
    "Einfach so",
    "Foto oder Skizze anhängen",
    "Für %(day)s",
    "Für %(n)s Gäste",
    "Für %(n)s, am %(day)s",
    "Ihre Auswahl",
    "Ihre Auswahl ansehen",
    "Ihre eigene Idee",
    "Im Preis enthalten.",
    "In der Vitrine",
    "Noch offen",
    "Tag oder Gäste ändern",
    "Tag und Gäste wählen",
    "Torten ansehen",
    "Torten für %(n)s ansehen",
    "Wann ist das Fest?",
    "Wann?",
    "Was soll daraufstehen?",
    "Was wird gefeiert?",
    "Welche Torte?",
    "Zurzeit nicht zu bestellen",
    "frühestens am %(day)s",
    "für %(n)s Gäste",
    "reicht für %(n)s Gäste",
    "Mindestens einen Tag vorher bestellen",
    "Der größte verfügbare reicht für %(n)s Gäste. Für mehr nehmen Sie mehrere.",
    "Für %(n)s Gäste gibt es gerade keine eigene Größe. Unser Vorschlag: %(m)s Gäste.",
    "Am %(day)s geht es nicht. Unser Vorschlag: %(next)s.",
    "Der Tag gilt dann für Ihre ganze Auswahl.",
    "%(n)s bis %(m)s Tage vorher bestellen",
)


def test_vitrine_strings_are_translated_in_all_five_catalogs():
    check_block(ANCHOR, MSGIDS)

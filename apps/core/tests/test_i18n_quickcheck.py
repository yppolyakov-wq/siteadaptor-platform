"""Замки `scripts/i18n_quickcheck.py` (T-53): строка с контекстом — другая запись каталога.

FB-33 стопка 23, сессия 23-11: `{% trans "Darstellung" context "block window form" %}` — msgid
«Darstellung» без контекста в `.po` уже был, местная сверка прошла, CI упал на «i18n coverage»
(прогон 48829897575, коммит `14fbe2c`).
"""

import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]

PO = """
msgid ""
msgstr ""

msgid "Darstellung"
msgstr "Darstellung"

msgctxt "payment"
msgid "Bar"
msgstr "Bar"

msgctxt "long"
msgid ""
"Erste Zeile "
"zweite Zeile"
msgstr ""
"""


def _mod():
    spec = importlib.util.spec_from_file_location(
        "i18n_quickcheck", ROOT / "scripts" / "i18n_quickcheck.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_catalog_entries_keep_the_context():
    entries = _mod().po_entries(PO)
    assert ("", "Darstellung") in entries
    assert ("payment", "Bar") in entries and ("", "Bar") not in entries
    assert ("long", "Erste Zeile zweite Zeile") in entries


def test_template_string_with_context_is_wanted_with_its_context():
    m = _mod()
    src = (
        '{% trans "Darstellung" context "block window form" %} '
        "{% translate 'Bar' context 'payment' as bar %} "
        '{% trans "Darstellung" %}'
    )
    wanted = m.wanted_from(src, ".html")
    assert ("block window form", "Darstellung") in wanted
    assert ("payment", "Bar") in wanted
    assert ("", "Darstellung") in wanted


def test_blocktrans_with_context_is_wanted_with_its_context():
    m = _mod()
    src = '{% blocktrans context "block window form" %}Darstellung{% endblocktrans %}'
    assert m.wanted_from(src, ".html") == {("block window form", "Darstellung")}


def test_pgettext_is_wanted_with_its_context():
    m = _mod()
    src = 'a = pgettext_lazy("payment", "Bar")\nb = _("Darstellung")\n'
    assert m.wanted_from(src, ".py") == {("payment", "Bar"), ("", "Darstellung")}


def test_string_with_context_is_missing_when_catalog_has_it_only_without_context():
    """Случай 23-11: запись без контекста строку с контекстом не закрывает — и наоборот."""
    m = _mod()
    entries = m.po_entries(PO)
    gap = m.missing({("block window form", "Darstellung"), ("", "Bar")}, entries)
    assert gap == [("", "Bar"), ("block window form", "Darstellung")]
    assert m.missing({("", "Darstellung"), ("payment", "Bar")}, entries) == []


def test_missing_line_names_the_context():
    m = _mod()
    line = m.shown(("block window form", "Darstellung"))
    assert "Darstellung" in line and "block window form" in line
    assert m.shown(("", "Darstellung")) == "Darstellung"

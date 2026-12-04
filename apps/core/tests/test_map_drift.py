"""T-32: карта области отстаёт молча — новые имена в её файлах, которых нет ни в одной карте.

Замок `test_area_maps.py` ловит только названное и исчезнувшее. Стопка 19 добавила в файлы карт 35
функций и констант (`locked_keys`, `draft_applies`, `path_page_visible`…), а раздел «Виды объектов»
ещё говорил «четыре вида ждут стопку 19» — карта не врала по ссылкам, но устарела по смыслу.
`scripts/map_drift.py` называет такие имена по диапазону git; закрытие стопки дописывает карту.
"""

import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]


def _mod():
    spec = importlib.util.spec_from_file_location("map_drift", ROOT / "scripts" / "map_drift.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["map_drift"] = mod
    spec.loader.exec_module(mod)
    return mod


OLD = "LIMIT = 3\n\ndef page(x):\n    return x\n"
NEW = (
    OLD
    + "\nKINDS_NEW = ()\n\ndef locked_keys(host):\n    def inner():\n        pass\n\nclass Row:\n    pass\n\ndef _helper():\n    pass\n"
)


def test_added_names_are_top_level_only():
    md = _mod()
    assert md.added(OLD, NEW) == ["KINDS_NEW", "Row", "_helper", "locked_keys"]
    assert md.added(NEW, NEW) == []


def test_drift_reports_names_missing_from_every_map():
    md = _mod()
    maps = {"docs/codemap-a.md": "`apps/x.py::page` и `Row`", "docs/codemap-b.md": "про другое"}
    got = md.drift(maps, {"apps/x.py": (OLD, NEW), "apps/y.py": ("", "def lost():\n    pass\n")})
    # файл y.py ни в одной карте не назван — в отчёт карт не идёт; Row назван в карте a
    assert got == {"docs/codemap-a.md": {"apps/x.py": ["KINDS_NEW", "_helper", "locked_keys"]}}


def test_report_separates_public_from_private():
    md = _mod()
    text = md.report({"docs/codemap-a.md": {"apps/x.py": ["KINDS_NEW", "_helper", "locked_keys"]}})
    assert "`apps/x.py`: `KINDS_NEW`, `locked_keys`" in text and "служебных: 1" in text
    assert md.report({}) == "карты не отстали: новых имён в файлах карт нет"

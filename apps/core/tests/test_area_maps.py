"""T-24.2: карта области называет только то, что есть в коде.

Карта области (`docs/codemap-*.md`, кроме оглавления ядра) — выжимка «где лежит, кто пишет,
кто читает» для следующей стопки. Инвентарь стопки 17 стоил 31,6 млн токенов чтения и умер
файлом: его факты устарели после реализации, и никто этого не заметил. Здесь каждая ссылка
карты вида `путь::имя` и каждый путь в обратных кавычках сверяются с деревом: переименовали
функцию или файл — замок красный, карту правят в том же коммите.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
MAPS = sorted(p for p in (ROOT / "docs").glob("codemap-*.md") if p.name != "codemap-core.md")
ROOTS = ("apps/", "scripts/", "templates/", "static/", "docs/", "config/", "locale/", ".claude/")

_SYMBOL = re.compile(r"`([\w./-]+\.(?:py|js))::([A-Za-z_]\w*)`")
_PATH = re.compile(r"`([\w./-]+)`")
#: что считается определением имени верхнего уровня (или функции/константы в JS)
_DEFINES = (
    r"^(?:async\s+)?def\s+{0}\b",
    r"^class\s+{0}\b",
    r"^{0}\s*(?::[^=\n]+)?=",
    r"^\s*(?:export\s+)?(?:async\s+)?function\s+{0}\b",
    r"^\s*(?:const|let|var)\s+{0}\b",
)


def _symbols(text):
    return sorted(set(_SYMBOL.findall(text)))


def _paths(text):
    found = {p for p in _PATH.findall(text) if p.startswith(ROOTS) and "*" not in p}
    return sorted(found | {path for path, _ in _SYMBOL.findall(text)})


def _defined(path, name):
    source = (ROOT / path).read_text(encoding="utf-8")
    return any(re.search(p.format(re.escape(name)), source, re.M) for p in _DEFINES)


def test_there_is_an_area_map():
    assert MAPS, "нет ни одной карты области docs/codemap-*.md"


@pytest.mark.parametrize("area_map", MAPS, ids=lambda p: p.name)
def test_every_named_path_exists(area_map):
    text = area_map.read_text(encoding="utf-8")
    missing = [p for p in _paths(text) if not (ROOT / p).exists()]
    assert not missing, f"{area_map.name}: путей нет в дереве — {missing}"


@pytest.mark.parametrize("area_map", MAPS, ids=lambda p: p.name)
def test_every_named_symbol_is_defined(area_map):
    text = area_map.read_text(encoding="utf-8")
    symbols = _symbols(text)
    assert len(symbols) >= 20, f"{area_map.name}: карта без ссылок `путь::имя` бесполезна"
    missing = [f"{p}::{n}" for p, n in symbols if (ROOT / p).is_file() and not _defined(p, n)]
    assert not missing, f"{area_map.name}: имён нет в названных файлах — {missing}"


def test_the_lock_itself_sees_a_stale_reference(tmp_path):
    text = (
        "`apps/core/money.py::parse_amount` и `apps/core/money.py::no_such_thing`, "
        "файл `apps/core/nope.py`"
    )
    assert _symbols(text) == [
        ("apps/core/money.py", "no_such_thing"),
        ("apps/core/money.py", "parse_amount"),
    ]
    assert _defined("apps/core/money.py", "parse_amount") and not _defined(
        "apps/core/money.py", "no_such_thing"
    )
    assert "apps/core/nope.py" in _paths(text) and not (ROOT / "apps/core/nope.py").exists()


READING_MAP = ROOT / "docs" / "reading-map.md"


def test_reading_map_names_only_existing_paths():
    """T-24.4: указатель «что, где и кому читать» не ссылается на несуществующее."""
    text = READING_MAP.read_text(encoding="utf-8")
    named = {p for p in _PATH.findall(text) if p.startswith((*ROOTS, "CLAUDE.md"))}
    missing = sorted(p for p in named if not (ROOT / p).exists())
    assert not missing, f"reading-map.md: путей нет в дереве — {missing}"


def test_reading_map_lists_every_area_map():
    text = READING_MAP.read_text(encoding="utf-8")
    unlisted = [p.name for p in MAPS if f"`docs/{p.name}`" not in text]
    assert not unlisted, f"карты области нет в docs/reading-map.md §2 — {unlisted}"
    for role in ("Исполнитель среза", "Координатор стопки", "Ревьюер", "Владелец"):
        assert role in text

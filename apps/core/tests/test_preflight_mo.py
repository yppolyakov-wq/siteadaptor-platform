"""T-28: гейт сам собирает `.mo`, которых нет или которые старше `.po`.

Правило «в свежем worktree сначала собери `.mo`» было в скилле и в брифах и не срабатывало
(стопки 16 и 18: сотни красных эталонов) — заменено механизмом в `scripts/preflight.py`.
"""

import importlib.util
import os
from pathlib import Path

import polib

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("preflight_mo", ROOT / "scripts" / "preflight.py")
preflight = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(preflight)

PO = 'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\nmsgid "Speichern"\nmsgstr "Сохранить"\n'


def _catalog(root, lang):
    folder = root / "locale" / lang / "LC_MESSAGES"
    folder.mkdir(parents=True)
    po = folder / "django.po"
    po.write_text(PO, encoding="utf-8")
    return po


def test_missing_and_older_mo_are_stale(tmp_path):
    missing = _catalog(tmp_path, "ru")
    older = _catalog(tmp_path, "tr")
    fresh = _catalog(tmp_path, "uk")
    for po in (older, fresh):
        po.with_suffix(".mo").write_bytes(b"x")
    os.utime(older.with_suffix(".mo"), (1, 1))
    os.utime(fresh, (1, 1))
    assert preflight.stale_catalogs(tmp_path) == [missing, older]


def test_compile_writes_readable_mo_and_clears_stale(tmp_path):
    po = _catalog(tmp_path, "ru")
    assert preflight.compile_catalogs(preflight.stale_catalogs(tmp_path)) == ["ru"]
    assert polib.mofile(str(po.with_suffix(".mo"))).find("Speichern").msgstr == "Сохранить"
    assert preflight.stale_catalogs(tmp_path) == []


def test_gate_compiles_before_pytest():
    source = (ROOT / "scripts" / "preflight.py").read_text(encoding="utf-8")
    body = source[source.index("def main()") :]
    assert body.index("compile_catalogs(stale_catalogs())") < body.index(
        "ok, why = runners[name]()"
    )

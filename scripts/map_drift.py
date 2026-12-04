#!/usr/bin/env python
"""Чего в картах областей не хватает после диапазона коммитов (T-32).

    uv run python scripts/map_drift.py --base origin/main      # что добавила ветка
    uv run python scripts/map_drift.py --base <коммит P0> --strict

Карта области (`docs/codemap-*.md`) называет файлы и имена. Замок `test_area_maps.py` краснеет, когда
названное исчезло, но молчит, когда в файле карты появилось новое: карта остаётся верной по ссылкам
и устаревает по смыслу. Скрипт сравнивает имена верхнего уровня (функции, классы, константы) в файлах,
названных картами, на базе и сейчас, и печатает те, которых нет ни в одной карте. Имя с подчёркиванием
— служебное: считается, но поимённо не требуется. Закрытие стопки дописывает карту по этому списку.
"""

from __future__ import annotations

import argparse
import ast
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
_FILE = re.compile(r"`([\w./-]+\.py)")


def names(src: str) -> set[str]:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return set()
    out = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            out |= {t.id for t in targets if isinstance(t, ast.Name)}
    return out


def added(old: str, new: str) -> list[str]:
    return sorted(names(new) - names(old))


def drift(
    maps: dict[str, str], files: dict[str, tuple[str, str]]
) -> dict[str, dict[str, list[str]]]:
    """карта → файл → новые имена, которых нет ни в одной карте."""
    everything = "\n".join(maps.values())
    out: dict[str, dict[str, list[str]]] = {}
    for rel, text in maps.items():
        for path in sorted(set(_FILE.findall(text)) & set(files)):
            missing = [
                n for n in added(*files[path]) if not re.search(rf"\b{re.escape(n)}\b", everything)
            ]
            if missing:
                out.setdefault(rel, {})[path] = missing
    return out


def report(found: dict[str, dict[str, list[str]]]) -> str:
    if not found:
        return "карты не отстали: новых имён в файлах карт нет"
    lines = []
    for rel, files in found.items():
        lines.append(f"{rel}:")
        for path, missing in files.items():
            public = [n for n in missing if not n.startswith("_")]
            private = len(missing) - len(public)
            shown = ", ".join(f"`{n}`" for n in public) or "—"
            lines.append(f"  `{path}`: {shown}" + (f" (служебных: {private})" if private else ""))
    return "\n".join(lines)


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout


def collect(base: str) -> dict[str, dict[str, list[str]]]:
    maps = {
        f"docs/{p.name}": p.read_text(encoding="utf-8")
        for p in sorted((ROOT / "docs").glob("codemap-*.md"))
        if p.name != "codemap-core.md"
    }
    changed = [f for f in _git("diff", "--name-only", base, "HEAD").split() if f.endswith(".py")]
    files = {}
    for f in changed:
        now = ROOT / f
        if "/tests/" in f or not now.exists():
            continue
        files[f] = (_git("show", f"{base}:{f}"), now.read_text(encoding="utf-8"))
    return drift(maps, files)


def main() -> int:
    ap = argparse.ArgumentParser(description="Новые имена в файлах карт областей (T-32)")
    ap.add_argument("--base", default="origin/main")
    ap.add_argument("--strict", action="store_true", help="код выхода 1, если есть публичные имена")
    args = ap.parse_args()
    found = collect(args.base)
    print(report(found))
    public = any(not n.startswith("_") for fs in found.values() for ns in fs.values() for n in ns)
    return 1 if args.strict and public else 0


if __name__ == "__main__":
    sys.exit(main())

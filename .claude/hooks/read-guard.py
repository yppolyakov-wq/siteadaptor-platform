#!/usr/bin/env python3
"""Сторож чтения кусками (T-58): третий кусок одного большого файла — подсказка справки.

Замеры T-56: `sed` и `grep` — 40–55 % прироста контекста рабочей сессии; слова в брифе не срабатывали
по 2–3 сессии (T-45). PostToolUse на Bash и Read: считает куски по файлу за сессию; на третьем куске
файла длиннее `BIG_LINES` строк один раз пишет в stderr с кодом 2 — Claude Code показывает это модели.
Вызов не блокируется (он уже прошёл). Сбой сторожа — молча код 0: сторож не должен ломать работу.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
BIG_LINES = 300
PIECES = 3
_SED = re.compile(r"\bsed\s+-n\s+['\"]?\d+(?:,\d+)?p['\"]?\s+([^\s;|&)]+)")
_HEADTAIL = re.compile(r"\b(?:head|tail)\s+-n?\s*\+?\d+\s+([^\s;|&)]+)")
HINT = (
    "read-guard (T-58): `{path}` ({lines} строк) читается {n}-м куском. Вместо кусков: функция — "
    "`uv run python scripts/impact.py {path}::<имя>` (кто зовёт, строки, тесты), файл — "
    "`scripts/codemap.py {path}`, область — её карта (`docs/reading-map.md` §2); раздел документа — "
    "`grep -n '^## '` и один `sed` по его строкам. Подсказка — один раз на файл."
)


def pieces(tool: str, tool_input: dict) -> list[str]:
    """Файлы, которые этот вызов читает куском (не целиком)."""
    if tool == "Read":
        if tool_input.get("offset") or tool_input.get("limit"):
            return [tool_input.get("file_path", "")]
        return []
    if tool != "Bash":
        return []
    command = tool_input.get("command", "")
    return [
        m.group(1).strip("'\"") for m in (*_SED.finditer(command), *_HEADTAIL.finditer(command))
    ]


def _lines(path: str) -> int:
    file = pathlib.Path(path)
    file = file if file.is_absolute() else ROOT / file
    try:
        with file.open("rb") as handle:
            return sum(1 for _ in handle)
    except OSError:
        return 0


def _state_path(session: str) -> pathlib.Path:
    safe = re.sub(r"[^\w-]", "_", session or "default")[:80]
    return pathlib.Path(tempfile.gettempdir()) / f"read-guard-{safe}.json"


def check(payload: dict, state: dict) -> str:
    """Подсказка или пусто; `state` (файл → число кусков, `!файл` — уже подсказано) правится на месте."""
    for path in pieces(payload.get("tool_name", ""), payload.get("tool_input") or {}):
        if not path:
            continue
        key = os.path.normpath(path).removeprefix(f"{ROOT}/")
        state[key] = state.get(key, 0) + 1
        if state[key] >= PIECES and not state.get("!" + key):
            lines = _lines(path)
            if lines > BIG_LINES:
                state["!" + key] = 1
                return HINT.format(path=key, lines=lines, n=state[key])
    return ""


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        store = _state_path(str(payload.get("session_id", "")))
        state = json.loads(store.read_text()) if store.is_file() else {}
        hint = check(payload, state)
        store.write_text(json.dumps(state))
    except Exception:  # noqa: BLE001 — сторож не должен ломать сессию
        return 0
    if hint:
        print(hint, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""T-64: сторож чтения большого файла кусками (T-58 §4 п. 6).

PreToolUse-перехватчик на Bash и Read. Считает куски одного файла за сессию: `sed -n`, `cat`/`head`/
`tail` по файлу, `Read` с offset или limit. На третьем куске файла длиннее 300 строк — ПОДСКАЗКА (не
отказ): сослаться на `scripts/impact.py` / `scripts/codemap.py` / карту области из `docs/reading-map.md`.
Слово «не читай кусками» в правилах не срабатывало 2–3 сессии (T-45) — механизм вместо слов.

Состояние — временный файл сессии (`$TMPDIR/read-guard-<сессия>.json`), без сети. Сбой разбора или
записи — молча пропуск: работу перехватчик не останавливает.
"""

import itertools
import json
import os
import pathlib
import re
import shlex
import sys

CHUNKS = 3  # на каком куске подсказать
BIG = 300  # строк: меньший файл читать кусками незачем подсказывать
READERS = ("sed", "cat", "head", "tail", "grep")
CHUNKERS = ("sed", "cat", "head", "tail")  # grep по файлу — поиск, не кусок
_SPLIT = re.compile(r"&&|\|\||[;|\n]")
# опции со значением отдельным словом
_VALUE_OPTS = {
    "head": {"-n", "-c", "--lines", "--bytes"},
    "tail": {"-n", "-c", "--lines", "--bytes"},
    "sed": {"-e", "-f", "-l", "--expression", "--file"},
    "grep": {
        "-e",
        "-f",
        "-m",
        "-A",
        "-B",
        "-C",
        "--regexp",
        "--file",
        "--max-count",
        "--after-context",
        "--before-context",
        "--context",
        "--include",
        "--exclude",
    },
    "cat": set(),
}

HINT = (
    "Третий кусок файла `{path}` ({lines} строк). Вместо чтения кусками — справка: "
    "`uv run python scripts/impact.py {path}` (кто зовёт и что заденет), "
    "`uv run python scripts/codemap.py {path}` (импортёры, тесты, писатель; `--field`/`--key`) "
    "или карта области из `docs/reading-map.md`; дальше — точечный grep по имени (T-64)."
)


def _words(segment: str) -> list[str]:
    words = []
    skip = False
    for word in shlex.split(segment):
        if skip:
            skip = False
            continue
        if word in (">", ">>", "<", "2>", "&>"):
            skip = True
            continue
        if ">" in word or "<" in word:
            continue
        word = word.strip("()")  # подоболочка `(cd x && cat a.py)`
        if word:
            words.append(word)
    while words and ("=" in words[0] and not words[0].startswith("-")):
        words.pop(0)  # VAR=x перед командой
    return words


def _short(args: list[str], letters: str) -> bool:
    """Есть ли короткая опция с одной из букв (`-n`, `-ne`, `-rn`)."""
    return any(
        a.startswith("-") and not a.startswith("--") and set(letters) & set(a[1:]) for a in args
    )


def _files(tool: str, args: list[str]) -> list[str]:
    if tool == "sed" and (_short(args, "i") or not _short(args, "n")):
        return []  # правка на месте или поток без -n — не чтение куска
    if tool == "grep" and (_short(args, "rR") or "--recursive" in args):
        return []  # обход каталога — не чтение файла
    values = _VALUE_OPTS[tool]
    script = tool in ("sed", "grep")  # первое слово — сценарий sed / шаблон grep
    rest, i = [], 0
    while i < len(args):
        arg = args[i]
        if arg in values:
            script = script and arg not in (
                "-e",
                "-f",
                "--expression",
                "--file",
                "--regexp",
            )  # шаблон задан опцией
            i += 2
            continue
        i += 1
        if arg.startswith("-") and arg != "-":
            continue
        if script:
            script = False
            continue
        rest.append(arg)
    return [a for a in rest if a != "-" and not a.endswith("/") and "*" not in a]


def targets(command: str, tools=READERS) -> list[str]:
    """Файлы, которые команда читает `sed -n`/`cat`/`head`/`tail`/`grep` (пути — как в команде)."""
    if "<<" in command:
        command = command.split("<<", 1)[0]  # тело heredoc — не команды
    found = []
    for segment in _SPLIT.split(command):
        try:
            words = _words(segment.strip())
        except ValueError:
            continue
        if not words:
            continue
        tool = words[0].rsplit("/", 1)[-1]
        if tool in tools:
            found += [f for f in _files(tool, words[1:]) if f not in found]
    return found


def _cds(command: str, cwd: str) -> str:
    """Каталог после `cd` в начале команды — пути в ней относительны ему."""
    for segment in _SPLIT.split(command):
        words = segment.split()
        if len(words) == 2 and words[0] == "cd":
            cwd = os.path.join(cwd, os.path.expanduser(words[1]))
    return cwd


def _lines(path: pathlib.Path) -> int:
    """Строки файла — только до порога `BIG + 1`; не обычный файл (устройство, FIFO) — 0."""
    try:
        if not path.is_file():
            return 0
        with path.open("rb") as handle:
            return sum(1 for _ in itertools.islice(handle, BIG + 1))
    except OSError:
        return 0


def state_path(payload: dict) -> pathlib.Path:
    session = re.sub(r"[^\w-]", "_", str(payload.get("session_id") or "nosession"))
    return pathlib.Path(os.environ.get("TMPDIR") or "/tmp") / f"read-guard-{session}.json"


def _load(state: pathlib.Path) -> dict:
    try:
        data = json.loads(state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _chunks(payload: dict) -> list[str]:
    tool, data = payload.get("tool_name"), payload.get("tool_input") or {}
    cwd = str(payload.get("cwd") or os.getcwd())
    if tool == "Read":
        if data.get("offset") is None and data.get("limit") is None:
            return []
        return [str(data.get("file_path") or "")]
    if tool == "Bash":
        command = str(data.get("command") or "")
        base = _cds(command, cwd)
        return [os.path.join(base, f) for f in targets(command, CHUNKERS)]
    return []


def decision(payload: dict, state: pathlib.Path):
    files = [f for f in _chunks(payload) if f]
    if not files:
        return None
    data = _load(state)
    counts, hinted = data.get("counts") or {}, set(data.get("hinted") or ())
    hint = None
    for name in files:
        path = pathlib.Path(name).resolve()
        key = str(path)
        counts[key] = counts.get(key, 0) + 1
        if hint is None and counts[key] >= CHUNKS and key not in hinted:
            lines = _lines(path)
            if lines > BIG:
                hinted.add(key)
                shown = os.path.relpath(key, payload.get("cwd") or os.getcwd())
                shown = key if shown.startswith("..") else shown
                hint = HINT.format(path=shown, lines=lines)
    try:
        fresh = state.with_name(f"{state.name}.{os.getpid()}.tmp")
        fresh.write_text(
            json.dumps({"counts": counts, "hinted": sorted(hinted)}, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(fresh, state)  # параллельные перехватчики не читают недописанное
    except OSError:
        pass
    if hint is None:
        return None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": hint}}


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        found = decision(payload, state_path(payload))
    except Exception:  # noqa: BLE001 — сбой сторожа не должен останавливать работу
        return 0
    if found:
        print(json.dumps(found, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""T-42: заслоны на обход перехватчиков и на широкий pytest у агента-исполнителя.

PreToolUse-перехватчик на Bash. Два правила, которые в тексте задания были и не сработали
(сессии 20d и 21-1):

1. `git commit` / `git push` с `--no-verify` (у коммита и `-n`) — отказ всем: перехватчик упал —
   чинить причину, а не обходить.
2. Агенту (в данных перехватчика есть `agent_id`) — отказ на pytest без файлов тестов или по
   каталогу и на полный `preflight.py`: исполнителю — `preflight.py --slice` и свои файлы тестов,
   полный прогон — CI ветки среза. Координатора правило не касается.

Остальные команды проходят без ответа; сбой разбора работу не блокирует.
"""

import json
import re
import shlex
import sys

_SPLIT = re.compile(r"\|\||&&|[;|&\n]")
_GIT = re.compile(r"^git(?:\s+-[Cc]\s+\S+)*\s+(commit|push)\b")
_SHORT_N = re.compile(r"^-[A-Za-z]*n[A-Za-z]*$")
# опции pytest, у которых следующий аргумент — значение, а не путь
_VALUE_OPTS = {"-k", "-m", "-p", "-n", "-o", "-c", "-W", "--deselect", "--ignore", "--rootdir"}
_NARROW_PREFLIGHT = ("--slice", "--fast", "--plan")

NO_VERIFY = (
    "Отказ: коммит или пуш в обход перехватчиков (--no-verify / -n). Перехватчик упал — чини причину "
    "или остановись и сообщи координатору (T-42)."
)
WIDE = (
    "Отказ: широкий прогон у исполнителя (pytest без файлов тестов или по каталогу, полный preflight). "
    "Исполнителю — `uv run python scripts/preflight.py --slice` и свои файлы тестов поимённо "
    "(`pytest путь/test_x.py -n 0 --reuse-db`); полный прогон — CI ветки среза. В 20d и 21-1 широкий "
    "прогон съел 254 и 325 тыс. контекста (T-42)."
)


def _segments(command: str):
    for part in _SPLIT.split(command):
        try:
            tokens = shlex.split(part)
        except ValueError:
            tokens = part.split()
        # переменные окружения перед командой (`A=1 git …`) не мешают разбору
        while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
            tokens.pop(0)
        if tokens:
            yield tokens


def skips_hooks(command: str) -> bool:
    for tokens in _segments(command):
        found = _GIT.match(" ".join(tokens))
        if not found:
            continue
        args, skip = [], False
        for tok in tokens[1:]:
            if skip:  # значение `-m`, `-F`, `-C` — текст, а не флаг
                skip = False
                continue
            if tok in ("-m", "-F", "-C", "-c", "--message", "--file"):
                skip = True
                continue
            args.append(tok)
        if "--no-verify" in args:
            return True
        if found.group(1) == "commit" and any(_SHORT_N.match(a) for a in args):
            return True
    return False


def _pytest_args(tokens: list[str]):
    """Аргументы после слова pytest, или None, если это не запуск pytest."""
    for i, tok in enumerate(tokens):
        if tok == "pytest" or tok.endswith("/pytest"):
            runner = tokens[:i]
            if (
                not runner
                or runner[-1] in ("run", "-m")
                or runner[0] in ("uv", "python", "python3")
            ):
                return tokens[i + 1 :]
    return None


def wide_run(command: str) -> bool:
    for tokens in _segments(command):
        if any(t.endswith("preflight.py") for t in tokens) and tokens[0] in (
            "uv",
            "python",
            "python3",
        ):
            if not any(t in _NARROW_PREFLIGHT for t in tokens):
                return True
            continue
        args = _pytest_args(tokens)
        if args is None:
            continue
        paths, skip = [], False
        for tok in args:
            if skip:
                skip = False
                continue
            if tok in _VALUE_OPTS:
                skip = True
                continue
            if tok.startswith("-"):
                continue
            paths.append(tok)
        if not paths or any(".py" not in p for p in paths):
            return True
    return False


def _deny(reason: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def decision(payload: dict):
    command = str((payload.get("tool_input") or {}).get("command") or "")
    if skips_hooks(command):
        return _deny(NO_VERIFY)
    if payload.get("agent_id") and wide_run(command):
        return _deny(WIDE)
    return None


def main() -> int:
    try:
        found = decision(json.load(sys.stdin))
    except Exception:  # noqa: BLE001 — сбой перехватчика не должен останавливать работу
        return 0
    if found:
        print(json.dumps(found, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

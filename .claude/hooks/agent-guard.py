#!/usr/bin/env python3
"""T-42: заслоны на обход перехватчиков и на широкий pytest у агента-исполнителя.

PreToolUse-перехватчик на Bash. Два правила, которые в тексте задания были и не сработали
(сессии 20d и 21-1):

1. `git commit` / `git push` с `--no-verify` (у коммита и `-n`) — отказ всем: перехватчик упал —
   чинить причину, а не обходить.
2. Агенту (в данных перехватчика есть `agent_id`) — отказ на pytest без файлов тестов или по
   каталогу и на полный `preflight.py`: исполнителю — `preflight.py --slice` и свои файлы тестов,
   полный прогон — CI ветки среза. Координатора правило не касается.

3. Агенту — потолок контекста (T-43): с 200 тыс. токенов — предупреждение (закоммитить, записка,
   сдать), с 250 тыс. разрешён только git: сохранить сделанное и сдать срез запиской. В 20d, 21-1 и
   21-2 исполнители проходили потолок без записки.

Остальные команды проходят без ответа; сбой разбора работу не блокирует.
"""

import json
import pathlib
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


_HEREDOC = re.compile(r"<<-?\s*['\"]?\w+['\"]?")
# перенаправления вывода и ввода: `2>&1`, `&> файл`, `> файл`, `>> файл`, `< файл`
_REDIRECT = re.compile(r"\d*>&\d+|&>>?\s*\S+|\d*>>?\s*\S+|<\s*\S+")


def _segments(command: str):
    # тело heredoc — данные, а не команды; перенаправления — не аргументы
    found = _HEREDOC.search(command)
    if found:
        command = command[: found.start()]
    command = _REDIRECT.sub(" ", command)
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


def _script(tokens: list[str]) -> str:
    """Файл, который запускает python (`uv run python x.py …`, `python3 x.py …`), иначе пусто."""
    for i, tok in enumerate(tokens[:-1]):
        if tok in ("python", "python3") or tok.endswith(("/python", "/python3")):
            return tokens[i + 1] if tokens[i + 1].endswith(".py") else ""
    return ""


def wide_run(command: str) -> bool:
    for tokens in _segments(command):
        if _script(tokens).endswith("preflight.py"):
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
        # путь в переменной (`$T`) не разобрать — не отказывать
        if not paths or any(".py" not in p and "$" not in p for p in paths):
            return True
    return False


WARN_AT, STOP_AT, BAND = 200_000, 250_000, 10_000
_GIT_ONLY = re.compile(
    r"^git(?:\s+-[Cc]\s+\S+)*\s+(add|commit|push|status|diff|log|stash|show|branch)\b"
)
OVER = (
    f"Отказ: контекст исполнителя выше {STOP_AT // 1000} тыс. токенов — потолок (T-43). Разрешён только git: "
    "закоммить и запушь сделанное, затем сдай срез последним сообщением — записка «сделано / осталось / где "
    "остановился». Остаток доделает свежий исполнитель."
)
NEAR = (
    f"Контекст исполнителя прошёл {WARN_AT // 1000} тыс. токенов из {STOP_AT // 1000} тыс. (T-43): доведи текущий шаг, "
    "закоммить и запушь, напиши записку «сделано / осталось / где остановился» и сдай срез. После "
    f"{STOP_AT // 1000} тыс. останется только git."
)


def contexts(payload: dict) -> list[int]:
    """Размер контекста агента на последних двух ответах — из его журнала рядом с журналом сессии."""
    session = pathlib.Path(str(payload.get("transcript_path") or ""))
    log = session.with_suffix("") / "subagents" / f"agent-{payload.get('agent_id')}.jsonl"
    if not log.is_file():
        return []
    with log.open("rb") as fh:
        fh.seek(0, 2)
        fh.seek(max(0, fh.tell() - 400_000))
        tail = fh.read().decode("utf-8", "replace").splitlines()
    sizes = []
    for line in tail:
        try:
            usage = (json.loads(line).get("message") or {}).get("usage") or {}
        except ValueError:
            continue
        size = sum(
            int(usage.get(k) or 0)
            for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        )
        if size:
            sizes.append(size)
    return sizes[-2:]


_FILTERS = {"head", "tail", "grep", "cut", "wc", "cat", "echo", "cd"}


def git_only(command: str) -> bool:
    """Только git (сохранить и посмотреть состояние) и безвредные фильтры его вывода."""
    return all(
        _GIT_ONLY.match(" ".join(tokens)) or tokens[0] in _FILTERS for tokens in _segments(command)
    )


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
    if not payload.get("agent_id"):
        return None
    if wide_run(command):
        return _deny(WIDE)
    sizes = contexts(payload)
    if not sizes:
        return None
    now, before = sizes[-1], (sizes[-2] if len(sizes) > 1 else 0)
    if now >= STOP_AT:
        return None if git_only(command) else _deny(OVER)
    if now >= WARN_AT and (before < WARN_AT or before // BAND != now // BAND):
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": NEAR}}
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

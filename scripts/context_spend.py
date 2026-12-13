#!/usr/bin/env python
"""На что сессия потратила контекст — счёт по её собственному журналу (T-56).

    uv run python scripts/context_spend.py              # журнал текущей сессии
    uv run python scripts/context_spend.py <файл.jsonl> --top 20

Простая рабочая сессия тянет один срез и кончает на 240–270 тыс. токенов. Чужую ленту целиком читать
дороже самой сессии, поэтому сессия считает себя сама: вход на первом шаге (правила, инструменты,
задание), контекст в конце и крупнейшие статьи — вывод какой команды, чтение какого файла, какой
скилл, агент или внешний инструмент. Статьи меряются знаками текста, попавшего в контекст: это доли,
а не точные токены (кириллица и код весят по-разному). Системные вложения журнала (снимок правил, списки
скиллов и инструментов) в статьи не идут — это и есть вход первого шага. Вывод — два десятка строк в передачу.
"""

from __future__ import annotations

import argparse
import collections
import importlib.util
import json
import pathlib
import re
import sys
import typing

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOP = 15
OWN = "свои рассуждения и ответы"
INBOX = "сообщения владельца и системы"
_SCRIPT = re.compile(r"\bscripts/[\w./-]+\.(?:py|sh)\b")
_SKIP_WORDS = {"cd", "uv", "run", "python", "python3", "bash", "sh", "env", "timeout"}


_READERS = {"sed", "grep", "cat", "head", "tail", "rg", "awk"}  # T-58: что читали кусками
_PATHLIKE = re.compile(r"^[\w./-]*[/.][\w./-]*\.(?:py|md|html|js|json|po|txt|yml|toml|css)$")


def _target(words: list[str]) -> str:
    """Файл, который команда чтения читает: последний аргумент, похожий на путь."""
    paths = [w.strip("'\"") for w in words[1:] if _PATHLIKE.match(w.strip("'\""))]
    return paths[-1].removeprefix(f"{ROOT}/") if paths else ""


def category(tool: str, tool_input: dict) -> str:
    """Статья расхода по вызову: скрипт, команда, файл, скилл, агент, внешний инструмент."""
    if tool == "Bash":
        command = tool_input.get("command", "")
        script = _SCRIPT.search(command)
        if script:
            return script.group(0)
        if "pytest" in command:
            return "pytest"
        for segment in re.split(r"&&|;|\|", command):
            words = [w for w in segment.split() if "=" not in w]
            if words and words[0] == "cd":
                continue
            for word in words:
                if word not in _SKIP_WORDS and not word.startswith("-"):
                    name = word.lstrip("(").rsplit("/", 1)[-1]
                    target = _target(words) if name in _READERS else ""
                    return f"{name} {target}" if target else name
        return "команда"
    if tool in ("Read", "Edit", "Write"):
        path = tool_input.get("file_path", "")
        mark = f"/{ROOT.name}/"
        path = path.split(mark, 1)[1] if mark in path else path
        return f"{'чтение' if tool == 'Read' else 'правка'} {path}"
    if tool == "Skill":
        return f"скилл {tool_input.get('skill', '?')}"
    if tool == "Agent":
        return f"агент {tool_input.get('subagent_type') or 'общий'}"
    return tool.rsplit("__", 1)[-1]


class Summary(typing.NamedTuple):
    found: bool = False
    steps: int = 0
    base: int = 0
    final: int = 0
    spent: tuple = ()


def read(path) -> list | None:
    """Строки журнала; битые пропускаются. Файла нет — `None`."""
    path = pathlib.Path(path) if path else None
    if not path or not path.is_file():
        return None
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _size(content) -> int:
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(_size(b.get("text", "")) if isinstance(b, dict) else _size(b) for b in content)
    return 0


def _context(usage: dict) -> int:
    return sum(
        usage.get(key, 0) or 0
        for key in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    )


def summarize(rows) -> Summary:
    if rows is None:
        return Summary()
    steps = base = final = 0
    spent = collections.Counter()
    calls = {}  # id вызова → статья
    seen = set()
    skill = ""  # текст скилла приходит сообщением следом за ответом вызова
    for row in rows:
        message = row.get("message") if isinstance(row.get("message"), dict) else {}
        content = message.get("content")
        if row.get("type") == "assistant":
            skill = ""
            key = message.get("id") or id(row)
            usage = message.get("usage") or {}
            if key not in seen and usage:
                seen.add(key)
                steps += 1
                base = base or _context(usage)
                final = _context(usage)
            for block in content if isinstance(content, list) else []:
                if block.get("type") == "tool_use":
                    name = category(block.get("name", "?"), block.get("input") or {})
                    calls[block.get("id")] = name
                    if name.startswith("правка "):  # тело правки — тоже текст в контексте
                        spent[name] += len(json.dumps(block.get("input"), ensure_ascii=False))
                else:
                    spent[OWN] += len(block.get("text") or block.get("thinking") or "")
        elif row.get("type") == "user":
            blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
            for block in blocks:
                if block.get("type") == "tool_result":
                    name = calls.get(block.get("tool_use_id"), "ответ без вызова")
                    spent[name] += _size(block.get("content"))
                    skill = name if name.startswith("скилл ") else skill
                else:
                    spent[skill or INBOX] += _size(block.get("text") or "")
    ranked = tuple((name, size) for name, size in spent.most_common() if size)
    return Summary(found=True, steps=steps, base=base, final=final, spent=ranked)


# T-58: вход первого шага по частям — из вложений журнала. Схемы инструментов и системный промпт среда
# кладёт в общий кэш (одинаковы у всех сессий, репозиторий их не задаёт); остальное — от репозитория
# (CLAUDE.md, правила, описания скиллов и агентов) и от задания.


def _skill_listing_parts(content: str) -> list[tuple[str, int]]:
    lines = content.splitlines(keepends=True)
    own = {p.name for p in (ROOT / ".claude" / "skills").glob("*") if p.is_dir()}
    mine = other = 0
    current = None
    for line in lines:
        if line.startswith("- "):
            current = line[2:].split(":", 1)[0].split(" (", 1)[0].strip()
        if current in own:
            mine += len(line)
        else:
            other += len(line)
    return [
        ("описания скиллов репозитория (.claude/skills)", mine),
        ("описания скиллов среды", other),
    ]


def input_parts(rows) -> tuple:
    """Части входа первого шага: (название, знаков), по убыванию; без журнала — пусто."""
    parts = collections.Counter()
    for row in rows or ():
        if row.get("type") == "assistant":  # дальше — уже не вход первого шага
            break
        att = row.get("attachment")
        if not isinstance(att, dict):
            continue
        kind = att.get("type", "")
        if kind == "prompt_snapshot" and "tools" in att:
            parts["системный промпт среды"] += len(
                json.dumps(att.get("systemPrompt"), ensure_ascii=False)
            )
            for tool in att.get("tools") or ():
                name = tool.get("name", "?") if isinstance(tool, dict) else "?"
                group = name.split("__")[1] if name.startswith("mcp__") else "встроенные"
                parts[f"схемы инструментов: {group}"] += len(json.dumps(tool, ensure_ascii=False))
        elif kind == "instructions":
            for item in att.get("files") or ():
                path = item.get("path", "?")
                # в CI имя папки встречается в пути дважды — режем по корню, а не по имени
                parts[path.removeprefix(f"{ROOT}/")] += len(item.get("content", ""))
        elif kind == "skill_listing":
            for name, size in _skill_listing_parts(att.get("content") or ""):
                parts[name] += size
        elif kind.startswith("agent_listing"):
            parts["описания агентов"] += len(json.dumps(att, ensure_ascii=False))
        elif kind != "prompt_snapshot":
            parts[f"вложение {kind}"] += len(json.dumps(att, ensure_ascii=False))
    return tuple((n, s) for n, s in parts.most_common() if s)


def input_report(rows, base_tokens: int = 0, *, top: int = TOP) -> str:
    parts = input_parts(rows)
    if not parts:
        return "вложений первого шага в журнале нет"
    total = sum(s for _n, s in parts) or 1
    lines = [
        f"Вход первого шага: {_thousands(base_tokens)} токенов, {total / 1000:.0f} тыс. знаков "
        "(по-русски знак дороже: доли знаков — не доли токенов):",
        "| часть | тыс. знаков | доля |",
    ]
    for name, size in parts[:top]:
        lines.append(f"| {name} | {size / 1000:.1f} | {100 * size / total:.0f} % |")
    return "\n".join(lines)


def _thousands(tokens: int) -> str:
    return f"{round(tokens / 1000)} тыс."


def report(summary: Summary, *, top: int = TOP) -> str:
    if not summary.found:
        return "журнал сессии не найден — передай путь к файлу `.jsonl` аргументом"
    total = sum(size for _name, size in summary.spent) or 1
    lines = [
        f"Контекст сессии: шагов {summary.steps} · вход на первом шаге {_thousands(summary.base)} · "
        f"в конце {_thousands(summary.final)} · прирост {_thousands(summary.final - summary.base)}",
        "Статьи — по знакам текста, попавшего в контекст (доля от учтённого; вход первого шага — отдельно):",
        "| статья | тыс. знаков | доля |",
    ]
    for name, size in summary.spent[:top]:
        lines.append(f"| {name} | {size / 1000:.1f} | {100 * size / total:.0f} % |")
    rest = summary.spent[top:]
    if rest:
        size = sum(s for _n, s in rest)
        lines.append(
            f"| остальное ({len(rest)}) | {size / 1000:.1f} | {100 * size / total:.0f} % |"
        )
    return "\n".join(lines)


def _current_journal() -> str:
    """Журнал текущей сессии — тем же поиском, что у `agent-guard.py --report` (T-51)."""
    spec = importlib.util.spec_from_file_location(
        "agent_guard", ROOT / ".claude" / "hooks" / "agent-guard.py"
    )
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    return guard._latest_session()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("journal", nargs="?")
    parser.add_argument("--top", type=int, default=TOP)
    parser.add_argument("--input", action="store_true", help="из чего вход первого шага (T-58)")
    args = parser.parse_args(argv)
    rows = read(args.journal or _current_journal())
    summary = summarize(rows)
    print(report(summary, top=args.top))
    if args.input:
        print(input_report(rows, summary.base, top=args.top))
    return 0


if __name__ == "__main__":
    sys.exit(main())

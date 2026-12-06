#!/usr/bin/env python
"""Сколько агент искал и читал до первой правки и читал ли карту области (T-30).

    uv run python scripts/agent_reads.py                # журналы агентов последней сессии
    uv run python scripts/agent_reads.py <папка|файл…>  # явные журналы agent-*.jsonl

Карты областей (T-24) должны заменять серию поисков: исполнитель открывает раздел карты и идёт к
нужной функции. Проверка — числом: вызовов чтения и поиска до первой правки у агентов, читавших карту,
против не читавших; шаги и контекст в конце — как в `agent_steps.py`; модель — проба T-29. Строки
таблицы — в передачу, итог по стопке — в `docs/dev-stats-history.md`.
"""

from __future__ import annotations

import dataclasses
import json
import pathlib
import re
import sys

PROJECTS = pathlib.Path.home() / ".claude" / "projects"
EDITS = ("Edit", "Write", "NotebookEdit", "MultiEdit")
READS = ("Read", "Grep", "Glob")
# Bash-команда считается чтением, если в ней есть просмотр или поиск по файлам
_BASH_READ = re.compile(r"(?:^|[\s;&|(])(?:cat|sed\s+-n|grep|rg|head|tail|find|ls|wc|awk)\b")
_MAP = "docs/codemap-"


@dataclasses.dataclass
class AgentStats:
    name: str
    model: str
    steps: int
    reads_before_edit: int
    first_edit: int | None
    map_read: bool
    context_end: int
    cost: float | None = None  # T-40: оценка, $


#: T-40: $/млн токенов — вход, вывод, чтение кэша (цены на 2026-11-03; запись в кэш — 1,25 × входа).
#: Оценка для сравнения агентов между собой, не счёт.
PRICES = {"sonnet": (2.0, 10.0, 0.10), "opus": (4.0, 20.0, 0.20), "fable": (8.0, 40.0, 0.20)}


def cost_of(model: str, usages) -> float | None:
    price = next((p for key, p in PRICES.items() if key in (model or "").lower()), None)
    if price is None:
        return None
    inp, out, cached = price
    total = 0.0
    for u in usages:
        total += int(u.get("input_tokens") or 0) * inp + int(u.get("output_tokens") or 0) * out
        total += int(u.get("cache_read_input_tokens") or 0) * cached
        total += int(u.get("cache_creation_input_tokens") or 0) * inp * 1.25
    return total / 1e6


def _tools(entry: dict) -> list[dict]:
    content = (entry.get("message") or {}).get("content")
    if not isinstance(content, list):
        return []
    return [c for c in content if isinstance(c, dict) and c.get("type") == "tool_use"]


def _is_read(tool: dict) -> bool:
    if tool.get("name") in READS:
        return True
    if tool.get("name") == "Bash":
        return bool(_BASH_READ.search(str((tool.get("input") or {}).get("command", ""))))
    return False


def _context(entry: dict) -> int:
    usage = (entry.get("message") or {}).get("usage") or {}
    keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    return sum(int(usage.get(k) or 0) for k in keys)


def stats(path: pathlib.Path) -> AgentStats:
    meta_path = path.with_name(path.name.removesuffix(".jsonl") + ".meta.json")
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    steps = reads = 0
    first_edit = None
    map_read = False
    context_end = 0
    usages: dict[str, dict] = {}  # один ответ модели записан несколькими строками — считаем раз
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if entry.get("type") != "assistant":
            continue
        context_end = _context(entry) or context_end
        message = entry.get("message") or {}
        usages[message.get("id") or str(len(usages))] = message.get("usage") or {}
        tools = _tools(entry)
        if not tools:
            continue
        steps += 1
        for tool in tools:
            if _is_read(tool) and _MAP in json.dumps(tool.get("input") or {}, ensure_ascii=False):
                map_read = True
            if first_edit is None and tool.get("name") in EDITS:
                first_edit = steps
            elif first_edit is None and _is_read(tool):
                reads += 1
    return AgentStats(
        name=meta.get("description") or path.stem,
        model=meta.get("model") or "",
        steps=steps,
        reads_before_edit=reads,
        first_edit=first_edit,
        map_read=map_read,
        context_end=context_end,
        cost=cost_of(meta.get("model") or "", usages.values()),
    )


def collect(target: pathlib.Path) -> list[AgentStats]:
    files = [target] if target.is_file() else sorted(target.rglob("agent-*.jsonl"))
    return [stats(f) for f in files]


def latest_session() -> pathlib.Path | None:
    dirs = [d for d in PROJECTS.glob("*/*/subagents") if d.is_dir()]
    return max(dirs, key=lambda d: d.stat().st_mtime) if dirs else None


def _k(n: int) -> str:
    return f"{n // 1000} тыс" if n else "—"


def table(rows: list[AgentStats]) -> str:
    out = [
        "| агент | модель | шагов | чтений до правки | карта | контекст в конце | расход, $ (оценка) |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        reads = f"{r.reads_before_edit}" + ("" if r.first_edit else " (правок нет)")
        out.append(
            f"| {r.name} | {r.model or '—'} | {r.steps} | {reads} | {'да' if r.map_read else 'нет'} "
            f"| {_k(r.context_end)} | {'—' if r.cost is None else f'{r.cost:.2f}'} |"
        )
    known = [r.cost for r in rows if r.cost is not None]
    if known:
        out.append(
            f"\nИтого по агентам с известной моделью: {sum(known):.2f} $ (оценка, без координатора)"
        )
    editors = [r for r in rows if r.first_edit]
    for label, group in (
        ("с картой", [r for r in editors if r.map_read]),
        ("без карты", [r for r in editors if not r.map_read]),
    ):
        if group:
            mean = sum(r.reads_before_edit for r in group) / len(group)
            out.append(
                f"\nИсполнители {label}: {len(group)}, чтений до правки в среднем {mean:.1f}"
            )
    return "\n".join(out)


def main(argv: list[str]) -> int:
    targets = [pathlib.Path(a) for a in argv] or [latest_session()]
    if not targets or targets[0] is None:
        print("журналов агентов не найдено (~/.claude/projects/*/*/subagents)")
        return 1
    rows = [row for t in targets for row in collect(t)]
    print(table(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

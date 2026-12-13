#!/usr/bin/env python
"""Кто сколько прочитал: разбор таблицы «агент · шагов · контекст в конце» из передачи (T-25.4).

    uv run python scripts/agent_steps.py docs/fb33-handoff-2026-11-24.md

Чтение из кэша — главная статья счёта (сессия 18a: 52 %). Оно равно «шаги × контекст», а контекст
растёт с каждым шагом, поэтому агент на 400 шагов стоит примерно в 16 раз дороже агента на 100.
Срез M6c2b: исполнитель на 401 шаг с контекстом 544 тыс. токенов — около 40 % чтения сессии.
Оценка грубая (контекст считается растущим равномерно от базы до конечного), но порядок показывает.
"""

from __future__ import annotations

import pathlib
import re
import sys

MAX_STEPS = 150
MAX_CONTEXT = 250_000
#: T-40: координатору владелец дал 200 шагов; у `sonnet` шаги дёшевы — потолок только по контексту
#: (сессия 20c: самый длинный прогон `sonnet`, 114 шагов, получил самое чистое ревью).
COORDINATOR_STEPS = 200


def step_cap(agent: str) -> int | None:
    name = agent.lower()
    if "координатор" in name or "coordinator" in name:
        return COORDINATOR_STEPS
    return None if "sonnet" in name else MAX_STEPS


BASE_CONTEXT = 30_000  # с чем агент стартует: правила проекта, скиллы, бриф

_SIZE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(тыс|млн)")


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _steps(cell: str) -> int | None:
    numbers = [int(n) for n in re.findall(r"\d+", cell)]
    return sum(numbers) if numbers else None


def _context(cell: str) -> int | None:
    found = _SIZE.search(cell)
    if not found:
        return None
    value = float(found.group(1).replace(",", "."))
    return int(value * (1_000 if found.group(2) == "тыс" else 1_000_000))


def _is_header(cells: list[str]) -> bool:
    # T-67: регистр заголовка не важен (§44 передачи стопки 23 писал строчными), важен порядок столбцов —
    # таблица `agent_reads.py` («агент | модель | шагов») сюда не попадает
    return len(cells) >= 3 and cells[0].lower() == "агент" and cells[1].lower().startswith("шагов")


def tables(text: str) -> list[list[dict]]:
    """Все таблицы шагов файла; каждая — список строк `agent`, `steps`, `context`."""
    out: list[list[dict]] = []
    current: list[dict] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("|") and _is_header(_cells(stripped)):
            current = []
            out.append(current)
        elif current is not None and stripped.startswith("|"):
            cells = _cells(stripped)
            if len(cells) >= 3 and not set(cells[0]) <= set("-: "):
                current.append(
                    {"agent": cells[0], "steps": _steps(cells[1]), "context": _context(cells[2])}
                )
        else:
            current = None
    return [rows for rows in out if rows]


def shares(rows: list[dict]) -> list[dict]:
    """Оценка чтения по агентам и их доли, самые дорогие — первыми; неизмеренные — в конце."""
    out = []
    for r in rows:
        measured = r["steps"] is not None and r["context"] is not None
        read = r["steps"] * (BASE_CONTEXT + r["context"]) // 2 if measured else None
        out.append({**r, "read": read})
    total = sum(r["read"] for r in out if r["read"] is not None)
    for r in out:
        r["share"] = round(100 * r["read"] / total) if r["read"] is not None and total else None
    return sorted(out, key=lambda r: -(r["read"] or -1))


def report(text: str) -> str:
    found = tables(text)
    if not found:
        return "таблиц шагов не найдено (заголовок «| Агент | Шагов | Контекст в конце |»)"
    lines = [
        f"Потолок агента: {MAX_STEPS} шагов или {MAX_CONTEXT // 1000} тыс. токенов контекста "
        f"(координатор — {COORDINATOR_STEPS} шагов; `sonnet` — только контекст)."
    ]
    for number, rows in enumerate(found, 1):
        lines += ["", f"Таблица {number}:"]
        for r in shares(rows):
            if r["read"] is None:
                lines.append(f"- {r['agent']}: не измерен (нет числа шагов или контекста)")
                continue
            cap = step_cap(r["agent"])
            over = (cap is not None and (r["steps"] or 0) > cap) or (
                r["context"] or 0
            ) > MAX_CONTEXT
            mark = " — выше потолка: дальше должен был идти свежий агент по записке" if over else ""
            lines.append(
                f"- {r['agent']}: {r['share']} % чтения (≈ {r['read'] / 1e6:.1f} млн; "
                f"{r['steps']} шагов, контекст {r['context'] // 1000} тыс.){mark}"
            )
    return "\n".join(lines)


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 1
    print(report(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")))
    return 0


if __name__ == "__main__":
    sys.exit(main())

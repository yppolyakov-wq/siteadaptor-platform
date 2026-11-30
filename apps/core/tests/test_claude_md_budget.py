"""Замок размера `CLAUDE.md` (T-12, 2026-11-13).

Файл грузится целиком в каждую сессию и каждому субагенту. За полгода он вырос до 618 КБ:
в §3 дописывали хронологию, которой место в `docs/build-log.md`. Тест не даёт этому
повториться — история идёт в журнал, решения и единые модули в `docs/project-memory.md`,
грабли в `docs/pitfalls.md`.
"""

import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]
BUDGET_BYTES = 45_000


def test_claude_md_stays_within_budget():
    size = (ROOT / "CLAUDE.md").stat().st_size
    assert size <= BUDGET_BYTES, (
        f"CLAUDE.md = {size} байт при бюджете {BUDGET_BYTES}. Хронологию перенесите в "
        "docs/build-log.md, решения владельца и единые модули — в docs/project-memory.md, "
        "грабли — в docs/pitfalls.md; в §3 остаются две-три строки «сейчас»."
    )


def test_claude_md_points_to_memory_docs():
    text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    for doc in ("build-log.md", "project-memory.md", "pitfalls.md", "task-catalog.md"):
        assert doc in text, f"CLAUDE.md потерял ссылку на docs/{doc}"
        assert (ROOT / "docs" / doc).exists(), f"docs/{doc} не существует"


def test_status_section_keeps_only_recent_history():
    # T-23.3 (2026-11-30): §3 накопил 14 строк «Ранее» — 6,7 КБ, которые каждая сессия и каждый
    # агент читали на каждом шаге. История живёт в docs/build-log.md.
    text = (pathlib.Path(__file__).resolve().parents[3] / "CLAUDE.md").read_text(encoding="utf-8")
    earlier = [line for line in text.splitlines() if line.startswith("- **Ранее")]
    assert len(earlier) <= 3, (
        "в CLAUDE.md §3 больше трёх строк «Ранее»: самую старую перенеси дословно в "
        "docs/claude-md-archive-2026-11-30.md"
    )

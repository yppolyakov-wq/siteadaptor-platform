#!/usr/bin/env python
"""Отчёт закрытия стопки — из фактов, а не по памяти; состав передачи — проверкой (T-46).

    uv run python scripts/stack_report.py --stack 23 --branch claude/fb33-stack23   # заготовка абзацев
    uv run python scripts/stack_report.py --stack SE-5a.1 --branch claude/se5a1-csrf-cache   # задача с ID (T-46.2)
    uv run python scripts/stack_report.py --check                                    # состав передачи

Список «что не забыть при закрытии» — `scripts/stack_close.py` (T-14.4); он зовёт отсюда `gaps`.

Стопка 22 закрыта передачей без расхода, красных прогонов CI, таблицы находок ревью и отчёта
перехватчика: требования жили только в тексте задания, а сессию запустили без него. Заготовка печатает
то, что берётся из git, CI и журнала перехватчика; расход и причины красных прогонов дописывает сессия.
Замок `test_stack_report.py` падает в CI, если в разделе закрытия стопки (с 23-й) нет обязательной части.
"""

from __future__ import annotations

import argparse
import collections
import json
import pathlib
import re
import subprocess
import sys
import typing

ROOT = pathlib.Path(__file__).resolve().parents[1]
HANDOFF = ROOT / "docs" / "fb33-handoff-2026-11-24.md"
JOURNAL = ROOT / "docs" / "skill-feedback.md"
REPO = "yppolyakov-wq/siteadaptor-platform"
#: с какой стопки состав передачи обязателен (22-я закрыта до правила)
FIRST_ENFORCED = 23

REQUIRED = (
    ("расход", r"расход"),
    ("красные прогоны CI", r"красны\w+ прогон\w* CI|красных CI"),
    ("находки ревью", r"находк\w+ ревью"),
    ("отчёт перехватчика", r"agent-guard"),
    ("отступления от плана", r"отступлени\w+|отклонени\w+"),
    ("карты областей", r"Карты областей"),
)
#: часть, обязательная только в разделах от даты (T-59): закрытые раньше не правим задним числом.
#: «Карты областей» заготовка ставит с T-57 (2026-12-12); требование — с первого дня после T-59.
SINCE = {"карты областей": "2026-12-14"}
_DATE = re.compile(r"\((\d{4}-\d{2}-\d{2})")


def section_date(title: str) -> str:
    """Дата раздела из шапки «… (2026-12-07…08)» — первая; без даты — пусто (раздел до правила)."""
    m = _DATE.search(title)
    return m.group(1) if m else ""


#: раздел передачи: «## 18. Стопка 23, …» или задача с ID — «## 20. SE-5a.1, …» (T-46.2)
_HEAD = re.compile(r"^## (\d+)\. (?:Стопка (\d+)\b|([A-Z][A-Za-z]*-\d[\w.]*\w))([^\n]*)$", re.M)


def stack_arg(value: str) -> int | str:
    """Номер стопки FB-33 или ID задачи (`SE-5a.1`)."""
    return int(value) if value.isdigit() else value


def label(stack: int | str) -> str:
    """Как стопка или задача названа в документах, журнале и темах коммитов."""
    return f"FB-33 стопка {stack}" if isinstance(stack, int) else stack


def _name(stack: int | str) -> str:
    return f"стопка {stack}" if isinstance(stack, int) else stack


def _enforced(stack: int | str) -> bool:
    return not isinstance(stack, int) or stack >= FIRST_ENFORCED


class Section(typing.NamedTuple):
    number: int
    stack: int | str
    title: str
    body: str

    @property
    def closing(self) -> bool:
        return "закрыти" in self.title.lower()


def sections(text: str) -> list[Section]:
    out = []
    for m in _HEAD.finditer(text):
        end = text.find("\n## ", m.end())
        body = text[m.end() : end if end != -1 else len(text)]
        stack = int(m.group(2)) if m.group(2) else m.group(3)
        out.append(Section(int(m.group(1)), stack, m.group(4), body))
    return out


def missing(body: str, date: str = "") -> list[str]:
    return [
        name
        for name, pattern in REQUIRED
        if (name not in SINCE or date >= SINCE[name]) and not re.search(pattern, body, re.I)
    ]


def check(text: str) -> list[str]:
    return [
        f"§{s.number} ({_name(s.stack)}): нет части «{name}»"
        for s in sections(text)
        if s.closing and _enforced(s.stack)
        for name in missing(s.body, section_date(s.title))
    ]


def gaps(text: str, stack: int | str) -> list[str]:
    """Чего не хватает в разделе закрытия этой стопки — для `stack_close.py` (любая стопка)."""
    closing = [s for s in sections(text) if s.stack == stack and s.closing]
    if not closing:
        return [f"в передаче нет раздела закрытия {_name(stack).replace('стопка', 'стопки')}"]
    return [
        f"§{closing[-1].number}: нет части «{name}»"
        for name in missing(closing[-1].body, section_date(closing[-1].title))
    ]


def _slice(subject: str, stack: int | str) -> str | None:
    # стопка: «FB-33 ст.22 22a: …»; задача с ID: «SE-5a.1 A: …»
    head = rf"ст\.\s*{stack}" if isinstance(stack, int) else rf"(?<![\w.-]){re.escape(stack)}"
    found = re.search(rf"{head}\s+([0-9A-Za-zА-Яа-я]+)\s*:", subject)
    return found.group(1) if found else None


def review_commits(subjects: list[str], stack: int | str) -> dict[str, int]:
    """Сколько коммитов «правки ревью» у каждого среза стопки — по темам коммитов."""
    out: collections.Counter = collections.Counter()
    for subject in subjects:
        name = _slice(subject, stack)
        if name and re.search(r"ревью", subject, re.I):
            out[name] += 1
    return dict(out)


def journal_rows(journal: str, stack: int | str) -> dict[str, int]:
    out: collections.Counter = collections.Counter()
    # T-67: строка журнала пишет срез в скобках «… (23b)» или через точку «… · 23b»;
    # после точки — те же символы, что в имени среза темы коммита (`_slice`)
    pattern = rf"^\|[^|]*\|\s*{re.escape(label(stack))}(?: \(([^)]+)\)| · ([0-9A-Za-zА-Яа-я]+))"
    for paren, dot in re.findall(pattern, journal, re.M):
        out[paren or dot] += 1
    return dict(out)


def unjournalled(subjects: list[str], journal: str, stack: int | str) -> list[str]:
    """Срезы, у которых правки ревью были, а строк в журнале находок нет."""
    rows = journal_rows(journal, stack)
    return sorted(name for name in review_commits(subjects, stack) if name not in rows)


def red_runs(runs: list[dict]) -> tuple[list[dict], int]:
    red = [
        {"sha": r["head_sha"][:9], "title": r.get("display_title", ""), "id": r.get("id")}
        for r in runs
        if r.get("conclusion") == "failure"
    ]
    return red, sum(1 for r in runs if r.get("conclusion") == "cancelled")


def _out(*cmd: str) -> str:
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False, cwd=ROOT)
    return done.stdout


def maps_line(drift: str) -> str:
    """Строка заготовки о картах областей по выводу `map_drift.py` (T-57)."""
    drift = drift.strip()
    if not drift:
        return "- **Карты областей.** не проверено: `scripts/map_drift.py` ничего не вывел — прогони сам."
    if drift.startswith("карты не отстали"):
        return "- **Карты областей.** ✓ " + drift + "."
    return (
        "- **Карты областей.** ✗ новых имён нет в картах — допиши карту области тем же коммитом (T-32):\n"
        + "\n".join("  " + line for line in drift.splitlines())
    )


def draft(stack: int | str, branch: str, base: str) -> str:
    subjects = _out("git", "log", "--format=%s", f"{base}..origin/{branch}").splitlines()
    # журнал находок — из ветки стопки, а не из рабочего дерева
    journal = _out("git", "show", f"origin/{branch}:docs/skill-feedback.md") or JOURNAL.read_text(
        encoding="utf-8"
    )
    try:
        runs = json.loads(
            # только полный прогон: короткий `ci-docs.yml` красных тестов кода не видит (FB-33 34a)
            _out(
                "gh",
                "api",
                f"repos/{REPO}/actions/workflows/ci.yml/runs?branch={branch}&per_page=100",
            )
            or "{}"
        ).get("workflow_runs", [])
    except ValueError:
        runs = []
    red, cancelled = red_runs(runs)
    reviews = review_commits(subjects, stack)
    rows = journal_rows(journal, stack)
    lines = [
        f"Заготовка закрытия «{label(stack)}» (ветка `{branch}`, {len(subjects)} коммитов от `{base}`).",
        "",
        "- **Расход.** <впиши: всего $ и по моделям — `get_session` своей сессии, `usage.cost_usd`>",
        f"- **Красные прогоны CI.** {len(red)}"
        + (f", отменённых {cancelled}" if cancelled else "")
        + (":" if red else " — нет." if runs else " — CI не ответил, проверь вручную."),
    ]
    lines += [f"  - `{r['sha']}` {r['title'][:70]} — <причина: тест и чем закрыто>" for r in red]
    lines.append(
        "- **Находки ревью.** Таблица «срез · ревьюеры · CRITICAL/HIGH/MEDIUM/LOW · суть HIGH · "
        "коммиты правок» — по отчётам ревьюеров. Коммитов правок ревью: "
        + (", ".join(f"{k} — {v}" for k, v in sorted(reviews.items())) or "нет")
        + "; строк журнала: "
        + (", ".join(f"{k} — {v}" for k, v in sorted(rows.items())) or "нет")
        + "."
    )
    gap = unjournalled(subjects, journal, stack)
    if gap:
        lines.append(
            "  ✗ правки ревью без строки в `docs/skill-feedback.md`: "
            + ", ".join(gap)
            + " — допиши."
        )
    guard = _out(sys.executable, str(ROOT / ".claude" / "hooks" / "agent-guard.py"), "--report")
    lines.append("- **Перехватчик `agent-guard`.** " + (guard.strip() or "журнала нет."))
    drift = _out(sys.executable, str(ROOT / "scripts" / "map_drift.py"), "--base", base)
    lines.append(maps_line(drift))
    lines.append(
        "- **Отступления от плана.** <впиши каждое: что, почему, чьё решение и где оно в ленте; "
        "изменение охраняемых эталонов и `GUARD_DIGEST` — только после сообщения владельца>"
    )
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="Отчёт закрытия стопки (T-46)")
    ap.add_argument("--stack", type=stack_arg, help="номер стопки или ID задачи (SE-5a.1)")
    ap.add_argument("--branch")
    ap.add_argument("--base", default="origin/main")
    ap.add_argument("--check", action="store_true", help="проверить состав передачи")
    args = ap.parse_args()
    if args.check:
        found = check(HANDOFF.read_text(encoding="utf-8"))
        print("\n".join(found) or "передача: состав разделов закрытия в порядке")
        return 1 if found else 0
    if not (args.stack and args.branch):
        ap.error("нужны --stack и --branch (или --check)")
    print(draft(args.stack, args.branch, args.base))
    return 0


if __name__ == "__main__":
    sys.exit(main())

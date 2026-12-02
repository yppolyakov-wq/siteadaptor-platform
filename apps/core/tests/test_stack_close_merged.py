"""Замок пункта «ветки срезов влиты» в `scripts/stack_close.py` (T-26, 2026-12-02).

Завершающая сессия стопки 18 записала в передаче «последним — свод M6b4.1», выдала порядок выката и
попросила «своди»; пяти коммитов среза в верхушке не было. Команда закрытия этого не видела: она
сверяла файлы срезов с планом, но не то, что ветки срезов дошли до верхушки. Отдельным файлом —
ветка стопки 18 правит `test_stack_close.py`.
"""

import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]

PLAN = (
    "## 11. Срезы\n\n| Срез | Зависит от | Свои файлы | Общие файлы | Эталоны | Ветка |\n"
    "|---|---|---|---|---|---|\n"
    "| M6b4 | — | `apps/tenants/demo_kits.py` | — | 0 | `claude/m6-m6b4` |\n"
    "| M6b4.1 | M6b4 | `apps/tenants/demo_fingerprint.py` | — | 0 | `claude/m6-m6b4..claude/m6-m6b4-1` |\n"
    "| P19 | M6b4.1 | `docs/x.md` | — | 0 | |\n"
)


def _mod():
    spec = importlib.util.spec_from_file_location(
        "stack_close", ROOT / "scripts" / "stack_close.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _slices():
    return _mod()._load("plan_check").parse(PLAN)


def test_slice_branch_ahead_of_the_tip_is_named_with_the_number_of_commits():
    m = _mod()
    ahead = {"claude/m6-m6b4": 0, "claude/m6-m6b4-1": 5}
    found = m.unmerged_slices(_slices(), "HEAD", ahead=lambda ref, branch: ahead[branch])
    assert len(found) == 1
    assert "M6b4.1" in found[0] and "claude/m6-m6b4-1" in found[0] and "5" in found[0]
    # срез без ветки сверять нечем — о нём говорит сверка плана, здесь он не «влит» и не «не влит»
    assert not any("P19" in line for line in found)


def test_branch_that_git_cannot_read_is_reported_not_assumed_merged():
    m = _mod()
    found = m.unmerged_slices(_slices(), "HEAD", ahead=lambda ref, branch: None)
    assert len(found) == 2 and all("не читается" in line for line in found)


def test_closing_fails_and_does_not_ask_for_the_owner_word_while_a_slice_is_not_merged():
    m = _mod()
    state = {
        "history": "| 2026-12-01 | FB-33 стопка 18 | 1 |\n",
        "journal": "## Тренд\n| FB-33 стопка 18 | 1 |\n## Находки\n",
        "build_log": "## 2026-12-01 — FB-33 стопка 18: закрытие\n",
        "claude": "- **Сейчас**: FB-33 стопка 18 — M6\n",
        "wip": [],
        "merged": False,
        "map_status": "в работе",
        "plan_problems": [],
        "unmerged": ["M6b4.1: claude/m6-m6b4-1 — 5 коммитов не в верхушке"],
    }
    failed = [name for ok, name, _ in m.checks("FB-33 стопка 18", "18", state) if ok is False]
    assert failed == ["ветки срезов влиты", "ветка в main"]
    # без плана пункт не «✓», а «не проверено»
    state["unmerged"] = None
    row = next(r for r in m.checks("FB-33 стопка 18", "18", state) if r[1] == "ветки срезов влиты")
    assert row[0] is None

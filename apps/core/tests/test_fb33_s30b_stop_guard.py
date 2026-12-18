"""FB-33 30b (A3): перехватчик остановки берёт ветку стопки из плана, а не из `HEAD`.

Стопка 29: диспетчер жил на `claude/dispatch-state`, `stop-guard` сверял `HEAD` — список закрытия
не находился (план называет другую ветку), а незапушенное, свежий main и CI считались по ветке
диспетчера. Теперь: план стопки «в работе» объявляет «Одна ветка стопки `claude/…`»
(`plan_check.stack_branch`) → все пункты — по `origin/<ветка>` после `git fetch`, закрытие —
`stack_close.py --ref origin/<ветка> --one-branch`. План без объявления — прежнее поведение.
"""

import importlib.util
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _plan_check():
    return _load(ROOT / "scripts" / "plan_check.py", "plan_check_s30b")


def _stop():
    return _load(ROOT / ".claude" / "hooks" / "stop-guard.py", "stop_guard_s30b")


# --- plan_check.stack_branch ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "branch"),
    [
        ("- Одна ветка стопки `claude/fb33-stack26`; волна B — от верхушки", "claude/fb33-stack26"),
        ("- **Одна ветка стопки** `claude/fb33-stack30` (от `origin/x`)", "claude/fb33-stack30"),
        ("- Одна ветка стопки `claude/fb33-stack28` (решение 7); волны", "claude/fb33-stack28"),
        ("## 0\n\nКаждый срез — своя ветка `claude/fb33-s25a`.", None),
        ("    ветку брать из плана (строка «Одна ветка стопки `claude/…`» §0)", None),
        ("- Одна ветка стопки `--evil` — не имя ветки", None),
    ],
)
def test_stack_branch_reads_the_declaration(text, branch):
    assert _plan_check().stack_branch(text) == branch


@pytest.mark.parametrize("n", [26, 27, 28, 29, 30])
def test_stack_branch_of_the_real_plans(n):
    plans = sorted((ROOT / "docs").glob(f"fb33-stack{n}-plan-*.md"))
    assert plans, n
    text = plans[0].read_text(encoding="utf-8")
    assert _plan_check().stack_branch(text) == f"claude/fb33-stack{n}"


# --- stop-guard: ветка из плана -------------------------------------------------------------------


def _tree(tmp_path, plan_line):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "fb33-map.md").write_text(
        "| Стопка | Статус | Тема | План | Ветка | Заметка |\n|---|---|---|---|---|---|\n"
        "| 30 | в работе | x | `fb33-stack30-plan-2026-12-18.md` | — | — |\n",
        encoding="utf-8",
    )
    (docs / "fb33-stack30-plan-2026-12-18.md").write_text(
        f"# План\n\n{plan_line}\n", encoding="utf-8"
    )
    return tmp_path


class _Git:
    """Подмена `_git`: отвечает по первым словам, записывает вызовы."""

    def __init__(self, head):
        self.head, self.calls = head, []

    def __call__(self, *args, timeout=15):
        self.calls.append(args)
        if args[:2] == ("rev-parse", "--abbrev-ref"):
            return 0, self.head
        if args[:2] == ("rev-parse", "--verify"):
            return 0, "abc"
        if args[0] == "rev-list":
            return 0, "3" if args[-1].startswith("origin/main..") else "0"
        if args[0] == "rev-parse":
            return 0, "abc123"
        if args[0] == "status":
            return 0, " M x.py"
        return 0, ""


@pytest.fixture
def stack_run(monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="  ✗ ветка в main — нет\n", stderr="")

    return calls, fake_run


def _gather(monkeypatch, tmp_path, plan_line, head, stack_run):
    s = _stop()
    monkeypatch.setattr(s, "ROOT", _tree(tmp_path, plan_line))
    git = _Git(head)
    monkeypatch.setattr(s, "_git", git)
    monkeypatch.setattr(s, "_ci", lambda sha: ("completed", "success"))
    calls, fake_run = stack_run
    monkeypatch.setattr(s.subprocess, "run", fake_run)
    return s.gather(), git.calls, calls


def test_one_branch_plan_closes_by_the_branch_with_both_flags(monkeypatch, tmp_path, stack_run):
    state, _, runs = _gather(
        monkeypatch,
        tmp_path,
        "- **Одна ветка стопки** `claude/fb33-stack30`",
        "claude/fb33-stack30",
        stack_run,
    )
    close = [c for c in runs if "scripts/stack_close.py" in c]
    assert close, runs
    cmd = close[0]
    assert "--one-branch" in cmd
    assert cmd[cmd.index("--ref") + 1] == "origin/claude/fb33-stack30"
    assert state["ahead"] == 3


def test_dispatcher_head_gets_the_same_call_and_no_item_is_about_head(
    monkeypatch, tmp_path, stack_run
):
    state, git_calls, runs = _gather(
        monkeypatch,
        tmp_path,
        "- **Одна ветка стопки** `claude/fb33-stack30`",
        "claude/dispatch-state",
        stack_run,
    )
    close = [c for c in runs if "scripts/stack_close.py" in c]
    assert close and "--one-branch" in close[0]
    assert close[0][close[0].index("--ref") + 1] == "origin/claude/fb33-stack30"
    assert ("fetch", "-q", "origin", "main", "claude/fb33-stack30") in git_calls
    about_head = [
        c for c in git_calls if "HEAD" in " ".join(c) and c[:2] != ("rev-parse", "--abbrev-ref")
    ]
    assert not about_head, about_head
    assert not state["dirty"] and not state["unpushed"], "дерево диспетчера — не стопка"
    assert state["ahead"] == 3


def test_plan_without_declaration_keeps_the_old_call(monkeypatch, tmp_path, stack_run):
    _, git_calls, runs = _gather(
        monkeypatch,
        tmp_path,
        "Срезы — ветки `claude/fb33-stack30` и др.",
        "claude/fb33-stack30",
        stack_run,
    )
    close = [c for c in runs if "scripts/stack_close.py" in c]
    assert close, runs
    assert "--one-branch" not in close[0] and "--ref" not in close[0]
    assert ("fetch", "-q", "origin", "main") in git_calls


def test_unreadable_plan_keeps_the_old_behaviour(monkeypatch, tmp_path, stack_run):
    s = _stop()
    monkeypatch.setattr(s, "_plan_branch", lambda path: (_ for _ in ()).throw(OSError("x")))
    monkeypatch.setattr(s, "ROOT", _tree(tmp_path, "- **Одна ветка стопки** `claude/fb33-stack30`"))
    monkeypatch.setattr(s, "_git", _Git("claude/fb33-stack30"))
    monkeypatch.setattr(s, "_ci", lambda sha: None)
    calls, fake_run = stack_run
    monkeypatch.setattr(s.subprocess, "run", fake_run)
    state = s.gather()
    assert state["ahead"] == 3 and state["dirty"], "сбой разбора — прежний сбор по HEAD, не тишина"


def test_every_caller_of_stack_close_knows_the_one_branch_mode():
    callers = []
    for path in [*(ROOT / ".claude" / "hooks").glob("*.py"), *(ROOT / "scripts").glob("*.py")]:
        text = path.read_text(encoding="utf-8")
        if path.name != "stack_close.py" and re.search(r"[\"']scripts/stack_close\.py[\"']", text):
            callers.append(path)
            assert "--one-branch" in text, f"{path.name} зовёт stack_close без режима одной ветки"
    assert callers, "детектор ослеп: stop-guard зовёт stack_close"

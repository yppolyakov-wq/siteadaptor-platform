"""T-40: отпечаток сторожа эталонов пересчитывает только координатор.

Сессия 20c, срез A1b: правка ревью меняла 25 эталонов и отпечаток сторожа M6 (`GUARD_DIGEST`);
исполнитель пересчитал отпечаток сам, чтобы пройти проверку. Правило «сторож красный — стоп» в
тексте было и не сработало; поймал координатор. Перехватчик `.claude/hooks/guard-digest.py`
отказывает `git commit`, если в коммит идёт изменённая строка отпечатка, пока в команде нет отметки
координатора `COORDINATOR_GUARD_OK=1`.
"""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
HOOK = ROOT / ".claude" / "hooks" / "guard-digest.py"


def _mod():
    spec = importlib.util.spec_from_file_location("guard_digest", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


DIFF = (
    "diff --git a/apps/core/tests/test_x.py b/apps/core/tests/test_x.py\n"
    "@@ -296 +296 @@\n"
    '-GUARD_DIGEST = "aaa"\n'
    '+GUARD_DIGEST = "bbb"\n'
)


def test_changed_digest_line_is_seen_only_as_a_change():
    m = _mod()
    assert m.changes_guard(DIFF)
    assert not m.changes_guard("@@ -1 +1 @@\n-x = 1\n+x = 2\n")
    assert not m.changes_guard("@@ -1 +1 @@\n+    assert _digest() == GUARD_DIGEST\n")


def test_only_commit_commands_are_checked_and_the_mark_lets_through():
    m = _mod()
    assert m.is_commit("git add -A && git commit -q -m 'x'")
    assert m.is_commit("cd /r && git -C . commit -am x")
    assert not m.is_commit("git status && git log --grep commit")
    assert m.decision("git commit -m x", DIFF)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert (
        "координатор"
        in m.decision("git commit -m x", DIFF)["hookSpecificOutput"]["permissionDecisionReason"]
    )
    assert m.decision("COORDINATOR_GUARD_OK=1 git commit -m x", DIFF) is None
    assert m.decision("git commit -m x", "@@\n+x = 1\n") is None
    assert m.decision("git push origin x", DIFF) is None


def test_hook_is_registered_for_bash():
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    commands = [
        h["command"]
        for group in settings["hooks"]["PreToolUse"]
        if group.get("matcher") == "Bash"
        for h in group["hooks"]
    ]
    assert any("guard-digest.py" in c for c in commands)
    assert any("push-main-guard.py" in c for c in commands)


def test_merge_is_compared_with_the_incoming_branch():
    # Свод `main` со стопкой 20 принёс отпечаток, пересчитанный там по ответу владельца: сравнение с
    # HEAD приняло его за самовольный пересчёт и отклонило коммит слияния.
    m = _mod()
    assert m.diff_base("") == "HEAD"
    assert m.diff_base("d9fff7670") == "d9fff7670"

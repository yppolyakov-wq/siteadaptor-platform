"""T-40: отпечаток сторожа эталонов пересчитывает только координатор.

Сессия 20c, срез A1b: правка ревью меняла 25 эталонов и отпечаток сторожа M6 (`GUARD_DIGEST`);
исполнитель пересчитал отпечаток сам, чтобы пройти проверку. Правило «сторож красный — стоп» в
тексте было и не сработало; поймал координатор. Перехватчик `.claude/hooks/guard-digest.py`
отказывает `git commit`, если в коммит идёт изменённая строка отпечатка, пока в команде нет отметки
координатора `COORDINATOR_GUARD_OK=1`.
"""

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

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


def test_merge_is_compared_with_both_sides():
    # Свод `main` со стопкой 20 принёс отпечаток, пересчитанный там по ответу владельца: сравнение с
    # HEAD приняло его за самовольный пересчёт и отклонило коммит слияния.
    m = _mod()
    assert m.diff_bases("") == ["HEAD"]
    assert m.diff_bases("d9fff7670") == ["HEAD", "d9fff7670"]


@pytest.fixture(autouse=True)
def _hermetic_git(monkeypatch):
    # Временные репозитории не берут глобальную настройку (подпись коммитов, hooksPath) и не уходят в
    # настоящий репозиторий через унаследованные GIT_DIR/GIT_INDEX_FILE (pytest из git-хука).
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)


def _git(cwd, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def _repo_with_branches(tmp_path, stack_digest, main_digest):
    """Ветка стопки со своим отпечатком и `main` с посторонней правкой; слияние `main` в стопку без
    коммита (T-61: ec418b4 в `claude/fb33-stack23`)."""
    _git(tmp_path, "init", "-q", "-b", "main")
    guard = tmp_path / "test_guard.py"
    guard.write_text('GUARD_DIGEST = "aaa"\n', encoding="utf-8")
    (tmp_path / "other.py").write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _git(tmp_path, "checkout", "-q", "-b", "stack")
    guard.write_text(f'GUARD_DIGEST = "{stack_digest}"\n', encoding="utf-8")
    _git(tmp_path, "commit", "-q", "-am", "stack digest")
    _git(tmp_path, "checkout", "-q", "main")
    (tmp_path / "other.py").write_text("x = 2\n", encoding="utf-8")
    if main_digest:
        guard.write_text(f'GUARD_DIGEST = "{main_digest}"\n', encoding="utf-8")
    _git(tmp_path, "commit", "-q", "-am", "main change")
    return guard


def test_merging_main_into_a_stack_with_its_own_digest_passes(tmp_path, monkeypatch):
    # T-61: слияние `origin/main` в стопку 23 (отпечаток пересчитан в 23a по слову владельца) получило
    # отказ — сравнение шло со стороной `main`. Само слияние отпечаток не меняло.
    _repo_with_branches(tmp_path, "bbb", None)
    _git(tmp_path, "checkout", "-q", "stack")
    _git(tmp_path, "merge", "-q", "--no-commit", "--no-ff", "main")
    monkeypatch.chdir(tmp_path)
    m = _mod()
    assert not m.guard_changed()
    assert m.decision("git commit -m merge", "", changed=m.guard_changed()) is None


def test_merging_a_stack_into_main_still_passes(tmp_path, monkeypatch):
    # Свод стопки 20 в `main`: отпечаток пришёл с приходящей ветки, где его меняли по слову владельца.
    _repo_with_branches(tmp_path, "bbb", None)
    _git(tmp_path, "merge", "-q", "--no-commit", "--no-ff", "stack")
    monkeypatch.chdir(tmp_path)
    assert not _mod().guard_changed()


def test_merge_with_a_new_digest_on_neither_side_is_denied(tmp_path, monkeypatch):
    # Отпечаток, которого нет ни у одной стороны (конфликт решён пересчётом), — прежнее требование.
    guard = _repo_with_branches(tmp_path, "bbb", "ccc")
    _git(tmp_path, "checkout", "-q", "stack")
    with pytest.raises(subprocess.CalledProcessError):
        _git(tmp_path, "merge", "-q", "--no-commit", "main")  # конфликт отпечатка
    assert (tmp_path / ".git" / "MERGE_HEAD").exists()
    guard.write_text('GUARD_DIGEST = "ddd"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    m = _mod()
    assert m.guard_changed()
    found = m.decision("git commit -m merge", "", changed=m.guard_changed())
    assert found["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_plain_commit_still_compares_with_head(tmp_path, monkeypatch):
    guard = _repo_with_branches(tmp_path, "bbb", None)
    guard.write_text('GUARD_DIGEST = "zzz"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert _mod().guard_changed()


def test_recalculation_staged_only_in_the_index_is_seen(tmp_path, monkeypatch):
    # Ревью T-61 (HIGH): `git diff <base>` сравнивает рабочее дерево — пересчёт в индексе при откаченном
    # рабочем дереве проходил мимо проверки, а `git commit` берёт индекс.
    guard = _repo_with_branches(tmp_path, "bbb", None)
    guard.write_text('GUARD_DIGEST = "zzz"\n', encoding="utf-8")
    _git(tmp_path, "add", "test_guard.py")
    guard.write_text('GUARD_DIGEST = "aaa"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert _mod().guard_changed()


# --- 24o (T-61-guard-rest): сбой `git diff` — не пропуск ---------------------------------------------


def _run_hook(cwd, command):
    payload = json.dumps({"tool_input": {"command": command}, "transcript_path": ""})
    # ревью 24o: без унаследованных GIT_* и не выше tmp — иначе git найдёт чужой репозиторий
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CEILING_DIRECTORIES"] = str(Path(cwd).parent)
    done = subprocess.run(
        ["python3", str(HOOK)],
        input=payload,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(done.stdout) if done.stdout.strip() else None


def test_failed_git_diff_is_denied_not_passed(tmp_path):
    # вне репозитория (или без HEAD) `git diff` падает, пустой вывод раньше читался «отпечаток не менялся»
    found = _run_hook(tmp_path, "git commit -m x")
    assert found["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "git diff" in found["hookSpecificOutput"]["permissionDecisionReason"]
    # не коммит — без ответа
    assert _run_hook(tmp_path, "git status") is None


def test_failed_git_diff_raises_in_guard_changed(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    monkeypatch.chdir(tmp_path)
    m = _mod()
    with pytest.raises(m.DiffFailed):
        m.guard_changed()

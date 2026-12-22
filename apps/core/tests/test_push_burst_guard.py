"""T-60: один пуш на срез — документы не отдельным пушем поверх идущего прогона.

Замер стопки 23 (`docs/t60-push-count-2026-12-13.md`): 116 прогонов CI на 29 срезов, 36 из них
отменены — пуш вставал в очередь и замещался следующим через 0–8 минут, чаще всего пушем одних
документов (передача, build-log, каталог) сразу после кода. Перехватчик
`.claude/hooks/push-burst-guard.py` смотрит только на локальный git (журнал ссылки
`origin/<ветка>`, записи «update by push»): пуш одних документов в ветку, куда эта сессия
пушила меньше `WINDOW_MIN` минут назад, — отказ с отметкой обхода; пуш кода в том же окне —
предупреждение (отличить нужный пуш от лишнего здесь нельзя). Остальное проходит молча.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
HOOK = ROOT / ".claude" / "hooks" / "push-burst-guard.py"
SETTINGS = ROOT / ".claude" / "settings.json"
BRANCH = "claude/x"


def _git(cwd, *args):
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def _commit(repo, path, text="x", message=None):
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text + str(time.time()))
    _git(repo, "add", path)
    _git(repo, "commit", "-q", "-m", message or f"T-60: {path}")


@pytest.fixture
def repo(tmp_path):
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "-q", "--bare", str(remote))
    work = tmp_path / "work"
    _git(tmp_path, "init", "-q", "-b", BRANCH, str(work))
    _git(work, "config", "core.logAllRefUpdates", "true")
    _git(work, "remote", "add", "origin", str(remote))
    _commit(work, "apps/a.py")
    _git(work, "push", "-q", "-u", "origin", BRANCH)
    return work


def _decision(command, cwd, now_shift_min=0):
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    if now_shift_min:
        env["PUSH_BURST_GUARD_NOW"] = str(time.time() + now_shift_min * 60)
    done = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        cwd=str(cwd),
        timeout=20,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    if not done.stdout.strip():
        return None
    return json.loads(done.stdout)


def _denied(out):
    return bool(out) and out.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


PUSHES = [
    "git push",
    f"git push -u origin {BRANCH}",
    f"git push origin HEAD:{BRANCH}",
    f"git push origin HEAD:refs/heads/{BRANCH}",
    f"git add -A && git commit -qm x; git push -u origin {BRANCH} 2>&1 | tail -2",
]


@pytest.mark.parametrize("command", PUSHES)
def test_docs_only_push_inside_window_denied(repo, command):
    _commit(repo, "docs/handoff.md")
    _commit(repo, "CLAUDE.md")
    out = _decision(command, repo)
    assert _denied(out), out
    assert "PUSH_BURST_OK=1" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_mark_lets_docs_push_through_and_is_shown(repo):
    _commit(repo, "docs/handoff.md")
    out = _decision(f"PUSH_BURST_OK=1 git push origin {BRANCH}", repo)
    assert not _denied(out)
    assert "T-60" in out["systemMessage"]


def test_code_push_inside_window_only_warns(repo):
    _commit(repo, "docs/handoff.md")
    _commit(repo, "apps/b.py")
    out = _decision(f"git push origin {BRANCH}", repo)
    assert not _denied(out)
    assert "T-60" in out["hookSpecificOutput"]["additionalContext"]


@pytest.mark.parametrize("path", ["docs/handoff.md", "apps/b.py"])
def test_all_skip_ci_commits_pass(repo, path):
    # T-60.1: пуш, где каждый коммит несёт `[skip ci]`, прогона CI не запускает — нечего замещать.
    _commit(repo, path, message="T-60: передача\n\n[skip ci]")
    _commit(repo, "CLAUDE.md", message="T-60: [skip ci] §3")
    assert _decision(f"git push origin {BRANCH}", repo) is None


def test_skip_ci_in_only_some_commits_still_denied(repo):
    _commit(repo, "docs/handoff.md", message="T-60: передача [skip ci]")
    _commit(repo, "CLAUDE.md")
    assert _denied(_decision(f"git push origin {BRANCH}", repo))


def test_docs_push_after_window_passes(repo):
    _commit(repo, "docs/handoff.md")
    assert _decision(f"git push origin {BRANCH}", repo, now_shift_min=60) is None


def test_first_push_of_new_branch_passes(repo):
    _git(repo, "checkout", "-q", "-b", "claude/y")
    _commit(repo, "docs/plan.md")
    assert _decision("git push -u origin claude/y", repo) is None


def test_fetch_updates_do_not_count_as_push(repo):
    _git(repo, "checkout", "-q", "-b", "claude/z")
    _commit(repo, "apps/c.py")
    sha = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "update-ref", "-m", "fetch: storing head", "refs/remotes/origin/claude/z", sha)
    _commit(repo, "docs/plan.md")
    assert _decision("git push origin claude/z", repo) is None


def test_nothing_new_to_push_passes(repo):
    assert _decision(f"git push origin {BRANCH}", repo) is None


@pytest.mark.parametrize(
    "command",
    [
        "git push origin HEAD:main",
        "git status",
        f"git log origin/{BRANCH}..HEAD",
        "echo 'git push' > /dev/null",
        "ls",
    ],
)
def test_other_commands_pass(repo, command):
    _commit(repo, "docs/handoff.md")
    assert _decision(command, repo) is None


def test_broken_payload_does_not_block(tmp_path):
    done = subprocess.run(
        [sys.executable, str(HOOK)], input="{", capture_output=True, text=True, timeout=20
    )
    assert done.returncode == 0 and not done.stdout.strip()


def test_hook_registered_on_bash():
    hooks = json.loads(SETTINGS.read_text())["hooks"]["PreToolUse"]
    commands = [h["command"] for e in hooks if e["matcher"] == "Bash" for h in e["hooks"]]
    assert any("push-burst-guard.py" in c for c in commands)


# --- FB-33 30b (A5): пуш в ветку стопки при красной верхушке — подсказка, не отказ -----------------


def _module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("push_burst_guard_s30b", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _main_out(mod, monkeypatch, capsys, command, cwd):
    import io

    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    # вне окна T-60: проверяется только подсказка 30b
    monkeypatch.setenv("PUSH_BURST_GUARD_NOW", str(time.time() + 3600))
    mod.main()
    out = capsys.readouterr().out.strip()
    return json.loads(out) if out else None


STACK = "claude/fb33-stack30"


@pytest.fixture
def stack_repo(tmp_path):
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "-q", "--bare", str(remote))
    work = tmp_path / "work"
    _git(tmp_path, "init", "-q", "-b", STACK, str(work))
    _git(work, "remote", "add", "origin", str(remote))
    _commit(work, "apps/a.py")
    _git(work, "push", "-q", "-u", "origin", STACK)
    _commit(work, "apps/b.py")
    return work


def test_s30b_red_tip_of_a_stack_branch_gives_a_hint(stack_repo, monkeypatch, capsys):
    mod = _module()
    monkeypatch.setattr(mod, "tip_conclusion", lambda cwd, branch: "failure")
    out = _main_out(mod, monkeypatch, capsys, f"git push -u origin {STACK}", stack_repo)
    assert out and not _denied(out), out
    text = out["hookSpecificOutput"]["additionalContext"]
    assert "красн" in text and STACK in text and "починк" in text


@pytest.mark.parametrize("state", ["timed_out", "startup_failure"])
def test_s31a_every_red_conclusion_gives_the_hint(stack_repo, monkeypatch, capsys, state):
    mod = _module()
    monkeypatch.setattr(mod, "tip_conclusion", lambda cwd, branch: state)
    out = _main_out(mod, monkeypatch, capsys, f"git push -u origin {STACK}", stack_repo)
    assert out and "красн" in out["hookSpecificOutput"]["additionalContext"]


def _asked_shas(mod, monkeypatch):
    asked = []

    class Ci:
        RED = ("failure",)

        @staticmethod
        def last_completed(sha):
            asked.append(sha)
            return "failure" if sha else None

    monkeypatch.setattr(mod, "_load_ci_state", lambda: Ci)
    return asked


def test_s31a_tip_is_taken_from_the_remote_not_from_a_stale_ref(stack_repo, monkeypatch):
    # чужая сессия запушила в ветку стопки: локальный origin/<ветка> об этом не знает
    old = _git(stack_repo, "rev-parse", "HEAD~1").strip()
    _git(stack_repo, "push", "-q", "origin", STACK)
    new = _git(stack_repo, "rev-parse", "HEAD").strip()
    _git(stack_repo, "update-ref", f"refs/remotes/origin/{STACK}", old)
    mod = _module()
    asked = _asked_shas(mod, monkeypatch)
    assert mod.tip_conclusion(str(stack_repo), STACK) == "failure"
    assert asked == [new]


def test_s31a_unreachable_remote_is_silent(stack_repo, monkeypatch, capsys):
    _git(stack_repo, "remote", "set-url", "origin", str(stack_repo / "нет.git"))
    mod = _module()
    asked = _asked_shas(mod, monkeypatch)
    assert _main_out(mod, monkeypatch, capsys, f"git push -u origin {STACK}", stack_repo) is None
    assert not any(asked), "сбой ls-remote — тишина, не старая верхушка"


@pytest.mark.parametrize("state", ["success", None, "cancelled"])
def test_s30b_green_or_unknown_tip_is_silent(stack_repo, monkeypatch, capsys, state):
    mod = _module()
    monkeypatch.setattr(mod, "tip_conclusion", lambda cwd, branch: state)
    assert _main_out(mod, monkeypatch, capsys, f"git push -u origin {STACK}", stack_repo) is None


def test_s30b_failing_ci_check_is_silent(stack_repo, monkeypatch, capsys):
    mod = _module()

    def boom(cwd, branch):
        raise RuntimeError("gh недоступен")

    monkeypatch.setattr(mod, "tip_conclusion", boom)
    assert _main_out(mod, monkeypatch, capsys, f"git push -u origin {STACK}", stack_repo) is None


def test_s30b_not_a_stack_branch_is_not_asked(repo, monkeypatch, capsys):
    mod = _module()
    asked = []
    monkeypatch.setattr(
        mod, "tip_conclusion", lambda cwd, branch: asked.append(branch) or "failure"
    )
    _commit(repo, "apps/b.py")
    out = _main_out(mod, monkeypatch, capsys, f"git push origin {BRANCH}", repo)
    assert not asked and "красн" not in json.dumps(out or {}, ensure_ascii=False)


def test_s30b_ci_state_reads_the_last_completed_run_of_the_tip(monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "ci_state_s30b", ROOT / ".claude" / "hooks" / "ci_state.py"
    )
    ci = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ci)
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"], seen["timeout"] = cmd, kwargs.get("timeout")
        body = {"workflow_runs": [{"status": "completed", "conclusion": "failure"}]}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")

    monkeypatch.setattr(ci.subprocess, "run", fake_run)
    assert ci.last_completed("abc123") == "failure"
    assert "head_sha=abc123" in seen["cmd"][-1] and "status=completed" in seen["cmd"][-1]
    assert seen["timeout"] <= 5
    monkeypatch.setattr(
        ci.subprocess,
        "run",
        lambda cmd, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 5)),
    )
    assert ci.last_completed("abc123") is None


def test_s31abr_ready_denial_does_not_wait_for_the_network(repo, monkeypatch, capsys):
    """Отказ T-60 готов до подсказки: сеть (до 10 с на пуш) съела бы таймаут хука вместе с ним."""
    mod = _module()
    asked = []
    monkeypatch.setattr(mod, "verdict", lambda *a: ("deny", STACK, 5))
    monkeypatch.setattr(mod, "red_stack_branch", lambda *a: asked.append(a))
    out = _main_out(mod, monkeypatch, capsys, f"git push -u origin {STACK}", repo)
    assert _denied(out) and asked == []

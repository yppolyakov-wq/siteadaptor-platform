"""T-27: свод в `main` — только после подтверждения владельца.

Сессия 18d свела стопку 18 в `main`, не дождавшись слова владельца: правило в скилле было,
не сработало. Перехватчик `.claude/hooks/push-main-guard.py` отказывает команде Bash, которая
пишет в `main`, пока в ней нет явной отметки о слове владельца (`OWNER_SAID_SVODI=1 git push …`);
решение «ask» в облачных сессиях запрос не показывает. Пуши в рабочие ветки не задеты.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from apps.core.tests.fake_gh import fake_gh

ROOT = Path(__file__).resolve().parents[3]
HOOK = ROOT / ".claude" / "hooks" / "push-main-guard.py"
SETTINGS = ROOT / ".claude" / "settings.json"


def _decision(command, branch="claude/x", gh=None):
    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    done = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env={
            "PATH": f"{gh}:/usr/bin:/bin" if gh else "/usr/bin:/bin",
            "PUSH_MAIN_GUARD_BRANCH": branch,
        },
        timeout=20,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    if not done.stdout.strip():
        return None
    return json.loads(done.stdout)


ASKS = [
    "git push origin HEAD:main",
    "git push origin main",
    "git push -u origin claude/x:main",
    "git push origin HEAD:refs/heads/main",
    "git push origin +HEAD:main",
    "git fetch origin main && git merge-base --is-ancestor origin/main HEAD && git push origin HEAD:main",
    "cd /home/user/siteadaptor-platform && git -C . push origin HEAD:main 2>&1 | tail -3",
    "git push --force-with-lease origin main",
    "git push 2>/dev/null origin main",
    "git push > /tmp/log 2>&1 origin HEAD:main",
    # 34-BR: `<`/`>` внутри кавычек — слово, а не перенаправление
    "git -c user.name='Claude <noreply@anthropic.com>' push origin HEAD:main",
    "git push -o '<x>' origin main",
    "git push origin --push-option='a>b' main",
    "git -C '/tmp/a>b' push origin main",
    "gh api -X PATCH repos/o/r/git/refs/heads/main -f sha=abc",
    "gh api repos/o/r/merges -f base=main -f head=claude/x",
]

PASSES = [
    "git push -u origin claude/quirky-shannon-okp4s2",
    "git push origin HEAD:claude/m6-main-fix",
    "git fetch origin main && git merge --ff-only origin/main",
    "git log origin/main..HEAD --oneline",
    "git push origin HEAD:maintenance",
    "gh api repos/o/r/git/refs/heads/main",
    "gh api 'repos/o/r/actions/runs?branch=main&per_page=1'",
    "echo 'git push origin main' > /dev/null",
    "ls",
]


@pytest.mark.parametrize("command", ASKS)
def test_write_to_main_denied_without_owner_word(command):
    out = _decision(command)
    assert out is not None, command
    out = out["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse"
    assert out["permissionDecision"] == "deny"
    assert "OWNER_SAID_SVODI=1" in out["permissionDecisionReason"]


def test_owner_word_mark_lets_push_through_and_is_shown(tmp_path):
    # 34a: слово — и зелёный полный прогон коммита (подставной `gh`)
    out = _decision(
        "git fetch origin main && OWNER_SAID_SVODI=1 git push origin HEAD:main",
        gh=fake_gh(tmp_path),
    )
    assert "hookSpecificOutput" not in out
    assert "своди" in out["systemMessage"]


def test_mark_on_another_command_does_not_count():
    out = _decision("OWNER_SAID_SVODI=1 git status && git push origin HEAD:main")
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    out = _decision("OWNER_SAID_SVODI=1 git push origin HEAD:main; git push origin HEAD:main")
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize("command", PASSES)
def test_other_commands_untouched(command):
    assert _decision(command) is None, command


def test_bare_push_on_main_denied():
    for command in ("git push", "git push origin"):
        assert (
            _decision(command, branch="main")["hookSpecificOutput"]["permissionDecision"] == "deny"
        )
    assert _decision("git push", branch="claude/x") is None


def test_broken_input_never_blocks_work():
    done = subprocess.run(
        [sys.executable, str(HOOK)],
        input="не json",
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert done.returncode == 0
    assert not done.stdout.strip()


def test_hook_registered_for_bash():
    hooks = json.loads(SETTINGS.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    commands = [
        h["command"] for entry in hooks if entry.get("matcher") == "Bash" for h in entry["hooks"]
    ]
    assert any("push-main-guard.py" in c for c in commands)

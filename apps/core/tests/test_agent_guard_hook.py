"""T-42: заслоны на обход перехватчиков и на широкий pytest у исполнителя.

Сессия 21-1: правщик среза 21a закоммитил замки с `--no-verify`; исполнители 21a и 21b гоняли широкий
pytest вопреки заданию и вышли на 249 и 325 тыс. контекста (в 20d — 254 тыс.). Правило словами не
сработало дважды. Перехватчик `.claude/hooks/agent-guard.py`: `--no-verify` — отказ всем; pytest без
файлов тестов, по каталогу и полный `preflight` — отказ агенту (в данных перехватчика есть `agent_id`).
"""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
HOOK = ROOT / ".claude" / "hooks" / "agent-guard.py"


def _mod():
    spec = importlib.util.spec_from_file_location("agent_guard", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(
    "command",
    [
        "git commit --no-verify -m x",
        "git add -A && git commit -q -n -m 'замки'",
        "git -C /x commit -qnm x",
        "git push --no-verify origin HEAD",
    ],
)
def test_no_verify_is_refused(command):
    assert _mod().skips_hooks(command)


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m 'про --no-verify и -n в тексте'",
        "git commit -q -m x && git log | head -n 3",
        "git log -n 5",
        "echo --no-verify",
    ],
)
def test_ordinary_commands_are_not_taken_for_a_bypass(command):
    assert not _mod().skips_hooks(command)


@pytest.mark.parametrize(
    "command",
    [
        "uv run pytest -q --reuse-db",
        "uv run pytest apps/core -q",
        "pytest apps/core/tests/ -k draft -n 4",
        "python -m pytest . -x",
        "uv run pytest apps/core/tests/test_a.py apps/events -q",
        "uv run python scripts/preflight.py",
        "uv run python scripts/preflight.py --base origin/main",
    ],
)
def test_wide_runs_are_recognised(command):
    assert _mod().wide_run(command)


@pytest.mark.parametrize(
    "command",
    [
        "uv run pytest apps/core/tests/test_a.py -q --reuse-db -k draft",
        "pytest apps/core/tests/test_a.py::test_x apps/events/tests/test_b.py -n 0",
        "uv run python scripts/preflight.py --slice",
        "uv run python scripts/preflight.py --fast",
        "uv run python scripts/preflight.py --plan",
        "grep -rn pytest docs/",
        "git commit -m 'pytest по каталогу'",
    ],
)
def test_narrow_runs_pass(command):
    assert not _mod().wide_run(command)


def test_wide_run_is_refused_only_to_an_agent():
    m = _mod()
    wide = {"tool_input": {"command": "uv run pytest apps/core -q"}}
    assert m.decision(wide) is None  # координатор: полный прогон — его право
    found = m.decision({**wide, "agent_id": "a1", "agent_type": "general-purpose"})
    assert found["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "--slice" in found["hookSpecificOutput"]["permissionDecisionReason"]


def test_no_verify_is_refused_to_everyone():
    m = _mod()
    found = m.decision({"tool_input": {"command": "git commit --no-verify -m x"}})
    assert found["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_hook_is_registered_for_bash():
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    commands = [
        h["command"]
        for entry in settings["hooks"]["PreToolUse"]
        if entry.get("matcher") == "Bash"
        for h in entry["hooks"]
    ]
    assert any("agent-guard.py" in c for c in commands)

"""T-72 (владелец, 2026-12-23): «сними все ограничения для новых сессий, иначе куча пересчёта».

Макеты ресторана и код FB-34 шли не меньше чем через восемь передач за день: каждая новая сессия заново читала план,
макеты и правила. Потолки контекста СЕССИЙ (T-47, T-68) выключены; остальные заслоны действуют.
"""

import pytest

from apps.core.tests.test_t68_context_ceiling import _bash, _deny, _edit, _guard, _session

HUGE = (290_000, 340_000)


@pytest.fixture(autouse=True)
def _default(monkeypatch):
    monkeypatch.delenv("SA_SESSION_CEILINGS", raising=False)


@pytest.mark.parametrize("child", ["1", ""])
@pytest.mark.parametrize(
    "call",
    [
        _edit("apps/core/fsm.py"),
        _bash("uv run pytest apps/core/tests/test_fsm.py"),
        _bash("PUSH_BURST_OK=1 git push -u origin claude/x"),
        {"tool_name": "Agent", "tool_input": {"subagent_type": "Explore", "prompt": "x"}},
    ],
)
def test_long_session_is_neither_refused_nor_nagged(tmp_path, monkeypatch, child, call):
    monkeypatch.setenv("CLAUDE_CODE_CHILD_SESSION", child)
    assert _guard().decision({**_session(tmp_path, *HUGE), **call}) is None


def test_soft_threshold_is_silent(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_CHILD_SESSION", "1")
    assert _guard().decision({**_session(tmp_path, 140_000, 160_000), **_bash("ls")}) is None


def test_other_guards_still_hold(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_CHILD_SESSION", "1")
    m, long = _guard(), _session(tmp_path, *HUGE)
    assert "--no-verify" in _deny(m.decision({**long, **_bash("git commit --no-verify -m x")}))
    junior = {"subagent_type": "django-reviewer", "model": "haiku", "prompt": "x"}
    assert _deny(m.decision({**long, "tool_name": "Agent", "tool_input": junior}))


def test_switch_brings_the_ceiling_back(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_CHILD_SESSION", "1")
    monkeypatch.setenv("SA_SESSION_CEILINGS", "1")
    call = {**_session(tmp_path, *HUGE), **_edit("apps/core/fsm.py")}
    assert "T-68" in _deny(_guard().decision(call))

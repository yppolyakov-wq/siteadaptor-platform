"""T-62: `permissions.deny` в `.claude/settings.json` снимает схемы неиспользуемых
инструментов среды (проба 2026-12-13, `docs/t58-read-cost-2026-12-13.md`). Замок: рабочие
инструменты сессии и диспетчера в запрет не попадают — ни по точному имени, ни целым сервером.
"""

import json
from pathlib import Path

SETTINGS = Path(__file__).resolve().parents[3] / ".claude" / "settings.json"

REQUIRED = (
    "Bash",
    "Read",
    "Edit",
    "Write",
    "Glob",
    "Grep",
    "Agent",
    "Skill",
    "ToolSearch",
    "TaskStop",
    "mcp__claude-code-remote__send_message",
    "mcp__claude-code-remote__create_session",
    "mcp__claude-code-remote__get_session",
    "mcp__claude-code-remote__list_sessions",
    "mcp__claude-code-remote__archive_session",
    "mcp__claude-code-remote__add_repo",
    "mcp__claude-code-remote__register_repo_root",
    "mcp__claude-code-remote__read_documentation",
    "mcp__claude-code-remote__send_later",
)


def _deny():
    return json.loads(SETTINGS.read_text(encoding="utf-8"))["permissions"]["deny"]


def _blocks(rule, tool):
    if "(" in rule:  # правило с аргументом запрещает вызов частично, не весь инструмент
        return False
    return tool == rule or tool.startswith(rule + "__")


def test_required_tools_not_denied():
    deny = _deny()
    hit = [(t, r) for t in REQUIRED for r in deny if _blocks(r, t)]
    assert not hit, f"нужные инструменты под запретом: {hit}"


def test_whole_remote_server_not_denied():
    assert "mcp__claude-code-remote" not in _deny()


def test_deny_has_known_heavy_tools():
    deny = set(_deny())
    assert {"Artifact", "Workflow", "ScheduleWakeup"} <= deny

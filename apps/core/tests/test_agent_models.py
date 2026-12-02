"""T-31: ревью и суждения — не младшей модели (находка сессии 19a).

В `.claude/agents/*.md` у ревьюеров стояло `model: sonnet`, и все ревью стопок шли на младшей модели,
хотя правило «ревью и суждения младшей модели не отдавать» было в каждом тексте запуска. Правило не
сработало — замок: у ревьюеров в frontmatter нет младшей модели (без строки `model` агент берёт модель
вызывающего), а текст запуска велит звать их с явной старшей моделью.
"""

import importlib.util
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
AGENTS = ROOT / ".claude" / "agents"
REVIEWERS = (
    "django-reviewer",
    "security-reviewer",
    "database-reviewer",
    "silent-failure-hunter",
    "a11y-architect",
    "code-reviewer",
    "python-reviewer",
)
JUNIOR = ("sonnet", "haiku")


def _model(name):
    head = (AGENTS / f"{name}.md").read_text(encoding="utf-8").split("---")[1]
    found = re.search(r"^model:\s*(\S+)", head, re.M)
    return found.group(1) if found else ""


def test_reviewers_do_not_pin_a_junior_model():
    pinned = {n: _model(n) for n in REVIEWERS if _model(n) in JUNIOR}
    assert not pinned, f"ревьюер на младшей модели в frontmatter: {pinned}"


def test_brief_tells_to_call_reviewers_with_senior_model():
    spec = importlib.util.spec_from_file_location(
        "session_brief", ROOT / "scripts" / "session_brief.py"
    )
    sb = importlib.util.module_from_spec(spec)
    sys.modules["session_brief"] = sb
    spec.loader.exec_module(sb)
    plan = ROOT / "docs" / "stack-plan-template.md"
    text = sb.brief(
        plan.read_text(encoding="utf-8"), "G1", "20", "docs/stack-plan-template.md", "x"
    )
    assert "ревьюеров зови с явной старшей моделью" in text
    assert 'model: "opus"' in text

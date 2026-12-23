"""T-47: правило, нарушенное дважды, держит действие, а не текст задания.

SE-5a.1 (2026-12-09): координатор дошёл до 330 тыс. контекста при правиле «250 тыс. — передача и стоп»
(правило было строкой ТЗ) и попросил «своди» при красном списке закрытия. Ревью на младшей модели шло в
стопках до 19 — тоже правило словами. Теперь: потолок координатора и модель ревьюера — отказ перехватчика
`agent-guard`; напоминание исполнителю и ревьюеру — вставкой перед запуском агента; просьба «своди» при
недоделанном — перехватчик остановки `stop-guard`.
"""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
HOOKS = ROOT / ".claude" / "hooks"


@pytest.fixture(autouse=True)
def _top_level_session(monkeypatch):
    """T-68: правила координатора — для сессии верхнего уровня; облачная рабочая сессия несёт
    `CLAUDE_CODE_CHILD_SESSION=1`, и её потолок проверяет `test_t68_context_ceiling.py`."""
    monkeypatch.delenv("CLAUDE_CODE_CHILD_SESSION", raising=False)
    monkeypatch.setenv("SA_SESSION_CEILINGS", "1")  # T-72: потолки сессий выключены по умолчанию


def _mod(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), HOOKS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _session(tmp_path, *contexts, owner=""):
    """Журнал главной сессии: размеры контекста по ответам и последнее сообщение владельца."""
    rows = [{"type": "user", "origin": {"kind": "human"}, "message": {"content": owner}}]
    rows += [{"type": "assistant", "message": {"usage": {"input_tokens": c}}} for c in contexts]
    path = tmp_path / "s1.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    return {"transcript_path": str(path)}


def _agent(kind, prompt="сделай срез", **extra):
    return {"tool_name": "Agent", "tool_input": {"subagent_type": kind, "prompt": prompt, **extra}}


def _bash(command="git status"):
    return {"tool_name": "Bash", "tool_input": {"command": command}}


def _deny(found):
    out = (found or {}).get("hookSpecificOutput", {})
    return (
        out.get("permissionDecisionReason", "") if out.get("permissionDecision") == "deny" else ""
    )


def _hint(found):
    return (found or {}).get("hookSpecificOutput", {}).get("additionalContext", "")


def test_coordinator_is_reminded_from_the_warning_mark_once_per_band(tmp_path):
    m = _mod("agent-guard")
    crossed = _session(tmp_path, 190_000, 203_000)
    assert "координатор" in _hint(m.decision({**crossed, **_bash()})).lower()
    assert "203" in _hint(m.decision({**crossed, **_bash()}))  # число — чтобы сессия видела остаток
    assert m.decision({**_session(tmp_path, 203_000, 206_000), **_bash()}) is None
    assert _hint(m.decision({**_session(tmp_path, 206_000, 212_000), **_bash()}))
    assert m.decision({**_session(tmp_path, 100_000, 120_000), **_bash()}) is None


def test_coordinator_over_the_cap_cannot_start_new_agents(tmp_path):
    m = _mod("agent-guard")
    over = _session(tmp_path, 240_000, 256_000, owner="сделай стопку")
    reason = _deny(m.decision({**over, **_agent("general-purpose")}))
    assert "передач" in reason and "продолжай" in reason
    assert _deny(m.decision({**over, **_agent("django-reviewer")}))
    # сохранить, проверить CI, дописать передачу — можно: отказ только на запуск агентов
    assert not _deny(
        m.decision({**over, **_bash("uv run python scripts/stack_close.py --stack 23")})
    )
    # слово владельца снимает потолок до следующего его сообщения
    allowed = _session(tmp_path, 240_000, 256_000, owner="продолжай")
    assert not _deny(m.decision({**allowed, **_agent("general-purpose")}))
    below = _session(tmp_path, 100_000, 120_000)
    assert not _deny(m.decision({**below, **_agent("general-purpose")}))


def test_reviewer_is_not_started_on_a_junior_model(tmp_path):
    m = _mod("agent-guard")
    base = _session(tmp_path, 50_000, 60_000)
    for junior in ("sonnet", "haiku"):
        reason = _deny(m.decision({**base, **_agent("security-reviewer", model=junior)}))
        assert "opus" in reason, junior
    assert not _deny(m.decision({**base, **_agent("django-reviewer", model="opus")}))
    assert not _deny(m.decision({**base, **_agent("django-reviewer")}))  # наследует координатора
    assert not _deny(m.decision({**base, **_agent("general-purpose", model="sonnet")}))


def test_reminder_is_given_at_the_launch_of_a_reviewer_and_of_an_executor(tmp_path):
    m = _mod("agent-guard")
    base = _session(tmp_path, 50_000, 60_000)
    review = _hint(m.decision({**base, **_agent("django-reviewer", model="opus")}))
    assert "review-checklist.md" in review and "file:line" in review and "pytest" in review
    full = "пройди docs/review-checklist.md по каждому вопросу; прогони pytest тронутого"
    assert not _hint(m.decision({**base, **_agent("django-reviewer", prompt=full)}))
    executor = _hint(m.decision({**base, **_agent("general-purpose")}))
    assert "--slice" in executor and "записк" in executor and "замк" in executor
    assert not _hint(m.decision({**base, **_agent("Explore")}))  # разведке напоминание не нужно
    # агент агента не зовёт координаторские правила
    assert m.decision({**base, "agent_id": "a1", **_agent("general-purpose")}) is None


def test_report_without_a_journal_does_not_crash():
    assert "событий 0" in _mod("agent-guard").report("")


def test_hooks_are_registered_for_agent_launch_and_for_stop():
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    pre = [
        (entry.get("matcher", ""), h["command"])
        for entry in settings["hooks"]["PreToolUse"]
        for h in entry["hooks"]
    ]
    assert any("Agent" in matcher and "agent-guard.py" in cmd for matcher, cmd in pre)
    stop = [h["command"] for entry in settings["hooks"].get("Stop", []) for h in entry["hooks"]]
    assert any("stop-guard.py" in c for c in stop)


# --- перехватчик остановки: «своди» нельзя попросить при недоделанном ---------------------------

READY = {
    "dirty": False,
    "unpushed": 0,
    "ahead": 3,
    "has_main": True,
    "ci": ("completed", "success"),
    "close": [],
}


def test_asking_for_the_merge_word_is_recognised():
    s = _mod("stop-guard")
    assert s.asks("CI зелёный. Жду вашего «своди».")
    assert s.asks("В `main` — по слову «своди»")
    assert not s.asks("Срез A готов, начинаю срез B.")


def test_problems_name_everything_that_is_not_done():
    s = _mod("stop-guard")
    assert s.problems(READY) == []
    assert s.problems({**READY, "ahead": 0, "dirty": True}) == []  # сводить нечего
    bad = {
        **READY,
        "dirty": True,
        "unpushed": 2,
        "has_main": False,
        "ci": ("in_progress", None),
        "close": ["состав передачи", "build-log"],
    }
    found = " | ".join(s.problems(bad))
    for part in (
        "незакоммиченн",
        "не запушен",
        "origin/main",
        "CI",
        "состав передачи",
        "build-log",
    ):
        assert part in found, part
    assert any("failure" in p for p in s.problems({**READY, "ci": ("completed", "failure")}))
    assert s.problems({**READY, "ci": None}) == []  # CI не спрашивали (ждём «эталоны меняй»)
    # FB-33 31a: «не узнать» — пункт, а не тишина (было: сбой остановку не держит)
    assert any("CI не узнать" in p for p in s.problems({**READY, "ci": ("unknown", "")}))
    for key in ("ahead", "dirty", "unpushed", "has_main"):
        assert any("не определить" in p for p in s.problems({**READY, key: None})), key


def test_stop_is_blocked_once_and_only_when_the_word_is_asked(tmp_path):
    s = _mod("stop-guard")
    bad = {**READY, "ci": ("completed", "failure")}
    found = s.decision({"stop_hook_active": False}, "Жду «своди».", bad)
    assert found["decision"] == "block" and "CI" in found["reason"] and "честно" in found["reason"]
    assert (
        s.decision({"stop_hook_active": True}, "Жду «своди».", bad) is None
    )  # второй раз не держим
    assert s.decision({"stop_hook_active": False}, "Срез готов.", bad) is None
    assert s.decision({"stop_hook_active": False}, "Жду «своди».", READY) is None


def test_last_assistant_text_is_read_from_the_session_journal(tmp_path):
    s = _mod("stop-guard")
    rows = [
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "старое «своди»"}]}},
        {"type": "user", "origin": {"kind": "human"}, "message": {"content": "проверь"}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Готово, жду."}]}},
    ]
    path = tmp_path / "s.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    assert s.last_assistant(str(path)) == "Готово, жду."
    assert s.last_assistant(str(tmp_path / "нет.jsonl")) == ""

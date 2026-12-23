"""T-71 (владелец, 2026-12-23): задача на анализ или проверку идёт без потолка контекста сессии.

Повторный запуск анализа дороже, чем довести его в той же сессии. Режим включают только слова владельца
(любое его сообщение сессии, не только последнее); правка файлов проекта вне `docs/` остаётся под потолком.
"""

import json

import pytest

from apps.core.tests.test_t68_context_ceiling import (  # noqa: F401
    _bash,
    _deny,
    _edit,
    _guard,
    _session,
    child,
)

TASK = "Проведи полную проверку всех шаблонов, нужен полноценный анализ и план"


@pytest.fixture(autouse=True)
def _ceilings_on(monkeypatch):
    """T-72: потолки сессий выключены по слову владельца; здесь — правило T-71 при включённых."""
    monkeypatch.setenv("SA_SESSION_CEILINGS", "1")


def _ask(tmp_path, tool, *, owner=TASK):
    return _guard().decision({**_session(tmp_path, 170_000, 320_000, owner=owner), **tool})


def test_analysis_runs_over_the_ceiling(tmp_path, child):  # noqa: F811
    assert not _deny(_ask(tmp_path, _bash("uv run python scripts/design_stand.py /tmp/x")))
    assert not _deny(_ask(tmp_path, _edit("docs/plan.md")))
    assert not _deny(_ask(tmp_path, _edit("/tmp/an/measure.py")))


def test_code_edits_stay_under_the_ceiling(tmp_path, child):  # noqa: F811
    assert _deny(_ask(tmp_path, _edit("apps/core/views.py")))


@pytest.mark.parametrize(
    "owner", ["сделай срез", "сделай срез и проверь", "без анализа, сразу код"]
)
def test_an_ordinary_task_keeps_the_ceiling(tmp_path, child, owner):  # noqa: F811
    assert _deny(_ask(tmp_path, _bash("uv run pytest"), owner=owner))


def test_the_word_survives_later_owner_messages(tmp_path, child):  # noqa: F811
    payload = _session(tmp_path, 170_000, 320_000, owner=TASK)
    row = {"type": "user", "origin": {"kind": "human"}, "message": {"content": "хорошо"}}
    with open(payload["transcript_path"], "a", encoding="utf-8") as fh:
        fh.write("\n" + json.dumps(row, ensure_ascii=False) + "\n")
    assert not _deny(_guard().decision({**payload, **_bash("uv run pytest")}))


def test_only_the_owner_turns_it_on(tmp_path, child):  # noqa: F811
    payload = _session(tmp_path, 170_000, 320_000, owner="сделай срез")
    row = {"type": "user", "origin": {"kind": "peer"}, "message": {"content": TASK}}
    with open(payload["transcript_path"], "a", encoding="utf-8") as fh:
        fh.write("\n" + json.dumps(row, ensure_ascii=False) + "\n")
    assert _deny(_guard().decision({**payload, **_bash("uv run pytest")}))

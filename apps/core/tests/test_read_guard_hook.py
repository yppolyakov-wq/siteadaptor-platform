"""Замок сторожа чтения `.claude/hooks/read-guard.py` (T-64, 2026-12-13).

T-58 §4 п. 6: слова «не читай большой файл кусками, зови impact/codemap/карту» не срабатывали 2–3
сессии (T-45). Механизм: PreToolUse на Bash и Read считает куски одного файла за сессию (`sed -n`,
`cat`/`head`/`tail` по файлу, `Read` с offset/limit); на третьем куске файла длиннее 300 строк —
подсказка (не отказ). Состояние — во временном файле сессии; сбой разбора — молча пропуск.
"""

import importlib.util
import io
import json
import os
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
HOOK = ROOT / ".claude" / "hooks" / "read-guard.py"


def _mod():
    spec = importlib.util.spec_from_file_location("read_guard", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def big(tmp_path):
    path = tmp_path / "big.py"
    path.write_text("x = 1\n" * 400, encoding="utf-8")
    return path


@pytest.fixture
def small(tmp_path):
    path = tmp_path / "small.py"
    path.write_text("x = 1\n" * 50, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "command,expected",
    [
        ("sed -n '10,80p' docs/a.md", ["docs/a.md"]),
        ("cd /x && sed -n 1,60p a.py && grep -n foo b.py", ["a.py", "b.py"]),
        ("head -40 a.py", ["a.py"]),
        ("tail -n 20 a.py | grep x", ["a.py"]),
        ("cat a.py b.py", ["a.py", "b.py"]),
        ("grep -n 'def ' scripts/x.py", ["scripts/x.py"]),
        ("ls -la", []),
        ("git log --oneline -5", []),
        ("cat <<'EOF' > f.py", []),
        ("sed -i 's/a/b/' a.py", []),
        ("grep -rn foo apps/", []),
    ],
)
def test_targets_find_the_file_read_by_a_command(command, expected):
    assert _mod().targets(command) == expected


def test_third_chunk_of_a_big_file_gives_a_hint(tmp_path, big):
    mod = _mod()
    state = tmp_path / "state.json"
    cmd = {"tool_name": "Bash", "tool_input": {"command": f"sed -n 1,100p {big}"}}
    assert mod.decision(cmd, state) is None
    assert mod.decision(cmd, state) is None
    out = mod.decision(cmd, state)
    text = out["hookSpecificOutput"]["additionalContext"]
    assert "permissionDecision" not in out["hookSpecificOutput"]  # подсказка, не отказ
    for word in ("impact.py", "codemap.py", "reading-map.md"):
        assert word in text
    assert mod.decision(cmd, state) is None  # подсказка один раз на файл


def test_read_with_offset_counts_and_whole_read_does_not(tmp_path, big):
    mod = _mod()
    state = tmp_path / "state.json"
    whole = {"tool_name": "Read", "tool_input": {"file_path": str(big)}}
    part = {"tool_name": "Read", "tool_input": {"file_path": str(big), "offset": 100, "limit": 50}}
    for _ in range(3):
        assert mod.decision(whole, state) is None
    assert mod.decision(part, state) is None
    assert mod.decision(part, state) is None
    assert mod.decision(part, state) is not None


def test_small_file_and_mixed_tools_count_per_file(tmp_path, big, small):
    mod = _mod()
    state = tmp_path / "state.json"
    for _ in range(4):
        assert (
            mod.decision({"tool_name": "Bash", "tool_input": {"command": f"cat {small}"}}, state)
            is None
        )
    mod.decision({"tool_name": "Bash", "tool_input": {"command": f"head -50 {big}"}}, state)
    mod.decision({"tool_name": "Read", "tool_input": {"file_path": str(big), "offset": 9}}, state)
    out = mod.decision({"tool_name": "Bash", "tool_input": {"command": f"tail -30 {big}"}}, state)
    assert out is not None


def test_broken_input_is_silently_skipped(tmp_path, monkeypatch, capsys):
    mod = _mod()
    monkeypatch.setattr(sys, "stdin", io.StringIO("не json"))
    assert mod.main() == 0
    assert capsys.readouterr().out == ""
    state = tmp_path / "state.json"
    state.write_text("{битое", encoding="utf-8")
    assert mod.decision({"tool_name": "Bash", "tool_input": {"command": "cat nope"}}, state) is None


def test_state_lives_in_a_temp_file_of_the_session(monkeypatch, tmp_path):
    mod = _mod()
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    path = mod.state_path({"session_id": "abc-1"})
    assert path.parent == tmp_path and "abc-1" in path.name
    assert "/" not in mod.state_path({"session_id": "../x"}).name.replace(str(tmp_path), "")


def test_hook_is_wired_on_bash_and_read():
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    wired = {
        entry["matcher"]
        for entry in settings["hooks"]["PreToolUse"]
        for hook in entry["hooks"]
        if "read-guard.py" in hook["command"]
    }
    assert any("Bash" in m for m in wired) and any("Read" in m for m in wired)


# Ревью T-64: не файл (устройство, FIFO) — не читать; большой файл — считать строки только до порога.
def test_devices_are_not_read_and_line_count_stops_at_the_threshold(tmp_path, monkeypatch):
    mod = _mod()
    state = tmp_path / "state.json"
    cmd = {"tool_name": "Bash", "tool_input": {"command": "head -c 8 /dev/zero"}}
    for _ in range(4):
        assert mod.decision(cmd, state) is None
    huge = tmp_path / "huge.log"
    huge.write_text("x\n" * 100_000, encoding="utf-8")
    assert mod._lines(huge) == mod.BIG + 1


@pytest.mark.parametrize(
    "command,expected",
    [
        ("head --lines 20 a.py", ["a.py"]),
        ("grep --max-count 3 foo a.py", ["a.py"]),
        ("(cd x && cat a.py)", ["a.py"]),
    ],
)
def test_long_options_and_subshells_are_not_taken_for_files(command, expected):
    assert _mod().targets(command) == expected


def test_state_is_written_atomically(tmp_path, big):
    mod = _mod()
    state = tmp_path / "state.json"
    mod.decision({"tool_name": "Bash", "tool_input": {"command": f"cat {big}"}}, state)
    assert json.loads(state.read_text(encoding="utf-8"))["counts"]
    assert not state.with_name(f"state.json.{os.getpid()}.tmp").exists()  # через os.replace

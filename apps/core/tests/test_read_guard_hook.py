"""Замок сторожа чтения кусками `.claude/hooks/read-guard.py` (T-58, 2026-12-13)."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
HOOK = ROOT / ".claude" / "hooks" / "read-guard.py"


def _mod():
    spec = importlib.util.spec_from_file_location("read_guard", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sed(path, a=1, b=50):
    return {"tool_name": "Bash", "tool_input": {"command": f"sed -n {a},{b}p {path}"}}


def test_pieces_recognises_sed_head_tail_and_read_with_offset():
    pieces = _mod().pieces
    assert pieces("Bash", {"command": "sed -n 18,40p docs/x.md | cut -c1-80"}) == ["docs/x.md"]
    assert pieces("Bash", {"command": "head -n 50 a.py; tail -20 b.py"}) == ["a.py", "b.py"]
    assert pieces("Read", {"file_path": "/x/a.py", "offset": 10, "limit": 40}) == ["/x/a.py"]
    assert pieces("Read", {"file_path": "/x/a.py"}) == []  # целиком — не кусок
    assert pieces("Bash", {"command": "git log -1"}) == []


def test_third_piece_of_a_big_file_gets_one_hint(tmp_path):
    mod = _mod()
    big = tmp_path / "big.py"
    big.write_text("x\n" * 400)
    state = {}
    assert mod.check(_sed(big), state) == ""
    assert mod.check(_sed(big, 51, 100), state) == ""
    hint = mod.check(_sed(big, 101, 150), state)
    assert "impact.py" in hint and "codemap.py" in hint and "400 строк" in hint
    assert mod.check(_sed(big, 151, 200), state) == ""  # один раз на файл


def test_small_file_is_not_flagged(tmp_path):
    mod = _mod()
    small = tmp_path / "small.md"
    small.write_text("x\n" * 100)
    state = {}
    assert all(mod.check(_sed(small, i, i + 10), state) == "" for i in range(5))


def test_hook_speaks_through_exit_code_2_and_never_breaks(tmp_path):
    big = tmp_path / "big.md"
    big.write_text("x\n" * 400)
    payload = {**_sed(big), "session_id": f"test-{tmp_path.name}"}
    codes = [
        subprocess.run(
            [sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True
        )
        for _ in range(3)
    ]
    assert [c.returncode for c in codes] == [0, 0, 2]
    assert "read-guard (T-58)" in codes[2].stderr
    broken = subprocess.run(
        [sys.executable, str(HOOK)], input="не json", capture_output=True, text=True
    )
    assert broken.returncode == 0


def test_hook_is_registered_after_bash_and_read():
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    post = settings["hooks"]["PostToolUse"]
    entry = [h for h in post if "read-guard.py" in json.dumps(h)]
    assert entry and entry[0]["matcher"] == "Bash|Read"

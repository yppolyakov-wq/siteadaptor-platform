"""Замок состояния диспетчера `scripts/dispatch_state.py` (T-55, 2026-12-12).

Диспетчера хватает примерно на пять рабочих сессий; передача следующему шла длинным письмом через
третью сессию и держалась на памяти. Состояние — файл на служебной ветке `state/dispatcher`
(слово владельца 2026-12-12: отдельная ветка): пишет и читает его программа, рабочее дерево и
ветку стопки она не трогает, CI на эту ветку не запускается.
"""

import importlib.util
import pathlib
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]


def _mod():
    spec = importlib.util.spec_from_file_location(
        "dispatch_state", ROOT / "scripts" / "dispatch_state.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def clones(tmp_path):
    """Общий «origin» и два клона — два диспетчера (или диспетчер и его преемник)."""
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(origin))
    out = []
    for name in ("a", "b"):
        repo = tmp_path / name
        _git(tmp_path, "clone", "-q", str(origin), str(repo))
        _git(repo, "config", "user.email", "t@example.invalid")
        _git(repo, "config", "user.name", "t")
        out.append(repo)
    _git(out[0], "commit", "-q", "--allow-empty", "-m", "код")
    _git(out[0], "push", "-q", "origin", "HEAD:refs/heads/claude/stack")
    return out


def _started(mod):
    state = mod.empty()
    mod.init(state, stack="23", branch="claude/stack", plan="docs/plan.md")
    return state


# --- чистые правки состояния ---------------------------------------------------------------


def test_slice_status_is_from_the_closed_list():
    mod = _mod()
    state = _started(mod)
    mod.set_slice(state, "23k", "готов", session="session_x", note="eb54aa9")
    assert state["slices"]["23k"] == {"status": "готов", "session": "session_x", "note": "eb54aa9"}
    with pytest.raises(ValueError, match="статус"):
        mod.set_slice(state, "23a", "почти")


def test_done_slice_leaves_the_queue():
    mod = _mod()
    state = _started(mod)
    mod.set_queue(state, ["23a", "23d", "23p"])
    mod.set_slice(state, "23a", "готов")
    assert state["queue"] == ["23d", "23p"]


def test_notes_are_dated_and_closed_by_number():
    mod = _mod()
    state = _started(mod)
    mod.add_note(state, "вопрос", "подпись общих блоков: А, Б или В?", today="2026-12-12")
    mod.add_note(state, "вопрос", "для каких видов?", today="2026-12-12")
    mod.add_note(state, "решение", "№17: вариант А", today="2026-12-12")
    mod.close_note(state, "вопрос", 1)
    assert [q["text"] for q in state["questions"]] == ["для каких видов?"]
    assert state["decisions"] == [{"date": "2026-12-12", "text": "№17: вариант А"}]
    with pytest.raises(ValueError, match="вопрос"):
        mod.close_note(state, "вопрос", 5)
    with pytest.raises(ValueError, match="решение, урок, вопрос"):
        mod.add_note(state, "заметка", "x", today="2026-12-12")


def test_problems_name_a_contradicting_state():
    mod = _mod()
    state = _started(mod)
    assert mod.problems(state) == []
    mod.set_current(state, session="session_y", slice_id="23o3", waits="2 ответа владельца")
    found = "\n".join(mod.problems(state))
    assert "23o3" in found and "в работе" in found  # идущая сессия ведёт срез без статуса
    mod.set_slice(state, "23o3", "в работе", session="session_y")
    assert mod.problems(state) == []
    assert mod.problems(mod.empty())  # без стопки и ветки состояние не принимается


def test_render_is_the_whole_entry_for_a_new_dispatcher():
    mod = _mod()
    state = _started(mod)
    mod.set_slice(state, "23k", "готов", note="eb54aa9")
    mod.set_slice(state, "23o3", "ждёт владельца", session="session_y")
    mod.set_queue(state, ["23a", "23d"])
    mod.set_current(state, session="session_y", slice_id="23o3", waits="2 ответа владельца")
    mod.add_note(state, "решение", "№17: вариант А", today="2026-12-12")
    mod.add_note(state, "урок", "main вливать до запуска сессии", today="2026-12-12")
    mod.add_note(state, "вопрос", "подпись общих блоков?", today="2026-12-12")
    text = mod.render(state, head="abc123456")
    for piece in (
        "стопка 23",
        "claude/stack",
        "docs/plan.md",
        "abc123456",
        "готов (1): 23k",
        "ждёт владельца (1): 23o3",
        "очередь: 23a, 23d",
        "session_y",
        "2 ответа владельца",
        "№17: вариант А",
        "main вливать до запуска сессии",
        "1. подпись общих блоков?",
    ):
        assert piece in text, piece


def test_render_says_when_the_branch_moved_since_the_last_record():
    mod = _mod()
    state = _started(mod)
    state["head"] = "aaaaaaaaa"
    assert "ушла вперёд" in mod.render(state, head="bbbbbbbbb")
    assert "ушла вперёд" not in mod.render(state, head="aaaaaaaaa")


# --- хранение на служебной ветке ------------------------------------------------------------


def test_state_travels_between_clones_without_touching_the_worktree(clones):
    mod = _mod()
    a, b = clones
    assert mod.load(repo=a)[0] == mod.empty()  # ветки ещё нет — пустое состояние, не ошибка

    def start(state):
        mod.init(state, stack="23", branch="claude/stack", plan="docs/plan.md")
        mod.set_slice(state, "23k", "готов")

    mod.update(start, "T-55: начало", repo=a)
    assert _git(a, "status", "--porcelain") == ""
    assert _git(a, "rev-parse", "--abbrev-ref", "HEAD") != mod.BRANCH

    state, _ = mod.load(repo=b)
    assert state["slices"]["23k"]["status"] == "готов"
    assert (
        state["head"] == _git(a, "rev-parse", "HEAD")[:9]
    )  # верхушка ветки стопки на момент записи
    assert state["updated"]


def test_concurrent_writers_do_not_lose_each_other(clones):
    """Запись без force: проигравший гонку перечитывает и повторяет свою правку поверх чужой."""
    mod = _mod()
    a, b = clones
    mod.update(
        lambda s: mod.init(s, stack="23", branch="claude/stack", plan="p.md"), "начало", repo=a
    )
    mod.load(repo=b)  # b видел состояние до правки a
    mod.update(lambda s: mod.set_slice(s, "23a", "готов"), "23a", repo=a)
    mod.update(lambda s: mod.set_slice(s, "23d", "в работе"), "23d", repo=b)
    state, _ = mod.load(repo=a)
    assert set(state["slices"]) == {"23a", "23d"}
    log = _git(a, "log", "--format=%s", "FETCH_HEAD")
    assert log.splitlines() == ["23d", "23a", "начало"]  # история линейная, без слияний


def test_a_contradicting_state_is_not_written(clones):
    mod = _mod()
    a, _ = clones
    with pytest.raises(SystemExit):
        mod.update(lambda s: mod.set_queue(s, ["23a"]), "без стопки", repo=a)
    assert mod.load(repo=a)[0] == mod.empty()


def test_cli_show_prints_the_entry(clones, capsys):
    mod = _mod()
    a, _ = clones
    assert (
        mod.main(
            [
                "--repo",
                str(a),
                "init",
                "--stack",
                "23",
                "--branch",
                "claude/stack",
                "--plan",
                "docs/plan.md",
            ]
        )
        == 0
    )
    assert mod.main(["--repo", str(a), "slice", "23k", "готов", "--note", "eb54aa9"]) == 0
    assert mod.main(["--repo", str(a), "queue", "23a", "23d"]) == 0
    assert mod.main(["--repo", str(a), "note", "вопрос", "подпись?"]) == 0
    capsys.readouterr()
    assert mod.main(["--repo", str(a), "show"]) == 0
    out = capsys.readouterr().out
    assert "готов (1): 23k" in out and "очередь: 23a, 23d" in out and "1. подпись?" in out


def test_ci_does_not_run_on_the_state_branch():
    """Ветка состояния — вне `claude/**`: запись состояния не должна стоить прогона CI."""
    mod = _mod()
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert not mod.BRANCH.startswith("claude/") and mod.BRANCH != "main"
    assert 'branches: [main, "claude/**"]' in ci


# --- T-59: идущая сессия, у которой ещё нет ID среза ---------------------------------------


def test_current_session_without_slice_id_is_not_a_problem():
    """Сессию запустили до того, как ей дали ID среза: записать её заметкой, а не ждать."""
    mod = _mod()
    state = _started(mod)
    mod.set_current(state, session="session_z", note="разведка хвоста 23, ID — после плана")
    assert state["current"]["slice"] == ""
    assert mod.problems(state) == []
    text = mod.render(state)
    assert "session_z" in text and "ID среза ещё нет" in text
    assert "разведка хвоста 23" in text
    # ID получен — та же команда со срезом заменяет временную запись целиком.
    mod.set_slice(state, "23v", "в работе", session="session_z")
    mod.set_current(state, session="session_z", slice_id="23v")
    assert state["current"] == {"session": "session_z", "slice": "23v"}
    assert mod.problems(state) == []


def test_cli_current_without_slice_needs_a_note(clones, capsys):
    mod = _mod()
    a, _ = clones
    mod.update(
        lambda s: mod.init(s, stack="23", branch="claude/stack", plan="p.md"), "начало", repo=a
    )
    with pytest.raises(SystemExit, match="--note"):
        mod.main(["--repo", str(a), "current", "session_z"])
    assert mod.main(["--repo", str(a), "current", "session_z", "--note", "разведка"]) == 0
    capsys.readouterr()
    assert mod.main(["--repo", str(a), "show"]) == 0
    out = capsys.readouterr().out
    assert "session_z" in out and "ID среза ещё нет" in out and "разведка" in out

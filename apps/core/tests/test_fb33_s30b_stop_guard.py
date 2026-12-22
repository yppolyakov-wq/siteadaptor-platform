"""FB-33 30b (A3): перехватчик остановки берёт ветку стопки из плана, а не из `HEAD`.

Стопка 29: диспетчер жил на `claude/dispatch-state`, `stop-guard` сверял `HEAD` — список закрытия
не находился (план называет другую ветку), а незапушенное, свежий main и CI считались по ветке
диспетчера. Теперь: план стопки «в работе» объявляет «Одна ветка стопки `claude/…`»
(`plan_check.stack_branch`) → все пункты — по `origin/<ветка>` после `git fetch`, закрытие —
`stack_close.py --ref origin/<ветка> --one-branch`. План без объявления — прежнее поведение.
"""

import importlib.util
import io
import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _plan_check():
    return _load(ROOT / "scripts" / "plan_check.py", "plan_check_s30b")


def _stop():
    return _load(ROOT / ".claude" / "hooks" / "stop-guard.py", "stop_guard_s30b")


# --- plan_check.stack_branch ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "branch"),
    [
        ("- Одна ветка стопки `claude/fb33-stack26`; волна B — от верхушки", "claude/fb33-stack26"),
        ("- **Одна ветка стопки** `claude/fb33-stack30` (от `origin/x`)", "claude/fb33-stack30"),
        ("- Одна ветка стопки `claude/fb33-stack28` (решение 7); волны", "claude/fb33-stack28"),
        ("## 0\n\nКаждый срез — своя ветка `claude/fb33-s25a`.", None),
        ("    ветку брать из плана (строка «Одна ветка стопки `claude/…`» §0)", None),
        ("- Одна ветка стопки `--evil` — не имя ветки", None),
    ],
)
def test_stack_branch_reads_the_declaration(text, branch):
    assert _plan_check().stack_branch(text) == branch


@pytest.mark.parametrize("n", [26, 27, 28, 29, 30])
def test_stack_branch_of_the_real_plans(n):
    plans = sorted((ROOT / "docs").glob(f"fb33-stack{n}-plan-*.md"))
    assert plans, n
    text = plans[0].read_text(encoding="utf-8")
    assert _plan_check().stack_branch(text) == f"claude/fb33-stack{n}"


# --- stop-guard: ветка из плана -------------------------------------------------------------------


def _tree(tmp_path, plan_line):
    docs = tmp_path / "docs"
    docs.mkdir(parents=True)
    (docs / "fb33-map.md").write_text(
        "| Стопка | Статус | Тема | План | Ветка | Заметка |\n|---|---|---|---|---|---|\n"
        "| 30 | в работе | x | `fb33-stack30-plan-2026-12-18.md` | — | — |\n",
        encoding="utf-8",
    )
    (docs / "fb33-stack30-plan-2026-12-18.md").write_text(
        f"# План\n\n{plan_line}\n", encoding="utf-8"
    )
    return tmp_path


class _Git:
    """Подмена `_git`: отвечает по первым словам, записывает вызовы."""

    def __init__(self, head):
        self.head, self.calls = head, []

    def __call__(self, *args, timeout=15):
        self.calls.append(args)
        if args[:2] == ("rev-parse", "--abbrev-ref"):
            return 0, self.head
        if args[:2] == ("rev-parse", "--verify"):
            return 0, "abc"
        if args[0] == "rev-list":
            return 0, "3" if args[-1].startswith("origin/main..") else "0"
        if args[0] == "rev-parse":
            return 0, "abc123"
        if args[0] == "status":
            return 0, " M x.py"
        return 0, ""


@pytest.fixture
def stack_run(monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="  ✗ ветка в main — нет\n", stderr="")

    return calls, fake_run


def _gather(monkeypatch, tmp_path, plan_line, head, stack_run):
    s = _stop()
    monkeypatch.setattr(s, "ROOT", _tree(tmp_path, plan_line))
    git = _Git(head)
    monkeypatch.setattr(s, "_git", git)
    monkeypatch.setattr(s, "_ci", lambda sha: ("completed", "success"))
    calls, fake_run = stack_run
    monkeypatch.setattr(s.subprocess, "run", fake_run)
    return s.gather(), git.calls, calls


def test_one_branch_plan_closes_by_the_branch_with_both_flags(monkeypatch, tmp_path, stack_run):
    state, _, runs = _gather(
        monkeypatch,
        tmp_path,
        "- **Одна ветка стопки** `claude/fb33-stack30`",
        "claude/fb33-stack30",
        stack_run,
    )
    close = [c for c in runs if "scripts/stack_close.py" in c]
    assert close, runs
    cmd = close[0]
    assert "--one-branch" in cmd
    assert cmd[cmd.index("--ref") + 1] == "origin/claude/fb33-stack30"
    assert state["ahead"] == 3


def test_dispatcher_head_gets_the_same_call_and_no_item_is_about_head(
    monkeypatch, tmp_path, stack_run
):
    state, git_calls, runs = _gather(
        monkeypatch,
        tmp_path,
        "- **Одна ветка стопки** `claude/fb33-stack30`",
        "claude/dispatch-state",
        stack_run,
    )
    close = [c for c in runs if "scripts/stack_close.py" in c]
    assert close and "--one-branch" in close[0]
    assert close[0][close[0].index("--ref") + 1] == "origin/claude/fb33-stack30"
    assert ("fetch", "-q", "origin", "main") in git_calls
    assert ("fetch", "-q", "origin", "claude/fb33-stack30") in git_calls
    about_head = [
        c for c in git_calls if "HEAD" in " ".join(c) and c[:2] != ("rev-parse", "--abbrev-ref")
    ]
    assert not about_head, about_head
    assert not state["dirty"] and not state["unpushed"], "дерево диспетчера — не стопка"
    assert state["ahead"] == 3


def test_plan_without_declaration_keeps_the_old_call(monkeypatch, tmp_path, stack_run):
    _, git_calls, runs = _gather(
        monkeypatch,
        tmp_path,
        "Срезы — ветки `claude/fb33-stack30` и др.",
        "claude/fb33-stack30",
        stack_run,
    )
    close = [c for c in runs if "scripts/stack_close.py" in c]
    assert close, runs
    assert "--one-branch" not in close[0] and "--ref" not in close[0]
    assert ("fetch", "-q", "origin", "main") in git_calls


def test_unreadable_plan_keeps_the_old_behaviour(monkeypatch, tmp_path, stack_run):
    s = _stop()
    monkeypatch.setattr(s, "_plan_branch", lambda path: (_ for _ in ()).throw(OSError("x")))
    monkeypatch.setattr(s, "ROOT", _tree(tmp_path, "- **Одна ветка стопки** `claude/fb33-stack30`"))
    monkeypatch.setattr(s, "_git", _Git("claude/fb33-stack30"))
    monkeypatch.setattr(s, "_ci", lambda sha: None)
    calls, fake_run = stack_run
    monkeypatch.setattr(s.subprocess, "run", fake_run)
    state = s.gather()
    assert state["ahead"] == 3 and state["dirty"], "сбой разбора — прежний сбор по HEAD, не тишина"


def test_every_caller_of_stack_close_knows_the_one_branch_mode():
    callers = []
    for path in [*(ROOT / ".claude" / "hooks").glob("*.py"), *(ROOT / "scripts").glob("*.py")]:
        text = path.read_text(encoding="utf-8")
        if path.name != "stack_close.py" and re.search(r"[\"']scripts/stack_close\.py[\"']", text):
            callers.append(path)
            assert "--one-branch" in text, f"{path.name} зовёт stack_close без режима одной ветки"
    assert callers, "детектор ослеп: stop-guard зовёт stack_close"


# --- FB-33 31a: сбой git, gh, карты и списка закрытия — пункт «не определить», а не тишина ---------

STACK = "claude/fb33-stack30"
DECLARED = f"- **Одна ветка стопки** `{STACK}`"
LOOSE = "Срезы — ветки `claude/fb33-stack30` и др."  # план без объявления: сбор по HEAD
ASK = "Готово, жду «своди»."
WAIT = "Жду «эталоны меняй», затем — «своди»."
READY = {
    "dirty": False,
    "unpushed": 0,
    "ahead": 3,
    "has_main": True,
    "ci": ("completed", "success"),
    "close": [],
}


class _Broken(_Git):
    """`_Git` с чистым деревом; `answers` — ответы по началу команды."""

    def __init__(self, answers=None, head=STACK):
        super().__init__(head)
        self.answers = answers or {}

    def __call__(self, *args, timeout=15):
        for start, answer in self.answers.items():
            if args[: len(start)] == start:
                self.calls.append(args)
                return answer
        code, out = super().__call__(*args, timeout=timeout)
        return code, "" if args[0] == "status" else out


def _closed(stdout="  ✓ build-log\n  ✗ ветка в main — нет\n", code=1):
    return lambda cmd, **kw: subprocess.CompletedProcess(cmd, code, stdout=stdout, stderr="")


def _reason(monkeypatch, tmp_path, plan_line=DECLARED, git=None, run=None, ci=None, text=ASK):
    """Причина отказа (пусто — сессию отпустили) при подменённых git, `gh` и `stack_close`."""
    s = _stop()
    monkeypatch.setattr(s, "ROOT", _tree(tmp_path, plan_line))
    monkeypatch.setattr(s, "_git", git or _Broken())
    monkeypatch.setattr(s, "_ci", lambda sha: ci or ("completed", "success"))
    monkeypatch.setattr(s.subprocess, "run", run or _closed())
    return (s.decision({"stop_hook_active": False}, text, s.gather()) or {}).get("reason", "")


def test_31a_everything_known_and_done_is_silent(monkeypatch, tmp_path):
    assert _reason(monkeypatch, tmp_path) == ""


@pytest.mark.parametrize("plan_line", [DECLARED, LOOSE], ids=["ветка стопки", "по HEAD"])
@pytest.mark.parametrize(
    ("start", "answer", "part"),
    [
        (("rev-list",), (128, ""), "состояние ветки не определить"),
        (("fetch", "-q", "origin", "main"), (1, ""), "fetch не удался"),
        (("status",), (128, ""), "незакоммиченн"),
        (("merge-base",), (128, ""), "origin/main"),
    ],
    ids=["rev-list", "fetch", "status", "merge-base"],
)
def test_31a_git_failure_is_named(monkeypatch, tmp_path, plan_line, start, answer, part):
    assert part in _reason(monkeypatch, tmp_path, plan_line, _Broken({start: answer}))


def test_31a_failed_ancestor_check_is_not_called_a_stale_branch(monkeypatch, tmp_path):
    reason = _reason(monkeypatch, tmp_path, git=_Broken({("merge-base",): (128, "")}))
    assert "не определить" in reason and "не влит" not in reason
    reason = _reason(monkeypatch, tmp_path / "2", git=_Broken({("merge-base",): (1, "")}))
    assert "не влит" in reason


def test_31a_unknown_head_is_not_a_branch_without_commits(monkeypatch, tmp_path):
    git = _Broken({("rev-parse", "--abbrev-ref"): (128, "")})
    assert "состояние ветки не определить" in _reason(monkeypatch, tmp_path, git=git)


def test_31a_honest_zero_stays_silent(monkeypatch, tmp_path):
    git = _Broken({("rev-list",): (0, "0")})
    assert _reason(monkeypatch, tmp_path, git=git) == ""
    # … но ноль по старому origin/main после неудачного fetch — уже не честный
    git = _Broken({("rev-list",): (0, "0"), ("fetch",): (1, "")})
    assert "fetch не удался" in _reason(monkeypatch, tmp_path / "2", git=git)


def test_31a_branch_missing_on_origin_is_unpushed_not_a_failed_fetch(monkeypatch, tmp_path):
    git = _Broken({("ls-remote",): (2, ""), ("rev-parse", "--verify"): (1, "")})
    reason = _reason(monkeypatch, tmp_path, git=git)
    assert "не запушен" in reason and "fetch не удался" not in reason
    assert ("fetch", "-q", "origin", STACK) not in git.calls


def test_31a_unreachable_origin_for_the_branch_is_a_failed_fetch(monkeypatch, tmp_path):
    git = _Broken({("ls-remote",): (128, "")})
    assert "fetch не удался" in _reason(monkeypatch, tmp_path, git=git)


def test_31a_unknown_ci_holds_except_while_waiting_for_the_etalon_word(monkeypatch, tmp_path):
    reason = _reason(monkeypatch, tmp_path, ci=("unknown", ""))
    assert "CI не узнать" in reason and "actions/runs?head_sha=" in reason
    assert _reason(monkeypatch, tmp_path / "2", ci=("unknown", ""), text=WAIT) == ""


def test_31a_ci_failure_gets_its_own_value(monkeypatch):
    s = _stop()
    for boom in (OSError("нет gh"), subprocess.TimeoutExpired("gh", 1)):

        def fail(cmd, _exc=boom, **kw):
            raise _exc

        monkeypatch.setattr(subprocess, "run", fail)
        assert s._ci("abc") == ("unknown", "")
    assert s._ci("") == ("unknown", "")


@pytest.mark.parametrize(
    "run",
    [
        _closed("", 0),
        _closed("", 1),
        _closed("usage: …", 2),
        _closed("что-то упало", 1),
        lambda cmd, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 60)),
        lambda cmd, **kw: (_ for _ in ()).throw(OSError("x")),
    ],
    ids=["пусто 0", "пусто 1", "код 2", "код 1 без пунктов", "таймаут", "OSError"],
)
def test_31a_unread_close_list_holds(monkeypatch, tmp_path, run):
    assert "список закрытия не прочитан" in _reason(monkeypatch, tmp_path, run=run)


def test_31a_unread_map_and_plan_hold(monkeypatch, tmp_path):
    s = _stop()
    monkeypatch.setattr(s, "ROOT", tmp_path)  # карты нет
    monkeypatch.setattr(s, "_git", _Broken())
    monkeypatch.setattr(s, "_ci", lambda sha: ("completed", "success"))
    found = s.decision({"stop_hook_active": False}, ASK, s.gather())
    assert found and "карта стопок не прочитана" in found["reason"]
    _tree(tmp_path, DECLARED)
    (tmp_path / "docs" / "fb33-stack30-plan-2026-12-18.md").unlink()
    found = s.decision({"stop_hook_active": False}, ASK, s.gather())
    assert found and "план стопки" in found["reason"]


def test_31a_of_two_active_stacks_the_one_that_declares_the_branch(monkeypatch, tmp_path):
    s = _stop()
    monkeypatch.setattr(s, "ROOT", _tree(tmp_path, DECLARED))
    docs = tmp_path / "docs"
    (docs / "fb33-stack31-plan-x.md").write_text(
        "- Одна ветка стопки `claude/fb33-stack31`\n", encoding="utf-8"
    )
    with (docs / "fb33-map.md").open("a", encoding="utf-8") as fh:
        fh.write("| 31 | в работе | x | `fb33-stack31-plan-x.md` | — | — |\n")
    assert s._active_plan("claude/fb33-stack31", [])[0] == "31"
    assert s._active_plan(STACK, [])[0] == "30"
    assert s._active_plan("claude/dispatch-state", [])[0] == "30"


def test_31a_whole_gathering_has_one_deadline(monkeypatch, tmp_path):
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    hook = next(
        h
        for entry in settings["hooks"]["Stop"]
        for h in entry["hooks"]
        if "stop-guard.py" in h["command"]
    )
    s = _stop()
    assert s.DEADLINE <= hook["timeout"] - 10
    monkeypatch.setattr(s, "ROOT", _tree(tmp_path, DECLARED))
    now, asked = [1000.0], []
    monkeypatch.setattr(s.time, "monotonic", lambda: now[0])

    def slow(cmd, **kw):
        asked.append(kw["timeout"])
        now[0] += kw["timeout"]  # каждый вызов съедает весь свой срок
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(subprocess, "run", slow)
    found = s.decision({"stop_hook_active": False}, ASK, s.gather())
    assert found and sum(asked) <= s.DEADLINE
    now[0], asked[:] = 1000.0, []

    def late(cmd, **kw):
        now[0] += 30
        asked.append(cmd)
        out = "abc" if "rev-parse" in cmd else "3"
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    monkeypatch.setattr(subprocess, "run", late)
    found = s.decision({"stop_hook_active": False}, ASK, s.gather())
    assert found and "не успел проверить" in found["reason"]
    assert len(asked) <= 4, "после срока новых вызовов нет"


def _stop_main(s, monkeypatch, capsys, tmp_path, text=ASK, active=False):
    row = {"type": "assistant", "message": {"content": text}}
    log = tmp_path / "log.jsonl"
    log.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
    payload = {"transcript_path": str(log), "stop_hook_active": active}
    monkeypatch.setattr(s.sys, "stdin", io.StringIO(json.dumps(payload)))
    assert s.main() == 0
    out = capsys.readouterr().out.strip()
    return json.loads(out) if out else None


def test_31a_crash_of_the_guard_holds_once_and_only_the_merge_request(
    monkeypatch, capsys, tmp_path
):
    s = _stop()

    def boom():
        raise RuntimeError("x")

    monkeypatch.setattr(s, "gather", boom)
    found = _stop_main(s, monkeypatch, capsys, tmp_path)
    assert found["decision"] == "block" and "не определить" in found["reason"]
    assert _stop_main(s, monkeypatch, capsys, tmp_path, active=True) is None  # второй раз не держим
    assert _stop_main(s, monkeypatch, capsys, tmp_path, text="Срез готов.") is None
    monkeypatch.setattr(s, "gather", lambda: READY)
    monkeypatch.setattr(s, "decision", lambda *a: boom())
    assert _stop_main(s, monkeypatch, capsys, tmp_path)["decision"] == "block"


# --- ci_state: только прогоны `ci.yml`, итог — последний --------------------------------------------


def _ci_state(monkeypatch, runs):
    ci = _load(ROOT / ".claude" / "hooks" / "ci_state.py", "ci_state_s31a")
    calls = []

    def fake(cmd, **kw):
        calls.append(cmd[-1])
        return subprocess.CompletedProcess(
            cmd, 0, stdout=json.dumps({"workflow_runs": runs}), stderr=""
        )

    monkeypatch.setattr(ci.subprocess, "run", fake)
    return ci, calls


def _runs(*conclusions):
    return [{"status": "completed", "conclusion": c} for c in conclusions]


def test_31a_the_newest_run_decides(monkeypatch):
    ci, calls = _ci_state(monkeypatch, _runs("failure", "success"))
    assert ci.runs_state("abc") == ("completed", "failure")
    assert "/actions/workflows/ci.yml/runs?" in calls[0], "чужой workflow не считается"
    ci, calls = _ci_state(monkeypatch, _runs("success", "failure"))
    assert ci.runs_state("abc") == ("completed", "success")
    assert ci.last_completed("abc") == "success"
    assert all("/actions/workflows/ci.yml/runs?" in c for c in calls)


def test_31a_empty_sha_does_not_ask(monkeypatch):
    ci, calls = _ci_state(monkeypatch, _runs("success"))
    assert ci.runs_state("") is None and ci.last_completed("") is None
    assert not calls


# --- FB-33 31-ABR: ноль коммитов на origin и ненайденная стопка — не «всё в порядке» ---------------


@pytest.mark.parametrize(
    ("answers", "part"),
    [
        ({("rev-list", "--count", f"origin/{STACK}..{STACK}"): (0, "4")}, "не запушен"),
        ({("rev-list", "--count", f"origin/{STACK}..{STACK}"): (128, "")}, "незапушенное"),
        ({("status",): (0, " M a.py")}, "незакоммиченные"),
    ],
    ids=["незапушенное", "сбой git", "грязное дерево"],
)
def test_31abr_zero_on_origin_does_not_hide_local_work(monkeypatch, tmp_path, answers, part):
    class Dirty(_Broken):
        def __call__(self, *args, timeout=15):
            if args[0] == "status" and ("status",) in self.answers:
                return self.answers[("status",)]
            return super().__call__(*args, timeout=timeout)

    git = Dirty({**answers, ("rev-list",): (0, "0")})
    assert part in _reason(monkeypatch, tmp_path, git=git)


@pytest.mark.parametrize("head", ["main", "HEAD", "claude/dispatch"])
def test_31abr_declared_branch_missing_on_origin_is_named(monkeypatch, tmp_path, head):
    answers = {("ls-remote",): (2, ""), ("rev-list",): (0, "0")}
    reason = _reason(monkeypatch, tmp_path, git=_Broken(answers, head=head))
    assert STACK in reason and "нет на origin" in reason


@pytest.mark.parametrize(
    "spoil",
    [
        lambda t: t.replace("| в работе |", "| в работе (волна B) |"),
        lambda t: re.sub(r"(?m)^(\|.*\| в работе \|.*)$", r"\1 лишняя |", t),
        lambda t: re.sub(r"`[\w.-]*plan[\w.-]*\.md`", "план", t),
    ],
    ids=["статус с припиской", "лишняя колонка", "нет плана"],
)
def test_31abr_unparsed_active_row_of_the_map_is_named(monkeypatch, tmp_path, spoil):
    s = _stop()
    root = _tree(tmp_path, DECLARED)
    path = root / "docs" / "fb33-map.md"
    text = path.read_text(encoding="utf-8")
    assert spoil(text) != text, "порча не сработала"
    path.write_text(spoil(text), encoding="utf-8")
    monkeypatch.setattr(s, "ROOT", root)
    unknown = []
    assert s._active_plan("main", unknown) is None
    assert unknown and "карт" in unknown[0]


def test_31abr_real_map_gives_no_false_item():
    s = _stop()
    unknown = []
    s._active_plan("main", unknown)
    assert unknown == []


def test_31abr_detached_head_with_commits_is_named(monkeypatch, tmp_path):
    git = _Broken(head="HEAD")
    assert "отсоединённый HEAD" in _reason(monkeypatch, tmp_path, LOOSE, git)


def test_31abr_unknown_tip_is_an_unknown_ci(monkeypatch):
    s = _stop()
    monkeypatch.setattr(s, "_git", lambda *a, **k: (128, ""))
    assert s._tip_ci("HEAD", 3, 0) == s.CI_UNKNOWN

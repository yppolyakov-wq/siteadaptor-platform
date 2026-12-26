"""FB-33 34a: короткий CI для правок только в документах — его нельзя принять за полный прогон.

`ci.yml` — только полный прогон, `ci-docs.yml` — документы (`docs/**`, `CLAUDE.md`). Свод в `main` держит
`push-main-guard`: у коммита, который уходит в `main`, обязан быть успешный прогон именно `ci.yml`.
Решение владельца 2026-12-23: код и всё перед `main` — всегда полный прогон.
"""

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from apps.core.tests.fake_gh import calls, fake_gh

ROOT = Path(__file__).resolve().parents[3]
HOOKS = ROOT / ".claude" / "hooks"
FLOWS = ROOT / ".github" / "workflows"
DOCS = ["docs/**", "CLAUDE.md"]


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _preflight():
    return _load(ROOT / "scripts" / "preflight.py", "preflight_s34a")


def _flow(name):
    data = yaml.safe_load((FLOWS / name).read_text(encoding="utf-8"))
    return data, data[True]  # YAML 1.1: ключ `on` — это True


# --- два файла прогонов -----------------------------------------------------------------------------


def test_filters_of_the_two_runs_mirror_each_other():
    full, full_on = _flow("ci.yml")
    short, short_on = _flow("ci-docs.yml")
    assert full_on["push"]["paths-ignore"] == DOCS, "код, перехватчики, скрипты, CI — полный прогон"
    assert short_on["push"]["paths"] == DOCS
    assert full_on["push"]["branches"] == short_on["push"]["branches"] == ["main", "claude/**"]
    assert set(full_on["push"]) == {"branches", "paths-ignore"}
    assert set(short_on) == {"push"}, "у запроса на слияние — полный прогон, короткого нет"


def test_full_run_of_a_pull_request_has_no_filter():
    full_on = _flow("ci.yml")[1]
    assert "pull_request" in full_on and not full_on["pull_request"]
    assert "workflow_dispatch" in full_on


def test_short_run_never_shares_a_queue_or_a_name_with_the_full_one():
    full, short = _flow("ci.yml")[0], _flow("ci-docs.yml")[0]
    assert full["concurrency"] == {"group": "ci-${{ github.ref }}", "cancel-in-progress": False}
    # отдельная очередь: пуш документов не вытесняет ждущий полный прогон кода
    assert short["concurrency"]["group"] == "ci-docs-${{ github.ref }}"
    assert full["name"] != short["name"]
    assert not set(full["jobs"]) & set(short["jobs"]), (
        "имя обязательной проверки — только у полного"
    )


def test_full_run_keeps_every_step_and_group():
    job = _flow("ci.yml")[0]["jobs"]["lint-and-test"]
    assert job["strategy"]["matrix"]["group"] == ["g1", "g2", "g3"]
    text = " ".join(str(s.get("run", "")) for s in job["steps"])
    for step in (
        "build:css",
        "msgfmt",
        "i18n_gap.py",
        "i18n_untranslated.py",
        "ruff check",
        "pytest",
    ):
        assert step in text, step


def test_short_run_takes_its_tests_from_preflight_and_never_an_empty_list():
    job = _flow("ci-docs.yml")[0]["jobs"]["docs-check"]
    text = "\n".join(str(s.get("run", "")) for s in job["steps"])
    assert "scripts/preflight.py --docs-tests" in text
    assert "ruff check ." in text and "ruff format --check ." in text
    # пустой список превратил бы `pytest` без аргументов в полный прогон без базы
    assert '[ -n "$TESTS" ]' in text
    assert "services" not in job, "короткий прогон — без базы"


# --- набор тестов, читающих документы ----------------------------------------------------------------


def test_docs_tests_hold_the_known_readers_of_documents():
    found = _preflight().docs_tests()
    known = {
        "apps/core/tests/test_claude_md_budget.py",
        "apps/core/tests/test_work_map.py",
        "apps/core/tests/test_area_maps.py",
        "apps/core/tests/test_project_skills.py",
        "apps/core/tests/test_plan_check.py",
        # документы читает не сам тест, а скрипт, который он зовёт
        "apps/core/tests/test_stack_close_merged.py",
        # `django_db` здесь — только слово в строке, метки нет
        "apps/core/tests/test_fb33_s34a_docs_ci.py",
    }
    assert known <= set(found), known - set(found)
    assert found == sorted(found) and all((ROOT / f).is_file() for f in found)
    # не ядро; базы не требует (план считал иначе — проверено запуском без Postgres)
    assert "apps/crm/tests/test_fb33_s27h_inbox.py" in found


@pytest.mark.parametrize(
    ("body", "taken"),
    [
        ('X = (ROOT / "docs" / "a.md").read_text()\n', True),
        ('X = open("docs/a.md").read()\n', True),
        ('X = Path("CLAUDE.md").read_text()\n', True),
        ('X = load(ROOT / "scripts" / "reader.py")\n', True),
        ('"""docs/a.md — план."""\nX = Path("b").read_text()\n', False),
        ('# docs/a.md\nX = Path("b").read_text()\n', False),
        ('X = Path("mydocs/a.md").read_text()\n', False),
        ('import pytest\n@pytest.mark.django_db\ndef test_a():\n    open("docs/a.md")\n', False),
    ],
)
def test_new_reader_of_documents_joins_the_set_by_itself(tmp_path, body, taken):
    tests = tmp_path / "apps" / "core" / "tests"
    tests.mkdir(parents=True)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "reader.py").write_text('A = "docs/map.md"\n', encoding="utf-8")
    (tests / "test_new.py").write_text(body, encoding="utf-8")
    assert _preflight().docs_tests(tmp_path) == (["apps/core/tests/test_new.py"] if taken else [])


def test_docs_tests_flag_prints_the_list():
    done = subprocess.run(
        [sys.executable, "scripts/preflight.py", "--docs-tests"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.split() == _preflight().docs_tests()


def test_slice_takes_the_po_lock_of_this_stack():
    # шаблон `s2*` не видел замков стопок 30 и новее
    assert "apps/core/tests/test_fb33_s34_p0.py" in _preflight().stack_po_locks()


# --- статус CI спрашивают только у ci.yml ------------------------------------------------------------


def test_nobody_asks_all_workflows_for_the_state_of_ci():
    places = [
        *HOOKS.glob("*.py"),
        *(ROOT / "scripts").glob("*.py"),
        *(ROOT / ".claude" / "skills").glob("sa-*/SKILL.md"),
        ROOT / "docs" / "pitfalls.md",
        ROOT / "CLAUDE.md",
    ]
    bad = [
        f"{p.relative_to(ROOT)}:{n}"
        for p in places
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if re.search(r"actions/runs\?", line)
    ]
    assert not bad, f"общий адрес отдаст зелёный короткий прогон: {bad}"


def _ci(monkeypatch, *answers):
    ci = _load(HOOKS / "ci_state.py", "ci_state_s34a")
    asked, left = [], list(answers)

    def fake(cmd, **kw):
        asked.append(cmd[-1])
        body = {"workflow_runs": left.pop(0) if left else []}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")

    monkeypatch.setattr(ci.subprocess, "run", fake)
    return ci, asked


def _run_row(status, conclusion=None):
    return {"status": status, "conclusion": conclusion}


def test_tip_without_a_full_run_is_never_green(monkeypatch):
    ci, asked = _ci(monkeypatch, [])
    assert ci.runs_state("abc") == ("нет прогона", "")
    assert "/actions/workflows/ci.yml/runs?" in asked[0]


@pytest.mark.parametrize(
    ("runs", "state"),
    [
        ([_run_row("completed", "failure")], "failure"),
        # замещённый прогон ничего не сказал — решает предыдущий
        ([_run_row("completed", "cancelled"), _run_row("completed", "failure")], "failure"),
        # починка ещё идёт — не «красная»
        ([_run_row("in_progress"), _run_row("completed", "failure")], None),
        ([_run_row("completed", "success"), _run_row("completed", "failure")], "success"),
        ([], None),
    ],
)
def test_branch_state_is_the_newest_run_that_says_something(monkeypatch, runs, state):
    ci, asked = _ci(monkeypatch, runs)
    assert ci.branch_conclusion("claude/fb33-stack34") == state
    assert "/actions/workflows/ci.yml/runs?" in asked[0]
    assert "branch=claude%2Ffb33-stack34" in asked[0] or "branch=claude/fb33-stack34" in asked[0]


def test_red_hint_survives_a_documents_push(monkeypatch):
    """Верхушка — коммит документов, прогона `ci.yml` у него нет: подсказку даёт прогон кода под ним."""
    guard = _load(HOOKS / "push-burst-guard.py", "push_burst_guard_s34a")
    ci, asked = _ci(monkeypatch, [], [_run_row("completed", "failure")])
    monkeypatch.setattr(guard, "_load_ci_state", lambda: ci)
    monkeypatch.setattr(guard, "_git", lambda *a: "abc\trefs/heads/x")
    assert guard.tip_conclusion(".", "claude/fb33-stack34") == "failure"
    assert "head_sha=abc" in asked[0] and "branch=" in asked[1]


def test_stop_guard_explains_a_tip_of_documents():
    stop = _load(HOOKS / "stop-guard.py", "stop_guard_s34a")
    state = {"ahead": 1, "unpushed": 0, "dirty": False, "has_main": True, "close": []}
    (item,) = stop.problems({**state, "ci": ("нет прогона", "")})
    assert "не зелёный" in item and ".github/full-ci/" in item


def test_stack_report_counts_red_runs_of_the_full_ci_only():
    text = (ROOT / "scripts" / "stack_report.py").read_text(encoding="utf-8")
    assert "actions/workflows/ci.yml/runs?branch=" in text


# --- push-main-guard: полный прогон у того коммита, который уходит ------------------------------------


def _git(cwd, *args):
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "claude/x")
    for name in ("one", "two"):
        (work / name).write_text(name, encoding="utf-8")
        _git(work, "add", ".")
        _git(work, "commit", "-q", "-m", name)
    return work


def _push(repo, command, gh, transcript=None):
    payload = {"tool_input": {"command": command}, "cwd": str(repo)}
    if transcript:
        payload["transcript_path"] = str(transcript)
    done = subprocess.run(
        [sys.executable, str(HOOKS / "push-main-guard.py")],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env={"PATH": f"{gh}:/usr/bin:/bin"},
        cwd=ROOT,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout) if done.stdout.strip() else None


def _denied(out):
    return bool(out) and out.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


MARKED = "OWNER_SAID_SVODI=1 git push origin HEAD:main"


def test_green_full_run_of_the_pushed_commit_lets_through(repo, tmp_path):
    gh = fake_gh(tmp_path)
    out = _push(repo, MARKED, gh)
    assert not _denied(out) and "своди" in out["systemMessage"]
    (asked,) = calls(gh)
    assert "/actions/workflows/ci.yml/runs?" in asked
    assert f"head_sha={_git(repo, 'rev-parse', 'HEAD')}" in asked


@pytest.mark.parametrize(
    ("runs", "code", "part"),
    [
        ([], 0, ".github/full-ci/"),
        ([_run_row("completed", "failure")], 0, "failure"),
        ([_run_row("in_progress")], 0, "in_progress"),
        ([_run_row("completed", "cancelled")], 0, "cancelled"),
        ([], 1, "gh или сеть"),
    ],
    ids=["только документы", "красный", "идёт", "замещён", "gh не ответил"],
)
def test_no_green_full_run_is_a_refusal_even_with_the_word(repo, tmp_path, runs, code, part):
    out = _push(repo, MARKED, fake_gh(tmp_path, runs, code))
    assert _denied(out), out
    assert part in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_green_run_does_not_replace_the_word(repo, tmp_path):
    out = _push(repo, "git push origin HEAD:main", fake_gh(tmp_path))
    assert _denied(out)
    assert "OWNER_SAID_SVODI=1" in out["hookSpecificOutput"]["permissionDecisionReason"]


@pytest.mark.parametrize(
    ("command", "ref"),
    [
        ("OWNER_SAID_SVODI=1 git push origin HEAD~1:main", "HEAD~1"),
        ("OWNER_SAID_SVODI=1 git push origin claude/x:refs/heads/main 2>&1 | tail -3", "HEAD"),
        ("cd {repo} && OWNER_SAID_SVODI=1 git push origin +HEAD:main", "HEAD"),
        ("OWNER_SAID_SVODI=1 git -C {repo} push origin HEAD:main", "HEAD"),
        ("git fetch -q origin main; OWNER_SAID_SVODI=1 git push origin HEAD:main", "HEAD"),
        ("OWNER_SAID_SVODI=1 gh api -X PATCH repos/o/r/git/refs/heads/main -f sha={sha}", "HEAD"),
    ],
)
def test_asked_about_exactly_the_commit_that_goes(repo, tmp_path, command, ref):
    sha = _git(repo, "rev-parse", ref)
    gh = fake_gh(tmp_path)
    out = _push(repo, command.format(repo=repo, sha=sha), gh)
    assert not _denied(out), out
    assert len(calls(gh)) == 1 and f"head_sha={sha}" in calls(gh)[0]


@pytest.mark.parametrize(
    "command",
    [
        # коммит, который уйдёт, в момент проверки ещё не существует
        "git merge -q origin/y && OWNER_SAID_SVODI=1 git push origin HEAD:main",
        "git commit -qam x; OWNER_SAID_SVODI=1 git push origin HEAD:main",
        "git fetch origin y:claude/x && OWNER_SAID_SVODI=1 git push origin claude/x:main",
        "OWNER_SAID_SVODI=1 git push origin нет-такой:main",
        "OWNER_SAID_SVODI=1 git push origin :main",
        "OWNER_SAID_SVODI=1 git push origin --delete main",
        "cd /нет/такого && OWNER_SAID_SVODI=1 git push origin HEAD:main",
        "OWNER_SAID_SVODI=1 git --git-dir=/x/.git push origin HEAD:main",
        # слияние на GitHub рождает новый коммит — прогона у него нет
        "OWNER_SAID_SVODI=1 gh api repos/o/r/merges -f base=main -f head=claude/x",
        "OWNER_SAID_SVODI=1 gh api -X PUT repos/o/r/pulls/5/merge",
        "OWNER_SAID_SVODI=1 gh api -X PUT repos/o/r/pulls/5/merge -f sha=abc",
        # два разных коммита одной командой
        "OWNER_SAID_SVODI=1 git push origin HEAD~1:main; OWNER_SAID_SVODI=1 git push origin HEAD:main",
    ],
)
def test_unknown_commit_is_a_refusal(repo, tmp_path, command):
    _git(repo, "branch", "main")  # своя `main` есть: удаление чужой — не свод её коммита
    gh = fake_gh(tmp_path)
    out = _push(repo, command, gh)
    assert _denied(out), out
    assert "не определить" in out["hookSpecificOutput"]["permissionDecisionReason"]
    assert calls(gh) == []


@pytest.mark.parametrize(
    "command",
    ["git push 2>&1 | tail -3", "git push origin 2>&1", "git push origin HEAD"],
)
def test_push_of_the_checked_out_main_is_seen(repo, tmp_path, command):
    _git(repo, "branch", "-m", "main")
    out = _push(repo, command, fake_gh(tmp_path))
    assert _denied(out), "перенаправление и `HEAD` прятали запись в main"


def test_push_from_another_folder_is_judged_by_that_folder(repo, tmp_path):
    _git(repo, "branch", "-m", "main")
    gh = fake_gh(tmp_path)
    assert _denied(_push(tmp_path, "git -C work push origin HEAD", gh))
    out = _push(tmp_path, "OWNER_SAID_SVODI=1 git -C work push origin HEAD", gh)
    assert not _denied(out) and _git(repo, "rev-parse", "HEAD") in calls(gh)[0]


def test_crash_of_the_ci_check_is_a_refusal(monkeypatch):
    guard = _load(HOOKS / "push-main-guard.py", "push_main_guard_s34a")

    def boom(*a):
        raise RuntimeError("сбой")

    monkeypatch.setattr(guard, "_pushed_commits", boom)
    assert "не узнать" in guard.full_run_problem("git push origin HEAD:main", ".")


def test_push_hooks_have_time_to_ask_github():
    """Хук, не уложившийся в свой таймаут, клиент считает пропуском."""
    hooks = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]
    times = {
        h["command"].rsplit("/", 1)[-1].strip('"'): h["timeout"]
        for entry in hooks["PreToolUse"]
        for h in entry["hooks"]
    }
    assert times["push-main-guard.py"] >= 30 and times["push-burst-guard.py"] >= 30

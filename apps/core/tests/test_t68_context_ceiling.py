"""T-68: потолок контекста рабочей сессии держит перехватчик; сверка плана для одной ветки на стопку.

1. Волны стопки 24 дошли до 245–276 тыс. контекста при строке задания «180 тыс. — передача». Рабочая
   сессия (создана диспетчером: `CLAUDE_CODE_CHILD_SESSION=1`) с `EXEC_SESSION_STOP` получает отказ на
   правку кода, запуск агентов и прогоны; разрешены git, правка `docs/` (передача) и сообщение диспетчеру.
2. Стопка 24 шла одной веткой: в колонке «Ветка» — коммиты, и `plan_check --verify` давал 24e и 24h
   «ветка не отличается от базы». Режим `--branch`: срезы сверяются по коммитам `<ID>: …` в диапазоне
   merge-base..верх ветки стопки; срез, сделанный в другой стопке («сделан в 22g»), — заметка, не находка.
"""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _guard():
    return _load(ROOT / ".claude" / "hooks" / "agent-guard.py", "agent_guard")


def _plan_check():
    return _load(ROOT / "scripts" / "plan_check.py", "plan_check")


def _session(tmp_path, *contexts, owner="сделай срез"):
    rows = [{"type": "user", "origin": {"kind": "human"}, "message": {"content": owner}}]
    rows += [{"type": "assistant", "message": {"usage": {"input_tokens": c}}} for c in contexts]
    path = tmp_path / "s1.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    return {"transcript_path": str(path)}


def _deny(found):
    out = (found or {}).get("hookSpecificOutput", {})
    return (
        out.get("permissionDecisionReason", "") if out.get("permissionDecision") == "deny" else ""
    )


def _bash(command):
    return {"tool_name": "Bash", "tool_input": {"command": command}}


def _edit(path):
    return {"tool_name": "Edit", "tool_input": {"file_path": path}}


@pytest.fixture(autouse=True)
def _ceilings_on(monkeypatch):
    """T-72: по слову владельца потолки сессий выключены; здесь проверяется механизм, когда он включён."""
    monkeypatch.setenv("SA_SESSION_CEILINGS", "1")


@pytest.fixture
def child(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_CHILD_SESSION", "1")


@pytest.fixture
def top(monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_CHILD_SESSION", raising=False)


# --- 1. потолок рабочей сессии -------------------------------------------------------------------


def test_ceiling_is_a_named_constant_below_the_coordinator_cap():
    m = _guard()
    assert m.EXEC_SESSION_STOP == 200_000 < m.STOP_AT


def test_worker_session_over_the_ceiling_may_only_save_and_hand_over(tmp_path, child, monkeypatch):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/repo")
    m = _guard()
    over = _session(tmp_path, 170_000, 212_000)
    reason = _deny(m.decision({**over, **_bash("uv run python scripts/preflight.py --slice")}))
    for word in ("коммит", "пуш", "передач", "диспетчер", "стоп"):
        assert word in reason, word
    assert _deny(m.decision({**over, **_edit("/repo/scripts/plan_check.py")}))
    assert _deny(m.decision({**over, **_edit("/repo/apps/core/views.py")}))
    agent = {
        "tool_name": "Agent",
        "tool_input": {"subagent_type": "python-reviewer", "prompt": "x"},
    }
    assert _deny(m.decision({**over, **agent}))
    for ok in (
        "git add -A && git commit -m 'T-68: передача'",
        "git push -u origin claude/t68",
        "git status --short | head -3",
    ):
        assert not _deny(m.decision({**over, **_bash(ok)})), ok
    for doc in ("/repo/docs/fb33-handoff-2026-11-24.md", "docs/build-log.md"):
        assert not _deny(m.decision({**over, **_edit(doc)})), doc


def test_worker_session_below_the_ceiling_is_not_held(tmp_path, child):
    m = _guard()
    below = _session(tmp_path, 160_000, 175_000)
    assert not _deny(m.decision({**below, **_edit("/repo/scripts/plan_check.py")}))
    assert not _deny(m.decision({**below, **_bash("uv run pytest apps/core/tests/test_a.py")}))


def test_top_level_session_keeps_the_coordinator_cap(tmp_path, top):
    m = _guard()
    over = _session(tmp_path, 170_000, 220_000)
    assert not _deny(m.decision({**over, **_edit("/repo/scripts/plan_check.py")}))
    assert not _deny(m.decision({**over, **_bash("uv run python scripts/preflight.py --slice")}))


def test_owner_word_lifts_the_worker_ceiling(tmp_path, child):
    m = _guard()
    allowed = _session(tmp_path, 170_000, 220_000, owner="продолжай")
    assert not _deny(m.decision({**allowed, **_edit("/repo/scripts/plan_check.py")}))


def test_guard_is_registered_for_edits():
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    pre = [
        (entry.get("matcher", ""), h["command"])
        for entry in settings["hooks"]["PreToolUse"]
        for h in entry["hooks"]
    ]
    assert any("Edit" in mt and "Write" in mt and "agent-guard.py" in c for mt, c in pre)


# --- 2. сверка плана по ветке стопки ------------------------------------------------------------

HEAD = "| Срез | Зависит от | Свои файлы | Общие файлы | Эталоны | Ветка |\n|---|---|---|---|---|---|\n"


def _git(root, *args):
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout


def _commit(root, name, subject):
    (root / name).write_text(subject)
    _git(root, "add", name)
    _git(root, "commit", "-q", "-m", subject)
    return _git(root, "rev-parse", "--short", "HEAD").strip()


def _stack(root):
    _git(root, "init", "-q", "-b", "main")
    for key, value in (("user.email", "t@t"), ("user.name", "t"), ("commit.gpgsign", "false")):
        _git(root, "config", key, value)
    _commit(root, "p0.py", "P0: план")
    _git(root, "checkout", "-q", "-b", "stack")
    shas = {
        "c": _commit(root, "c.py", "FB-33 24c: полоса"),
        "d": _commit(root, "d.py", "FB-33 24d: форма"),
        "e": _commit(root, "e.py", "FB-33 24e: корзина"),
        "x": _commit(root, "handoff.md", "FB-33 24-C: передача, 24e сделан"),
    }
    _git(root, "checkout", "-q", "main")
    _commit(root, "main_later.py", "T-99: параллельно в main")
    return shas


def _plan(shas):
    return _plan_check().parse(
        HEAD
        + f"| 24c | — | `c.py` | — | 0 | `{shas['c']}` |\n"
        + f"| 24d | 24c | `d.py` | — | 0 | `{shas['d']}` |\n"
        + f"| 24e | 24c, 24d | `e.py` | — | 0 | `{shas['e']}` |\n"
        + f"| 24h | 24e | `h.py` | — | 0 | `{shas['e']}` (сделан в 22g) |\n"
    )


def test_old_mode_reproduces_the_stack_24_red(tmp_path):
    # замок причины: коммиты в колонке «Ветка» + вычитание зависимостей съедают срез
    m = _plan_check()
    shas = _stack(tmp_path)
    # у 24d в колонке — верх волны (позже коммита 24e), как `2becfc0` в плане стопки 24
    slices = [s for s in _plan({**shas, "d": shas["x"]}) if s.name != "24h"]
    touched, _ = m.touched_by_slice(slices, "main", root=tmp_path)
    assert any("24e" in f and "не отличается" in f for f in m.verify(slices, touched))


def test_stack_branch_mode_credits_each_slice_by_its_commits(tmp_path):
    m = _plan_check()
    shas = _stack(tmp_path)
    slices = _plan(shas)
    notes: list[str] = []
    touched, problems = m.touched_by_stack(slices, "stack", "main", root=tmp_path, notes=notes)
    assert problems == [], problems
    assert touched == {"24c": ["c.py"], "24d": ["d.py"], "24e": ["e.py"]}
    assert m.verify(slices, touched, one_branch=True) == []
    assert any("24h" in n and "22g" in n for n in notes), notes
    assert any("не засчитано" in n for n in notes), "коммит координатора — заметкой"


def test_stack_branch_mode_credits_only_the_head_of_the_subject():
    # «24-C: передача, 24e сделан» — коммит координатора, не 24e (стопка 24: daaff48, f22cd8f)
    m = _plan_check()
    assert m.owners("FB-33 24-C: передача, 24e сделан", ["24e"]) == []
    assert m.owners("FB-33 24d/24e: охраняемые эталоны", ["24d", "24e"]) == ["24d", "24e"]


def test_stack_branch_mode_reports_a_slice_without_commits(tmp_path):
    m = _plan_check()
    shas = _stack(tmp_path)
    slices = _plan_check().parse(
        HEAD + f"| 24c | — | `c.py` | — | 0 | `{shas['c']}` |\n| 24z | 24c | `z.py` | — | 0 | — |\n"
    )
    touched, problems = m.touched_by_stack(slices, "stack", "main", root=tmp_path)
    assert any("24z" in p and "нет коммитов" in p for p in problems), problems
    assert "24z" not in touched


def test_stack_branch_mode_unreadable_branch_is_a_finding(tmp_path):
    m = _plan_check()
    shas = _stack(tmp_path)
    touched, problems = m.touched_by_stack(_plan(shas), "nope", "main", root=tmp_path)
    assert touched == {} and any("не читается" in p for p in problems), problems


def test_done_elsewhere_is_read_from_the_branch_cell():
    m = _plan_check()
    assert m.done_elsewhere("`bc8d8bd` (сделан в 22g)") == "22g"
    assert m.done_elsewhere("Сделано в стопке 22: 22g") == ""
    assert m.done_elsewhere("`claude/x`") == ""


def test_done_elsewhere_slice_is_not_red_in_the_old_mode_either(tmp_path):
    m = _plan_check()
    shas = _stack(tmp_path)
    slices = [s for s in _plan(shas) if s.name in ("24c", "24h")]
    notes: list[str] = []
    touched, problems = m.touched_by_slice(slices, "main", root=tmp_path, notes=notes)
    assert "24h" not in touched and problems == []
    assert any("24h" in n and "22g" in n for n in notes), notes


def test_stack_close_takes_the_one_branch_mode():
    text = (ROOT / "scripts" / "stack_close.py").read_text(encoding="utf-8")
    assert "--one-branch" in text and "touched_by_stack" in text
    assert "--branch" in (ROOT / "scripts" / "plan_check.py").read_text(encoding="utf-8")


# --- правки ревью T-68 (python-reviewer) ---------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "cat > apps/core/x.py <<EOF\nx = 1\nEOF",
        "echo 'x=1' > apps/core/fsm.py",
        "git show HEAD:a.py > apps/b.py",
        "git log >> apps/b.py",
        "git diff --output=apps/core/fsm.py",
        "git status $(touch /tmp/pwn)",
        "git status `touch /tmp/pwn`",
        "git -c alias.status='!sh -c id' status",
    ],
)
def test_git_only_does_not_let_a_file_be_written(command):
    assert not _guard().git_only(command)


@pytest.mark.parametrize(
    "command",
    [
        "git status --short 2>&1 | head -3",
        "git commit -q -m 'T-68: a -> b, `код` $(не подстановка)'",
        "git commit -q -F - <<'EOF'\nT-68: передача > всё\nEOF",
        "git push -u origin claude/t68 2>&1 | tail -2",
    ],
)
def test_git_only_still_lets_save_and_push(command):
    assert _guard().git_only(command)


@pytest.mark.parametrize(
    "path",
    [
        "/home/user/siteadaptor-platform/docs/../apps/core/fsm.py",
        "docs/../config/settings/base.py",
        "/tmp/docs/x.md",
        "apps/core/docs/x.py",
    ],
)
def test_docs_path_is_only_the_docs_of_the_project(path):
    assert not _guard()._docs_path(path)


def test_docs_path_accepts_the_handoff(monkeypatch):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/repo")
    m = _guard()
    assert m._docs_path("/repo/docs/fb33-handoff-2026-11-24.md")
    assert m._docs_path("docs/build-log.md")


def test_stack_already_in_the_base_is_one_finding(tmp_path):
    m = _plan_check()
    shas = _stack(tmp_path)
    touched, problems = m.touched_by_stack(_plan(shas), "stack", "stack", root=tmp_path)
    assert touched == {} and len(problems) == 1 and "--base" in problems[0], problems


def test_golden_restored_by_a_later_slice_stays_with_the_slice(tmp_path):
    m = _plan_check()
    _git_init = _stack(tmp_path)
    _git(tmp_path, "checkout", "-q", "stack")
    (tmp_path / "golden").mkdir()
    _commit(tmp_path, "golden/g.html", "FB-33 24c: эталон")
    (tmp_path / "golden" / "g.html").unlink()
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "FB-33 24d: эталон снят")
    slices = _plan(_git_init)
    touched, _ = m.touched_by_stack(slices, "stack", "main", root=tmp_path)
    assert "golden/g.html" in touched["24c"], touched


def test_done_elsewhere_needs_the_brackets():
    m = _plan_check()
    assert m.done_elsewhere("`abc` — сделано в 3 коммита") == ""


def test_stack_close_skips_a_slice_done_elsewhere():
    sc = _load(ROOT / "scripts" / "stack_close.py", "stack_close")
    slices = _plan_check().parse(HEAD + "| 24h | — | `h.py` | — | 0 | `bc8d8bd` (сделан в 22g) |\n")
    assert sc.unmerged_slices(slices, "HEAD", ahead=lambda ref, b: None) == []


# --- T-68.1: коммит передачи над потолком (сессия 25-B не смогла закоммитить) -------------------


@pytest.mark.parametrize(
    "command",
    [
        f"cd {ROOT} && git add -A && git commit -q -F - <<'EOF'\nT-68.1: x\nEOF",
        "git add docs/build-log.md && git commit -F - <<'EOF'\nT: передача > всё\nEOF",
        "git commit -q -m \"$(cat <<'EOF'\nFB-33 25-B: передача §50\n\n`код` > x\nEOF\n)\"",
        f"cd {ROOT} && git commit -m \"$(cat <<'EOF'\nT\nEOF\n)\" && git push -u origin claude/x",
        "git rev-parse HEAD",
    ],
)
def test_worker_ceiling_lets_the_usual_commit_forms_through(command):
    assert _guard().git_only(command)


@pytest.mark.parametrize(
    "command",
    [
        # после тела heredoc — запись файла: не git
        "git commit -q -F - <<'EOF'\nx\nEOF\ncat > apps/core/x.py <<'E2'\ny\nE2",
        "git commit -F - <<'EOF'\nx\nEOF\necho 1 > apps/core/fsm.py",
        # ревью 25-B2 HIGH: остаток первой строки после `<<'EOF'` и heredoc без кавычек
        "git commit -F - <<'EOF'; touch /tmp/x\nmsg\nEOF",
        "git commit -F - <<'EOF' > /tmp/x\nmsg\nEOF",
        "git commit -F - <<EOF\n$(touch /tmp/x)\nEOF",
        "git commit -F - <<-'EOF'\nmsg\n\tEOF\ntouch /tmp/x",
        # ревью 25-B2 HIGH-2/3: тело `$(cat <<'EOF' …)` до первого разделителя; `-c` после `-C`
        "git commit -m \"$(cat <<'EOF'\nx\nEOF\ntouch apps/pwn.py\nEOF\n)\"",
        "git commit -m \"$(cat <<-'EOF'\nx\n\tEOF\ntouch apps/pwn.py\nEOF\n)\"",
        "git commit -F - <<'EOF' && python3 -c \"open('apps/x.py','w').write('1')\"\nmsg\nEOF",
        "git -C . -c 'core.fsmonitor=touch${IFS}pwn5' status",
        "git -C . --config-env=core.fsmonitor=X status",
        "git stash pop",
        # heredoc не у коммита
        "git add -A && cat > apps/core/x.py <<'EOF'\nx\nEOF",
        # подстановка не `cat` своего heredoc с кавычками — исполняет код
        'git commit -m "$(cat <<EOF\n$(touch /tmp/pwn)\nEOF\n)"',
        'git commit -m "$(sh -c id)"',
    ],
)
def test_worker_ceiling_commit_forms_do_not_open_a_write(command):
    assert not _guard().git_only(command)


def test_worker_session_over_the_ceiling_may_commit_the_handover(tmp_path, child):
    payload = {
        **_session(tmp_path, 150_000, 220_000),
        **_bash(
            f"cd {ROOT} && git add docs/ && git commit -q -F - <<'EOF'\n"
            "FB-33 25-B: передача §50\nEOF"
        ),
    }
    assert not _deny(_guard().decision(payload))


# --- T-68.2: белый список над потолком (повторное ревью 25-B2, §50) ----------------------------


@pytest.mark.parametrize(
    "command",
    [
        # HIGH-1: подстановка процесса
        "cat <(touch /tmp/pwn)",
        "git diff >(touch /tmp/pwn)",
        "git status | cat <(sh -c id)",
        # HIGH-2: переменные окружения перед командой
        "GIT_EXTERNAL_DIFF='touch /tmp/pwn' git diff",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.pager GIT_CONFIG_VALUE_0='touch x' git log",
        "GIT_PAGER='touch /tmp/pwn' git log",
        "GIT_SSH_COMMAND='touch /tmp/pwn' git push origin claude/x",
        "A=1 git status",
        "git add -A && PAGER=x git log",
        # HIGH-3: push с исполняемой программой и чужие формы push
        "git push --receive-pack='touch X' .",
        "git push --exec='touch X' origin claude/x",
        "git push --upload-pack='touch X' origin claude/x",
        "git push . HEAD:main",
        "git push --force origin claude/x",
        "git push origin claude/x --receive-pack=touch",
        # MEDIUM: строка `EOF)` закрывает heredoc внутри `$(…)`
        "git commit -m \"$(cat <<'EOF'\nmsg\nEOF)\ntouch apps/pwn.py\nEOF\n)\"",
        # LOW: stash и branch над потолком, подкоманда после глобальных опций
        "git -C . stash pop",
        "git stash branch x",
        "git branch -D main",
        "git -C . stash",
        # белый список: прочее git и глобальные опции кроме `-C`
        "git checkout -- apps/core/fsm.py",
        "git reset --hard",
        "git --git-dir=/tmp/x status",
        "git commit --amend -m x",
        "git add --chmod=+x apps/x.py",
        # ревью T-68.2 (security): апостроф в двойных кавычках прятал `$(…)` от регулярки
        'echo "it\'s" $(touch /tmp/pwn) "x\'y"',
        'git log "a\'b" `touch /tmp/pwn` "c\'d"',
        # `-C` вне проекта: чужой `.git/config` (fsmonitor, pager, diff.external)
        "git -C /tmp/x status",
        "git -C .. log",
        # `<>` создаёт файл; внешний diff и textconv
        "cat <>/tmp/newfile",
        "git diff --ext-diff",
        "git log -p --textconv",
        # повтор ревью T-68.2 (HIGH-1): `<<`/`$(cat <<` внутри кавычек — для bash не heredoc, «тело» исполняется
        "git log --grep '$(cat <<'EOF'\n' ; touch /tmp/pwn #\nEOF\n)'",
        "git commit -F - -m '<<'EOF''\ntouch /tmp/pwn\nEOF",
        # повтор ревью T-68.2 (HIGH-2): `cd` вне проекта — чужой `.git/config`
        "cd /tmp/x && git status",
        "cd .. && git diff",
        "cd /home/user/siteadaptor-platform && git -C ../x status",
        # ревью §51 (CRITICAL-1, HIGH-1): `$'…'` рассинхронизирует разбор кавычек; `$'--output=…'`
        "echo $'\\'' $(touch /tmp/pwn) \\'",
        "git status $'\\'' $(touch /tmp/pwn) \\'",
        "git log -1 --format=%B $'--output=.git/config'",
        "git add $'--chmod=+x' x",
        'git log $"x"',
        "git log --{output=.git/config,}",
        # ревью §51 (CRITICAL-2): путь `-C`/`cd` раскрывает bash — проверка по сырому тексту врёт
        "git -C ~ status",
        "git -C $HOME status",
        'git -C "$TMPDIR" status',
        "git -C {/tmp/evil,status} status",
        f"cd {ROOT}/${{HOME:+..}}/${{HOME:+..}}/${{HOME:+..}}/tmp/evil && git status",
        f"cd {ROOT}/* && git status",
        f"git -C {ROOT}/docs/../.. status",
    ],
)
def test_t68_2_ceiling_whitelist_refuses(command):
    assert not _guard().git_only(command)


@pytest.mark.parametrize(
    "command",
    [
        "git status --short",
        f"git -C {ROOT} log --oneline -3",
        "git diff --stat origin/main",
        "git show HEAD --stat",
        "git add docs/build-log.md apps/core/x.py",
        "git add -A",
        "git commit -q -m 'T-68.2: x'",
        "git push -u origin claude/s25-tails 2>&1 | tail -2",
        "git push origin claude/s25-tails",
        "git commit -q -m \"$(cat <<'EOF'\nT-68.2: тело\n`код` > x\nEOF\n)\"",
    ],
)
def test_t68_2_ceiling_whitelist_allows_save_and_push(command):
    assert _guard().git_only(command)


# --- T-68.3: один консервативный токенизатор (`_lex`) вместо четырёх разборов -------------------


@pytest.mark.parametrize(
    "command",
    [
        # glob и раскрытия, которых нет в белом списке символов вне кавычек
        "git add apps/*.py",
        "git log ?",
        "git add [ab]",
        "git log a=~",
        "git -C ~/x status",
        "git log HEAD@{1}",
        # подоболочка, группа, фон, `|&`, комментарий, `\` вне кавычек, продолжение строки
        "(git status)",
        "{ git status; }",
        "git status & touch /tmp/pwn",
        "git status |& cat",
        "git status # x",
        "git add a\\ b",
        "git status \\\n; touch /tmp/pwn",
        "! git status",
        # `$` в двойных кавычках и вне их
        'git log "${HOME}"',
        'git log "$HOME"',
        "git log $HOME",
        # перенаправления кроме `N>&M`
        "git log 2>/tmp/x",
        "git log < /etc/hostname",
        "git status <<< x",
        "git log &>/tmp/x",
        # heredoc: без кавычек, `<<-`, не у `commit -F -`, строка с разделителем в начале, без конца
        "git commit -F - <<-'EOF'\nmsg\nEOF",
        "cat <<'EOF'\nmsg\nEOF",
        "git commit -F - <<'EOF'\nmsg\nEOF x\nEOF",
        "git commit -F - <<'EOF'\nmsg",
        # сообщение из `$(cat <<'EOF' …)` — только значение `-m`
        "git log \"$(cat <<'EOF'\n--output=x\nEOF\n)\"",
        "echo \"$(cat <<'EOF'\nx\nEOF\n)\"",
        "git commit -m \"$(cat <<'EOF'\nx\nEOF x\nEOF\n)\"",
        "git commit -m \"$(cat <<'EOF'\nx\nEOF\n) $(id)\"",
        "git commit -m \"x $(cat <<'EOF'\nx\nEOF\n)\"",
        # `-C`/`cd` в кавычках — путь вне проекта всё равно вне
        'git -C "/tmp/x" status',
        "cd '/tmp/x' && git status",
        # сокращения длинных опций (`push`/`commit` понимают `--rec=` как `--receive-pack=`)
        "git log --outp=x",
        "git diff --ext",
    ],
)
def test_t68_3_lexer_refuses(command):
    assert not _guard().git_only(command)


@pytest.mark.parametrize(
    "command",
    [
        "git commit -q -m 'T-68.3: a; b && c | d'",
        'git commit -q -m "T-68.3: \\"цитата\\" и \\$ знак"',
        "git commit -q -F - <<'EOF'\nT: `x` $(y) > z; touch q\nEOF",
        'git commit -q -F - <<"EOF"\nT\nEOF',
        "git commit -q --message=\"$(cat <<'EOF'\nT-68.3\nEOF\n)\"",
        "git log --oneline -3 HEAD~1",
        "git log -1 --format=%B",
        f"git -C '{ROOT}' status",
        "git status --short 2>&1 | head -3 && git diff --stat | tail -1",
        "git push origin HEAD",
    ],
)
def test_t68_3_lexer_allows_save_and_push(command):
    assert _guard().git_only(command)


@pytest.mark.parametrize(
    "command, skips",
    [
        ("git commit -m 'a;b' -n", True),  # LOW: `;` в кавычках дробил сегмент — `-n` терялся
        ("git commit -m 'a; --no-verify'", False),
        ("echo 'x; y' && git commit --no-verify -m z", True),
    ],
)
def test_t68_3_segments_split_outside_quotes(command, skips):
    assert _guard().skips_hooks(command) is skips


def test_t68_3_note_reports_an_unwritable_journal(tmp_path, capsys):
    m = _guard()
    session = tmp_path / "s1.jsonl"
    session.write_text("", encoding="utf-8")
    m._journal_path(str(session)).mkdir(parents=True)  # журнал — папка: open() даёт OSError
    m._note({"transcript_path": str(session)}, "over", "git status")
    assert "agent-guard" in capsys.readouterr().err


@pytest.mark.parametrize(
    "command",
    [
        # ревью T-68.3 HIGH-1: `\d` ловил юникод-цифры — `>&١` для bash имя файла (запись)
        "echo pwned >&١",
        "echo pwned >&１",
        "git status ²>&1",
        # ревью T-68.3 MEDIUM-1: относительный `-C` проверялся от папки перехватчика, а не оболочки
        "git -C sub status",
        "git -C . status",
    ],
)
def test_t68_3_review_refuses(command):
    assert not _guard().git_only(command)


def test_t68_3_shell_dir_outside_the_project_needs_a_cd_first():
    m = _guard()
    assert not m.git_only("git status", cwd="/tmp/x")
    assert not m.git_only("git add -A && cd /tmp && git status", cwd="/tmp/x")
    assert m.git_only(f"cd {ROOT} && git status", cwd="/tmp/x")
    assert m.git_only(f"git -C {ROOT} status", cwd="/tmp/x")
    assert m.git_only("git status", cwd=str(ROOT / "docs"))


# --- T-70: fail-closed `main()` над потолком; фильтры не читают файлы вне проекта ----------------


def _run_main(m, monkeypatch, capsys, payload):
    import io
    import sys

    def boom(_payload):
        raise RuntimeError("Symlink loop")  # петля симлинков в `resolve()` (ревью T-68.3 LOW-2)

    monkeypatch.setattr(m, "decision", boom)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(sys, "argv", ["agent-guard.py"])
    assert m.main() == 0
    out = capsys.readouterr().out.strip()
    return _deny(json.loads(out)) if out else ""


def test_t70_crash_over_the_worker_ceiling_refuses(tmp_path, child, monkeypatch, capsys):
    m = _guard()
    over = _session(tmp_path, 170_000, 212_000)
    reason = _run_main(m, monkeypatch, capsys, {**over, **_bash("git status")})
    assert "agent-guard" in reason and "RuntimeError" in reason
    for word in ("коммит", "пуш", "передач"):
        assert word in reason, word


def test_t70_crash_over_the_agent_ceiling_refuses(tmp_path, top, monkeypatch, capsys):
    m = _guard()
    session = _session(tmp_path)
    log = tmp_path / "s1" / "subagents" / "agent-a1.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text(
        json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": m.STOP_AT + 1}}}),
        encoding="utf-8",
    )
    payload = {**session, "agent_id": "a1", **_bash("git status")}
    assert m.contexts(payload), "журнал агента не найден — замок проверял бы не то"
    assert _run_main(m, monkeypatch, capsys, payload)


def test_t70_crash_below_the_ceiling_still_lets_through(tmp_path, child, monkeypatch, capsys):
    m = _guard()
    below = _session(tmp_path, 100_000, 120_000)
    assert not _run_main(m, monkeypatch, capsys, {**below, **_bash("git status")})


def test_t70_crash_in_a_top_session_still_lets_through(tmp_path, top, monkeypatch, capsys):
    m = _guard()
    big = _session(tmp_path, 170_000, 400_000)
    assert not _run_main(m, monkeypatch, capsys, {**big, **_bash("git status")})


def test_t70_crash_over_the_ceiling_yields_to_the_owner_word(tmp_path, child, monkeypatch, capsys):
    m = _guard()
    over = _session(tmp_path, 170_000, 212_000, owner="продолжай")
    assert m.owner_word.said(over["transcript_path"], "dalshe"), "слово владельца не распознано"
    assert not _run_main(m, monkeypatch, capsys, {**over, **_bash("git status")})


def test_t70_unreadable_payload_still_lets_through(monkeypatch, capsys, child):
    import io
    import sys

    m = _guard()
    monkeypatch.setattr(sys, "stdin", io.StringIO("не json"))
    monkeypatch.setattr(sys, "argv", ["agent-guard.py"])
    assert m.main() == 0
    assert capsys.readouterr().out.strip() == ""


@pytest.mark.parametrize(
    "command",
    [
        # ревью T-68.3 LOW-1: фильтры и `diff --no-index` читали любой файл
        "cat /etc/passwd",
        "head -5 /etc/passwd",
        "grep -r token /root",
        "grep --file=/etc/passwd x",
        "grep -f/etc/passwd x",
        "cat docs/../../../etc/passwd",
        "tail ../other/.git/config",
        "git diff --no-index /etc/passwd docs/x.md",
        "git diff --no-i /etc/passwd docs/x.md",
    ],
)
def test_t70_filters_do_not_read_outside_the_project(command):
    assert not _guard().git_only(command)


@pytest.mark.parametrize(
    "command",
    [
        "git status --short | head -3",
        "git log --oneline -5 | grep T-70",
        f"cat {ROOT}/docs/build-log.md | tail -5",
        "grep -n T-70 docs/task-catalog.md",
        "git diff --stat origin/main | tail -1",
        "echo /etc/passwd",
        # ревью T-70 MEDIUM: шаблон grep и разделитель cut со `/` — не путь
        "git log --oneline -3 | cut -d/ -f2",
        "git diff --stat | grep /tests/",
        "grep -rn /api/ apps",
    ],
)
def test_t70_filters_still_read_the_project(command):
    assert _guard().git_only(command), command


def test_t70_filter_with_a_file_needs_the_shell_inside_the_project():
    m = _guard()
    assert not m.git_only("cat passwd", cwd="/etc")
    assert m.git_only("echo ok", cwd="/etc")
    assert m.git_only(f"cd {ROOT} && cat docs/build-log.md", cwd="/etc")


# --- T-68.4: рабочая сессия над потолком не могла сохранить сделанное ----------------------------

_T684_MSG = "FB-33 26-B: «срез» `x` $y (26d)\n\nCo-Authored-By: Claude <noreply@anthropic.com>"
_T684_PASS = [
    "git status",
    "git log --oneline -3",
    "git push -u origin claude/fb33-stack26",
    "git push -u origin claude/fb33-stack26 2>&1 | tail -5",
    "cd {root} && git add docs/a.md apps/x.py && git commit -m \"$(cat <<'EOF'\n"
    + _T684_MSG
    + '\nEOF\n)" && git push -u origin claude/t68-4 2>&1 | tail -3',
    "cd {root} && git add docs/a.md && git commit -F - <<'EOF'\n" + _T684_MSG + "\nEOF",
    "cd {root}/ && git status",
    # безвредные формы, на которых сессия 26-B получала отказ и решала, что закрыто всё
    "git status 2>/dev/null",
    "git push -u origin claude/x 2>/dev/null | tail -3",
    "git commit -a -m 'T-68.4: x'",
    "git commit -am 'T-68.4: x'",
    "git commit --all -q -m x",
    "git branch --show-current",
]


@pytest.mark.parametrize("command", _T684_PASS)
@pytest.mark.parametrize("cwd", [None, "{root}", "{root}/docs"])
def test_t684_save_forms_pass_the_ceiling(child, tmp_path, command, cwd):
    root = str(ROOT)
    m = _guard()
    payload = _session(tmp_path, 211_000, 214_000) | _bash(command.format(root=root))
    payload["cwd"] = cwd.format(root=root) if cwd else None
    assert not _deny(m.decision(payload)), command


@pytest.mark.parametrize(
    "command",
    [
        "git status > apps/core/x.py",
        "git status 2>apps/core/x.py",
        "git status >/dev/null.py",
        "git status >/dev/nullx",
        "git status 2>/dev/null/../../apps/x.py",
        "git commit -am",
        "git commit -amx",
        "git commit -aF /etc/passwd",
        "git commit -a --no-verify -m x",
        "git -c core.hooksPath=/tmp commit -am x",
        "git branch -D main",
        "git branch --show-current x",
        "git branch --show-current > apps/x.py",
        "cd /tmp && git status",
        "git -C /tmp status",
        "uv run pytest apps/core",
    ],
)
def test_t684_bypasses_stay_closed(child, tmp_path, command):
    payload = _session(tmp_path, 211_000, 214_000) | _bash(command)
    payload["cwd"] = str(ROOT)
    assert _deny(_guard().decision(payload)), command


@pytest.mark.parametrize(
    "command", ['git log --oneline -3 | grep "a\nb"', 'git log | tail " EOF\n)"']
)
def test_t684_newline_in_filter_argument_is_parsed_not_a_crash(child, tmp_path, command):
    """Перевод строки в аргументе фильтра ронял `_filter_reads_project` (AttributeError) — над потолком
    сбой давал отказ CRASH_OVER. В проекте — пропуск; папка оболочки вне проекта — отказ, не сбой."""
    m = _guard()
    assert m.git_only(command, str(ROOT)) is True
    assert m.git_only(command, "/etc") is False
    payload = _session(tmp_path, 211_000, 214_000) | _bash(command)
    payload["cwd"] = str(ROOT)
    assert not _deny(m.decision(payload))


#: формы, которые текст отказа называет проходящими, — каждая обязана пройти (ревью T-68.4 MEDIUM-2)
_T684_PROMISED = {
    "cd <абсолютный путь проекта> && …": "cd {root} && git status",
    "git status|diff|log|show|branch": "git status && git diff && git log && git show",
    "branch --show-current": "git branch --show-current",
    "git add <пути без * и ?>": "git add docs/a.md",
    "git commit [-a] -m '…'": "git commit -a -m 'x'",
    "git commit -m \\\"$(cat <<'EOF'": "git commit -m \"$(cat <<'EOF'\nx\nEOF\n)\"",
    "git commit -F - <<'EOF'": "git commit -F - <<'EOF'\nx\nEOF",
    "git push -u origin <ветка>": "git push -u origin claude/x",
    "2>&1": "git status 2>&1",
    "2>/dev/null": "git status 2>/dev/null",
    "| tail|head|grep|wc|cut": "git log | tail -1 | head -1 | grep x | wc -l | cut -c1",
}


@pytest.mark.parametrize("form", sorted(_T684_PROMISED))
def test_t684_refusal_names_forms_that_really_pass(form):
    m = _guard()
    assert form.replace('\\"', '"') in m.WORKER_OVER, form
    assert m.git_only(_T684_PROMISED[form].format(root=ROOT), str(ROOT)) is True, form


# --- T-68.5: сессия-диспетчер (дочерняя, создавшая сессию) живёт по правилу координатора T-47 ------
#
# Решение владельца 2026-12-15 (план стопки 29 §3.1, вариант А): признак — вызов `tool_use`
# `mcp__claude-code-remote__create_session` в строке главной сессии журнала, сделанный ДО первого
# достижения `EXEC_SESSION_STOP`. Текст сообщения, результат инструмента и строки субагента — не признак.

CREATE = "mcp__claude-code-remote__create_session"


def _call(name=CREATE, size=0, sidechain=False):
    row = {
        "type": "assistant",
        "message": {"content": [{"type": "tool_use", "id": "t1", "name": name, "input": {}}]},
    }
    if size:
        row["message"]["usage"] = {"input_tokens": size}
    if sidechain:
        row["isSidechain"] = True
    return row


def _usage(size):
    return {"type": "assistant", "message": {"usage": {"input_tokens": size}}}


def _journal(tmp_path, rows, owner="сделай волну"):
    head = [{"type": "user", "origin": {"kind": "human"}, "message": {"content": owner}}]
    path = tmp_path / "s1.jsonl"
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in head + rows), encoding="utf-8"
    )
    return {"transcript_path": str(path)}


def _launch_agent():
    return {
        "tool_name": "Agent",
        "tool_input": {"subagent_type": "general-purpose", "prompt": "x"},
    }


def test_t685_worker_without_create_session_is_still_held(tmp_path, child):
    m = _guard()
    s = _journal(tmp_path, [_usage(170_000), _usage(215_000)])
    assert not m.dispatcher_session(s)
    assert _deny(m.decision({**s, **_edit("/repo/apps/core/views.py")}))


def test_t685_dispatcher_lives_by_the_coordinator_rule(tmp_path, child, monkeypatch):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/repo")
    m = _guard()
    rows = [_usage(20_000), _call(size=25_000), _usage(170_000)]
    at201 = _journal(tmp_path, [*rows, _usage(201_000)])
    assert m.dispatcher_session(at201)
    assert not _deny(m.decision({**at201, **_edit("/repo/apps/core/views.py")}))
    assert not _deny(m.decision({**at201, **_bash("uv run python scripts/preflight.py --slice")}))
    at205 = _journal(tmp_path, [*rows, _usage(185_000), _usage(205_000)])
    found = m.decision({**at205, **_bash("git status")})
    assert "координатора" in found["hookSpecificOutput"]["additionalContext"]
    at255 = _journal(tmp_path, [*rows, _usage(205_000), _usage(255_000)])
    assert "T-47" in _deny(m.decision({**at255, **_launch_agent()}))
    assert not _deny(m.decision({**at255, **_edit("/repo/docs/fb33-handoff.md")}))
    assert not _deny(m.decision({**at255, **_bash("git push -u origin claude/x")}))


def test_t685_owner_word_lifts_the_dispatcher_cap(tmp_path, child):
    m = _guard()
    rows = [_call(size=25_000), _usage(205_000), _usage(255_000)]
    s = _journal(tmp_path, rows, owner="продолжай")
    assert not _deny(m.decision({**s, **_launch_agent()}))


def test_t685_subagent_of_a_dispatcher_is_unchanged(tmp_path, child):
    m = _guard()
    s = _journal(tmp_path, [_call(size=25_000), _usage(215_000)])
    payload = {**s, "agent_id": "a1", **_bash("uv run pytest apps/core/tests/test_a.py")}
    assert m._worker_over(payload) is None  # агент — своё правило (T-43), не потолок сессии


def test_t685_crash_of_a_dispatcher_lets_through(tmp_path, child, monkeypatch, capsys):
    m = _guard()
    for top_size in (215_000, 255_000):
        s = _journal(tmp_path, [_call(size=25_000), _usage(top_size)])
        assert not _run_main(m, monkeypatch, capsys, {**s, **_bash("git status")}), top_size


@pytest.mark.parametrize(
    "row",
    [
        {"type": "user", "origin": {"kind": "human"}, "message": {"content": f"зови {CREATE}"}},
        {
            "type": "user",
            "message": {
                "content": [{"type": "tool_result", "tool_use_id": "t", "content": CREATE}]
            },
        },
        {"type": "assistant", "message": {"content": [{"type": "text", "text": CREATE}]}},
        _call(sidechain=True),
        _call(name="mcp__claude-code-remote__send_message"),
    ],
    ids=["owner-text", "tool-result", "assistant-text", "sidechain", "other-tool"],
)
def test_t685_only_a_main_tool_use_counts(tmp_path, child, row):
    m = _guard()
    s = _journal(tmp_path, [_usage(20_000), row, _usage(215_000)])
    assert not m.dispatcher_session(s)
    assert _deny(m.decision({**s, **_edit("/repo/apps/core/views.py")}))


def test_t685_call_early_in_a_big_journal_is_found(tmp_path, child):
    m = _guard()
    filler = {"type": "user", "message": {"content": "x" * 2_000}}
    rows = [_call(size=25_000)] + [filler] * 400 + [_usage(215_000)]  # ≈ 800 КБ > хвоста 400 КБ
    s = _journal(tmp_path, rows)
    assert Path(s["transcript_path"]).stat().st_size > 400_000
    assert m.dispatcher_session(s)
    assert not _deny(m.decision({**s, **_edit("/repo/apps/core/views.py")}))


def test_t685_call_after_the_worker_ceiling_does_not_promote(tmp_path, child):
    m = _guard()
    for rows in (
        [_usage(211_000), _call(size=212_000), _usage(215_000)],
        [_usage(100_000), _call(size=211_000), _usage(215_000)],
    ):
        s = _journal(tmp_path, rows)
        assert not m.dispatcher_session(s)
        assert _deny(m.decision({**s, **_edit("/repo/apps/core/views.py")}))


def test_t685_top_level_session_is_not_a_dispatcher_by_flag(tmp_path, top):
    m = _guard()
    s = _journal(tmp_path, [_call(size=25_000), _usage(215_000)])
    assert not m.dispatcher_session(s)  # верхний уровень — координатор и без признака


def test_t685_scan_is_cheap_on_a_10_mb_journal(tmp_path, child):
    import time

    m = _guard()
    line = {"type": "user", "message": {"content": "y" * 10_000}}
    s = _journal(tmp_path, [_usage(1_000)] + [line] * 1_000)
    assert Path(s["transcript_path"]).stat().st_size > 10_000_000
    started = time.perf_counter()
    assert not m.dispatcher_session(s)
    assert time.perf_counter() - started < 0.5  # замер ≤ 50 мс; потолок теста — с запасом на CI


def test_t685_report_names_the_worker_ceiling_for_a_non_dispatcher():
    m = _guard()
    assert "кроме диспетчера" in dict(m._KINDS)["worker_over"]


@pytest.mark.parametrize(
    "bad",
    [
        {"type": "assistant", "message": "строка вместо словаря"},
        {"type": "assistant", "message": {"usage": {"input_tokens": "abc"}}},
        {"type": "assistant", "message": {"usage": {"input_tokens": [1]}}},
        ["не", "словарь"],
    ],
    ids=["message-str", "usage-str", "usage-list", "row-list"],
)
def test_t685_malformed_row_keeps_the_worker_held(tmp_path, child, bad):
    """29-A ревью (silent-failure, security): сбой разбора строки журнала не выпускает рабочую
    сессию над потолком (T-70 fail-closed) — строка пропускается, признак диспетчера не найден."""
    m = _guard()
    s = _journal(tmp_path, [_usage(20_000), bad, _usage(215_000)])
    assert not m.dispatcher_session(s)
    assert _deny(m.decision({**s, **_edit("/repo/apps/core/views.py")}))


def test_t685_unreadable_journal_is_not_a_dispatcher(tmp_path, child, monkeypatch):
    m = _guard()
    s = _journal(tmp_path, [_call(size=25_000), _usage(215_000)])

    def boom(*a, **k):
        raise OSError("нет доступа")

    monkeypatch.setattr(m.pathlib.Path, "open", boom)
    assert not m.dispatcher_session(s)


# --- FB-33 30a: потолок рабочей сессии 200 тыс., мягкий порог 150 тыс., доводка до пуша (A1, A2) ----
#
# Решение владельца 2026-12-18 (план стопки 30 §1.1, §7.1 п. 1, 11, 18): над потолком, кроме git и
# `docs/`, — доводка: `uv run ruff format|check --fix <пути>`, `npm run build:css`,
# `uv run python scripts/preflight.py --fast`. `--slice` над потолком исполнил бы тест из `docs/`
# (Write туда разрешён) — отказ. Разбор — тот же `_Lexer` (T-70: без второго разборщика).


def test_s30a_ceiling_is_200_with_a_soft_mark_at_150():
    m = _guard()
    assert (m.EXEC_SESSION_WARN, m.EXEC_SESSION_STOP) == (150_000, 200_000)
    assert "200" in m.WORKER_OVER.format(now=205, stop=m.EXEC_SESSION_STOP // 1000)


def test_s30a_code_edit_at_185_passes_and_at_205_is_refused(tmp_path, child):
    m = _guard()
    at185 = _session(tmp_path, 170_000, 185_000)
    assert not _deny(m.decision({**at185, **_edit("/repo/apps/core/views.py")}))
    at205 = _session(tmp_path, 185_000, 205_000)
    assert _deny(m.decision({**at205, **_edit("/repo/apps/core/views.py")}))


_S30A_FINISH = [
    "uv run ruff format apps/x.py",
    "uv run ruff format apps/x.py apps/core/tests/test_y.py",
    "uv run ruff check --fix apps/x.py",
    "uv run ruff check apps/x.py --fix",
    "npm run build:css",
    "uv run python scripts/preflight.py --fast",
    "uv run python scripts/preflight.py --fast 2>&1 | tail -20",
    "cd {root} && uv run ruff format apps/core/views.py",
    "uv run ruff format {root}/apps/x.py",
    "cd {root} && npm run build:css && git add static/css/app.css",
]


@pytest.mark.parametrize("command", _S30A_FINISH)
def test_s30a_finishing_commands_pass_over_the_ceiling(tmp_path, child, command):
    m = _guard()
    payload = _session(tmp_path, 195_000, 205_000) | _bash(command.format(root=ROOT))
    assert not _deny(m.decision({**payload, "cwd": str(ROOT)})), command


_S30A_REFUSED = [
    "uv run ruff format apps/x.py; rm -rf y",
    "uv run ruff format apps/x.py && rm -rf y",
    "uv run ruff format apps/x.py > f",
    "uv run ruff format $(echo apps/x.py)",
    "uv run ruff format `echo apps/x.py`",
    "uv run ruff format",
    "uv run ruff format -",
    "uv run ruff format --config=x.toml apps/x.py",
    "uv run ruff format apps/core/migrations/0001_initial.py",
    "uv run ruff format apps/*/migrations/0001_x.py",
    "uv run ruff format /etc/x.py",
    "uv run ruff format ../x.py",
    "uv run ruff check --fix --unsafe-fixes apps/x.py",
    "uv run ruff check --fix --extend-select=ALL apps/x.py",
    "uv --with evil run ruff format apps/x.py",
    "ruff format apps/x.py",
    "uv run python scripts/preflight.py",
    "uv run python scripts/preflight.py --slice",
    "uv run python scripts/preflight.py --fast --base x",
    "uv run python scripts/preflight.py --fast --slice",
    "uv run python docs/preflight.py --fast",
    "uv run pytest",
    "npm run build",
    "npm run build:css -- --watch",
    "npm ci",
    "X=1 npm run build:css",
]


@pytest.mark.parametrize("command", _S30A_REFUSED)
def test_s30a_anything_else_stays_refused_over_the_ceiling(tmp_path, child, command):
    m = _guard()
    payload = _session(tmp_path, 195_000, 205_000) | _bash(command)
    assert _deny(m.decision({**payload, "cwd": str(ROOT)})), command


def test_s30a_relative_paths_need_the_shell_inside_the_project(tmp_path, child):
    m = _guard()
    payload = _session(tmp_path, 195_000, 205_000) | _bash("uv run ruff format apps/x.py")
    assert _deny(m.decision({**payload, "cwd": "/tmp"}))
    assert not _deny(
        m.decision(
            {**payload, **_bash(f"cd {ROOT} && uv run ruff format apps/x.py"), "cwd": "/tmp"}
        )
    )
    for command in ("npm run build:css", "uv run python scripts/preflight.py --fast"):
        assert _deny(m.decision({**payload, **_bash(command), "cwd": "/tmp"})), command


def test_s30a_finishing_is_not_opened_to_agents_over_their_cap():
    m = _guard()
    assert not m.git_only("uv run ruff format apps/x.py", str(ROOT))
    assert not m.git_only("npm run build:css", str(ROOT))


def test_s30a_refusal_names_the_finishing_commands():
    m = _guard()
    for form in ("ruff format", "ruff check --fix", "npm run build:css", "preflight.py --fast"):
        assert form in m.WORKER_OVER, form
    assert "preflight.py --slice" not in m.WORKER_OVER


def _near(found):
    return ((found or {}).get("hookSpecificOutput") or {}).get("additionalContext", "")


def test_s30a_soft_mark_reminds_once_when_crossing_150(tmp_path, child):
    m = _guard()
    crossing = _session(tmp_path, 140_000, 155_000)
    found = m.decision({**crossing, **_edit("/repo/apps/core/views.py")})
    assert not _deny(found), "напоминание — не отказ"
    text = _near(found)
    for word in ("150", "200", "пуш", "диспетчер"):
        assert word in text, word
    for sizes in ((155_000, 156_000), (156_000, 165_000), (170_000, 185_000)):
        later = _session(tmp_path, 140_000, *sizes)
        assert not _near(m.decision({**later, **_bash("git status")})), sizes


def test_s30a_soft_mark_is_silent_for_a_dispatcher_and_a_subagent(tmp_path, child):
    m = _guard()
    s = _journal(tmp_path, [_call(size=25_000), _usage(140_000), _usage(155_000)])
    assert m.dispatcher_session(s)
    assert "150" not in _near(m.decision({**s, **_bash("git status")}))
    sub = _session(tmp_path, 140_000, 155_000)
    assert m._worker_over({**sub, "agent_id": "a1", **_bash("git status")}) is None
    assert not _near(m.decision({**sub, "agent_id": "a1", **_bash("git status")}))


def test_s30a_soft_mark_does_not_touch_a_top_level_session(tmp_path, top):
    m = _guard()
    crossing = _session(tmp_path, 140_000, 155_000)
    assert not _near(m.decision({**crossing, **_bash("git status")}))


def test_s30a_crash_refuses_only_over_200(tmp_path, child, monkeypatch, capsys):
    m = _guard()
    at185 = _session(tmp_path, 170_000, 185_000)
    assert not _run_main(m, monkeypatch, capsys, {**at185, **_bash("git status")})
    at205 = _session(tmp_path, 185_000, 205_000)
    assert _run_main(m, monkeypatch, capsys, {**at205, **_bash("git status")})


def test_s30a_report_names_the_new_numbers():
    m = _guard()
    kinds = dict(m._KINDS)
    assert "200" in kinds["worker_over"]
    assert "150" in kinds["worker_near"]


def _blocks(mid, size, *kinds):
    """30-ABR (ревью H1): настоящий журнал пишет одно сообщение модели строкой на блок с одним
    `usage` — thinking/text и tool_use подряд с равным размером."""
    return [
        {
            "type": "assistant",
            "message": {"id": mid, "content": [{"type": k}], "usage": {"input_tokens": size}},
        }
        for k in kinds
    ]


def test_s30abr_soft_mark_fires_when_the_crossing_message_has_several_blocks(tmp_path, child):
    m = _guard()
    rows = _blocks("m1", 140_000, "tool_use") + _blocks(
        "m2", 155_000, "thinking", "text", "tool_use"
    )
    crossing = _journal(tmp_path, rows, owner="сделай срез")
    found = m.decision({**crossing, **_edit("/repo/apps/core/views.py")})
    assert "150" in _near(found)
    rows += _blocks("m3", 156_000, "thinking", "tool_use")
    later = _journal(tmp_path, rows, owner="сделай срез")
    assert not _near(m.decision({**later, **_bash("git status")}))


# --- FB-33 31b: сбой мягкого порога, доводка только из корня, порог вместе с отказом, один проход журнала


def test_s31b_soft_mark_crash_keeps_the_refusal(tmp_path, child, monkeypatch, capsys):
    """AB-M4: сбой `dispatcher_session` на пересечении 150 тыс. терял уже вынесенный отказ."""
    m = _guard()

    def boom(_payload):
        raise RuntimeError("сбой прохода журнала")

    monkeypatch.setattr(m, "dispatcher_session", boom)
    crossing = _session(tmp_path, 140_000, 151_000)
    assert _deny(m.decision({**crossing, **_bash("git commit --no-verify -m x")}))
    assert "RuntimeError" in capsys.readouterr().err, "сбой порога не молчит"
    assert m.decision({**crossing, **_bash("git status")}) is None


_S31B_FINISH = [
    "npm run build:css",
    "uv run python scripts/preflight.py --fast",
    "uv run ruff format apps/x.py",
    "uv run ruff check --fix apps/x.py",
    "uv run ruff format {root}/apps/x.py",
]


@pytest.mark.parametrize("command", _S31B_FINISH)
def test_s31b_finishing_runs_only_from_the_project_root(tmp_path, child, command):
    """AB-M5: `uv run` и `npm` берут `pyproject.toml`/`package.json` из папки оболочки — подпапка
    проекта (`docs/` правится над потолком) исполнила бы подложенный файл."""
    m = _guard()
    command = command.format(root=ROOT)
    over = _session(tmp_path, 195_000, 205_000)

    def refused(line, cwd):
        payload = {**over, **_bash(line)}
        if cwd is not None:
            payload["cwd"] = str(cwd)
        return bool(_deny(m.decision(payload)))

    assert refused(command, ROOT / "docs")
    assert refused(command, None), "папка оболочки неизвестна — отказ"
    assert refused(command, "."), "относительная папка — неизвестна"
    assert refused(f"cd {ROOT}/docs/x && {command}", ROOT)
    assert refused(f"cd {ROOT} && cd {ROOT}/docs && {command}", ROOT)
    assert not refused(command, ROOT)
    assert not refused(f"cd {ROOT} && {command}", ROOT / "docs")
    link = tmp_path / "link"
    link.symlink_to(ROOT)
    assert not refused(command, link), "симлинк на корень — тот же корень"
    assert not refused(f"cd {link} && {command}", ROOT / "docs")


def test_s31b_git_and_filters_still_pass_from_a_subfolder(tmp_path, child):
    m = _guard()
    over = _session(tmp_path, 195_000, 205_000)
    for command in ("git status | tail -3", "git add a.md && git commit -m x", "cat a.md"):
        assert not _deny(m.decision({**over, **_bash(command), "cwd": str(ROOT / "docs")})), command


def test_s31b_refusal_says_from_the_project_root():
    assert "из корня проекта" in _guard().WORKER_OVER


@pytest.mark.parametrize(
    "call",
    [
        _bash("git push --no-verify"),
        {
            "tool_name": "Agent",
            "tool_input": {"subagent_type": "python-reviewer", "model": "haiku"},
        },
    ],
)
def test_s31b_refusal_at_the_soft_mark_carries_the_reminder(tmp_path, child, call):
    """AB-L2: напоминание одно на сессию — отказ на том же вызове не должен его съесть."""
    m = _guard()
    plain = _deny(m.decision({**_session(tmp_path, 100_000, 110_000), **call}))
    reason = _deny(m.decision({**_session(tmp_path, 140_000, 151_000), **call}))
    assert plain and reason.startswith(plain)
    assert "мягкий порог 150 тыс." in reason
    assert "мягкий порог" not in plain


def test_s31b_journal_tail_is_read_once_per_call(tmp_path, child, monkeypatch):
    """AB-L5: `_worker_over`, `_decide_rest` и `_worker_near` читали один хвост трижды."""
    m = _guard()
    s = _session(tmp_path, 100_000, 120_000)
    opened, real = [], Path.open

    def counting(self, *args, **kwargs):
        opened.append(str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counting)
    assert m.decision({**s, **_bash("git status")}) is None
    assert opened.count(s["transcript_path"]) == 1
    grown = _session(tmp_path, 100_000, 120_000, 130_000)  # журнал вырос — читать заново
    assert m.main_contexts(grown) == [120_000, 130_000]


def test_s31b_unreadable_stat_reads_without_the_cache():
    import io

    m = _guard()

    class Log:
        size = 100

        def is_file(self):
            return True

        def stat(self):
            raise OSError("stat")

        def open(self, _mode):
            return io.BytesIO(json.dumps(_usage(self.size)).encode())

    log = Log()
    assert m._sizes(log) == [100]
    log.size = 200
    assert m._sizes(log) == [200], "без `stat` старое значение не отдаём"

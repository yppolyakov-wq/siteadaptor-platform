"""Замок текста запуска сессии по срезу `scripts/session_brief.py` (T-22.1, 2026-11-30).

Сессия 18a: 52 % счёта — повторное чтение накопленного контекста координатора (509 тыс. токенов);
отступления от правил пришлись на вторую половину сессии. Последовательный срез ведёт своя короткая
сессия; текст её запуска собирает программа из таблицы плана, а не пишется по памяти.
"""

import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]

PLAN = (
    "## 11. Срезы\n\n| Срез | Зависит от | Свои файлы | Общие файлы | Эталоны | Ветка |\n"
    "|---|---|---|---|---|---|\n"
    "| M6a | — | `apps/catalog/models.py`, `+apps/catalog/migrations/0047_x.py` | — | 0 | `claude/m6-a` |\n"
    "| M6b | M6a | `apps/core/object_structure.py`, `apps/core/view_perms.py` | — | 0 | |\n"
    "| M6c | M6b | `templates/tenant/_bw_tr.html`, `static/js/aufbau.js` | `static/css/app.css` | 6 | |\n"
    "| M6d | M6b | `apps/core/management/commands/move_x.py` | — | 0 | |\n"
)


def _mod():
    spec = importlib.util.spec_from_file_location(
        "session_brief", ROOT / "scripts" / "session_brief.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _brief(name, **kw):
    kw.setdefault("stack", "18")
    kw.setdefault("plan_path", "docs/x-plan.md")
    kw.setdefault("stack_branch", "claude/stack-18")
    return _mod().brief(PLAN, name, **kw)


def test_brief_names_the_slice_its_files_and_where_to_start_from():
    text = _brief("M6b")
    assert "срез M6b" in text and "docs/x-plan.md" in text
    assert "apps/core/object_structure.py" in text and "apps/core/view_perms.py" in text
    # срез-предшественник отдан на ветке — стартуем с неё, а не с main и не с ветки стопки
    assert "git fetch origin claude/m6-a" in text and "merge --ff-only" in text
    assert "PREFLIGHT_BASE=origin/claude/m6-a" in text


def test_brief_starts_from_the_stack_branch_when_the_predecessor_has_no_branch():
    text = _brief("M6c")
    assert "git fetch origin claude/stack-18" in text
    assert "ветка среза M6b в плане не записана" in text


def test_brief_picks_reviewers_and_skills_by_the_files_of_the_slice():
    m = _mod()
    assert m.reviewers(["apps/catalog/models.py", "apps/catalog/migrations/0047_x.py"]) == [
        "django-reviewer",
        "database-reviewer",
    ]
    assert "security-reviewer" in m.reviewers(["apps/core/view_perms.py"])
    assert "a11y-architect" in m.reviewers(["templates/tenant/_bw_tr.html"])
    assert "silent-failure-hunter" in m.reviewers(["apps/core/management/commands/move_x.py"])
    assert m.skills(["templates/tenant/_bw_tr.html", "static/js/aufbau.js"])[:2] == [
        "sa-increment",
        "sa-block-editor",
    ]
    assert "sa-stand" in m.skills(["static/js/aufbau.js"])
    text = _brief("M6c")
    assert "a11y-architect" in text and "sa-block-editor" in text and "Прогноз эталонов: 6" in text


def test_brief_carries_the_reminders_that_were_broken_in_session_18a():
    text = _brief("M6b")
    for needle in (
        "по каждому из",  # ревьюер проходит чеклист целиком, выборочный отчёт не принимать
        "ID среза — в тему каждого коммита",
        "сторож красный — стоп",
        "агент одной строкой",  # статус CI координатор сам не читает
        ".mo",  # свежий worktree без .mo — сотни красных эталонов
        "В `main` — только по моему «своди»",
    ):
        assert needle in text, needle
    # число вопросов чеклиста берётся из файла, а не вписано в текст
    assert f"по каждому из {_mod().checklist_size()}" in text


def test_unknown_slice_and_parallel_wave_are_reported():
    m = _mod()
    assert "нет в таблице плана" in m.brief(PLAN, "ZZ", "18", "docs/x.md", "claude/s")
    # M6c и M6d стартуют после M6b и могут идти параллельно — их ведёт одна сессия
    assert "M6d" in _brief("M6c") and "одной сессией" in _brief("M6c")
    assert "одной сессией" not in _brief("M6b")

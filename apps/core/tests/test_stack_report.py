"""T-46: отчёт закрытия стопки собирается скриптом, а его состав держит замок.

Стопка 22 закрыта передачей без расхода, красных прогонов CI, таблицы находок ревью и отчёта перехватчика:
требования были только в тексте задания `session_brief`, а сессия запускалась без него.
"""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _mod():
    spec = importlib.util.spec_from_file_location(
        "stack_report", ROOT / "scripts" / "stack_report.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FULL = (
    "- **Расход.** 40 $.\n- **Красные прогоны CI.** нет.\n- **Находки ревью.** таблица.\n"
    "- **Перехватчик `agent-guard`.** событий 0.\n- **Отступления от плана.** нет.\n"
)
HANDOFF = (
    "## 17. Стопка 22, сессия 22-1 — код и закрытие: P0 (2026-12-08)\n\n- **Ветка.** x\n\n"
    "## 18. Стопка 23, сессия 23-0 — проектирование без кода (2026-12-10)\n\n- план\n\n"
    "## 19. Стопка 23, сессия 23-1 — код, волны 1–3 и закрытие (2026-12-11)\n\n" + FULL
)


def test_sections_are_read_with_stack_number_and_closing_flag():
    sc = _mod()
    found = sc.sections(HANDOFF)
    assert [(s.stack, s.closing) for s in found] == [(22, True), (23, False), (23, True)]


def test_closing_section_names_every_required_part():
    sc = _mod()
    assert sc.missing(FULL) == []
    assert sc.missing("- **Ветка.** x\n") == [
        "расход",
        "красные прогоны CI",
        "находки ревью",
        "отчёт перехватчика",
        "отступления от плана",
    ]
    assert sc.missing(FULL.replace("Красные прогоны CI", "CI")) == ["красные прогоны CI"]


def test_check_reports_only_stacks_closed_after_the_rule():
    sc = _mod()
    assert sc.check(HANDOFF) == []  # 22 закрыта до правила, 23-0 — не закрытие
    broken = HANDOFF.replace("- **Расход.** 40 $.\n", "")
    assert sc.check(broken) == ["§19 (стопка 23): нет части «расход»"]


def test_review_commits_are_counted_per_slice_and_compared_with_the_journal():
    sc = _mod()
    log = [
        "FB-33 ст.22 22a: правки ревью — фокус не теряется в слайдере",
        "FB-33 ст.22 22a: замки правок ревью — красные",
        "FB-33 ст.22 22b: правки ревью — контраст текста баннера",
        "FB-33 ст.22 22c1: янтарь amber-700",
        "FB-33 ст.21 21h: правки ревью",
    ]
    assert sc.review_commits(log, 22) == {"22a": 2, "22b": 1}
    journal = "| 2026-12-08 | FB-33 стопка 22 (22a) | дифф | x |\n| 2026-12-08 | FB-33 стопка 21 (21h) | дифф | x |\n"
    assert sc.journal_rows(journal, 22) == {"22a": 1}
    assert sc.unjournalled(log, journal, 22) == ["22b"]


def test_red_runs_are_listed_from_the_ci_answer():
    sc = _mod()
    runs = [
        {"head_sha": "aaaaaaaaa1", "conclusion": "failure", "display_title": "ст.22 22d", "id": 1},
        {"head_sha": "bbbbbbbbb2", "conclusion": "success", "display_title": "ok", "id": 2},
        {"head_sha": "ccccccccc3", "conclusion": "cancelled", "display_title": "x", "id": 3},
    ]
    red, cancelled = sc.red_runs(runs)
    assert [r["sha"] for r in red] == ["aaaaaaaaa"] and cancelled == 1


def test_real_handoff_passes_the_check():
    text = (ROOT / "docs" / "fb33-handoff-2026-11-24.md").read_text(encoding="utf-8")
    assert _mod().check(text) == []


def test_brief_and_project_rules_name_the_closing_script_and_the_owner_words():
    brief = (ROOT / "scripts" / "session_brief.py").read_text(encoding="utf-8")
    assert "stack_report.py" in brief and "эталоны меняй" in brief
    claude = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert "stack_report.py" in claude and "эталоны меняй" in claude


def test_gaps_name_what_the_closing_section_of_a_stack_lacks():
    sc = _mod()
    assert sc.gaps(HANDOFF, 23) == []
    assert sc.gaps(HANDOFF, 22)[0] == "§17: нет части «расход»" and len(sc.gaps(HANDOFF, 22)) == 5
    assert sc.gaps(HANDOFF, 24) == ["в передаче нет раздела закрытия стопки 24"]


def test_stack_close_checklist_includes_the_handoff_contents():
    src = (ROOT / "scripts" / "stack_close.py").read_text(encoding="utf-8")
    assert "состав передачи" in src and "stack_report" in src


# --- T-46.2: задача с ID вместо номера стопки (SE-5a.1) ---

NAMED = (
    HANDOFF
    + "\n## 20. SE-5a.1, сессия — координатор, срезы A, B и закрытие (2026-12-12)\n\n"
    + FULL.replace("- **Расход.** 40 $.\n", "")
)


def test_task_with_an_id_instead_of_a_stack_number_is_read_and_always_checked():
    sc = _mod()
    last = sc.sections(NAMED)[-1]
    assert (last.stack, last.closing) == ("SE-5a.1", True)
    assert sc.check(NAMED) == ["§20 (SE-5a.1): нет части «расход»"]
    assert sc.gaps(NAMED, "SE-5a.1") == ["§20: нет части «расход»"]
    assert sc.gaps(HANDOFF, "SE-5a.1") == ["в передаче нет раздела закрытия SE-5a.1"]


def test_review_commits_and_journal_rows_of_a_task_with_an_id():
    sc = _mod()
    log = [
        "SE-5a.1 A: правки ревью — метка не уходит в ответ 404",
        "SE-5a.1 B: стенд без JS",
        "SE-5ab1 A: правки ревью",  # точка в ID — не «любой символ»
    ]
    assert sc.review_commits(log, "SE-5a.1") == {"A": 1}
    journal = "| 2026-12-12 | SE-5a.1 (A) | дифф | x |\n| 2026-12-12 | FB-33 стопка 23 (23a) | дифф | x |\n"
    assert sc.journal_rows(journal, "SE-5a.1") == {"A": 1}
    assert sc.unjournalled(log, "", "SE-5a.1") == ["A"]


def test_stack_argument_takes_a_number_or_a_task_id():
    sc = _mod()
    assert sc.stack_arg("23") == 23 and sc.stack_arg("SE-5a.1") == "SE-5a.1"
    assert sc.label(23) == "FB-33 стопка 23" and sc.label("SE-5a.1") == "SE-5a.1"


def test_stack_close_uses_the_task_id_as_the_label_and_checks_its_handoff():
    spec = importlib.util.spec_from_file_location(
        "stack_close", ROOT / "scripts" / "stack_close.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.default_label("SE-5a.1") == "SE-5a.1"
    assert mod.default_label("23") == "FB-33 стопка 23"
    assert mod.handoff_gaps(NAMED, "SE-5a.1") == ["§20: нет части «расход»"]
    assert mod.handoff_gaps(HANDOFF, "22") == []  # закрыта до правила


def test_draft_line_about_area_maps_names_missing_names_or_says_clean():
    """T-57: `map_drift` в простом режиме никто не гонял — карты отставали всю стопку 23."""
    sc = _mod()
    clean = sc.maps_line("карты не отстали: новых имён в файлах карт нет")
    assert clean.startswith("- **Карты областей.** ✓")
    behind = sc.maps_line("docs/codemap-storefront.md:\n  `apps/core/card_forms.py`: `STANDARD`")
    assert "✗" in behind and "`STANDARD`" in behind and "допиши карту" in behind
    assert "не проверено" in sc.maps_line("")  # скрипт не отработал — не «чисто»


def test_draft_runs_map_drift_from_the_stack_base():
    src = (ROOT / "scripts" / "stack_report.py").read_text(encoding="utf-8")
    assert '"map_drift.py"), "--base", base' in src


# --- T-59: «Карты областей» — обязательная часть закрытия, с разделов после правила ----------

MAPS = "- **Карты областей.** ✓ карты не отстали.\n"


def test_area_maps_line_is_required_in_closing_sections_after_the_rule():
    sc = _mod()
    assert "карты областей" in [name for name, _ in sc.REQUIRED]
    new = "## 20. Стопка 24, сессия 24-1 — код и закрытие (2026-12-14)\n\n" + FULL
    assert sc.check(HANDOFF + "\n" + new) == ["§20 (стопка 24): нет части «карты областей»"]
    assert sc.check(HANDOFF + "\n" + new + MAPS) == []
    assert sc.gaps(HANDOFF + "\n" + new, 24) == ["§20: нет части «карты областей»"]


def test_area_maps_line_is_not_required_in_sections_closed_before_the_rule():
    sc = _mod()
    assert sc.check(HANDOFF) == []  # §19 от 2026-12-11 — до правила
    assert sc.check(NAMED.replace("2026-12-12", "2026-12-13")) == [
        "§20 (SE-5a.1): нет части «расход»"
    ]
    assert sc.section_date("## 16. Стопка 21, … (2026-12-07…08)") == "2026-12-07"
    assert sc.section_date("без даты") == ""


def test_journal_rows_read_both_slice_formats():
    # T-67: журнал стопки 23 пишет «FB-33 стопка 23 · 23b», прежние — «FB-33 стопка 22 (22a)»
    sc = _mod()
    journal = (
        "| 2026-12-13 | FB-33 стопка 23 · 23b | дифф | x |\n"
        "| 2026-12-13 | FB-33 стопка 23 · 23st | дифф | x |\n"
        "| 2026-12-13 | FB-33 стопка 23 (23b) | дифф | x |\n"
        "| 2026-12-13 | FB-33 стопка 230 · 230a | дифф | x |\n"
        "| 2026-12-12 | SE-5a.1 · A | дифф | x |\n"
        "| 2026-12-13 | FB-33 стопка 23 · 23c, 23d | дифф | x |\n"
    )
    assert sc.journal_rows(journal, 23) == {"23b": 2, "23st": 1, "23c": 1}
    assert sc.journal_rows(journal, "SE-5a.1") == {"A": 1}
    log = ["FB-33 ст.23 23b: правки ревью", "FB-33 ст.23 23k: правки ревью"]
    assert sc.unjournalled(log, journal, 23) == ["23k"]

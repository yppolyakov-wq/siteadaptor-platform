"""Замок проверяемого плана стопки `scripts/plan_check.py` (T-14.2 / T-14.3, 2026-11-24).

Планы стопок подробны, но это проза: кто какие файлы правит, от чего зависит срез и сколько эталонов
изменится — с фактом никто не сверял. Расхождения всплывали при своде и в CI (журнал находок:
«предпосылка-без-grep» — 11 из 105; правка ядра после старта срезов; эталоны вне прогноза).
Таблица срезов в плане теперь читается программой: до кода — зависимости, пересечения, существование
названного; после кода — что срез тронул на самом деле.
"""

import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]


def _mod():
    spec = importlib.util.spec_from_file_location("plan_check", ROOT / "scripts" / "plan_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


HEAD = (
    "## 3. Срезы\n\n| Срез | Зависит от | Свои файлы | Общие файлы | Эталоны | Ветка |\n"
    "|---|---|---|---|---|---|\n"
)


def _plan(*lines):
    return _mod().parse(HEAD + "\n".join(lines) + "\n")


def _exists(*present):
    return lambda path: path in present


def test_parse_reads_dependencies_files_ranges_and_forecast():
    (p0, g3) = _plan(
        "| P0 | — | `apps/core/a.py`, `+apps/core/new.py` | `static/css/app.css` | 2 | claude/s-p0 |",
        "| G3 | P0 | `apps/core/a.py:137-141,213-216` | — | 0 | |",
    )
    assert p0.name == "P0" and p0.deps == [] and p0.goldens == 2 and p0.branch == "claude/s-p0"
    assert [f.path for f in p0.own] == ["apps/core/a.py", "apps/core/new.py"]
    assert p0.own[1].new and not p0.own[0].new
    assert g3.deps == ["P0"] and g3.own[0].ranges == [(137, 141), (213, 216)]
    assert [f.path for f in p0.shared] == ["static/css/app.css"]


def test_clean_plan_has_no_problems():
    slices = _plan(
        "| P0 | — | `apps/core/a.py` | — | 0 | |",
        "| G1 | P0 | `apps/core/a.py:10-20` | — | 0 | |",
        "| G2 | G1 | `apps/core/a.py:30-40` | — | 1 | |",
    )
    assert _mod().check(slices, _exists("apps/core/a.py")) == []


def test_unknown_dependency_and_cycle_are_reported():
    text = " ".join(_mod().check(_plan("| A | Z | `x.py` | — | 0 | |"), _exists("x.py")))
    assert "Z" in text
    loop = _plan("| A | B | `x.py` | — | 0 | |", "| B | A | `y.py` | — | 0 | |")
    assert any("цикл" in p for p in _mod().check(loop, _exists("x.py", "y.py")))


def test_parallel_slices_may_not_share_a_file_or_overlapping_lines():
    whole = _plan("| A | — | `x.py` | — | 0 | |", "| B | — | `x.py:5-9` | — | 0 | |")
    assert any("A" in p and "B" in p and "x.py" in p for p in _mod().check(whole, _exists("x.py")))
    lines = _plan("| A | — | `x.py:1-10` | — | 0 | |", "| B | — | `x.py:8-20` | — | 0 | |")
    assert any("x.py" in p for p in _mod().check(lines, _exists("x.py")))
    # T-17: разные строки одного файла — тоже пересечение. Первый срез сдвигает строки, и
    # разделение «по номерам» перестаёт быть точным (план стопки 14: три среза в одном файле).
    apart = _plan("| A | — | `x.py:1-10` | — | 0 | |", "| B | — | `x.py:11-20` | — | 0 | |")
    found = _mod().check(apart, _exists("x.py"))
    assert any("x.py" in p and "по очереди" in p for p in found), found


def test_dependent_slices_may_touch_the_same_file():
    # Срез после P0 правит тот же файл по очереди — это не пересечение.
    chain = _plan("| P0 | — | `x.py` | — | 0 | |", "| A | P0 | `x.py` | — | 0 | |")
    assert _mod().check(chain, _exists("x.py")) == []


def test_file_reserved_for_the_coordinator_is_not_a_slice_file():
    slices = _plan(
        "| P0 | — | `x.py` | `static/css/app.css` | 0 | |",
        "| A | P0 | `static/css/app.css` | — | 0 | |",
    )
    found = _mod().check(slices, _exists("x.py", "static/css/app.css"))
    assert any("app.css" in p and "координатор" in p for p in found)


def test_named_file_that_does_not_exist_is_a_premise_without_grep():
    slices = _plan("| A | — | `apps/core/gone.py`, `+apps/core/new.py` | — | 0 | |")
    found = _mod().check(slices, _exists())
    assert any("gone.py" in p for p in found)
    assert not any("new.py" in p for p in found), "новый файл помечен «+» — его ещё нет"


def test_missing_golden_forecast_is_reported():
    assert any(
        "прогноз" in p for p in _mod().check(_plan("| A | — | `x.py` | — | ? | |"), _exists("x.py"))
    )


def test_waves_show_what_can_run_in_parallel():
    slices = _plan(
        "| P0 | — | `a.py` | — | 0 | |",
        "| G1 | P0 | `b.py` | — | 0 | |",
        "| G2 | P0 | `c.py` | — | 0 | |",
        "| K | G1 | `d.py` | — | 0 | |",
    )
    assert _mod().waves(slices) == [["P0"], ["G1", "G2"], ["K"]]


def test_verify_reports_files_outside_the_plan_and_golden_surprises():
    slices = _plan(
        "| P0 | — | `apps/core/a.py`, `templates/tenant/_bw_*.html` | `static/css/app.css` | 0 | |",
        "| G1 | P0 | `apps/core/b.py:10-20` | — | 2 | |",
    )
    touched = {
        "P0": ["apps/core/a.py", "templates/tenant/_bw_inhalt.html"],
        "G1": [
            "apps/core/b.py",
            "apps/core/a.py",
            "static/css/app.css",
            "apps/core/tests/test_b.py",
            "apps/core/tests/golden_x/one.html",
            "apps/core/tests/golden_x/two.html",
            "apps/core/tests/golden_y/three.html",
        ],
    }
    found = _mod().verify(slices, touched)
    text = " ".join(found)
    assert "G1" in text and "apps/core/a.py" in text, "правка чужого файла ядра после старта срезов"
    assert "app.css" in text and "координатор" in text
    assert "эталон" in text and "3" in text and "2" in text
    assert "test_b.py" not in text, "свои тесты срез пишет без записи в плане"
    assert not any(p.startswith("P0") for p in found)


def test_template_is_a_valid_plan_table():
    text = (ROOT / "docs" / "stack-plan-template.md").read_text(encoding="utf-8")
    slices = _mod().parse(text)
    assert len(slices) >= 3
    assert [p for p in _mod().check(slices, lambda path: True) if "прогноз" not in p] == []


# --- ревью silent-failure-hunter (2026-11-24): где скрипт молча говорил «в порядке» ---------------


def test_row_with_wrong_number_of_cells_is_an_error_not_a_skipped_slice():
    text = HEAD + "| A | — | `x.py` | — | 0 | |\n| B | — | `y.py` | a | b | 0 | |\n"
    errors = _mod().table_errors(text)
    assert any("B" in e and "6" in e for e in errors), errors
    assert _mod().table_errors(HEAD + "| A | — | `x.py` | — | 0 | |\n") == []


def test_rows_after_a_blank_line_are_reported_not_lost():
    text = HEAD + "| A | — | `x.py` | — | 0 | |\n\n| B | — | `y.py` | — | 0 | |\n"
    assert [s.name for s in _mod().parse(text)] == ["A"]
    assert any("разрыв" in e and "B" in e for e in _mod().table_errors(text))


def test_slice_without_files_or_with_files_outside_backticks_is_reported():
    bare = _plan("| A | — | a.py | — | 0 | |", "| B | — | a.py | — | 0 | |")
    found = _mod().check(bare, _exists("a.py"))
    assert any("A" in p and "бэктик" in p for p in found), found
    empty = _plan("| A | — | — | — | 0 | |")
    assert any("A" in p and "файл" in p for p in _mod().check(empty, _exists()))


def test_directory_and_file_inside_it_overlap():
    slices = _plan("| A | — | `apps/core/` | — | 0 | |", "| B | — | `apps/core/x.py` | — | 0 | |")
    found = _mod().check(slices, _exists("apps/core/", "apps/core/x.py"))
    assert any("A" in p and "B" in p for p in found), found


def test_verify_does_not_pass_a_slice_it_could_not_compare():
    slices = _plan("| A | — | `x.py` | — | 0 | |", "| B | — | `y.py` | — | ? | |")
    found = _mod().verify(slices, {"A": [], "B": ["y.py"]})
    assert any("A" in p and "не отличается" in p for p in found), found
    assert any("B" in p and "прогноз" in p for p in found), found


def test_verify_compares_a_chained_slice_by_its_own_range():
    """FB-33 стопка 13: ветки срезов шли цепочкой (d4b от d4a от d3) — сверка «база...ветка»
    приписывала срезу файлы предшественников (52 ложных ✗). В колонке «Ветка» — диапазон
    `откуда..куда`: сверяется только он; простая ветка — как раньше, от `--base`."""
    m = _mod()
    yes = lambda ref: True  # noqa: E731
    assert m.log_args("P0", "claude/x-d4a..claude/x-d4b", [], yes) == [
        "claude/x-d4b",
        "--not",
        "claude/x-d4a",
    ]
    assert m.log_args("P0", "claude/x-d3", [], yes) == ["claude/x-d3", "--not", "P0"]
    # T-14.3.1: база среза — ветки его зависимостей (все), плюс `--base`
    assert m.log_args("P0", "b", ["a1", "a2"], yes) == ["b", "--not", "P0", "a1", "a2"]
    assert m.branch_ref(" `claude/m6-m6a1` ") == "claude/m6-m6a1"


# --- T-17 (2026-11-24): последовательность вместо параллельности ---------------------------------


def test_file_repeated_in_slices_must_be_done_in_sequence():
    chain = _plan("| A | — | `x.py:1-10` | — | 0 | |", "| B | A | `x.py:11-20` | — | 0 | |")
    assert _mod().check(chain, _exists("x.py")) == [], "тот же файл по очереди — можно"


def test_wave_wider_than_the_limit_is_reported():
    # Стопка 13: исполнители и агенты — ≈ 80 % счёта. Семь исполнителей сразу — семь больших контекстов.
    mod = _mod()
    rows = ["| P0 | — | `p.py` | — | 0 | |"] + [
        f"| S{i} | P0 | `f{i}.py` | — | 0 | |" for i in range(mod.MAX_PARALLEL + 1)
    ]
    files = ["p.py"] + [f"f{i}.py" for i in range(mod.MAX_PARALLEL + 1)]
    found = mod.check(_plan(*rows), _exists(*files))
    assert any("волна 2" in p and str(mod.MAX_PARALLEL) in p for p in found), found
    ok = ["| P0 | — | `p.py` | — | 0 | |"] + [
        f"| S{i} | P0 | `f{i}.py` | — | 0 | |" for i in range(mod.MAX_PARALLEL)
    ]
    assert mod.check(_plan(*ok), _exists(*files)) == []


# --- T-17b (2026-11-25): у цепочки срезов своя база у каждого — «Ветка» вида `база..ветка` ----------


def test_branch_cell_may_carry_its_own_base():
    # Цепочка срезов: у каждого своя база (стопка 13; с T-14.3.1 — `log_args`). Замок на оба вида записи.
    mod = _mod()
    yes = lambda ref: True  # noqa: E731
    assert mod.log_args("origin/main", "claude/s-e8", [], yes) == [
        "claude/s-e8",
        "--not",
        "origin/main",
    ]
    assert mod.log_args("origin/main", "63421de..origin/claude/s-e8", [], yes) == [
        "origin/claude/s-e8",
        "--not",
        "63421de",
    ]


def test_unreadable_slice_range_is_a_finding_not_a_crash():
    # Проверка закрытия стопки 14 из другого клона: ветки срезов не были подтянуты, и
    # stack_close упал с трассировкой git вместо строки «не читается — git fetch».
    mod = _mod()
    slices = _plan("| A | — | `x.py` | — | 0 | no-such-ref-zz..also-missing-zz |")
    touched, problems = mod.touched_by_slice(slices, "origin/main")
    assert touched == {} and any("A" in p and "не читается" in p for p in problems)


# --- T-19 (2026-11-26): разбор стопки 15 -----------------------------------------------------


def test_branch_is_read_from_origin_when_there_is_no_local_one():
    # Колонка «Ветка» пишется без `origin/`; из чужого клона локальной ветки нет (стопка 15).
    m = _mod()
    only_remote = lambda ref: ref.startswith("origin/")  # noqa: E731
    assert m.log_args("P0", "claude/s-k0", ["claude/s-a"], only_remote) == [
        "origin/claude/s-k0",
        "--not",
        "P0",
        "origin/claude/s-a",
    ]
    assert m.log_args("P0", "claude/s-k0..claude/s-e8c", [], only_remote) == [
        "origin/claude/s-e8c",
        "--not",
        "origin/claude/s-k0",
    ]
    # локальная есть — берём её; нет нигде — имя как записано (git сам скажет «не читается»)
    assert m.log_args("P0", "claude/s-k0", [], lambda ref: True)[0] == "claude/s-k0"
    assert m.log_args("P0", "claude/s-k0", [], lambda ref: False)[0] == "claude/s-k0"


def test_review_fix_batch_is_checked_against_the_plan_table():
    # Стопка 15: пачка правок ревью добавила `views.py` срезу M5e-2b, параллельному M1d, который
    # правил тот же файл; план после проверки не трогали — T-17 обойдён без единого сообщения.
    m = _mod()
    slices = _plan(
        "| M1d | — | `apps/core/views.py` | — | 0 | — |",
        "| M5e-2b | — | `apps/core/site_schema.py` | — | 0 | — |",
        "| E1t | M1d | `apps/core/forms.py` | — | 0 | — |",
    )
    found = m.would_add(slices, "M5e-2b", ["apps/core/views.py"], exists=lambda path: True)
    assert len(found) == 1 and "M1d" in found[0] and "apps/core/views.py" in found[0]
    # срез, идущий после M1d, тот же файл взять может; свой файл повторно — не находка
    assert m.would_add(slices, "E1t", ["apps/core/views.py"], exists=lambda path: True) == []
    assert m.would_add(slices, "M1d", ["apps/core/views.py"], exists=lambda path: True) == []
    assert "нет" in m.would_add(slices, "ZZ", ["a.py"], exists=lambda path: True)[0]
    # расхождение уже записано в плане (файл вписали, зависимость — нет): ответ не «можно отдавать»
    clash = _plan(
        "| M1d | — | `apps/core/views.py` | — | 0 | — |",
        "| M5e-2b | — | `apps/core/views.py` | — | 0 | — |",
    )
    assert m.would_add(clash, "M5e-2b", ["apps/core/views.py"], exists=lambda path: True)


# --- T-21 (2026-11-27): инвентарь до плана, план отвечает на каждую ловушку -------------------

RECON = (
    "## 10. Ловушки\n\n| № | Ловушка | file:line | Проверено |\n|---|---|---|---|\n"
    "| Л1 | полный save() формы перетирает поле | `apps/catalog/views.py:10` | проверено |\n"
    "| Л2 | восстановление версии создаёт хосты заново | `apps/core/studio.py:5` | вывод |\n"
    "| Л12 | потолок normalize режет блоки | `apps/tenants/siteconfig.py:9` | проверено |\n"
)


def test_plan_must_answer_every_trap_of_the_inventory():
    m = _mod()
    assert m.recon_traps(RECON) == ["Л1", "Л2", "Л12"]
    plan = "## 17. Ловушки\n| Л1 | охрана save | §2 |\n| Л12 | потолок поднят | §3 |\n"
    found = m.traps_unanswered(RECON, plan)
    assert len(found) == 1 and "Л2" in found[0] and "восстановление версии" in found[0]
    # «Л1» не должно засчитываться за «Л12» и наоборот
    assert m.traps_unanswered(RECON, "| Л12 | ответ |\n| Л2 | ответ |\n")[0].startswith("Л1 ")
    assert m.traps_unanswered(RECON, plan + "| Л2 | охрана в писателе | §2 |\n") == []


def test_inventory_without_traps_or_unverified_rows_is_reported():
    m = _mod()
    # пустой инвентарь — не «ловушек нет», а «проверять нечего»
    assert "ни одной ловушки" in m.recon_errors("# Инвентарь\n\nтекст\n")[0]
    # ловушка без file:line — предпосылка без проверки по коду
    bad = RECON + "| Л13 | кэш не сбрасывается | — | вывод |\n"
    assert any("Л13" in e and "file:line" in e for e in m.recon_errors(bad))
    assert m.recon_errors(RECON) == []


def test_recon_template_is_a_valid_inventory_and_names_its_sections():
    m = _mod()
    text = (ROOT / "docs" / "recon-template.md").read_text(encoding="utf-8")
    assert m.recon_errors(text) == []
    for needle in (
        "Писатели и читатели",
        "Потолки",
        "Кэш",
        "Тесты и эталоны",
        "проверено",
        "вывод",
    ):
        assert needle in text, needle


# --- T-14.3.1 (2026-11-29, срез «стенды»): `--verify` понимает срезы цепочкой ------------------
# FB-33 стопка 18: срезы шли цепочкой (M6a1 → M6a2 → волна), а `--verify --base <P0>` сравнивал
# каждую ветку с P0 — поздние срезы показывали файлы ранних «вне плана»; кавычки в «Ветка» мешали.


def _git(root, *args):
    import subprocess

    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _commit(root, name, subject=None):
    (root / name).write_text(name)
    _git(root, "add", name)
    _git(root, "commit", "-q", "-m", subject or name)


def _repo(root):
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    _git(root, "config", "commit.gpgsign", "false")
    _commit(root, "p0.py", "P0: план")
    _git(root, "tag", "P0")


def test_verify_takes_the_branch_of_the_dependency_as_the_base(tmp_path):
    root = tmp_path
    _repo(root)
    _git(root, "checkout", "-q", "-b", "sl-a")
    _commit(root, "a.py", "FB-33 A: a")
    _git(root, "checkout", "-q", "-b", "sl-c", "P0")
    _commit(root, "c.py", "FB-33 C: c")  # чужой срез, придёт в B слиянием
    _git(root, "checkout", "-q", "-b", "sl-b", "sl-a")
    _commit(root, "b.py", "FB-33 B: b")
    _commit(root, "stray.py", "FB-33 B: лишнее")
    _git(root, "merge", "-q", "--no-edit", "sl-c")
    m = _mod()
    slices = _plan(
        "| A | P0 | `a.py` | — | 0 | `sl-a` |",
        "| B | A | `b.py` | — | 0 | `sl-b` |",
    )
    touched, problems = m.touched_by_slice(slices, "P0", root=root)
    assert problems == [], problems
    assert sorted(touched["A"]) == ["a.py"]
    assert sorted(touched["B"]) == ["b.py", "stray.py"], "файлы A и слитого C — не срезу B"
    found = m.verify(slices, touched)
    assert any("B" in f and "stray.py" in f for f in found), found
    assert not any("a.py" in f or "c.py" in f for f in found), found


# --- T-14.3.1, правки ревью (django-reviewer, 2026-11-29) ---------------------------------------


def test_verify_credits_a_slice_only_with_commits_that_name_it(tmp_path):
    # Стопка 18: ветку стопки перемотали в ветку M6c1 — коммиты координатора (план, передача,
    # журнал) засчитались срезу. Срезу — только коммиты с его ID словом; остальные — строкой.
    root = tmp_path
    _repo(root)
    _git(root, "checkout", "-q", "-b", "sl-a")
    _commit(root, "a.py", "FB-33 M6b1: a")
    _git(root, "checkout", "-q", "-b", "stack", "P0")
    _commit(root, "handoff.md", "FB-33 стопка 18: передача")
    _git(root, "checkout", "-q", "-b", "sl-b", "stack")  # ветка среза от перемотанной ветки стопки
    _commit(root, "b.py", "FB-33 M6b1a: b")
    _commit(root, "plan.md", "FB-33 стопка 18: журнал")
    _git(root, "merge", "-q", "--no-edit", "sl-a")  # зависимость — вторым родителем
    _commit(root, "b2.py", "FB-33 M6b1a: стык")
    m = _mod()
    slices = _plan(
        "| M6b1 | P0 | `a.py` | — | 0 | `sl-a` |",
        "| M6b1a | M6b1 | `b.py`, `b2.py` | — | 0 | `sl-b` |",
    )
    notes = []
    touched, problems = m.touched_by_slice(slices, "P0", root=root, notes=notes)
    assert problems == [], problems
    assert touched == {"M6b1": ["a.py"], "M6b1a": ["b.py", "b2.py"]}, touched
    assert m.verify(slices, touched) == []
    assert any(n.startswith("M6b1a: не засчитано срезу: 2 коммита (") for n in notes), notes


def test_verify_slice_equal_to_the_base_is_a_note_not_a_finding(tmp_path):
    root = tmp_path
    _repo(root)
    m = _mod()
    slices = _plan("| P0 | — | `p0.py` | — | 0 | `P0` |")
    notes = []
    touched, problems = m.touched_by_slice(slices, "P0", root=root, notes=notes)
    assert problems == [] and "P0" not in touched
    assert m.verify(slices, touched) == []
    assert any("P0" in n and "совпадает с базой" in n for n in notes), notes


def test_verify_lets_a_slice_edit_its_row_in_the_plan():
    # Стопка 18: M6b1a, M6b2, M6c1 дописывали свои строки плана по `--add`; вписать план в строки
    # параллельных срезов — это «делят файл» у `check`. Файл плана не в счёт, другой документ — в счёт.
    slices = _plan("| A | — | `x.py` | — | 0 | a |")
    found = _mod().verify(slices, {"A": ["x.py", "docs/p.md", "docs/q.md"]}, "docs/p.md")
    assert found == ["A: тронул docs/q.md вне плана — дописать в план или вернуть"], found


# --- T-37 (2026-12-05, отложенное 18d-11): удалённые файлы, `.po` координатора, «ветка → ветка» ----


def test_file_deleted_by_the_slice_is_written_with_minus():
    mod = _mod()
    todo = _plan("| A | — | `-apps/core/old.py`, `apps/core/a.py` | — | 0 | |")
    assert todo[0].own[0].path == "apps/core/old.py" and todo[0].own[0].gone
    # до кода файл обязан существовать — иначе удалять нечего (предпосылка без проверки)
    assert any("old.py" in p for p in mod.check(todo, _exists("apps/core/a.py")))
    assert not mod.check(todo, _exists("apps/core/a.py", "apps/core/old.py"))
    # срез сделан (ветка названа) — файла уже нет, и это не находка
    done = _plan("| A | — | `-apps/core/old.py`, `apps/core/a.py` | — | 0 | `claude/a` |")
    assert not mod.check(done, _exists("apps/core/a.py"))
    assert not mod.verify(done, {"A": ["apps/core/old.py", "apps/core/a.py"]})


def test_verify_does_not_blame_a_slice_for_translation_catalogs():
    # `.po` и `.mo` в worktree среза коммитит координатор (сборка каталогов) — срезу не в счёт
    slices = _plan(
        "| A | — | `apps/core/a.py` | — | 0 | |",
        "| B | A | `apps/core/b.py` | `locale/*/LC_MESSAGES/django.po` | 0 | |",
    )
    touched = {
        "A": [
            "apps/core/a.py",
            "locale/ru/LC_MESSAGES/django.po",
            "locale/ru/LC_MESSAGES/django.mo",
        ]
    }
    assert not _mod().verify(slices, touched)
    assert _mod().verify(slices, {"A": ["apps/core/a.py", "locale/README.md"]})


def test_branch_cell_with_arrow_names_the_branch_of_the_slice():
    mod = _mod()
    assert mod.branch_ref("`claude/s-a` → `claude/stack-18`") == "claude/s-a"
    assert mod.branch_ref("claude/s-a -> claude/stack-18") == "claude/s-a"
    assert mod.branch_ref("`63421de..claude/s-a`") == "63421de..claude/s-a"


# --- T-40 (2026-12-06): ложные находки сверки стопки 20 — roadmap и эталон, возвращённый обратно ---


def test_verify_lets_a_slice_tick_its_items_in_the_roadmap():
    # Правило владельца: пункт не краснеет — ✅ в roadmap. Шесть срезов 20c получили «вне плана».
    slices = _plan("| A | — | `apps/core/a.py` | — | 0 | |")
    touched = {"A": ["apps/core/a.py", "docs/roadmap-next-sprints.md"]}
    assert not _mod().verify(slices, touched)
    assert _mod().verify(slices, {"A": ["apps/core/a.py", "docs/pitfalls.md"]})


def test_golden_changed_and_restored_is_not_counted(tmp_path):
    # A1b стопки 20: правка сняла 25 эталонов и вернула обратно — сверка насчитала 25 при итоге 0.
    root = tmp_path
    _repo(root)
    (root / "golden_x").mkdir()
    (root / "golden_x" / "one.html").write_text("v1")
    (root / "golden_x" / "two.html").write_text("v1")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "P0: эталоны")
    _git(root, "tag", "-f", "P0")
    _git(root, "checkout", "-q", "-b", "sl-a")
    (root / "golden_x" / "one.html").write_text("v2")
    (root / "golden_x" / "two.html").write_text("v2")
    _git(root, "commit", "-q", "-am", "FB-33 A: правка")
    (root / "golden_x" / "one.html").write_text("v1")
    _git(root, "commit", "-q", "-am", "FB-33 A: правка снята")
    m = _mod()
    slices = _plan("| A | — | `a.py` | — | 1 | `sl-a` |")
    touched, problems = m.touched_by_slice(slices, "P0", root=root)
    assert problems == [] and touched["A"] == ["golden_x/two.html"], touched


# --- T-43 (2026-12-07): прогноз эталонов — верхняя граница -------------------------------------


def test_fewer_goldens_than_forecast_is_not_a_finding():
    # Сессия 21-2: прогноз считали grep-ом с запасом (21f — 11 из 37) — сверка краснела без причины.
    slices = _plan("| A | — | `x.py` | — | 5 | |")
    fewer = {"A": ["x.py", "apps/core/tests/golden_x/a.html"]}
    assert not any("прогноз" in p for p in _mod().verify(slices, fewer))
    more = {"A": ["x.py"] + [f"apps/core/tests/golden_x/{i}.html" for i in range(6)]}
    assert any("прогноз" in p for p in _mod().verify(slices, more))


# --- T-46.4 (2026-12-09): срезы одной задачи в одной ветке ------------------------------------
# SE-5a.1: срезы A и B шли друг за другом в ветке задачи, P0 (план) уже лежал в `main`. Сверка
# вычитала из ветки B ветку зависимости A — ту же самую — и получала пусто: «ветка не отличается
# от базы — сверка не выполнена» у P0 и B, красный пункт списка закрытия при готовой задаче.


def test_slices_that_share_one_branch_are_told_apart_by_the_commit_subject(tmp_path):
    root = tmp_path
    _repo(root)
    _git(root, "checkout", "-q", "-b", "task")
    _commit(root, "a.py", "SE-5a.1 A: механизм")
    _commit(root, "b.py", "SE-5a.1 B: стенд")
    _commit(root, "stray.py", "SE-5a.1 B: лишнее")
    _commit(root, "doc.md", "SE-5a.1: документы")
    m = _mod()
    slices = _plan(
        "| A | P0 | `a.py` | — | 0 | `task` |",
        "| B | A | `b.py` | — | 0 | `task` |",
    )
    notes = []
    touched, problems = m.touched_by_slice(slices, "P0", root=root, notes=notes)
    assert problems == [], problems
    assert touched["A"] == ["a.py"] and touched["B"] == ["b.py", "stray.py"]
    found = m.verify(slices, touched)
    assert found == ["B: тронул stray.py вне плана — дописать в план или вернуть"], found


def test_slice_without_dependencies_that_is_already_in_the_base_is_a_note(tmp_path):
    root = tmp_path
    _repo(root)
    _git(root, "branch", "plan-branch")  # P0 сведён в базу до начала кода
    _commit(root, "later.py", "другая работа в main")
    _git(root, "tag", "-f", "BASE")
    _git(root, "checkout", "-q", "-b", "task")
    _commit(root, "a.py", "SE-5a.1 A: механизм")
    m = _mod()
    slices = _plan(
        "| P0 | — | `p0.py` | — | 0 | `plan-branch` |",
        "| A | P0 | `a.py` | — | 0 | `task` |",
    )
    notes = []
    touched, problems = m.touched_by_slice(slices, "BASE", root=root, notes=notes)
    assert problems == [] and "P0" not in touched
    assert any(n.startswith("P0: уже в базе") for n in notes), notes
    assert m.verify(slices, touched) == []
    # срез С зависимостями, целиком лежащий в базе, — по-прежнему «сверка не выполнена»
    _git(root, "checkout", "-q", "main")
    _git(root, "merge", "-q", "--no-edit", "task")
    _commit(root, "after.py", "ещё работа в main")
    _git(root, "tag", "-f", "BASE")
    touched, _ = m.touched_by_slice(slices, "BASE", root=root)
    assert m.verify(slices, touched) == ["A: ветка не отличается от базы — сверка не выполнена"]


def test_findings_journal_is_not_a_shared_file_of_another_slice():
    # SE-5a.1: журнал находок записан общим файлом среза A, а строку находки ревью срез B по правилу
    # цикла кладёт в коммит правки — сверка называла это «тронул общий файл».
    m = _mod()
    slices = _plan(
        "| A | P0 | `a.py` | `docs/skill-feedback.md` | 0 | `task` |",
        "| B | A | `b.py` | — | 0 | `task` |",
    )
    touched = {"A": ["a.py"], "B": ["b.py", "docs/skill-feedback.md"]}
    assert m.verify(slices, touched) == []


def test_session_closing_documents_are_not_counted_to_a_slice():
    # Стопка 23, сессия 23-1: передача, build-log, каталог и строка CLAUDE.md §3 ушли в коммит с ID среза
    # в теме — сверка называла четыре обязательных документа закрытия «тронул вне плана» (T-46.5).
    m = _mod()
    slices = _plan("| P0 | — | `a.py` | — | 0 | `task` |")
    closing = [
        "CLAUDE.md",
        "docs/build-log.md",
        "docs/task-catalog.md",
        "docs/fb33-handoff-2026-11-24.md",
    ]
    assert m.verify(slices, {"P0": ["a.py", *closing]}) == []
    # чужой документ по-прежнему находка
    assert m.verify(slices, {"P0": ["a.py", "docs/pitfalls.md"]}) == [
        "P0: тронул docs/pitfalls.md вне плана — дописать в план или вернуть"
    ]


# --- T-50: заготовка следующего среза в коммите предыдущего (одна ветка) -------------------------


def _one_branch_plan(b_own: str, b_branch: str = "claude/x"):
    return _plan(
        "| A | — | `apps/core/a.py` | — | 0 | `claude/x` |",
        f"| B | A | {b_own} | `static/css/app.css` | 0 | `{b_branch}` |",
    )


def test_verify_new_file_of_a_later_slice_on_the_same_branch_is_not_outside_the_plan():
    """FB-33 стопка 23: стенд среза 23u (`+scripts/fb33_s23_usp_stand.py` в его строке) лёг в коммит
    с темой 23e — «✗ 23e: тронул … вне плана» не уходило и после `--add 23u <файл>`: файл уже чей-то."""
    m = _mod()
    slices = _one_branch_plan("`+scripts/b_stand.py`")
    notes: list[str] = []
    found = m.verify(slices, {"A": ["apps/core/a.py", "scripts/b_stand.py"]}, notes=notes)
    assert found == []
    assert any("A" in n and "scripts/b_stand.py" in n and "B" in n for n in notes), (
        "не находка, но и не молча: сверка называет, чей это файл"
    )


def test_verify_still_reports_a_file_nobody_declared():
    m = _mod()
    slices = _one_branch_plan("`+scripts/b_stand.py`")
    found = m.verify(slices, {"A": ["apps/core/a.py", "scripts/stray.py"]}, notes=[])
    assert len(found) == 1 and "scripts/stray.py" in found[0] and "вне плана" in found[0]


def test_verify_still_reports_an_existing_file_of_another_slice_on_the_same_branch():
    """Послабление — только заготовке (файл, который другой срез СОЗДАЁТ): правка существующего
    чужого файла остаётся находкой и в одной ветке."""
    m = _mod()
    slices = _one_branch_plan("`apps/core/b.py:10-20`")
    found = m.verify(slices, {"A": ["apps/core/a.py", "apps/core/b.py"]}, notes=[])
    assert len(found) == 1 and "apps/core/b.py" in found[0] and "вне плана" in found[0]


def test_verify_still_reports_a_new_file_of_a_slice_on_another_branch():
    m = _mod()
    slices = _one_branch_plan("`+scripts/b_stand.py`", b_branch="claude/y")
    found = m.verify(slices, {"A": ["apps/core/a.py", "scripts/b_stand.py"]}, notes=[])
    assert len(found) == 1 and "scripts/b_stand.py" in found[0] and "вне плана" in found[0]


def test_verify_still_reports_a_shared_file_on_the_same_branch():
    m = _mod()
    slices = _one_branch_plan("`+scripts/b_stand.py`")
    found = m.verify(slices, {"A": ["apps/core/a.py", "static/css/app.css"]}, notes=[])
    assert len(found) == 1 and "общий файл" in found[0]


# --- T-52: «не засчитано срезу» — счёт, а не список ----------------------------------------------


def test_uncounted_note_names_the_count_and_only_a_few_commits():
    """Стопка 23 в одной ветке: десять строк по 40–50 коммитов — около 6 КБ на каждый `--verify`."""
    m = _mod()
    shas = [f"{i:07x}" for i in range(47)]
    note = m.uncounted_note("23e", shas)
    assert note.startswith("23e: не засчитано срезу: 47 коммитов (")
    assert shas[0] in note and shas[m.UNCOUNTED_SHOWN - 1] in note
    assert shas[m.UNCOUNTED_SHOWN] not in note and f"ещё {47 - m.UNCOUNTED_SHOWN}" in note
    assert len(note) < 200


def test_uncounted_note_lists_a_short_set_whole():
    m = _mod()
    note = m.uncounted_note("M6b1a", ["aaaaaaa", "bbbbbbb"])
    assert note.startswith("M6b1a: не засчитано срезу: 2 коммита (aaaaaaa, bbbbbbb)")
    assert "ещё" not in note
    assert m.uncounted_note("A", ["aaaaaaa"]).startswith("A: не засчитано срезу: 1 коммит (")


# --- T-54: колонка «Ветка» с пояснением -----------------------------------------------------------


def test_branch_ref_ignores_a_note_after_the_value():
    """Стопка 23, срез 23w: «`7a0cd50..a2324c8` (ветка среза `claude/fb33-stack23-23w`)» — вся ячейка
    шла в git как имя ветки: «ветка не читается — сверка не выполнена»."""
    m = _mod()
    cell = "`7a0cd50..a2324c8` (ветка среза `claude/fb33-stack23-23w`)"
    assert m.branch_ref(cell) == "7a0cd50..a2324c8"
    assert m.branch_ref("claude/x (влит 2026-12-11)") == "claude/x"
    assert m.branch_ref("`claude/x`, влит") == "claude/x"
    assert m.branch_ref("`claude/s-a` (срез) → `claude/stack-18`") == "claude/s-a"


def test_branch_ref_keeps_the_plain_forms():
    m = _mod()
    assert m.branch_ref(" `claude/m6-m6a1` ") == "claude/m6-m6a1"
    assert m.branch_ref("claude/s-a -> claude/stack-18") == "claude/s-a"
    assert m.branch_ref("`63421de..claude/s-a`") == "63421de..claude/s-a"
    assert m.branch_ref("") == "" and m.branch_ref("—") == "—"


# --- T-59: ID другого среза в пояснении темы коммита — не приписка ему ------------------------
# Стопка 23: коммит «23v: правки ревью — … в замке P0» засчитался и срезу P0 (`_head.html` P0 «вне
# плана»), «23r2: … снята AST-сверка 23y» — срезу 23y. Срез, названный ДО двоеточия, — владелец.


def test_slice_named_only_after_the_colon_is_not_credited_with_the_commit(tmp_path):
    root = tmp_path
    _repo(root)
    _git(root, "checkout", "-q", "-b", "task")
    _commit(root, "p0_lock.py", "ст.23 P0: замок")
    _commit(root, "head.html", "ст.23 23v: правки ревью — новый msgid в замке P0")
    _commit(root, "old.py", "ст.23 23r2: подсказка, снята AST-сверка 23y")
    m = _mod()
    slices = _plan(
        "| P0 | — | `p0_lock.py` | — | 0 | `task` |",
        "| 23y | P0 | `y.py` | — | 0 | `task` |",
        "| 23v | P0 | `head.html` | — | 0 | `task` |",
        "| 23r2 | P0 | `old.py` | — | 0 | `task` |",
    )
    touched, problems = m.touched_by_slice(slices, "P0", root=root)
    assert problems == [], problems
    assert touched["P0"] == ["p0_lock.py"]
    assert touched["23v"] == ["head.html"] and touched["23r2"] == ["old.py"]
    assert touched["23y"] == []
    assert not any("вне плана" in p for p in m.verify(slices, touched))


def test_subject_without_a_slice_before_the_colon_is_read_whole():
    m = _mod()
    names = ["A", "B"]
    assert m.credited("SE-5a.1 A: механизм для B", names) == ["A"]
    assert m.credited("SE-5a.1 A+B: стык", names) == ["A", "B"]
    assert m.credited("SE-5a.1: документы среза B", names) == ["B"]  # до двоеточия срезов нет
    assert m.credited("правка B без двоеточия", names) == ["B"]


# --- T-59: одна и та же находка — одной строкой ------------------------------------------------


def test_file_named_twice_in_a_row_is_reported_once():
    slices = _plan("| A | — | `apps/core/gone.py:10-20`, `apps/core/gone.py:90` | — | 0 | |")
    found = _mod().check(slices, _exists())
    assert sum("gone.py" in p for p in found) == 1, found


def test_cli_prints_every_line_once(tmp_path, monkeypatch, capsys):
    plan = tmp_path / "plan.md"
    plan.write_text(
        HEAD + "| A | — | `apps/core/gone.py:1`, `apps/core/gone.py:2` | — | 0 | |\n",
        encoding="utf-8",
    )
    m = _mod()
    monkeypatch.setattr("sys.argv", ["plan_check.py", str(plan)])
    assert m.main() == 1
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == len(set(lines)), lines


# --- T-66 (2026-12-13): `--add` принимает новый файл, опечатку в существующем — нет --------------


def test_add_accepts_a_new_file_with_a_warning_and_still_catches_typos(tmp_path):
    # 23b: `plan_check.py --add 23b <новый файл тестов>` (и с «+») отвечал «такого файла нет» —
    # исполнитель вписал файл в строку плана руками, мимо проверки пересечений.
    m = _mod()
    (tmp_path / "apps" / "core" / "tests").mkdir(parents=True)
    (tmp_path / "apps" / "core" / "tests" / "test_fb33_s23.py").write_text("")
    slices = _plan("| 23b | — | `apps/core/banners.py` | — | 0 | — |")
    exists = lambda path: (tmp_path / path.lstrip("+")).exists()  # noqa: E731
    new = "apps/core/tests/test_fb33_s23b.py"
    for given in (new, "+" + new):
        assert m.would_add(slices, "23b", [given], exists=exists, root=tmp_path) == [], given
        notes = m.add_notes([given], exists=exists, root=tmp_path)
        assert len(notes) == 1 and new in notes[0] and "пока нет" in notes[0], given
    # опечатка в имени существующего файла — по-прежнему «такого файла нет» с подсказкой
    typo = m.would_add(
        slices, "23b", ["apps/core/tests/test_fb33_s32.py"], exists=exists, root=tmp_path
    )
    assert len(typo) == 1 and "такого файла нет" in typo[0] and "test_fb33_s23.py" in typo[0]
    # каталога нет — тоже опечатка, а не новый файл
    gone = m.would_add(slices, "23b", ["apps/kore/tests/test_x.py"], exists=exists, root=tmp_path)
    assert len(gone) == 1 and "такого файла нет" in gone[0]
    # существующий файл — без предупреждения
    assert m.add_notes(["apps/core/tests/test_fb33_s23.py"], exists=exists, root=tmp_path) == []


def test_add_catches_an_extra_letter_globs_and_outside_paths(tmp_path):
    # ревью T-66: лишняя буква (`fsmm.py` при `fsm.py`) проходила как новый файл; шаблон без
    # совпадений — тоже; абсолютный путь вне репозитория ронял `--add` трассировкой
    m = _mod()
    (tmp_path / "apps" / "core").mkdir(parents=True)
    (tmp_path / "apps" / "core" / "fsm.py").write_text("")
    (tmp_path / "apps" / "core" / "test_s23.py").write_text("")
    for bad in (
        "apps/core/fsmm.py",
        "apps/core/fasm.py",
        "apps/core/test_*_nothing.py",
        "/nope/x.py",
    ):
        assert "такого файла нет" in m._typo(bad, tmp_path), bad
    assert m._typo("apps/core/test_s23b.py", tmp_path) == ""
    assert m._typo("apps/core/brand_new.py", tmp_path) == ""


# --- T-70: план стопки с `.po` называет якорь своей стопки в P0 (3 красных CI в стопке 25) ----------

_PO_HEAD = "| Срез | Зависит от | Свои файлы | Общие файлы | Эталоны | Ветка |\n|---|---|---|---|---|---|\n"


def _po_plan(p0_shared: str, extra: str = "") -> str:
    return (
        extra
        + "\n\n"
        + _PO_HEAD
        + f"| P0 | — | `apps/core/a.py` | {p0_shared} | 0 | |\n"
        + "| A | P0 | `apps/core/b.py` | — | 0 | |\n"
    )


def test_t70_po_plan_without_the_anchor_is_a_finding():
    text = _po_plan("`locale/*/LC_MESSAGES/django.po`")
    found = _mod().po_anchor_errors(text, _mod().parse(text))
    assert len(found) == 1 and "fb33-stack-anchor-s" in found[0] and "_p0" in found[0], found


def test_t70_po_plan_with_the_anchor_and_its_lock_passes():
    extra = "P0: якорь `fb33-stack-anchor-s26` в конце пяти `.po` и замок `test_fb33_s26_p0` первым коммитом."
    text = _po_plan("`locale/*/LC_MESSAGES/django.po`", extra)
    assert _mod().po_anchor_errors(text, _mod().parse(text)) == []


def test_t70_po_plan_with_only_the_anchor_but_no_lock_is_a_finding():
    text = _po_plan("`locale/*/LC_MESSAGES/django.po`", "якорь `fb33-stack-anchor-s26`")
    assert _mod().po_anchor_errors(text, _mod().parse(text))


def test_t70_plan_without_po_needs_no_anchor():
    text = _po_plan("`static/css/app.css`")
    assert _mod().po_anchor_errors(text, _mod().parse(text)) == []


def test_t70_template_names_the_anchor_in_p0_but_its_placeholder_is_a_finding():
    # ревью T-70 MEDIUM-1: `sNN`, переписанный из шаблона без номера, — не якорь
    text = (ROOT / "docs" / "stack-plan-template.md").read_text(encoding="utf-8")
    assert "fb33-stack-anchor-sNN" in text and "test_fb33_sNN_p0" in text
    assert _mod().po_anchor_errors(text, _mod().parse(text))


def test_t70_po_plan_with_only_the_lock_but_no_anchor_is_a_finding():
    text = _po_plan("`locale/*/LC_MESSAGES/django.po`", "замок `test_fb33_s26_p0`")
    assert _mod().po_anchor_errors(text, _mod().parse(text))


def test_t70_anchor_and_lock_must_be_of_one_stack():
    # ревью T-70 MEDIUM-2: якорь одной стопки и замок другой — не пункт P0
    extra = "якорь `fb33-stack-anchor-s24` не трогать; замок `test_fb33_s26_p0`"
    text = _po_plan("`locale/*/LC_MESSAGES/django.po`", extra)
    assert _mod().po_anchor_errors(text, _mod().parse(text))


def test_t70_a_neighbours_anchor_does_not_count_for_this_stack():
    extra = "блок `fb33-stack-anchor-s24` и `test_fb33_s24_p0` не трогать"
    text = _po_plan("`locale/*/LC_MESSAGES/django.po`", extra)
    assert _mod().po_anchor_errors(text, _mod().parse(text)) == []  # номер стопки неизвестен
    assert _mod().po_anchor_errors(text, _mod().parse(text), stack=26)
    ok = extra + "; P0 — `fb33-stack-anchor-s26`, `test_fb33_s26_p0`"
    text = _po_plan("`locale/*/LC_MESSAGES/django.po`", ok)
    assert _mod().po_anchor_errors(text, _mod().parse(text), stack=26) == []


def test_t70_stack_number_is_read_from_the_plan_name():
    assert _mod().stack_number("docs/fb33-stack26-plan-2026-12-15.md") == 26
    assert _mod().stack_number("docs/fb33-m6-plan-2026-11-27.md") is None


def test_t70_locale_dir_without_po_counts_as_po():
    text = _po_plan("`locale/de/LC_MESSAGES/`")
    assert _mod().po_anchor_errors(text, _mod().parse(text))


def test_s32f_json_debt_base_under_locale_needs_no_anchor():
    """FB-33 32f: `locale/*.json` — не каталог переводов, строк в `.po` срез не добавляет."""
    text = _po_plan("`locale/i18n-untranslated-baseline.json`")
    assert _mod().po_anchor_errors(text, _mod().parse(text)) == []


def test_s32f_everything_else_under_locale_still_needs_the_anchor():
    """Неизвестное — в строгую сторону: каталог, шаблон, `.po`, `.mo`, JSON рядом с `.po`."""
    base = "`locale/i18n-untranslated-baseline.json`"
    for path in (
        "locale/",
        "locale/de/",
        "locale/*",
        "locale/*/LC_MESSAGES/django.po",
        "locale/de/LC_MESSAGES/django.mo",
        "locale/de/LC_MESSAGES/extra.json",
        "locale/neu.txt",
    ):
        for text in (_po_plan(f"`{path}`"), _po_plan(f"{base}, `{path}`")):
            assert _mod().po_anchor_errors(text, _mod().parse(text)), path


def test_t70_main_reports_the_missing_anchor(tmp_path, capsys, monkeypatch):
    import sys

    plan = tmp_path / "plan.md"
    plan.write_text(_po_plan("`locale/*/LC_MESSAGES/django.po`"), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["plan_check.py", str(plan)])
    mod = _mod()
    monkeypatch.setattr(mod, "check", lambda slices, exists=None: [])
    assert mod.main() == 1
    assert "fb33-stack-anchor-s" in capsys.readouterr().out

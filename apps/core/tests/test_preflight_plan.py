"""Замок выбора проверок `scripts/preflight.py` (T-13.1, 2026-11-21).

Финальный гейт перед пушем жил абзацем в CLAUDE.md §5 и выполнялся по памяти — отсюда красные
CI 1116/1121/1122/1145. Теперь набор проверок выбирает чистая функция `plan(files)` по списку
изменённых путей; тест закрепляет таблицу «путь → проверки», чтобы правило нельзя было
молча потерять.
"""

import ast
import importlib.util
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]


def _mod():
    spec = importlib.util.spec_from_file_location("preflight", ROOT / "scripts" / "preflight.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _plan(
    *files,
    importers=lambda module: set(),
    tests_of=lambda script: set(),
    goldens=lambda: set(),
):
    return _mod().plan(list(files), importers=importers, tests_of=tests_of, goldens=goldens)


def test_ruff_runs_always_and_on_whole_tree():
    p = _plan("docs/build-log.md")
    assert "ruff_check" in p.steps and "ruff_format" in p.steps


def test_docs_only_change_runs_doc_locks_not_app_tests():
    p = _plan("docs/pitfalls.md")
    # T-14.1: правка документа проверяет и карту работ — порядок и статус стопок живут в docs/.
    assert p.pytest_targets == [
        "apps/core/tests/test_claude_md_budget.py",
        "apps/core/tests/test_work_map.py",
    ]
    assert "css" not in p.steps and "i18n" not in p.steps


def test_app_python_change_tests_that_app_and_runs_i18n():
    p = _plan("apps/orders/views.py")
    assert "apps/orders" in p.pytest_targets
    assert "i18n" in p.steps
    assert not p.create_db


def test_core_change_also_tests_tenants():
    # Урок CI 1145: секции главной рендерят карточки через стабы контракта SellableEntity.
    p = _plan("apps/core/sellable.py")
    assert "apps/core" in p.pytest_targets and "apps/tenants" in p.pytest_targets


def test_template_change_runs_css_comments_and_i18n():
    p = _plan("templates/orders/cart.html")
    assert {"css", "i18n"} <= set(p.steps)
    assert "apps/orders" in p.pytest_targets
    wide = _plan("templates/zzz/cart.html").pytest_targets  # ядро и главная целиком
    assert {"apps/core", "apps/tenants"} <= set(wide)
    for lock in ("test_template_comments", "test_template_tag_balance", "test_a11y_templates"):
        assert f"apps/core/tests/{lock}.py" in p.pytest_targets, lock
    assert "apps/tenants/tests/test_template_sweep.py" in p.pytest_targets


def test_app_level_template_counts_as_template():
    p = _plan("apps/catalog/templates/catalog/x.html")
    assert "css" in p.steps and "apps/catalog" in p.pytest_targets


def test_shared_template_without_own_app_tests_core_and_tenants():
    p = _plan("templates/storefront/home.html")
    assert {"apps/core", "apps/tenants"} <= set(p.pytest_targets)


def test_tailwind_sources_trigger_css_check():
    for path in ("tailwind.config.js", "static/src/app.css", "package.json"):
        assert "css" in _plan(path).steps, path


def test_migration_forces_fresh_test_db():
    p = _plan("apps/stays/migrations/0050_x.py")
    assert p.create_db and "apps/stays" in p.pytest_targets


def test_claude_md_and_rules_and_skills_run_their_locks():
    assert "apps/core/tests/test_claude_md_budget.py" in _plan("CLAUDE.md").pytest_targets
    assert (
        "apps/core/tests/test_claude_rules_budget.py"
        in _plan(".claude/rules/project-overrides.md").pytest_targets
    )
    assert (
        "apps/core/tests/test_project_skills.py"
        in _plan(".claude/skills/sa-increment/SKILL.md").pytest_targets
    )


def test_script_change_runs_the_tests_that_mention_it():
    # Тесты скриптов лежат в приложениях — настоящий поиск по имени файла.
    mod = _mod()
    assert (
        "apps/core/tests/test_preflight_plan.py"
        in mod.plan(["scripts/preflight.py"]).pytest_targets
    )
    p = _plan("scripts/x.py", tests_of=lambda script: {"apps/booking/tests/test_x.py"})
    assert "apps/booking/tests/test_x.py" in p.pytest_targets


def test_core_module_change_tests_the_apps_that_import_it():
    # Ревью плана: правка ядра роняла третью группу CI при зелёном местном прогоне.
    p = _plan("apps/core/form_spec.py", importers=lambda module: {f"apps/uses_{module}"})
    assert "apps/uses_form_spec" in p.pytest_targets
    real = _mod().plan(["apps/core/form_spec.py"]).pytest_targets
    assert "apps/orders" in real, real


def test_core_test_or_template_change_does_not_fan_out():
    p = _plan("apps/core/tests/test_x.py", importers=lambda module: {"apps/everything"})
    assert "apps/everything" not in p.pytest_targets


def test_dependency_files_check_the_lock():
    assert "lock" in _plan("pyproject.toml").steps and "lock" in _plan("uv.lock").steps
    assert "lock" not in _plan("apps/orders/views.py").steps


def test_translation_catalog_change_runs_i18n():
    assert "i18n" in _plan("locale/ru/LC_MESSAGES/django.po").steps


def test_whole_app_target_swallows_single_files_of_that_app():
    p = _plan("apps/core/fsm.py", "templates/core/x.html", "CLAUDE.md")
    assert "apps/core" in p.pytest_targets
    assert not [t for t in p.pytest_targets if t.startswith("apps/core/")]


def test_pytest_command_never_uses_x_and_skips_the_hanging_module():
    mod = _mod()
    cmd = mod.pytest_command(mod.plan(["apps/billing/models.py"]))
    assert "-x" not in cmd
    assert "--ignore=apps/billing/tests/test_tasks.py" in cmd
    assert "--reuse-db" in cmd and "--create-db" not in cmd
    assert "--create-db" in mod.pytest_command(mod.plan(["apps/billing/migrations/0009_x.py"]))


def test_every_lock_file_named_by_the_plan_exists_or_is_scheduled():
    mod = _mod()
    for path in mod.LOCKS.values():
        assert (ROOT / path).exists(), f"preflight называет несуществующий замок {path}"


# --- T-13.9 (2026-11-23): находки «правило было, не сработало» стопок 8–10 → механизм ----------


def test_template_change_runs_every_golden_suite_of_every_app():
    # Журнал находок, трижды за стопки 8–10 (M3-9c ×2, M5b-2) и красный CI 4445: правка шаблона
    # задевала наборы эталонов вне списка плана, срез гонял их выборочно. Текст в скилле не помог.
    extra = {"apps/promotions/tests/test_fb31p3_golden.py", "apps/orders/tests/test_x_golden.py"}
    p = _plan("templates/storefront/_card.html", goldens=lambda: extra)
    assert extra <= set(p.pytest_targets)
    assert not (extra & set(_plan("apps/orders/views.py", goldens=lambda: extra).pytest_targets))


def test_real_golden_suites_are_found_across_apps():
    found = _mod().golden_tests()
    apps = {path.split("/")[1] for path in found}
    assert {"core", "tenants", "promotions"} <= apps, apps
    assert all(path.endswith(".py") and "/tests/" in path for path in found)


def test_storefront_layout_change_reminds_about_the_owner_walk():
    # Находка «после мержа» стопки 8: мелкие цели нашёл обход владельца, который до мержа не гоняли.
    notes = " ".join(_plan("templates/storefront/home.html").notes)
    assert "fb33_m3_9_owner_stand.py" in notes
    assert "owner_stand" not in " ".join(_plan("apps/orders/views.py").notes)


def test_parallel_pytest_guard_looks_only_at_the_same_test_database():
    # Находка стопки 9: гейт отказывал при ЛЮБОМ чужом pytest, даже на другой `DB_NAME` —
    # параллельные срезы в worktree гоняли pytest вручную, мимо гейта.
    mod = _mod()
    procs = [("101", "platform", "pytest apps/core"), ("102", "platform_m5c", "pytest apps/orders")]
    assert mod.same_db_pytest(procs, "platform") == "pytest apps/core"
    assert mod.same_db_pytest(procs, "platform_m5d") == ""
    assert (
        mod.same_db_pytest([("7", "", "pytest x")], "platform") == "pytest x"
    )  # без DB_NAME — общая


# --- T-16 (2026-11-24): исполнитель среза не ждёт долгих тестов — полный прогон идёт в CI --------


def test_slice_mode_runs_only_fast_checks_and_own_tests():
    # Запись расхода стопки 13: 47 % счёта — перезапись контекста агентов, ждавших тесты дольше
    # пяти минут (кэш агента живёт 5 минут). Исполнитель гоняет быстрое, полное — GitHub.
    mod = _mod()
    p = mod.slice_plan(
        [
            "apps/core/form_spec.py",
            "apps/core/tests/test_fb33_x.py",
            "apps/orders/tests/test_new.py",
            "templates/tenant/_bw_x.html",
        ],
        exists=lambda path: True,
    )
    assert p.steps[:3] == ["ruff_check", "ruff_format", "i18n"] and "css" not in p.steps
    assert "apps/core/tests/test_fb33_x.py" in p.pytest_targets
    assert "apps/orders/tests/test_new.py" in p.pytest_targets
    assert "apps/core/tests/test_template_comments.py" in p.pytest_targets
    assert not [t for t in p.pytest_targets if t.count("/") == 1], "целые приложения — это CI"
    assert not [t for t in p.pytest_targets if "golden" in t], "эталоны — это CI"
    assert any("CI" in n for n in p.notes)


def test_slice_mode_without_own_tests_says_so():
    mod = _mod()
    p = mod.slice_plan(["apps/core/form_spec.py"])
    # T-19.5: правка кода зовёт сканеры исходников, но это не «свои тесты» среза
    # FB-33 30b: узел сканера поглощается целым файлом в наборе (`_dedupe_nodes`) — покрыт и так
    covered = {
        t.split("::", 1)[0] if t.split("::", 1)[0] in p.pytest_targets else t
        for t in mod.SOURCE_SCANNERS
    }
    assert mod.SOURCE_SCANNERS and covered <= set(p.pytest_targets)
    assert any("своих тестов" in n for n in p.notes), "срез без тестов — это видно, а не «чисто»"


def test_slice_mode_ignores_deleted_tests(tmp_path):
    p = _mod().slice_plan(["apps/core/tests/test_gone_zz.py"])
    assert "apps/core/tests/test_gone_zz.py" not in p.pytest_targets


def test_slice_mode_runs_test_convention_locks_when_tests_change():
    # FB-33 стопка 14 (E5): срез добавил `@override_settings` рядом с фикстурой `settings`;
    # замок `test_settings_fixture_guard` был, но `--slice` его не гонял — красный лишь в полном
    # прогоне верхушки. Статические замки тестов (без БД, секунды) — в наборе среза.
    mod = _mod()
    p = mod.slice_plan(["apps/core/tests/test_fb33_x.py"], exists=lambda path: True)
    for key in mod.FAST_TEST_LOCKS:
        assert mod.LOCKS[key] in p.pytest_targets
    assert "apps/core/tests/test_settings_fixture_guard.py" in p.pytest_targets
    p = mod.slice_plan(["apps/core/form_spec.py"])
    assert "apps/core/tests/test_settings_fixture_guard.py" not in p.pytest_targets
    assert any("своих тестов" in n for n in p.notes), "замок конвенций — не «свой тест»"


# --- T-19 (2026-11-26): срез гоняет тесты изменённых файлов, а не только изменённые тесты ------


def test_slice_takes_tests_of_changed_files_from_the_code_map():
    # Стопка 15: 4 красных CI из 9 — тест существовал, но срез его не менял и `--slice` не взял.
    mod = _mod()
    related = lambda files: {  # noqa: E731
        "apps/core/home_texts.py": {"apps/core/tests/test_home_texts.py"},
        "apps/core/views.py": {f"apps/core/tests/test_{n}.py" for n in range(200)},
    }
    p = mod.slice_plan(["apps/core/home_texts.py", "apps/core/views.py"], related=related)
    assert "pytest" in p.steps and "apps/core/tests/test_home_texts.py" in p.pytest_targets
    # файл, у которого тестов больше потолка, срез не гоняет — и говорит об этом, а не молчит
    assert "apps/core/tests/test_0.py" not in p.pytest_targets
    assert any("apps/core/views.py" in n and "200" in n for n in p.notes)


def test_slice_without_the_code_map_keeps_the_old_set():
    mod = _mod()
    # T-49: `form_spec.py` — источник окна блока и тянет эталоны окна; здесь файл не из окна.
    assert mod.slice_plan(["apps/core/money.py"]).pytest_targets == sorted(mod.SOURCE_SCANNERS)


def test_related_tests_follow_a_template_to_the_tests_of_code_that_names_it():
    mod = _mod()
    index = {
        "templates/storefront/x.html": {"__strings__": {"apps/catalog/views_x.py"}},
    }
    tests = {
        "templates/storefront/x.html": set(),
        "apps/catalog/views_x.py": {"apps/catalog/tests/test_views_x.py"},
    }
    got = mod.related_tests(
        ["templates/storefront/x.html", "docs/a.md", "apps/core/tests/test_a.py"],
        tests_of=lambda path: tests.get(path, set()),
        named_by=lambda path: sorted(index.get(path, {}).get("__strings__", ())),
    )
    assert got == {"templates/storefront/x.html": {"apps/catalog/tests/test_views_x.py"}}


# --- T-19.5 (2026-11-29, срез «стенды»): сканеры исходников и импортёры тест-модулей -----------
# FB-33 стопка 18: `--slice` не взял сканеры (не импортируют и не называют файл) — 3 красных CI
# M6a2; не взял `test_s15_m5e3_own_category.py`, который берёт помощников из изменённого
# `test_fb33_e2_studio_links.py`, — красный CI верхушки; файлы > 40 тестов пропускал молча.


def test_slice_takes_source_scanners_on_any_app_code_change():
    mod = _mod()
    p = mod.slice_plan(["apps/core/object_structure.py"])
    for node in (
        "apps/core/tests/test_cabinet_review_fixes.py::test_no_gettext_aliases_in_sources",
        "apps/core/tests/test_fb33_m5b_page_row.py::test_rule_lives_only_in_site_schema",
    ):
        assert node in p.pytest_targets, node
    assert "pytest" in p.steps
    assert any("своих тестов" in n for n in p.notes), "сканер — не «свой тест»"
    # реестр живой: каждый узел — существующая функция существующего файла
    for node in mod.SOURCE_SCANNERS:
        path, _, func = node.partition("::")
        assert f"def {func}(" in (ROOT / path).read_text(encoding="utf-8"), node
    assert mod.slice_plan(["docs/a.md"]).pytest_targets == [], "документы сканеры не зовут"


def test_slice_takes_test_modules_that_import_a_changed_test_module():
    p = _mod().slice_plan(["apps/core/tests/test_fb33_e2_studio_links.py"])
    assert "apps/core/tests/test_s15_m5e3_own_category.py" in p.pytest_targets


def test_slice_prints_what_it_did_not_run_and_takes_the_namesake_test():
    mod = _mod()
    big = {f"apps/tenants/tests/test_{n}.py" for n in range(mod.SLICE_FILE_CAP + 10)}
    big.add("apps/tenants/tests/test_siteconfig.py")
    p = mod.slice_plan(["apps/tenants/siteconfig.py"], related=lambda files: {files[0]: big})
    assert (
        f"не гонялось: apps/tenants/siteconfig.py ({len(big)} тестов) — проверит CI" in p.notes
    ), p.notes
    assert "apps/tenants/tests/test_siteconfig.py" in p.pytest_targets
    assert "apps/tenants/tests/test_0.py" not in p.pytest_targets


# --- T-19.5, правки ревью (django-reviewer, 2026-11-29) ------------------------------------------
_ENUM = re.compile(r"\.(rglob|glob|iterdir)\(|os\.walk\(")
_READ = re.compile(r"read_text\(|\bopen\(|ast\.parse\(|read_bytes\(")
_PY = re.compile(r"""["'][^"']*\.py["']""")


def _scanner_candidates():
    """Тесты, которые перечисляют файлы и читают их, с целью `*.py`: функция теста вместе с
    помощниками и константами модуля, которые она называет (транзитивно)."""
    for path in sorted(ROOT.glob("apps/*/tests/**/test_*.py")):
        src = path.read_text(encoding="utf-8")
        if not _ENUM.search(src):
            continue
        parts = {}
        for node in ast.parse(src).body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                parts[node.name] = ast.get_source_segment(src, node)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        parts[target.id] = ast.get_source_segment(src, node)
        for name, body in parts.items():
            if not name.startswith("test_") or not body.startswith(("def", "async")):
                continue
            whole, seen = body, {name}
            while more := [
                k for k in parts if k not in seen and re.search(rf"\b{re.escape(k)}\b", whole)
            ]:
                seen.update(more)
                whole += "".join(parts[k] for k in more)
            if _ENUM.search(whole) and _READ.search(whole) and _PY.search(whole):
                yield f"{path.relative_to(ROOT)}::{name}"


def test_source_scanner_registry_is_complete():
    # Ревью среза «стенды»: девять сканеров вне реестра — их срез снова бы не взял.
    mod = _mod()
    found = set(_scanner_candidates())
    assert len(found) > 40, "детектор ослеп"
    missing = sorted(found - set(mod.SOURCE_SCANNERS) - set(mod.NOT_SCANNERS))
    assert not missing, "сканер — в SOURCE_SCANNERS, иначе в NOT_SCANNERS с причиной: " + str(
        missing
    )
    assert all(why.strip() for why in mod.NOT_SCANNERS.values())
    assert not set(mod.SOURCE_SCANNERS) & set(mod.NOT_SCANNERS)
    for node in [*mod.SOURCE_SCANNERS, *mod.NOT_SCANNERS]:
        path, _, func = node.partition("::")
        assert f"def {func}(" in (ROOT / path).read_text(encoding="utf-8"), node


@pytest.mark.parametrize(
    "line, hit",
    [
        ("from apps.core.tests.test_x import _a, _b", True),
        ("    from apps.core.tests.test_x import _a", True),
        ("from .test_x import _a", True),
        ("from apps.core.tests import test_x as g4", True),
        ("    from apps.core.tests import test_y, test_x as p3", True),
        ("from . import test_x", True),
        ("import apps.core.tests.test_x", True),
        ("from apps.core.tests.test_x_more import _a", False),
        ("from apps.core.tests import test_xy", False),
        ("from apps.orders.tests.test_x import _a", False),
        ("x = test_x", False),
    ],
)
def test_importing_tests_reads_every_import_form(line, hit):
    assert _mod().imports_module(line, "apps.core.tests.test_x") is hit


def test_namesake_is_taken_only_if_it_exists():
    mod = _mod()
    big = {f"apps/tenants/tests/test_{n}.py" for n in range(mod.SLICE_FILE_CAP + 10)} | {
        "apps/tenants/tests/test_siteconfig.py"
    }
    p = mod.slice_plan(
        ["apps/tenants/siteconfig.py"],
        exists=lambda path: path != "apps/tenants/tests/test_siteconfig.py",
        related=lambda files: {files[0]: big},
    )
    assert "apps/tenants/tests/test_siteconfig.py" not in p.pytest_targets


def test_slice_with_scanners_runs_in_parallel_small_set_in_one_process():
    mod = _mod()
    big = mod.slice_plan(["apps/core/form_spec.py"])
    assert mod.slice_jobs(big, 4) == 4
    assert mod.slice_jobs(mod.Plan([], ["apps/core/tests/test_a.py"], False, []), 4) == 0


# --- T-38 (2026-12-05): находки стопки 20 — сторож связей приложений и тесты «горячего» модуля ----


def test_slice_takes_the_cross_app_guard_on_any_app_code_change():
    # Стопка 20: три красных CI (D4, S3) — новый импорт между приложениями ловил только полный прогон.
    mod = _mod()
    node = "apps/core/tests/test_codemap.py::test_no_new_mutual_dependencies_between_apps"
    assert node in mod.slice_plan(["apps/crm/services.py"]).pytest_targets
    assert node not in mod.slice_plan(["docs/a.md"]).pytest_targets


def test_slice_runs_tests_of_a_hot_core_module():
    # Стопка 20, S1: у `apps/core/site_schema.py` 140 тест-файлов — при потолке 40 срез их не гонял и
    # два прогона CI покраснели на старом тесте. Замер: 140 файлов в 4 процесса — 2 мин 52 с.
    mod = _mod()
    hot = {f"apps/core/tests/test_{n}.py" for n in range(140)}
    p = mod.slice_plan(["apps/core/site_schema.py"], related=lambda files: {files[0]: hot})
    assert hot <= set(p.pytest_targets)
    assert not any("не гонялось" in n for n in p.notes), p.notes


# --- T-49: тихий вывод `--slice` и эталоны окон в наборе среза ---------------------------------

WINDOW_FAILED_IN_23_6 = {
    "apps/core/tests/test_fb33_m35c_before.py",
    "apps/core/tests/test_fb33_m3_2_nojs.py",
}


def test_slice_takes_window_goldens_when_a_window_source_is_changed():
    """FB-33 стопка 23, сессия 23-6: срез 23e правил `window_parts.py` и `_bw_*.html`, `--slice`
    эталоны окна не взял — два красных CI подряд на `confirmation|summary`."""
    mod = _mod()
    goldens = {"apps/core/tests/test_window_golden_zz.py"}
    for source in ("apps/core/window_parts.py", "templates/tenant/_bw_faq.html"):
        p = mod.slice_plan([source], window_goldens=lambda: goldens)
        assert goldens <= set(p.pytest_targets), source
        assert "pytest" in p.steps


def test_slice_leaves_window_goldens_to_ci_when_window_is_untouched():
    mod = _mod()
    goldens = {"apps/core/tests/test_window_golden_zz.py"}
    for source in ("apps/core/money.py", "templates/storefront/home.html", "docs/build-log.md"):
        p = mod.slice_plan([source], window_goldens=lambda: goldens)
        assert not goldens & set(p.pytest_targets), source


def test_window_goldens_cover_the_tests_that_failed_in_session_23_6():
    found = _mod().window_goldens()
    assert WINDOW_FAILED_IN_23_6 <= found
    assert "apps/core/tests/test_fb33_m3_window_before.py" in found
    assert all((ROOT / t).is_file() for t in found)


def test_window_sources_exist():
    """Имя в списке источников окна, которого нет в дереве, — список отстал от кода."""
    mod = _mod()
    for source in mod.WINDOW_SOURCES:
        hits = list(ROOT.glob(source + "*"))
        assert hits, source


PYTEST_FAIL_OUTPUT = (
    "bringing up nodes...\n"
    + "." * 72
    + " [ 10%]\n"
    + "=========================== short test summary info ============================\n"
    + "".join(
        f"FAILED apps/core/tests/test_x.py::test_{i} - " + "y" * 900 + "\n" for i in range(50)
    )
    + "ERROR apps/core/tests/test_y.py::test_setup - boom\n"
    + "======= 50 failed, 618 passed, 30 warnings, 1 error in 97.17s (0:01:37) =======\n"
)


def test_failure_excerpt_keeps_only_failed_lines_and_clips_them():
    mod = _mod()
    lines = mod.failure_excerpt("pytest", PYTEST_FAIL_OUTPUT)
    assert lines[0].startswith("FAILED apps/core/tests/test_x.py::test_0")
    assert len(lines) <= mod.FAIL_LINES_MAX + 1
    assert all(len(line) <= mod.LINE_MAX for line in lines)
    assert "ещё 21" in lines[-1]  # 51 строка, показано 30 — остаток назван числом, не молча
    assert not any("bringing up" in line or "....." in line for line in lines)
    assert sum(len(line) for line in lines) < 7000


def test_failure_excerpt_of_a_non_pytest_step_is_a_short_tail():
    mod = _mod()
    out = "\n".join(f"apps/x.py:{i}:1: E501 line too long " + "z" * 500 for i in range(400))
    lines = mod.failure_excerpt("ruff_check", out)
    assert 0 < len(lines) <= mod.TAIL_LINES
    assert lines[-1].startswith("apps/x.py:399:")
    assert all(len(line) <= mod.LINE_MAX for line in lines)


def test_pytest_summary_is_the_last_counts_line():
    mod = _mod()
    assert mod.pytest_summary(PYTEST_FAIL_OUTPUT) == (
        "50 failed, 618 passed, 30 warnings, 1 error in 97.17s (0:01:37)"
    )
    assert mod.pytest_summary("ничего похожего\n") == ""


def test_quiet_run_prints_nothing_and_writes_the_whole_output_to_the_log(tmp_path, capfd):
    mod = _mod()
    log = tmp_path / "preflight.log"
    cmd = [mod.sys.executable, "-c", "import sys; print('x' * 5000); sys.exit(3)"]
    ok, out = mod._run_quiet(cmd, log)
    shown = capfd.readouterr()
    assert ok is False and "x" * 5000 in out
    assert shown.out == "" and shown.err == ""
    assert "x" * 5000 in log.read_text() and "-c" in log.read_text()


def test_slice_header_does_not_list_every_target():
    """Набор среза — сотня целей, из них 78 сканеров: 8,5 КБ на каждый запуск (замер 2026-12-11)."""
    mod = _mod()
    p = mod.Plan(
        ["ruff_check", "ruff_format", "pytest"],
        sorted({*mod.SOURCE_SCANNERS, *(f"apps/core/tests/test_own_{i}.py" for i in range(25))}),
        False,
        [],
    )
    run = "\n".join(mod.header_lines(9, "origin/main", p, brief=True, listing=False))
    assert len(run) < 400 and "test_own_3.py" not in run
    assert str(len(p.pytest_targets)) in run
    listing = "\n".join(mod.header_lines(9, "origin/main", p, brief=True, listing=True))
    assert "test_own_3.py" in listing and len(mod.SOURCE_SCANNERS) > 50
    assert mod.SOURCE_SCANNERS[0] not in listing and str(len(mod.SOURCE_SCANNERS)) in listing
    full = "\n".join(mod.header_lines(9, "origin/main", p, brief=False, listing=True))
    assert mod.SOURCE_SCANNERS[0] in full  # полный гейт и `--verbose` — как раньше


# --- T-53: сверка переводов получает файлы ветки, а не только незакоммиченные ----------------------


def test_i18n_sources_are_the_changed_code_and_templates_of_the_branch():
    """`i18n_quickcheck.py` без аргументов смотрит `git diff HEAD`: после коммита — «изменённых
    исходников нет», и гейт перед пушем сверял пустоту."""
    mod = _mod()
    files = [
        "apps/core/window_parts.py",
        "templates/tenant/_bw_list.html",
        "apps/core/tests/test_x.py",
        "apps/core/migrations/0001_initial.py",
        "apps/core/gone.py",
        "docs/build-log.md",
        "locale/de/LC_MESSAGES/django.po",
        "static/js/aufbau.js",
    ]
    assert mod.i18n_sources(files, exists=lambda path: path != "apps/core/gone.py") == [
        "apps/core/window_parts.py",
        "templates/tenant/_bw_list.html",
    ]


def test_slice_po_change_runs_every_stack_po_block_lock():
    # FB-33 25-B: строка стопки 25 легла в блок якоря s24 — красный CI `0148eb5` (второй раз после
    # `d69b0c1`): `--slice` на правке `.po` не брал замки блоков стопок. Берёт все, не только свой.
    mod = _mod()
    p = mod.slice_plan(["locale/de/LC_MESSAGES/django.po"])
    locks = mod.stack_po_locks()
    assert "apps/core/tests/test_fb33_s24_p0.py" in locks
    assert "apps/core/tests/test_fb33_s25_p0.py" in locks
    assert set(locks) <= set(p.pytest_targets) and "pytest" in p.steps
    assert not set(locks) & set(mod.slice_plan(["docs/a.md"]).pytest_targets)


# --- FB-33 30b (A4): рендер-сторожа nonce/CSP — в срез при правке витрины и CSP -------------------
# Стопка 28/29: правка `templates/storefront/**` и middleware CSP — срез сторожей nonce не брал,
# красный — только на CI. §7.1 п. 1: тест вне `apps/` (`docs/**/tests/test_*.py`, куда над потолком
# разрешён `Write`) срез не исполняет.


@pytest.mark.parametrize(
    "path",
    [
        "templates/storefront/_base.html",
        "templates/storefront/partials/_x.html",
        "templates/tenant/_base_dashboard.html",
        "apps/core/middleware.py",
        "apps/core/pagecache.py",
    ],
)
def test_s30b_nonce_sources_take_every_nonce_guard(path):
    mod = _mod()
    targets = set(mod.slice_plan([path], exists=lambda p: True).pytest_targets)
    missing = set(mod.NONCE_GUARDS) - targets
    assert not missing, (path, missing)


def test_s30b_unrelated_change_does_not_take_nonce_guards():
    mod = _mod()
    targets = set(mod.slice_plan(["apps/crm/services.py"]).pytest_targets)
    assert not (set(mod.NONCE_GUARDS) - set(mod.SOURCE_SCANNERS)) & targets


def test_s30b_nonce_guard_file_swallows_its_scanner_nodes():
    mod = _mod()
    targets = mod.slice_plan(["apps/core/middleware.py"]).pytest_targets
    files = {t for t in targets if "::" not in t}
    doubled = [t for t in targets if "::" in t and t.split("::")[0] in files]
    assert not doubled, doubled


def _nonce_test_files():
    for path in sorted(ROOT.glob("apps/*/tests/test_*.py")):
        if re.search(r"nonce", path.read_text(encoding="utf-8"), re.I):
            yield str(path.relative_to(ROOT))


def test_s30b_nonce_guard_registry_is_complete():
    mod = _mod()
    found = set(_nonce_test_files())
    assert len(found) > 8, "детектор ослеп"
    assert all("::" not in g for g in mod.NONCE_GUARDS), "реестр — по файлу (§7.1 п. 15)"
    missing = sorted(found - set(mod.NONCE_GUARDS) - set(mod.NOT_NONCE_GUARDS))
    assert not missing, (
        "файл с nonce — в NONCE_GUARDS, иначе в NOT_NONCE_GUARDS с причиной: " + str(missing)
    )
    assert not set(mod.NONCE_GUARDS) & set(mod.NOT_NONCE_GUARDS)
    assert all(why.strip() for why in mod.NOT_NONCE_GUARDS.values())
    stale = sorted((set(mod.NONCE_GUARDS) | set(mod.NOT_NONCE_GUARDS)) - found)
    assert not stale, "в реестре файл без nonce или несуществующий: " + str(stale)


@pytest.mark.parametrize(
    "path", ["docs/x/tests/test_a.py", "scripts/tests/test_b.py", "static/tests/test_c.py"]
)
def test_s30b_slice_runs_tests_only_under_apps(path):
    targets = _mod().slice_plan([path], exists=lambda p: True).pytest_targets
    assert not [t for t in targets if not t.startswith("apps/")], targets


def test_css_source_change_runs_the_tests_that_read_it():
    """FB-34.50.7: блок стилей лёг после блока пользовательских страниц — поймал только CI."""
    guard = "apps/core/tests/test_m21_10_text_pages_hub.py"
    assert guard in _plan("static/src/app.css").pytest_targets
    assert guard in _mod().slice_plan(["static/src/app.css"]).pytest_targets
    assert guard not in _mod().slice_plan(["templates/storefront/x.html"]).pytest_targets

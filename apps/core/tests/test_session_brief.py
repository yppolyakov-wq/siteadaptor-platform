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
    # новая сессия стартует с ветки стопки: в ветке одного среза-предшественника нет остальных
    # срезов и правок ревью (первая редакция скрипта послала срез M6b1b на ветку M6b2 без M6b1a)
    assert "git fetch origin claude/stack-18" in text and "merge --ff-only" in text
    assert "claude/m6-a" not in text
    assert "PREFLIGHT_BASE=origin/claude/stack-18" in text
    assert "зависит от M6a" in text and "влиты в эту ветку" in text


def test_first_slice_has_no_dependency_note():
    assert "зависит от" not in _brief("M6a")


def test_brief_picks_reviewers_and_skills_by_the_files_of_the_slice():
    m = _mod()
    assert m.reviewers(["apps/catalog/models.py", "apps/catalog/migrations/0047_x.py"]) == [
        "django-reviewer",
        "database-reviewer",
    ]
    assert "security-reviewer" in m.reviewers(["apps/core/view_perms.py"])
    assert "a11y-architect" in m.reviewers(["templates/tenant/_bw_tr.html"])
    assert "silent-failure-hunter" in m.reviewers(["apps/core/management/commands/move_x.py"])
    assert m.skills(["templates/tenant/_bw_tr.html", "static/js/aufbau.js"])[:3] == [
        "sa-increment",
        "sa-stack",
        "sa-block-editor",
    ]
    # T-63: простой бриф — без `sa-stack` (полный режим стопки ему не нужен)
    assert m.skills(["static/js/aufbau.js"], "simple")[:2] == ["sa-increment", "sa-block-editor"]
    assert "sa-stand" in m.skills(["static/js/aufbau.js"])
    text = _brief("M6c")
    assert "a11y-architect" in text and "sa-block-editor" in text and "Прогноз эталонов: 6" in text


def test_brief_carries_the_reminders_that_were_broken_in_session_18a():
    text = _brief("M6b")
    for needle in (
        "по каждому вопросу",  # ревьюер проходит свои разделы целиком, выборочный отчёт не принимать
        "ID среза — в тему каждого коммита",
        "сторож красный — стоп",
        "агент одной строкой",  # статус CI координатор сам не читает
        ".mo",  # свежий worktree без .mo — сотни красных эталонов
        "В `main` — только по моему «своди»",
    ):
        assert needle in text, needle
    # число вопросов чеклиста берётся из файла, а не вписано в текст
    assert f"всего вопросов {_mod().checklist_size()}" in text


def test_unknown_slice_and_parallel_wave_are_reported():
    m = _mod()
    assert "нет в таблице плана" in m.brief(PLAN, "ZZ", "18", "docs/x.md", "claude/s")
    # M6c и M6d стартуют после M6b и могут идти параллельно — их ведёт одна сессия
    assert "M6d" in _brief("M6c") and "одной сессией" in _brief("M6c")
    assert "одной сессией" not in _brief("M6b")


# --- T-23 (2026-11-30): перечитывание контекста — 52 % счёта сессии 18a ------------------------


def test_brief_carries_the_rules_that_cut_context_rereading():
    text = _brief("M6b")
    for needle in (
        "одним шагом",  # независимые вызовы вместе: каждый шаг оплачивает весь контекст заново
        "gh api",  # статус CI одной строкой, а не ответ в десятки килобайт
        "--jq",
        "file:line",  # агент-читатель возвращает выписку, а не вывод
        "шагов",  # таблица закрытия: агент · шагов · контекст в конце
        "контекст в конце",
    ):
        assert needle in text, needle
    # суждение младшей модели не отдаём — только то, что можно проверить
    assert "суждени" in text


# --- T-25 (2026-11-30): долго живущий агент и ревью всего диффа всеми вопросами -----------------


def test_brief_sets_the_step_cap_for_executors():
    text = _brief("M6b")
    assert "150 шагов" in text and "250 тыс." in text and "записк" in text
    assert "scripts/agent_steps.py" in text  # сессия сама видит своего самого дорогого агента


def test_brief_gives_each_reviewer_its_sections_of_the_checklist():
    m = _mod()
    # django-reviewer — весь список: находку на стыке областей ловит он
    assert m.review_sections("django-reviewer") == "все разделы"
    assert "К" in m.review_sections("database-reviewer") and "Л" in m.review_sections(
        "database-reviewer"
    )
    assert "Е" in m.review_sections("a11y-architect") and "Ж" not in m.review_sections(
        "a11y-architect"
    )
    assert "Ж" in m.review_sections("security-reviewer")
    # каждый названный раздел существует в чеклисте
    letters = set(m.checklist_letters())
    for reviewer in (
        "database-reviewer",
        "security-reviewer",
        "silent-failure-hunter",
        "a11y-architect",
    ):
        assert set(m.review_sections(reviewer).replace(",", " ").split()) <= letters, reviewer
    text = _brief("M6c")
    assert "`a11y-architect` — разделы" in text and "`django-reviewer` — все разделы" in text


def test_area_maps_are_found_without_the_core_index(tmp_path):
    """T-24.3: текст запуска называет карты областей — сначала карта, поиск — чего в ней нет."""
    docs = tmp_path / "docs"
    docs.mkdir()
    for name in ("codemap-core.md", "codemap-object-structure.md", "codemap-mutual-baseline.txt"):
        (docs / name).write_text("x", encoding="utf-8")
    assert _mod().area_maps(tmp_path) == ["docs/codemap-object-structure.md"]


def test_maps_for_names_only_maps_that_mention_the_slice_files(tmp_path):
    """T-30: исполнителю — карты, где названы его файлы, а не все восемь (карта — 12–15 тыс. токенов)."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "codemap-storefront.md").write_text("`apps/core/seo.py::build`", encoding="utf-8")
    (docs / "codemap-i18n.md").write_text("`apps/core/i18n_input.py`", encoding="utf-8")
    m = _mod()
    assert m.maps_for(["apps/core/seo.py"], tmp_path) == ["docs/codemap-storefront.md"]
    assert m.maps_for(["apps/nothing.py"], tmp_path) == []


def test_brief_points_to_sections_of_own_maps_and_to_the_new_mechanisms():
    text = _brief("M6b")
    assert "«За минуту»" in text and "«Ловушки»" in text and "целиком не читать" in text
    assert "docs/reading-map.md" in text and "agent_reads.py" in text
    assert "focus_kept" in text and "собирает сам `preflight`" in text


# --- T-35 (2026-12-04): модель по виду среза, карта — справка (замеры ab-skills-models) -----------

PLAN_MODEL = (
    "## 11. Срезы\n\n| Срез | Зависит от | Свои файлы | Общие файлы | Эталоны | Ветка | Модель |\n"
    "|---|---|---|---|---|---|---|\n"
    "| C1 | — | `apps/core/list_blocks.py` | — | 0 | | sonnet |\n"
    "| C2 | — | `apps/core/management/commands/move_x.py` | — | 0 | | sonnet |\n"
    "| C3 | — | `apps/core/refunds.py` | — | 0 | | |\n"
)


def test_heavy_recognises_data_money_and_rights():
    sb = _mod()
    assert sb.heavy(["apps/core/list_blocks.py", "templates/tenant/x.html"]) == []
    assert sb.heavy(["apps/core/structure_migration.py"]) == ["перенос данных"]
    assert sb.heavy(["apps/catalog/migrations/0047_x.py", "apps/core/fsm.py"]) == [
        "перенос данных",
        "деньги",
    ]
    assert sb.heavy(["apps/core/view_perms.py"]) == ["права"]


def test_heavy_slice_is_not_given_to_junior_model():
    sb = _mod()
    kw = {"stack": "20", "plan_path": "docs/x.md", "stack_branch": "claude/s20"}
    light = sb.brief(PLAN_MODEL, "C1", **kw)
    assert 'model: "sonnet"' in light and "по образцу" in light
    heavy = sb.brief(PLAN_MODEL, "C2", **kw)
    assert 'model: "sonnet"' not in heavy
    assert "перенос данных" in heavy and "младшей модели не отдавать" in heavy
    money = sb.brief(PLAN_MODEL, "C3", **kw)
    assert "деньги" in money and "младшей модели не отдавать" in money


def test_map_is_reference_after_impact_not_required_reading():
    text = _brief("M6b")
    assert "карта — справка" in text and "сначала `impact.py`" in text


def test_skill_names_the_model_rule():
    text = (ROOT / ".claude/skills/sa-stack/SKILL.md").read_text(encoding="utf-8")
    assert "T-35" in text and "младшей модели не отдавать" in text


# --- T-39 (2026-12-05): схема расхода — младшая на всех срезах «по образцу», ревью по весу среза ---


def test_heavy_slice_goes_to_the_most_senior_model_by_name():
    # Координатора владелец запускает на `opus`; срез с деньгами или переносом данных — на `fable`
    # (замер 2: у `fable` ни одной HIGH в четырёх прогонах, у `opus` одна).
    sb = _mod()
    kw = {"stack": "20", "plan_path": "docs/x.md", "stack_branch": "claude/s20"}
    heavy = sb.brief(PLAN_MODEL, "C2", **kw)
    assert 'model: "fable"' in heavy and "полное ревью" in heavy


def test_light_slice_gets_junior_executor_and_one_review_round():
    sb = _mod()
    kw = {"stack": "20", "plan_path": "docs/x.md", "stack_branch": "claude/s20"}
    plain = PLAN_MODEL.replace(
        "| C3 | — | `apps/core/refunds.py`", "| C3 | — | `apps/core/facets.py`"
    )
    light = sb.brief(
        plain, "C3", **kw
    )  # колонка «Модель» пуста, срез не задевает деньги, данные, права
    assert 'model: "sonnet"' in light and "один круг ревью" in light
    assert "один круг ревью" not in sb.brief(PLAN_MODEL, "C2", **kw)


# --- T-40 (2026-12-06): разбор сессии 20c — потолок, правки ревью, вопросы до кода ---------------


def test_brief_carries_the_rules_from_the_review_of_session_20c():
    sb = _mod()
    kw = {"stack": "21", "plan_path": "docs/x.md", "stack_branch": "claude/s21"}
    light = sb.brief(PLAN_MODEL, "C1", **kw)
    # правки MEDIUM и LOW простого среза — младшей моделью с красным замком; HIGH — старшей
    assert "правки MEDIUM и LOW" in light and "LOW можно в отложенное" in light
    # у `sonnet` шаги дёшевы: потолок только по контексту
    assert "только по контексту" in light
    # вопросы владельцу — до кода, а не в конце сессии (в 20c — восемь, два пункта не сделаны)
    assert "«не понял»" in light and "до кода" in light
    # отпечаток сторожа пересчитывает только координатор
    assert "GUARD_DIGEST" in light and "COORDINATOR_GUARD_OK" in light


# --- T-41 (2026-12-07): срез, который план отдал старшей модели, — не «по образцу» ---------------


def test_slice_the_plan_gave_to_a_senior_model_gets_full_review():
    # Стопка 21: срезы 21c (публичный POST) и 21i (бронь прошедшего события) — `fable` в колонке
    # «Модель», но по файлам `heavy` их не узнаёт; задание писало «механический» и один круг ревью.
    sb = _mod()
    kw = {"stack": "21", "plan_path": "docs/x.md", "stack_branch": "claude/s21"}
    plan = PLAN_MODEL.replace(
        "list_blocks.py` | — | 0 | | sonnet |", "list_blocks.py` | — | 0 | | fable |"
    )
    text = sb.brief(plan, "C1", **kw)
    assert 'model: "fable"' in text and "полное ревью" in text
    assert "по образцу" not in text and "один круг ревью" not in text
    assert "краевые" in text
    # младшая модель в колонке — как раньше
    assert "один круг ревью" in sb.brief(PLAN_MODEL, "C1", **kw)


# --- T-42 (2026-12-07): разбор сессии 21-1 — доступность до кода, заслоны вместо слов ------------


def test_slice_with_templates_gets_accessibility_list_before_code():
    # 21-1: четыре из пяти HIGH на трёх срезах — доступность (контраст, aria-current, подпись плитки).
    sb = _mod()
    kw = {"stack": "21", "plan_path": "docs/x.md", "stack_branch": "claude/s21"}
    ui = PLAN_MODEL.replace(
        "`apps/core/list_blocks.py`", "`templates/storefront/event_detail.html`"
    )
    text = sb.brief(ui, "C1", **kw)
    assert "Доступность — до кода" in text
    for word in ("контраст", "44", "aria-current", "подпись"):
        assert word in text
    assert "Доступность — до кода" not in sb.brief(PLAN_MODEL, "C1", **kw)


def test_brief_names_the_guards_against_bypass_and_wide_pytest():
    text = _brief("M6b")
    assert "--no-verify" in text and "agent-guard" in text


def test_brief_carries_the_rules_from_the_review_of_session_21_2():
    # T-43: потолок контекста — перехватчиком; отмена прогона — только ветка среза с новым коммитом.
    text = _brief("M6b")
    assert "с 250 тыс. агенту остаётся только git" in text
    assert "прогон ветки СРЕЗА" in text and "верхняя граница" in text


def test_brief_carries_the_rules_from_the_review_of_session_21_3():
    # T-44: счёт отказов — из журнала перехватчика, а не по памяти; ревьюеру — эталоны по каталогу;
    # замок до правки и «ложная находка» только после запуска.
    text = _brief("M6b")
    assert "agent-guard.py --report" in text
    assert "ревьюеру" in text and "каталог" in text
    assert "ложной" in text and "запуск" in text


# --- T-45: простой режим — одна сессия на opus сама пишет код ------------------------------------


def _simple(name, plan=PLAN, **kw):
    kw.setdefault("stack", "22")
    kw.setdefault("plan_path", "docs/x-plan.md")
    kw.setdefault("stack_branch", "claude/stack-22")
    return _mod().brief(plan, name, mode="simple", **kw)


def test_simple_mode_has_no_executors_and_one_review_round():
    # 21-3: 73 из 105 $ ушло на координатора; правила словами не срабатывали 2–3 сессии подряд
    text = _simple("M6c")
    assert "Простой режим" in text and "сама пишет код" in text
    assert "агента-исполнителя" not in text and 'model: "sonnet"' not in text
    assert "один круг ревью" in text and 'model: "opus"' in text
    assert "`a11y-architect`" in text  # ревьюеры — по файлам среза, как в полном режиме
    assert "Красные замки первым коммитом" in text and "preflight.py --slice" in text
    assert len(text) < len(_brief("M6c")) * 0.7  # короче полного задания


def test_simple_mode_keeps_only_the_mechanical_reminders():
    text = _simple("M6c")
    for kept in ("PREFLIGHT_BASE=origin/claude/stack-22", "ID среза", "GUARD_DIGEST", "своди"):
        assert kept in text, kept
    for dropped in ("agent_reads.py", "agent_steps.py", "150 шагов", "map_drift.py"):
        assert dropped not in text, dropped
    assert "Доступность — до кода" in text  # срез с вёрсткой
    assert "Доступность — до кода" not in _simple("M6d", plan=PLAN.replace("M6d | M6b", "M6d | —"))


def test_simple_mode_limits_the_session_and_asks_for_comparable_numbers():
    text = _simple("M6c")
    assert "2–3 среза" in text and "200 тыс." in text
    for word in ("режим", "$", "красных CI", "HIGH"):
        assert word in text, word
    assert "agent-guard.py --report" in text


def test_simple_mode_hands_a_heavy_slice_back_to_the_full_mode():
    # деньги, перенос данных, права — только полным режимом: исполнитель старшей модели, полное ревью
    text = _simple("M6a")
    assert text.startswith("Срез M6a — не для простого режима")
    assert "младшей модели не отдавать" in text and "Этому срезу — полное ревью" in text


def test_mode_is_a_command_line_option_and_full_is_the_default():
    sb = _mod()
    assert sb.brief(PLAN, "M6c", "22", "docs/x-plan.md", "claude/stack-22") == _brief(
        "M6c", stack="22", stack_branch="claude/stack-22"
    )
    src = (ROOT / "scripts" / "session_brief.py").read_text(encoding="utf-8")
    assert '"--mode"' in src and '"simple"' in src


def test_skill_names_the_two_modes():
    skill = (ROOT / ".claude" / "skills" / "sa-increment" / "SKILL.md").read_text(encoding="utf-8")
    assert "--mode simple" in skill and "T-45" in skill


def test_task_with_an_id_is_not_called_a_stack():
    # T-46.2: SE-5a.1 — не стопка FB-33; задание печатало «FB-33 стопка SE-5a.1» и команду
    # `stack_report.py --stack SE-5a.1`, которая падала на разборе аргумента
    for mode in ("full", "simple"):
        text = _brief("M6c", stack="SE-5a.1", mode=mode)
        assert text.startswith("SE-5a.1, срез M6c") and "FB-33 стопка SE-5a.1" not in text
        assert "шаг «SE-5a.1»" in text and "--stack SE-5a.1" in text
    assert _brief("M6c").startswith("FB-33 стопка 18, срез M6c")


# --- T-58 (2026-12-13): вход сессии и чтение кусками ---------------------------------------------


def test_handoff_pointer_names_the_last_section_with_its_lines(tmp_path):
    # «§1» вёл в 72 тыс. знаков состояния на 2026-12-02 — сессии читали его кусками `sed`
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "fb33-handoff-2026-11-24.md").write_text(
        "# H\n\n## 1. Старое\nа\nб\n## 2. Новое\nв\nг\n", encoding="utf-8"
    )
    text = _mod().handoff_pointer(tmp_path)
    assert "§2" in text and "строки 6–8" in text and "sed -n 6,8p" in text
    assert "§1" in text and "не читать" in text


def test_handoff_pointer_survives_a_missing_file(tmp_path):
    assert "последний раздел" in _mod().handoff_pointer(tmp_path)


def test_both_modes_send_to_the_last_handoff_section_not_to_section_one():
    for text in (_brief("M6b"), _simple("M6c")):
        assert "§1." not in text and "§1 —" in text and "не читать" in text


def test_simple_mode_says_how_to_read_without_sed_and_grep():
    text = _simple("M6c")
    for needle in ("impact.py", "codemap.py", "docs/reading-map.md", "300 строк", "tail -20"):
        assert needle in text, needle
    # прогноз эталонов — по `impact.py`, а не grep-ом по всем `golden_*`
    plan = PLAN.replace("| 6 |", "| |")
    assert "выясни `impact.py" in _simple("M6c", plan=plan)

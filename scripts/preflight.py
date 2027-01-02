"""Финальный гейт перед пушем (T-13.1): один запуск вместо списка «не забыть» из CLAUDE.md §5.

Смотрит, что изменено относительно `origin/main` (коммиты ветки + рабочее дерево + новые
файлы), и гоняет ровно те проверки, которые CI прогонит на этих путях:

    uv run python scripts/preflight.py            # всё по изменённым путям
    uv run python scripts/preflight.py --fast     # без pytest (ruff, i18n, CSS)
    uv run python scripts/preflight.py --slice    # исполнитель среза: быстрое и свои тесты (T-16)
    uv run python scripts/preflight.py --plan     # только показать, что будет запущено
    uv run python scripts/preflight.py --slice --verbose  # срез с полным выводом, как раньше
    uv run python scripts/preflight.py --jobs 0   # pytest в один процесс (по умолчанию 4)
    uv run python scripts/preflight.py --base origin/claude/x
    uv run python scripts/preflight.py --docs-tests   # тесты, читающие документы (`ci-docs.yml`)

Шаг, который нельзя выполнить (нет npm-пакетов и т.п.), считается НЕ пройденным: гейт не
должен молча зеленеть. `msgfmt --check-format` и `i18n_gap.py` локально не запускаются
(нет gettext) — это остаётся за CI, скрипт об этом напоминает при правке `.po`.

Таблица «путь → проверки» — чистая функция `plan()`, замок
`apps/core/tests/test_preflight_plan.py`.

`--slice` молчит (T-49): итог в несколько строк, у упавшего шага — только упавшее, с обрезкой;
полный вывод команд — в файле, путь печатается последней строкой.
"""

import argparse
import ast
import dataclasses
import importlib.util
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]

# Локально виснет (среда), на CI зелёный — CLAUDE.md §5.
HANGING = "apps/billing/tests/test_tasks.py"

LOCKS = {
    "claude_md": "apps/core/tests/test_claude_md_budget.py",
    "work_map": "apps/core/tests/test_work_map.py",
    "rules": "apps/core/tests/test_claude_rules_budget.py",
    "skills": "apps/core/tests/test_project_skills.py",
    "template_comments": "apps/core/tests/test_template_comments.py",
    "template_tags": "apps/core/tests/test_template_tag_balance.py",
    "template_extends": "apps/core/tests/test_template_extends.py",
    "template_a11y": "apps/core/tests/test_a11y_templates.py",
    "template_sweep": "apps/tenants/tests/test_template_sweep.py",
    "preflight": "apps/core/tests/test_preflight_plan.py",
    "tests_settings_guard": "apps/core/tests/test_settings_fixture_guard.py",
}

# Источники сборки Tailwind (tailwind.config.js: content + сам конфиг).
CSS_SOURCES = ("tailwind.config.js", "package.json", "package-lock.json", "static/src/")
# Исходник стилей читают тесты разных приложений: связи по импорту у них нет (FB-34.50.7).
APP_CSS = "static/src/app.css"


@dataclasses.dataclass
class Plan:
    steps: list[str]
    pytest_targets: list[str]
    create_db: bool
    notes: list[str]


TEMPLATE_LOCKS = tuple(k for k in LOCKS if k.startswith("template_"))


def _tests_mentioning(needle: str) -> set[str]:
    """Тестовые файлы приложений, где встречается `needle` (git grep; пусто — нет совпадений)."""
    out = subprocess.run(
        ["git", "grep", "-l", "-F", needle, "--", "apps/*/tests/*.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    ).stdout
    return {line for line in out.splitlines() if line}


def core_importers(module: str) -> set[str]:
    """Приложения, чей код (не тесты) импортирует `apps.core.<module>`.

    Ядро зовут все приложения: правка `apps/core/form_spec.py` роняет тесты `apps/orders`,
    а они в третьей группе CI — местный прогон одного ядра этого не видит.
    """
    out = subprocess.run(
        ["git", "grep", "-l", "-E", rf"core(\.| import .*\b){module}\b", "--", "apps/*.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    ).stdout
    return {
        "apps/" + line.split("/")[1]
        for line in out.splitlines()
        if "/tests/" not in line and line.split("/")[1] != "core"
    }


def golden_tests() -> set[str]:
    """Все тесты с эталонами (`golden`) во всех приложениях.

    Правка шаблона задевает наборы эталонов вне списка плана: трижды за стопки 8–10 срез гонял
    их выборочно и получал красный CI (журнал находок, T-13.9). Искать grep-ом по разметке
    ненадёжно — проще и дешевле прогнать все.
    """
    return _tests_mentioning("golden")


def script_tests(script: str) -> set[str]:
    """Тесты скрипта лежат в приложениях (`test_backup_script.py` и т.п.) — ищем по имени."""
    return _tests_mentioning(pathlib.PurePosixPath(script).name)


# FB-33 34a: короткий прогон CI (`ci-docs.yml`) — тесты, которые читают документы. Список ищется, а не
# ведётся: новый тест, читающий `docs/`, попадает сам. Имя в пояснении или комментарии — не чтение.
_DOC_NAME = re.compile(r"(^|/)(docs|\.claude)(/|$)|CLAUDE\.md")
_READS = re.compile(
    r"read_text|read_bytes|\bopen\(|glob\(|iterdir|spec_from_file_location|import_module|subprocess"
)

_NEEDS_DB = re.compile(r"^\s*(@|pytestmark\b.*)pytest\.mark\.django_db", re.M)


def _strings(text: str) -> list[str]:
    """Строки кода без пояснений (docstring и отдельно стоящих строк)."""
    tree = ast.parse(text)
    notes = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
    return [
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in notes
    ]


def docs_tests(root: pathlib.Path = ROOT) -> list[str]:
    """Тесты, которые читают документы сами или зовут скрипт, который их называет. Кому нужна база
    (`django_db`), остаётся полному прогону: в коротком базы нет."""
    scripts = {
        p.name
        for p in root.glob("scripts/*.py")
        if any(_DOC_NAME.search(s) for s in _strings(p.read_text(encoding="utf-8")))
    }
    out = []
    for path in root.glob("apps/*/tests/test_*.py"):
        text = path.read_text(encoding="utf-8")
        if _NEEDS_DB.search(text):
            continue
        strings = _strings(text)
        own = _READS.search(text) and any(_DOC_NAME.search(s) for s in strings)
        if own or any(s.rsplit("/", 1)[-1] in scripts for s in strings):
            out.append(path.relative_to(root).as_posix())
    return sorted(out)


def _apps() -> set[str]:
    return {p.name for p in (ROOT / "apps").iterdir() if (p / "__init__.py").exists()}


OWNER_WALK = (
    "вёрстка витрины: до мержа стопки — полный обход владельца "
    "`scripts/fb33_m3_9_owner_stand.py` (стенд среза мерит только свои страницы)"
)


def plan(
    files: list[str], importers=core_importers, tests_of=script_tests, goldens=golden_tests
) -> Plan:
    apps = _apps()
    steps = ["ruff_check", "ruff_format"]
    targets: set[str] = set()
    notes: list[str] = []
    create_db = False

    def step(name: str) -> None:
        if name not in steps:
            steps.append(name)

    for f in files:
        parts = f.split("/")
        is_html = f.endswith(".html")
        is_template = is_html and (parts[0] == "templates" or "/templates/" in f)
        in_code = parts[0] in ("apps", "templates", "config")

        if (in_code and (f.endswith(".py") or is_html)) or parts[0] == "locale":
            step("i18n")
        if f in ("pyproject.toml", "uv.lock"):
            step("lock")
        if is_template or f.startswith(CSS_SOURCES):
            step("css")
        if is_template:
            targets.update(LOCKS[k] for k in TEMPLATE_LOCKS)
            targets.update(goldens())
        if f.startswith(("templates/storefront/", "static/js/", "static/src/")):
            notes.append(OWNER_WALK)
        if f == APP_CSS:
            targets.update(_tests_mentioning("app.css"))

        if parts[0] == "apps" and len(parts) > 2 and parts[1] in apps:
            targets.add(f"apps/{parts[1]}")
            if "migrations" in parts:
                create_db = True
            if parts[1] == "core" and len(parts) == 3 and f.endswith(".py"):
                targets.update(importers(parts[2][:-3]))
        elif parts[0] == "templates":
            if len(parts) > 2 and parts[1] in apps:
                targets.add(f"apps/{parts[1]}")
            else:  # общие шаблоны (base, storefront, konto…) рендерят ядро и главная
                targets.update({"apps/core", "apps/tenants"})
        elif parts[0] == "config":
            targets.add("apps/core")
        elif parts[0] == "locale":
            notes.append("locale/: msgfmt --check-format и i18n_gap.py проверит только CI")
        elif f == "CLAUDE.md" or parts[0] == "docs":
            targets.update({LOCKS["claude_md"], LOCKS["work_map"]})
        elif f.startswith(".claude/rules/"):
            targets.add(LOCKS["rules"])
        elif f.startswith(".claude/skills/"):
            targets.add(LOCKS["skills"])
        elif parts[0] == "scripts" and f.endswith(".py"):
            targets.update(tests_of(f))

    # Урок CI 1145: главная рендерит карточки через стабы контрактов ядра.
    if "apps/core" in targets:
        targets.add("apps/tenants")
    # Каталог приложения уже включает свои отдельные файлы.
    whole = {t for t in targets if t.count("/") == 1}
    targets = {t for t in targets if t in whole or not any(t.startswith(w + "/") for w in whole)}

    if targets:
        step("pytest")
    return Plan(steps, sorted(targets), create_db, sorted(set(notes)))


# Статические замки шаблонов: без БД, секунды — их исполнитель среза гоняет сам.
FAST_TEMPLATE_LOCKS = ("template_comments", "template_tags", "template_extends")
# Статические замки конвенций тестов (ast, без БД): срез с изменённым тестом гоняет их сам —
# FB-33 стопка 14 (E5): `--slice` не видел `test_settings_fixture_guard`, красный — только на верхушке.
FAST_TEST_LOCKS = ("tests_settings_guard",)
# Замки-сканеры исходников (T-19.5): читают `apps/**` регэкспом или AST, не импортируя файлы, —
# справка `codemap` их не связывает ни с одним файлом. FB-33 стопка 18: имя `setting_codes` и псевдоним
# `gettext_lazy as _lazy` — 3 красных CI M6a2, `--slice` сканеров не брал. Срез гоняет их при любой
# правке `apps/**/*.py`. Новый сканер — строкой сюда, рендер эталонов — в `NOT_SCANNERS` с причиной:
# полноту держит `test_preflight_plan.py::test_source_scanner_registry_is_complete` (перечисление
# файлов + чтение + цель `*.py`). Сквозные замки стопки в реестре бывают strict xfail — это ожидаемо.
SOURCE_SCANNERS = (
    "apps/aggregator/tests/test_conversions.py::test_legacy_session_channel_key_is_not_written_anywhere",
    "apps/aggregator/tests/test_ratelimit_isolation.py::test_every_manual_ratelimit_hit_uses_isolated_cache",
    "apps/aggregator/tests/test_stock_sync.py::test_every_mass_stock_update_sits_next_to_ledger_movement",
    "apps/aggregator/tests/test_stock_sync.py::test_every_promotion_limit_update_touches_listing",
    "apps/aggregator/tests/test_theme_portal.py::test_portal_scope_single_entry",
    "apps/ai/tests/test_registered_at_startup.py::test_every_ai_task_module_is_imported_at_startup",
    "apps/billing/tests/test_25a_stripe_event_dict.py::test_construct_event_result_is_never_read",
    "apps/billing/tests/test_fb33_s34c1_terms.py::test_only_featured_terms_writes_the_term",
    "apps/billing/tests/test_fb33_s34c2_pause.py::test_only_featured_terms_removes_listings",
    "apps/booking/tests/test_ga1_table_rules.py::test_manual_confirm_flag_read_only_in_table_rules",
    "apps/catalog/tests/test_fb33_s33e1_photo_order.py::"
    "test_scanner_every_photo_removal_is_written_first",
    "apps/core/tests/test_cabinet_review_fixes.py::test_no_gettext_aliases_in_sources",
    "apps/core/tests/test_codemap.py::test_core_index_lists_every_core_module",
    # T-38: новый импорт между приложениями — три красных CI стопки 20 (D4, S3)
    "apps/core/tests/test_codemap.py::test_no_new_mutual_dependencies_between_apps",
    "apps/core/tests/test_connection_patch_guard.py::test_tests_do_not_monkeypatch_the_connection_proxy",
    "apps/core/tests/test_directions.py::test_direction_constants_live_only_in_directions_module",
    "apps/core/tests/test_fb33_e5_faq_title.py::test_one_title_writer",
    "apps/core/tests/test_fb33_e7_woher_list.py::test_flags_moved_once",
    "apps/core/tests/test_fb33_e7_woher_list.py::test_removed_msgids_gone",
    "apps/core/tests/test_fb33_e8_main_list_name.py::test_main_list_name_everywhere_calls",
    "apps/core/tests/test_fb33_m2b2b_object_faq.py::test_one_writer_of_object_faq",
    "apps/core/tests/test_fb33_m2b2b_review.py::test_commit_is_called_with_the_request_user",
    "apps/core/tests/test_fb33_m2c_quick_links_before.py::test_known_places_that_touch_hero_widget",
    "apps/core/tests/test_fb33_m2c_quick_links_before.py::test_no_indirect_hero_widget_key_outside_owners",
    "apps/core/tests/test_fb33_m2i2_answers.py::test_answers_never_leave_through_webhooks_or_search",
    "apps/core/tests/test_fb33_m2i5_before.py::test_form_fields_has_one_writer",
    "apps/core/tests/test_fb33_m35b_faq_writers.py::test_one_writer_of_site_faq",
    "apps/core/tests/test_fb33_m3_3d_text_source.py::test_search_seo_and_text_facts_do_not_read_block_data",
    "apps/core/tests/test_fb33_m3_4b_card_labels.py::test_no_old_german_names_in_translatable_strings",
    "apps/core/tests/test_fb33_m5b2_names.py::test_m5b2_dead_code",
    "apps/core/tests/test_fb33_m5b2_server.py::test_page_titles_writers_unchanged",
    "apps/core/tests/test_fb33_m5b_page_row.py::test_rule_lives_only_in_site_schema",
    "apps/core/tests/test_fb33_m6a1_field.py::test_m6_legacy_flag_modules_only_shrink",
    "apps/core/tests/test_fb33_m6a1_field.py::test_m6_migrations_one_table_each",
    "apps/core/tests/test_fb33_m6a1_field.py::test_m6_seam_patches_test_creation_only",
    "apps/core/tests/test_fb33_m6a1_review.py::test_m6_no_structure_write_bypasses_save_outside_writer",
    "apps/core/tests/test_fb33_m6a2_registry.py::test_m6_structure_single_writer",
    "apps/core/tests/test_fb33_m6a2_registry.py::test_m6_system_callers_cover_walkers",
    "apps/core/tests/test_fb33_m6a2_review.py::test_m6_views_never_import_system_writers",
    "apps/core/tests/test_fb33_m6b1_readers.py::test_m6_raw_config_files_classified_before_code",
    "apps/core/tests/test_fb33_m6b1_readers.py::test_m6_readers_classified",
    "apps/core/tests/test_fb33_m6b1b_listing.py::test_m6_copy_setting_readers_listed",
    "apps/core/tests/test_fb33_m6b1b_listing.py::test_m6_bulk_readers_defer_structure",
    "apps/catalog/tests/test_fb33_m6c4_form_row.py::test_m6_tab_partial_has_no_callers",
    # 29f (5): сторож nonce читает и Python-модули витрины (литералы шаблонов)
    "apps/core/tests/test_fb33_s28a_csp_nonce.py::test_closure_covers_known_partials",
    "apps/core/tests/test_fb33_s28a_csp_nonce.py::test_closure_follows_templates_named_in_python_and_params",
    "apps/core/tests/test_fb33_s28a_csp_nonce.py::test_every_storefront_inline_script_carries_nonce_form",
    "apps/core/tests/test_fb33_s28a_csp_nonce.py::test_every_storefront_use_of_shared_partials_passes_storefront_flag",
    "apps/core/tests/test_fb33_s28a_csp_nonce.py::test_no_inline_event_handler_attributes_on_storefront",
    "apps/core/tests/test_fb33_s28a_csp_nonce.py::test_no_javascript_urls_on_storefront",
    "apps/core/tests/test_i18n_guard.py::test_form_labels_are_translatable",
    "apps/core/tests/test_ka_h4_refunds.py::test_no_direct_connect_refund_outside_refunds_module",
    "apps/core/tests/test_map_tiles.py::test_basemap_only_through_shared_loader",
    "apps/core/tests/test_map_tiles.py::test_no_osm_tiles_or_embed_anywhere",
    "apps/core/tests/test_media_serving.py::test_every_upload_folder_is_classified",
    "apps/core/tests/test_no_external_cdn.py::test_no_cdn_in_templates_or_asset_registries",
    "apps/core/tests/test_orphan_decorators.py::test_atomic_does_not_sit_on_a_pure_helper",
    "apps/core/tests/test_orphan_decorators.py::test_view_decorators_sit_on_views",
    "apps/core/tests/test_perm_grants.py::test_single_writer",
    "apps/core/tests/test_perm_parity.py::test_no_role_checks_outside_registry",
    "apps/core/tests/test_preflight_plan.py::test_source_scanner_registry_is_complete",
    "apps/core/tests/test_referrer_policy_forms.py::test_no_page_response_uses_no_referrer",
    "apps/core/tests/test_s15_m5e1a_home_texts.py::test_home_texts_writers_ast",
    "apps/core/tests/test_s15_m5e2b_seitenkopf.py::test_head_read_only_in_page_title",
    "apps/core/tests/test_s16_e10_gear.py::test_one_content_page_host_regex",
    "apps/core/tests/test_s16_t1a_usp_i18n.py::test_usp_translation_written_by_block_i18n_only",
    "apps/core/tests/test_s16_t1b_seo_i18n.py::test_one_rule_for_window_languages",
    "apps/core/tests/test_s16_t2_felder_langs.py::test_window_langs_owns_note_strings",
    "apps/core/tests/test_sell_gate.py::test_every_storefront_sale_call_passes_the_channel",
    "apps/core/tests/test_settings_fixture_guard.py::test_no_override_settings_decorator_with_settings_fixture",
    "apps/core/tests/test_sm11_tenant_isolation.py::test_every_beat_loop_uses_isolation",
    "apps/core/tests/test_t135_repeat_pitfalls.py::test_no_vacuous_asserts_in_tests",
    "apps/core/tests/test_t135_repeat_pitfalls.py::test_snapshots_are_not_compared_as_whole_dicts",
    "apps/core/tests/test_tenant_migration_safety.py::test_tenant_migrations_are_transactional",
    "apps/core/tests/test_view_perms.py::test_legacy_role_gates_are_gone_from_code",
    "apps/core/tests/test_w8_nav_registry.py::test_every_view_nav_key_has_sidebar_anchor",
    "apps/imports/tests/test_views.py::test_upload_rename_is_the_only_way_a_job_gets_a_file",
    "apps/notifications/tests/test_fb33_d5_payload_retention.py::test_owner_mail_keys_registry_covers_code",
    "apps/orders/tests/test_fb34_pickup_number.py::test_only_one_place_hands_out_numbers",
    "apps/platform_bot/tests/test_i18n_bot.py::test_every_bot_string_is_translated",
    "apps/promotions/tests/test_ka12_e66_abuse.py::test_no_direct_activation_outside_limits",
    "apps/stays/tests/test_z3_night_rates_service.py::test_nightrate_access_stays_in_allowed_modules",
    "apps/stays/tests/test_z4_rate_plan_units.py::test_active_plans_only_through_helper",
    "apps/tenants/tests/test_demo_emails.py::test_demo_seed_uses_only_reserved_mail_domains",
    "apps/tenants/tests/test_demo_emails.py::test_no_address_with_domain_from_a_variable",
    "apps/tenants/tests/test_demo_emails.py::test_scan_actually_sees_addresses",
    "apps/tenants/tests/test_demo_phones.py::test_every_phone_in_demo_sources_is_a_drama_number",
    # FB-33 21p (ПДн): `owner_phone` называют только модель и admin
    "apps/tenants/tests/test_fb33_s21p_owner_phone.py::test_only_model_and_admin_name_owner_phone",
    "apps/tenants/tests/test_s16_d9_studio_overlay_base.py::test_every_overlay_key_has_a_case",
    # FB-33 26c: одно правило «началось/прошло» — своих сравнений вне белого списка окон нет
    "apps/events/tests/test_fb33_s26c_one_rule.py::test_no_own_started_or_over_comparisons_outside_windows",
    "apps/events/tests/test_fb33_s26c_one_rule.py::test_windows_whitelist_is_not_stale",
    # FB-33 27f: ручной `replace(",", ".")` в `apps/` — только белый список (суммы — `parse_amount`)
    "apps/core/tests/test_fb33_s27_money_guard.py::test_manual_comma_parsing_only_in_whitelist",
    "apps/core/tests/test_fb33_s27_money_guard.py::test_whitelist_is_not_stale",
    "apps/core/tests/test_fb33_s27_money_guard.py::test_27e_27f_modules_are_clean",
    "apps/core/tests/test_fb33_s28a_csp_nonce.py::test_storefront_inclusion_tags_with_script_are_guarded",
    # FB-33 28h: `.update(site_config=…)` мимо сигнала SE-5a — со сбросом кэша витрины или в белом списке
    "apps/core/tests/test_fb33_s28h_review_low.py::test_site_config_update_writers_reset_storefront_cache",
    "apps/core/tests/test_fb33_s31d_config_writers.py::test_s31d_config_writers_guard_photo_urls",
    "apps/core/tests/test_fb33_s31d_config_writers.py::test_s32b4_every_writer_goes_through_a_locked_point",
    "apps/core/tests/test_fb33_s31d_config_writers.py::test_s32b4_no_writer_stores_a_config_read_before_the_lock",
    # FB-33 30b (A4): файл с `nonce` — в реестре сторожей nonce или в белом списке с причиной
    "apps/core/tests/test_preflight_plan.py::test_s30b_nonce_guard_registry_is_complete",
)
# Перечисляют и читают `*.py`, но не сканеры исходников `apps/` — замок полноты их пропускает.
NOT_SCANNERS = {
    "apps/tenants/tests/test_demo_photo_sources.py::test_every_photo_has_a_source": "файлы фото и `SOURCES.md`, не код `apps/`",
    "apps/tenants/tests/test_demo_photo_sources.py::test_generated_set_is_recorded": "файлы фото и `SOURCES.md`, не код `apps/`",
    "apps/core/tests/test_fb33_m6a1_field.py::test_m6_goldens_equal_in_both_born_modes": "рендер эталонов (БД, минуты) — эталоны гоняет CI",
    "apps/core/tests/test_fb33_m6b1_readers.py::test_m6_legacy_goldens_unchanged": "рендер эталонов (БД, минуты) — эталоны гоняет CI",
    "apps/core/tests/test_standlib.py::test_new_stands_must_use_standlib": "читает `scripts/*_stand.py`, не `apps/` — его берёт справка по скрипту",
    "apps/core/tests/test_fb33_s30b_stop_guard.py::test_every_caller_of_stack_close_knows_the_one_branch_mode": "читает `.claude/hooks` и `scripts`, не `apps/`",
    "apps/core/tests/test_fb33_s34a_docs_ci.py::test_nobody_asks_all_workflows_for_the_state_of_ci": "читает перехватчики, `scripts` и скиллы, не `apps/`",
    "apps/core/tests/test_fb33_s30b_stop_guard.py::test_stack_branch_of_the_real_plans": "читает планы `docs/`, не `apps/`",
}
# FB-33 30b (A4): рендер-сторожа nonce/CSP — по файлу (§7.1 п. 15). Стопки 28–29: правка витрины и
# middleware CSP, срез их не брал — красный только на CI. Берутся при правке источника nonce
# (`NONCE_SOURCES`, `_base*.html`). Сторож s28a ещё и в `SOURCE_SCANNERS` (узлами) — осознанно: файл
# здесь поглощает свои узлы (`_dedupe_nodes`). Полноту держит
# `test_preflight_plan.py::test_s30b_nonce_guard_registry_is_complete` (файл с `nonce` — сюда или в
# `NOT_NONCE_GUARDS` с причиной).
NONCE_GUARDS = (
    "apps/core/tests/test_fb33_s28a_csp_nonce.py",
    "apps/core/tests/test_fb33_s28c_csp_enforce.py",
    "apps/core/tests/test_se5a1_csrf_slot.py",
    "apps/events/tests/test_fb33_e1_event_page.py",
    "apps/events/tests/test_fb33_e1_review_fixes.py",
)
NOT_NONCE_GUARDS = {
    "apps/aggregator/tests/test_portal_pages.py": "nonce только в пояснении: вьюха без middleware CSP",
    "apps/catalog/tests/test_fb3016_catalog_golden.py": "эталон снимает nonce перед сравнением",
    "apps/core/tests/test_fb33_m5a2_cache_search.py": "кэш витрины: тела сравниваются без nonce",
    "apps/core/tests/test_fb33_m5c_measure.py": "замер кэша: снятие nonce из тела",
    "apps/core/tests/test_fb33_s23w.py": "эталон снимает nonce перед сравнением",
    "apps/core/tests/test_fb31p5_detail_golden.py": "эталон снимает nonce перед сравнением",
    "apps/core/tests/test_preflight_plan.py": "реестр сторожей nonce, не сторож",
    "apps/finance/tests/test_b2_7c_manual_credit.py": "`credit_nonce` формы — защита от повтора, не CSP",
    "apps/jobs/tests/test_fb33_s21c1_rueckruf.py": "nonce подписанного токена заявки, не CSP",
    "apps/promotions/tests/test_fb31p3_promo_golden.py": "эталон снимает nonce перед сравнением",
    "apps/orders/tests/test_fb34_delivery_date.py": "пустой csp_nonce в рендере партиала, не сторож",
    "apps/publishing/tests/test_oauth.py": "OAuth state nonce, не CSP",
}
NONCE_SOURCES = (
    "templates/storefront/",
    "apps/core/middleware.py",
    "apps/core/pagecache.py",
    "apps/core/csp",
)


def _nonce_source(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    is_base = path.startswith("templates/") and name.startswith("_base") and name.endswith(".html")
    return path.startswith(NONCE_SOURCES) or is_base


def _dedupe_nodes(targets: set[str]) -> set[str]:
    """Узел `файл::тест` при целом файле в наборе — лишний (pytest прогнал бы его дважды)."""
    return {t for t in targets if "::" not in t or t.split("::", 1)[0] not in targets}


SLICE_NOTE = (
    "режим среза: только быстрое и свои тесты. Полный прогон (приложения, эталоны, CSS) — CI на ветке "
    "среза: запушь ветку и заверши ход, не жди — кэш агента живёт 5 минут, ожидание дороже прогона. "
    "XFAIL сквозных замков стопки из реестра сканеров (`SOURCE_SCANNERS`) — ожидаем, это не пробел"
)


# Эталоны окна блока (T-49). FB-33 стопка 23, сессия 23-6: срез 23e правил `window_parts.py` и
# `_bw_*.html`, набор среза эталоны окна не взял — два красных CI подряд. Набор окна — 12 файлов,
# 434 теста, 65 с в 4 процесса (замер 2026-12-11): в пятиминутное окно исполнителя помещается, так что
# при правке источника окна срез гоняет их сам. Остальные эталоны по-прежнему гоняет CI.
# Источники — префиксы путей: разметка окна и код, который её собирает. Новый модуль окна — строкой сюда.
WINDOW_SOURCES = (
    "templates/tenant/_bw_",
    "templates/tenant/_block_window",
    "templates/tenant/_schema_",
    "templates/tenant/site_schema",
    "apps/core/block_window.py",
    "apps/core/window_parts.py",
    "apps/core/checkout_window.py",
    "apps/core/block_i18n.py",
    "apps/core/form_spec.py",
    "apps/core/site_schema_views.py",
)
# Случаи окна (страница, блок, вкладка) заданы здесь; тест с эталонами, который их берёт, — эталон окна.
WINDOW_CASES = "apps/core/tests/test_fb33_m3_window_before.py"


def window_goldens() -> set[str]:
    """Тесты эталонов окна: модуль случаев окна и тесты с эталонами, которые берут случаи из него."""
    name = pathlib.PurePosixPath(WINDOW_CASES).stem
    return {WINDOW_CASES} | (_tests_mentioning(name) & _tests_mentioning("golden"))


# Тесты изменённого файла по справке `codemap` (T-19). Файл, у которого их больше потолка
# (`apps/core/views.py` — 191), срез не гоняет: это уже не «свои тесты», их проверит CI.
# T-38: потолок был 40 — срез S1 стопки 20 не гонял 140 тестов `site_schema.py`, два красных CI на
# старом тесте. Замер 2026-12-05: 140 файлов (3210 тестов) в 4 процесса — 2 мин 52 с, в пределах
# пятиминутного окна исполнителя (T-16).
SLICE_FILE_CAP = 150


def _codemap():
    spec = importlib.util.spec_from_file_location("codemap", ROOT / "scripts" / "codemap.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("codemap", mod)
    spec.loader.exec_module(mod)
    return mod


def _is_test_file(path: str) -> bool:
    # FB-33 30b (§7.1 п. 1): тесты — только под `apps/`; `docs/**/tests/test_*.py` срез не исполняет
    # (над потолком рабочей сессии `Write` в `docs/` разрешён)
    return (
        path.startswith("apps/")
        and "/tests/" in path
        and path.rsplit("/", 1)[-1].startswith("test_")
    )


def related_tests(files: list[str], tests_of=None, named_by=None) -> dict[str, set[str]]:
    """Изменённый файл кода или шаблон → тесты, которые его импортируют или называют.

    Шаблон тесты по имени почти не называют — идём на шаг дальше: тесты кода, где шаблон назван
    строкой. Стопка 15: 4 красных CI из 9 — тест был, но срез его не менял и `--slice` не взял.
    """
    if tests_of is None:
        cm = _codemap()
        index = cm.build_index()
        tests_of = lambda path: cm._tests_of(ROOT, index, path)[0]  # noqa: E731
        named_by = lambda path: cm.string_refs(index, path)  # noqa: E731
    out: dict[str, set[str]] = {}
    for f in files:
        is_html = f.endswith(".html")
        is_code = f.endswith(".py") and f.split("/")[0] in ("apps", "config")
        if "/tests/" in f or not (is_html or is_code):
            continue
        found = {t for t in tests_of(f) if _is_test_file(t)}
        for src in named_by(f) if is_html else ():
            found |= {t for t in ([src] if "/tests/" in src else tests_of(src)) if _is_test_file(t)}
        if found:
            out[f] = found
    return out


def imports_module(line: str, module: str) -> bool:
    """Строка кода импортирует тест-модуль `module` (`apps.core.tests.test_x`) в любой форме:
    `from <модуль> import …`, `from .test_x import …`, `from <пакет> import test_x [as y]`,
    `from . import test_x`, `import <модуль>` — в том числе с отступом, внутри функции."""
    pkg, name = module.rsplit(".", 1)
    mod, pkg = re.escape(module), re.escape(pkg)
    return bool(
        re.match(rf"\s*from\s+({mod}|\.{name})\s+import\b", line)
        or re.match(rf"\s*from\s+({pkg}|\.)\s+import\s+\(?([\w\s]+,\s*)*{name}\b", line)
        or re.match(rf"\s*import\s+{mod}\b(?!\.)", line)
    )


def importing_tests(test_files) -> set[str]:
    """Тест-модули, которые импортируют изменённый тест-модуль (берут из него помощники).

    FB-33 стопка 18: `test_s15_m5e3_own_category.py` берёт `_studio` из `test_fb33_e2_studio_links.py`;
    срез правил второй, `--slice` первый не взял — красный CI верхушки.
    """
    out: set[str] = set()
    for path in test_files:
        module = path.removesuffix(".py").replace("/", ".")
        name = module.rsplit(".", 1)[-1]
        found = subprocess.run(
            ["git", "grep", "-n", "-w", "-F", name, "--", "apps/*/tests/*.py"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        ).stdout
        for hit in found.splitlines():
            where, _, line = hit.partition(":")
            if where != path and imports_module(line.partition(":")[2], module):
                out.add(where)
    return out


def slice_plan(
    files: list[str],
    exists=lambda path: (ROOT / path).is_file(),
    related=None,
    importing_tests=importing_tests,
    window_goldens=window_goldens,
) -> Plan:
    """Набор исполнителя среза (T-16): линт, переводы, изменённые тесты и статические замки шаблонов.

    Запись расхода стопки 13: 47 % счёта — перезапись контекста агентов, ждавших тесты дольше
    пяти минут. Целые приложения, эталоны и сборку CSS гоняет GitHub на ветке среза — бесплатно
    по токенам; результат читает координатор.
    """
    steps = ["ruff_check", "ruff_format"]
    targets: set[str] = set()
    notes = [SLICE_NOTE]
    for f in files:
        parts = f.split("/")
        is_html = f.endswith(".html")
        if (
            parts[0] in ("apps", "templates", "config") and (f.endswith(".py") or is_html)
        ) or parts[0] == "locale":
            if "i18n" not in steps:
                steps.append("i18n")
        if is_html and (parts[0] == "templates" or "/templates/" in f):
            targets.update(LOCKS[k] for k in FAST_TEMPLATE_LOCKS)
        if _is_test_file(f) and f.endswith(".py") and exists(f):
            targets.add(f)
            targets.update(LOCKS[k] for k in FAST_TEST_LOCKS)
    if not any(
        "/tests/test_" in t and t not in LOCKS.values() and t not in SOURCE_SCANNERS
        for t in targets
    ):
        notes.append(
            "своих тестов в срезе нет — замки первого коммита обязательны (sa-increment, шаг 5)"
        )
    if any(f.startswith("apps/") and f.endswith(".py") for f in files):
        targets.update(SOURCE_SCANNERS)
    targets.update(importing_tests([f for f in files if _is_test_file(f) and exists(f)]))
    if APP_CSS in files:
        targets.update(_tests_mentioning("app.css"))
    if any(f.startswith(WINDOW_SOURCES) for f in files):
        targets.update(window_goldens())
    if any(_nonce_source(f) for f in files):
        targets.update(NONCE_GUARDS)
    for f, tests in sorted((related(files) if related else {}).items()):
        if len(tests) <= SLICE_FILE_CAP:
            targets.update(tests)
            continue
        # Не молча: координатор видит пробел. Тест-модуль с именем файла — свой, его берём.
        namesake = "test_" + f.rsplit("/", 1)[-1].removesuffix(".py").removesuffix(".html") + ".py"
        targets.update(t for t in tests if t.rsplit("/", 1)[-1] == namesake and exists(t))
        notes.append(f"не гонялось: {f} ({len(tests)} тестов) — проверит CI")
    if any(f.startswith("locale/") and f.endswith(".po") for f in files):
        targets.update(stack_po_locks())
    targets = _dedupe_nodes(targets)
    if targets:
        steps.append("pytest")
    return Plan(steps, sorted(targets), False, notes)


# FB-33 25-B: правка `.po` красила чужие замки блоков стопок (`test_fb33_s2*_p0.py`) — строка встала
# в блок чужого якоря, а `--slice` эти замки не брал (красный CI `d69b0c1`, затем `0148eb5`).
STACK_PO_LOCKS_GLOB = "apps/core/tests/test_fb33_s[2-9]*_p0.py"


def stack_po_locks() -> list[str]:
    """Замки блоков стопок в `.po` — все, не только своей стопки."""
    return sorted(str(p.relative_to(ROOT)) for p in ROOT.glob(STACK_PO_LOCKS_GLOB))


# Набор среза со сканерами (≈ 75 тестов) в один процесс — 71 с, в четыре — 23 с при живых тест-БД
# и 108 с при первом создании четырёх (замер 2026-11-29). У каждого процесса своя тест-БД
# (`test_<DB_NAME>_gwN`) — изоляция как в полном прогоне. Мелкий набор — в один процесс.
SLICE_PARALLEL_MIN = 20


def slice_jobs(p: Plan, jobs: int) -> int:
    return jobs if len(p.pytest_targets) >= SLICE_PARALLEL_MIN else 0


def pytest_command(p: Plan, jobs: int = 0) -> list[str]:
    cmd = ["uv", "run", "pytest", "-q", "-ra", *p.pytest_targets]
    cmd.append("--create-db" if p.create_db else "--reuse-db")
    cmd.append(f"--ignore={HANGING}")
    if jobs:
        cmd += ["-n", str(jobs), "--dist", "loadscope"]
    return cmd


def i18n_sources(files: list[str], exists=lambda path: (ROOT / path).is_file()) -> list[str]:
    """Что отдать сверке переводов (T-53): код и шаблоны ветки. Без списка `i18n_quickcheck.py` смотрит
    `git diff HEAD` — после коммита там пусто, и гейт перед пушем сверял пустоту."""
    return [
        f
        for f in files
        if f.split("/")[0] in ("apps", "templates", "config")
        and f.endswith((".py", ".html"))
        and "/migrations/" not in f
        and "/tests/" not in f
        and exists(f)
    ]


def changed_files(base: str) -> list[str]:
    def git(*args: str) -> list[str]:
        out = subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout
        return [line for line in out.splitlines() if line]

    merge_base = git("merge-base", base, "HEAD")[0]
    files = git("diff", "--name-only", merge_base)
    files += git("ls-files", "--others", "--exclude-standard")
    return sorted(set(files))


def same_db_pytest(procs: list[tuple[str, str, str]], db_name: str) -> str:
    """Из (pid, DB_NAME процесса, команда) — первый pytest на НАШЕЙ тест-БД.

    Параллельные срезы в worktree гоняют pytest на своей `DB_NAME` — они не мешают. Процесс без
    `DB_NAME` в окружении работает на базе по умолчанию, то есть на общей.
    """
    for _pid, their_db, cmd in procs:
        if (their_db or "platform") == (db_name or "platform"):
            return cmd[:120]
    return ""


def other_pytest() -> str:
    """Чужой pytest на той же тест-БД (грабля 2026-11-20: два прогона на одной `--reuse-db`
    дают ложные падения у обоих). Возвращает строку процесса или пусто."""
    out = subprocess.run(["pgrep", "-fa", "bin/pytest"], capture_output=True, text=True).stdout
    procs = []
    for line in out.splitlines():
        pid, _, cmd = line.partition(" ")
        their_db = ""
        try:
            env = pathlib.Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
            their_db = next((e[8:].decode() for e in env if e.startswith(b"DB_NAME=")), "")
        except OSError:  # процесс уже завершился или чужой — считаем, что на общей базе
            pass
        procs.append((pid, their_db, cmd))
    return same_db_pytest(procs, os.environ.get("DB_NAME", ""))


def stale_catalogs(root: pathlib.Path = ROOT) -> list[pathlib.Path]:
    """Каталоги `.po`, у которых `.mo` нет или он старше (T-28).

    `.mo` в git нет: в свежем worktree без них краснеют сотни эталонов. Правило «сначала собери
    `.mo`» стояло в скилле и в каждом брифе и всё равно не срабатывало — теперь собирает гейт.
    """
    stale = []
    for po in sorted(root.glob("locale/*/LC_MESSAGES/*.po")):
        mo = po.with_suffix(".mo")
        if not mo.is_file() or mo.stat().st_mtime < po.stat().st_mtime:
            stale.append(po)
    return stale


def compile_catalogs(catalogs: list[pathlib.Path]) -> list[str]:
    """Собрать `.mo` polib-ом (gettext локально нет); вернуть языки собранных каталогов."""
    import polib

    for po in catalogs:
        polib.pofile(str(po)).save_as_mofile(str(po.with_suffix(".mo")))
    return [po.parent.parent.name for po in catalogs]


def _run(cmd: list[str]) -> bool:
    print("    $ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=ROOT).returncode == 0


# Тихий вывод среза (T-49). Замер 2026-12-11 на срезе 23e: один запуск `--slice` — 21,7 КБ при успехе
# и 24,3 КБ при падении (список сотни целей дважды, точки, предупреждения) — и так каждый запуск.
LINE_MAX = 200
FAIL_LINES_MAX = 30
TAIL_LINES = 15


def _run_quiet(cmd: list[str], log: pathlib.Path) -> tuple[bool, str]:
    """Команда без вывода в ленту: всё, что она напечатала, — в файл `log` и в ответ."""
    done = subprocess.run(
        cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace"
    )
    with log.open("a", encoding="utf-8") as fh:
        fh.write("$ " + " ".join(cmd) + "\n" + done.stdout + f"[код выхода {done.returncode}]\n\n")
    return done.returncode == 0, done.stdout


def _clip(line: str) -> str:
    return line if len(line) <= LINE_MAX else line[: LINE_MAX - 1] + "…"


def pytest_summary(out: str) -> str:
    """Последняя строка pytest со счётом («2 failed, 668 passed … in 97s») без рамки из `=`."""
    for line in reversed(out.splitlines()):
        text = line.strip("= \t")
        if re.match(
            r"\d+ (passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?)\b", text
        ):
            return text
    return ""


def failure_excerpt(name: str, out: str) -> list[str]:
    """Что показать от упавшего шага: у pytest — строки FAILED/ERROR, у остальных — хвост вывода.

    Строки режутся до `LINE_MAX`, число строк — до потолка; сколько не показано — сказано числом.
    """
    lines = [line for line in out.splitlines() if line.strip() and "UV_NATIVE_TLS" not in line]
    if name == "pytest":
        bad = [line for line in lines if line.startswith(("FAILED ", "ERROR "))]
        if bad:
            rest = len(bad) - FAIL_LINES_MAX
            return [_clip(line) for line in bad[:FAIL_LINES_MAX]] + (
                [f"… ещё {rest} — в полном выводе"] if rest > 0 else []
            )
    return [_clip(line) for line in lines[-TAIL_LINES:]]


def header_lines(n_files: int, base: str, p: Plan, brief: bool, listing: bool) -> list[str]:
    """Шапка запуска. `brief` (срез) — сканеры исходников одним числом; без `listing` — только счёт."""
    out = [
        f"preflight: {n_files} изменённых путей относительно {base}",
        "  шаги: " + ", ".join(p.steps),
    ]
    if p.pytest_targets:
        flag = "  [--create-db]" if p.create_db else ""
        scanners = [t for t in p.pytest_targets if t in SOURCE_SCANNERS]
        rest = [t for t in p.pytest_targets if t not in SOURCE_SCANNERS]
        if not brief:
            out.append("  pytest: " + " ".join(p.pytest_targets) + flag)
        elif listing:
            out.append(
                f"  pytest: {len(p.pytest_targets)} целей — {len(scanners)} сканеров исходников "
                f"(`SOURCE_SCANNERS`) и: " + " ".join(rest) + flag
            )
        else:
            out.append(
                f"  pytest: {len(p.pytest_targets)} целей ({len(scanners)} сканеров исходников, "
                f"{len(rest)} своих и связанных; список — `--plan`)" + flag
            )
    # Замечания тихого запуска печатает итог — один раз, а не дважды.
    return out + ([f"  ! {note}" for note in p.notes] if listing or not brief else [])


def _css() -> tuple[bool, str]:
    if not shutil.which("npm"):
        return False, "npm не найден — свежесть app.css не проверена"
    if not (ROOT / "node_modules" / ".bin" / "tailwindcss").exists() and not _run(["npm", "ci"]):
        return False, "npm ci не прошёл — свежесть app.css не проверена"
    if not _run(["npm", "run", "--silent", "build:css"]):
        return False, "npm run build:css упал"
    # Сверяем с HEAD, как CI: пересобранный, но не закоммиченный app.css — тоже «устарел».
    fresh = subprocess.run(
        ["git", "diff", "--quiet", "HEAD", "--", "static/css/app.css"], cwd=ROOT
    ).returncode
    if fresh != 0:
        return False, "static/css/app.css отличается от закоммиченного — закоммитьте его"
    return True, ""


def main() -> int:
    ap = argparse.ArgumentParser(description="Финальный гейт перед пушем (T-13.1)")
    # Срез в стопке: база — коммит P0 или ветка предыдущего среза (`PREFLIGHT_BASE` в брифе),
    # иначе в набор попадают файлы всех уже влитых срезов (T-19).
    ap.add_argument("--base", default=os.environ.get("PREFLIGHT_BASE", "origin/main"))
    ap.add_argument("--fast", action="store_true", help="без pytest")
    ap.add_argument(
        "--slice",
        action="store_true",
        help="исполнитель среза: быстрые проверки и свои тесты; полный прогон — CI на ветке среза",
    )
    ap.add_argument("--plan", action="store_true", help="только показать набор проверок")
    ap.add_argument(
        "--verbose", action="store_true", help="срез с полным выводом команд в ленту (как до T-49)"
    )
    # Ядро с импортёрами в один процесс идёт больше 20 минут (замер 2026-11-21) — по умолчанию
    # как в рабочей практике срезов: 4 процесса, у каждого своя тест-БД. `--jobs 0` — в один.
    ap.add_argument(
        "--docs-tests", action="store_true", help="напечатать тесты, читающие документы"
    )
    ap.add_argument("--jobs", type=int, default=4, help="pytest -n N (0 — в один процесс)")
    args = ap.parse_args()

    if args.docs_tests:
        print("\n".join(docs_tests()))
        return 0

    files = changed_files(args.base)
    p = slice_plan(files, related=related_tests) if args.slice else plan(files)
    quiet = args.slice and not args.verbose
    for line in header_lines(len(files), args.base, p, brief=quiet, listing=args.plan):
        print(line)
    if args.plan:
        return 0

    log = pathlib.Path(tempfile.gettempdir()) / f"preflight-{os.getpid()}.log"
    captured: list[str] = []

    def run(cmd: list[str]) -> bool:
        if not quiet:
            return _run(cmd)
        ok, out = _run_quiet(cmd, log)
        captured.append(out)
        return ok

    runners = {
        "ruff_check": lambda: (run(["uv", "run", "ruff", "check", "."]), ""),
        "ruff_format": lambda: (run(["uv", "run", "ruff", "format", "--check", "."]), ""),
        "i18n": lambda: (
            run(["uv", "run", "python", "scripts/i18n_quickcheck.py", *i18n_sources(files)])
            and run(["uv", "run", "python", "scripts/i18n_untranslated.py", "--check"]),
            "",
        ),
        "lock": lambda: (run(["uv", "lock", "--check"]), ""),
        "css": _css,
        "pytest": lambda: (
            (False, f"уже идёт другой pytest ({other_pytest()}) — на общей тест-БД не запускаю")
            if other_pytest()
            else (
                run(pytest_command(p, slice_jobs(p, args.jobs) if args.slice else args.jobs)),
                "",
            )
        ),
    }
    results: list[tuple[str, str, str]] = []
    excerpts: dict[str, list[str]] = {}
    for name in p.steps:
        if name == "pytest" and args.fast:
            results.append((name, "–", "пропущен по --fast (не проверено)"))
            continue
        if not quiet:
            print(f"\n== {name}", flush=True)
        if name == "pytest":
            built = compile_catalogs(stale_catalogs())
            if built and not quiet:
                print("  собраны .mo (не было или старше .po): " + ", ".join(built), flush=True)
        captured.clear()
        ok, why = runners[name]()
        out = "".join(captured)
        if quiet and name == "pytest" and not why:
            why = pytest_summary(out)
        if quiet and not ok and out:
            excerpts[name] = failure_excerpt(name, out)
        results.append((name, "✓" if ok else "✗", why))

    print("\npreflight — итог:")
    for name, mark, why in results:
        print(f"  {mark} {name}" + (f" — {why}" if why else ""))
        for line in excerpts.get(name, ()):
            print("      " + line)
    for note in p.notes:
        print(f"  ! {note}")
    if quiet and log.is_file():
        print(f"  полный вывод команд: {log}")
    failed = [n for n, mark, _ in results if mark == "✗"]
    if failed:
        print("НЕ пушить: " + ", ".join(failed))
        return 1
    print("Чисто." if not args.fast else "Чисто без pytest — полный прогон перед пушем обязателен.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

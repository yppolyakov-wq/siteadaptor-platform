# FB-33 стопка 26 — передача волны B (сессия 26-B, 2026-12-14)

План — `docs/fb33-stack26-plan-2026-12-14.md` (§1.2, §2); итог волны A — `docs/fb33-stack26-waveA-handoff-2026-12-14.md`.
Ветка `claude/fb33-stack26`, база волны `202e116` (CI 49270177812 зелёный). Миграций нет, эталоны не тронуты (прогноз 0).

## Сделано
- `e647a5e` — замки волны B до кода (красные): `apps/core/tests/test_fb33_s26_waveB.py`.
- `e814916` — **26d** (24B-1): `apps/core/views.py::site_cblock_photo_edit` — блок только в черновике (БД-`_draft` или
  сессия `site_preview_draft`) патчит черновик, опубликованное не трогает; 404 и удаление файла — только если блока нет
  нигде. Клиент `postPhoto` (`templates/tenant/site_home.html`) при отказе пишет в строку статуса причину (400 →
  `d.error`) или «Vorschau nicht gespeichert — bitte erneut versuchen.». **24B-4** (Save чужой устаревшей вкладки
  откатывает фото): существующая сверка его НЕ ловит — `site_schema.structure_hash` фото не включает → по плану в
  roadmap `26d-stale-tab-photo` (отдельный срез с ревью черновика), JS не латали.
- `78912f3` — **26h** (24B-6): `aria-pressed` у `data-ab="vis"` (разметка + `syncBar`, зовётся при выборе и клике).
- `fdb121e` — **26e** (24B-2): `sitetemplates._apply_bundle_axes` — `sorted` копией → `realign_block_overlays` → замена.
  Тесты сборок/демо-китов (22 модуля, grep `sitetemplates|apply_look|sections_order`) — без новых падений; эталоны 0.
- `10b0966` — **26f** (24B-3): `apps/tenants/apps.py` — сброс кэша витрины **сразу и ещё раз** в
  `transaction.on_commit(..., robust=True)`. Отклонение от плана («только on_commit»): вариант «только после коммита»
  уронил 9 тестов-кандидатов (страница из кэша внутри транзакции теста), полный набор таких — неизвестен; второй сброс
  после коммита закрывает то же окно (чужой запрос закэшировал старый конфиг внутри `atomic`). `bump_storefront_cache`
  уже fail-open — 500 при сбое Redis нет.
- `1139b2d` — **26i** (24B-7): сняты `_INK_DARK`/`_INK_LIGHT`; строки срезов волны B в таблице плана — фактические файлы
  (26k зависит и от 26d: общий `docs/roadmap-next-sprints.md`).

## Локальная среда (знать волне C)
8 тестов падают локально и на базе `202e116` (CI там зелёный) — окружение, не код: `test_s15_m5e1a_home_texts.py`
(×4), `test_s15_m5e1b_home_window.py::test_refusal_alert_names_field`, `test_s15_m5e2b_seitenkopf.py::
test_empty_head_same_fallback_everywhere`, `test_fb33_e5_faq_title.py::test_storefront_default_title_bytes`,
`apps/jobs/tests/test_fb33_s21c1_rueckruf.py::test_success_is_inside_block_as_status`. Не чинить по ним код — сверять с CI.

## Ревью и гейт
- **Один круг** (django-reviewer, a11y-architect, silent-failure-hunter по `202e116..1139b2d`): CRITICAL нет.
  - django HIGH (26e): `realign_block_overlays` правит `i18n` на месте, а `apply_preview_bundle` (превью сборки на GET)
    копировал конфиг поверхностно — переводы тенанта/сессии переписывались → `f7fa912` замок, `7fe2923` правка.
  - a11y MEDIUM ×2 + silent MEDIUM ×2 (клиент `postPhoto`/`push`: нет живой области, ошибку не видно на узком экране,
    сеть молчит, редирект на вход давал «Saved ✓») → `44a091b` замок, `cb1ed9f` правка (`#home-prev-alert`
    `role="status"`, `sayPrevError`/`clearPrevError`).
- **Проверочный круг по HIGH** (django-reviewer): HIGH закрыта для всех трёх вызывающих; MEDIUM — отвязка стояла
  только под `sections_order`, а `apply_page_preset` тоже выравнивает оверлей → замок
  `test_26e_review_preset_only_bundle_preview_leaves_caller_i18n_untouched` (красный) и правка: `deepcopy(i18n)`
  перенесён в `apply_preview_bundle`. Второго HIGH нет.
- LOW → `docs/roadmap-next-sprints.md` «26d-review-low». Журнал — `docs/skill-feedback.md` (2 строки), грабля —
  `sa-block-editor`.
- **preflight `--slice`** (база `202e116`, до правки проверочного круга): ruff, i18n ✓; pytest 2932 ✓; «не гонялось» —
  импортёры `apps/core/views.py` (203 теста) — CI. После последней правки: `test_fb33_s26_waveB.py` 11 ✓, 22 модуля
  сборок/демо — 642 ✓.
- **plan_check `--verify --branch`**: 26d/26h/26e/26f/26i — без ✗ (26g/26j/26k — волна C).
- Перехватчик T-68 (180 тыс.) остановил сессию посреди ревью; продолжено после «продолжай» владельца.

## Волне C
- `docs/roadmap-next-sprints.md` правит и 26k — в таблице плана 26k теперь зависит и от 26d.
- `#home-prev-alert` (`site_home.html` под `#home-prev-status`) — общая живая область отказов Студии; новые
  fetch-клиенты Студии зовут `sayPrevError`.
- 8 локальных падений окружения (раздел выше) — сверять с CI, а не чинить.

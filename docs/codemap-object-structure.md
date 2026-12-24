# Карта области «своя структура объекта» (M6, FB-33 стопка 18)

Снято с кода 2026-12-02 (стопка 18 в `main`) для исполнителя стопки 19. План —
`docs/fb33-m6-plan-2026-11-27.md` (§4 формат, §5 писатель, §6 чтение, §7 черновик, §8 перенос,
§11 срезы, §15 замки); передачи 18a…18d — `docs/fb33-handoff-2026-11-24.md`; порядок стопок —
`docs/fb33-map.md`; инвентарь ДО реализации — `docs/audit/fb33-m6-run2-2026-11-27/inventory-run2.md`.
Ссылки «путь::имя» — символ верхнего уровня файла, номеров строк нет намеренно. Справка по файлу —
`uv run python scripts/codemap.py <файл>`, по полю — `--field structure`.

## 1. За минуту

Страница объекта на витрине (товар, услуга, номер, событие, тур, акция, категория, группа акций;
со стопки 19 — Kombi, запись блога, учитель и своя текстовая страница `seite:<slug>`)
собирается из строк (блоки, якоря разделов, строки осей), видимости и порядка разделов, шаблона
страницы, настроек типа и переводов блоков. До M6 всё это было общим на тип, а объект хранил
только отличия. M6 даёт объекту отвязанную копию всей структуры в JSON-поле `structure`.

**Три состояния поля** (`apps/core/object_structure.py::_state_value`, строгая версия —
`apps/core/object_structure.py::state_of`):

| Значение поля | Состояние | Что читается |
|---|---|---|
| `{}` | `legacy` — «не тронуто» | общая структура типа + старые отличия: `page_override`, свой хост в `site_config["page_blocks"]`, `page_style` |
| `{"v": 1}` (+ `src`, `lh`) | `inherit` — «наследует» | только общая структура типа; старое хранилище не читается нигде |
| `{"v": 1, "rows": …}` | `own` — «своя» | только копия; общая структура даёт лишь недостающие настройки и новые разделы реестра |

Мусор и незнакомая версия читаются как `inherit` (не как `legacy`). Новый объект, созданный новым
кодом, рождается `{"v": 1}` (`apps/core/models.py::structure_born`); строки, существовавшие до
миграции, и вставки старого web получают `{}` (`db_default`).

**Чтение (витрина):** поле объекта + `Tenant.site_config` →
`apps/core/object_structure.py::page` → неизменяемая `apps/core/object_structure.py::OwnPage`
→ вьюха кладёт её в контекст как `own_page` → `apps/core/detail_parts.py::page_config` подменяет
в копии конфига общий хост вида строками, разделами, шаблоном, настройками и переводами копии →
шаблоны и теги `apps/tenants/templatetags/siteui.py` рисуют как обычную общую страницу.

**Запись (кабинет):** экран «Seitenaufbau» (`apps/core/site_schema_views.py::site_schema_view`) →
операция → черновик в сессии под ключом `aufbau_own` (`apps/core/aufbau_draft.py::_own_op`) →
«Speichern» → `apps/core/aufbau_draft.py::_own_commit` → `apps/core/object_structure.py::write`
(права → проверка → блокировка `Tenant` → блокировка объекта → сверка отпечатков →
`QuerySet.update`) → сброс кэша витрины после коммита.

**Перенос (деплой):** `apps/core/structure_migration.py::migrate_schema` превращает `{}` в
`inherit` (старых данных нет) или в `own` (кандидат = то, что страница показывает сейчас), сверяя
вид «до = после»; хосты `seite:<slug>` своих страниц — туда же (`_born`, раздел 6). Старые данные не
удаляются до стопки 20 (срез M7e плана `docs/fb33-stack20-plan-2026-12-02.md`).

## 2. Хранение

### 2.1. Поля моделей

| Поле | Модели | Миграция | Формат, потолки |
|---|---|---|---|
| `structure` (JSONField, `default=structure_born`, `db_default={}`, `editable=False`) | примесь `apps/core/models.py::OwnStructureMixin` у двенадцати моделей (§8) | двенадцать файлов `*_fb33_m6_*` (§8) | формат v1 ниже; отказ, не обрезка: `STRUCTURE_MAX_BYTES` 262 144, `MAX_BLOCKS` 30, `MAX_ROWS` 80, `MAX_DEPTH` 7 |
| `key` (≤ 64, unique), `host` (≤ 48, unique) | `PromoGroupPage` в `apps/promotions/models.py` | `apps/promotions/migrations/0039_fb33_m6_promo_group_page.py` | `key` — точная строка `Promotion.group` или `sys:*`, NFC, без управляющих символов (`apps/core/object_structure.py::_check_group_key`, `GROUP_KEY_MAX`); `host` = `promo_group_host(key)` |
| `page_override` (старое) | Product, Service, StayUnit, Event, Tour, Promotion | `*_fb29_page_override` (до M6) | `{"hidden", "shown", "layout", "order", "blocks_first"}`; чистит `apps/core/object_structure.py::clean`; читается только при `{}` |
| `page_style` (старое, FB-31.7) | Category, Promotion | до M6 | код шаблона; читается только при `{}` (`apps/core/object_structure.py::page_style`) |

**Формат v1** (план §4.2; проверка — `apps/core/object_structure.py::validate`):
`rows` — каноническая форма `normalize_page_blocks` под ключом ОБЩЕГО хоста вида
(`apps/core/object_structure.py::canonical_rows`); `sections` = `{hidden, order, seen, layout}`
(`SECTION_KEYS`, `LAYOUTS`); `settings` = `{код настройки: значение}` только из
`apps/core/object_structure.py::stored_setting_codes`; `i18n` = `{язык: {id блока: {"data": …}}}`;
служебные `v`, `src` (`migrate` | `seed`), `lh` (sha1 старых данных на момент переноса). Пользователь
шлёт только `USER_KEYS`; `SYSTEM_KEYS` ставит сервер, пользовательская запись их снимает.

### 2.2. Ключи `Tenant.site_config` (public-схема)

| Ключ | Что | Статус после M6 |
|---|---|---|
| `page_blocks[<общий хост>]` (`product_detail`, `service_detail`, `stay_detail`, `event_detail`, `promo_detail`, «Alle Kategorien» либо каталог, `promo_group`) | общая структура типа — источник `inherit` и основа кандидата | живой; пишут экран типа и Студия |
| `page_blocks["<kind>:<hex>"]`, `["catalog:<slug>"]`, `["promo_group:<md5>"]` | старые свои хосты (виртуальные имена) | читаются только у `{}`; у объекта с `v` — «мёртвый хост» (`apps/core/object_structure.py::dead_hosts`), не удаляется до стопки 20 |
| `i18n.<язык>.page_blocks.<хост>` | позиционный оверлей переводов блоков хоста | для своих хостов — то же, что строкой выше; в копии переводы по `id` |
| `<kind>_detail` (ключ `siteconfig.detail_section_config_key`) | `hidden` / `order` разделов и `layout` типа | живой; у `own` перекрывается в `apps/core/detail_parts.py::page_config` |
| ключи настроек типа (`apps/core/object_structure.py::config_key`) | значения настроек | живые; копия хранит свои в `settings` |
| `promo_groups[<key>]` (`style`, `card`, `layout`) | вид группы / типа акций | `style` — старые данные группы (входит в `lh`); `card`, `layout` — текущие данные типа, в `lh` не входят (M6b4.1) |
| `_object_override` (`apps/core/object_structure.py::DRAFT_KEY`) | черновик старой формы в конфиге превью | только превью; `normalize` не хранит; у объекта с `v` не читается |

Потолки хостов `normalize` (`_MAX_OBJECT_HOSTS`, `_MAX_CATEGORY_HOSTS` — 120, `_MAX_PROMO_GROUP_HOSTS` — 40, `apps/tenants/siteconfig.py`) касаются только старого хранилища.

### 2.3. Сессия и кэш

| Где | Ключ | Что | Потолки |
|---|---|---|---|
| сессия | `aufbau_own` (`apps/core/aufbau_draft.py::OWN_KEY` = `apps/core/detail_parts.py::OWN_DRAFT_KEY`) | черновики страниц своей структуры: `{sv, copy, reset, base, shared_base, host, items, …части}` | `DRAFT_MAX_BYTES` 524 288 на черновик, `DRAFTS_TOTAL_MAX_BYTES` 1 048 576 на ключ (`apps/core/aufbau_draft.py::_check_own_size`), `MAX_DRAFTS` 10 |
| сессия | `aufbau_draft` (`apps/core/aufbau_draft.py::SESSION_KEY`) | черновики общих страниц; у кода своей структуры — «старая форма», снимается конфликтом (`apps/core/aufbau_draft.py::_drop_old_form`) | — |
| кэш Django | `m6:skipped:<схема>` (`apps/core/object_structure.py::SKIPPED_CACHE`) | памятка переноса «ПРОПУЩЕНО» | TTL `SKIPPED_TTL` 30 дней, штамп с `MEMO_VERSION` |

## 3. Единственные писатели

| Что | Писатель | Кто зовёт |
|---|---|---|
| `structure`, пользователь | `apps/core/object_structure.py::write` | только `apps/core/aufbau_draft.py::_own_commit` |
| `structure`, целая системная запись | `apps/core/object_structure.py::write_system` (`SYSTEM_CALLERS`: migrate, undo, seed, clone) | `apps/core/structure_migration.py::_write_one`, `apps/core/structure_migration.py::_undo_objects`, `apps/core/management/commands/migrate_object_structures.py::render_check` (в откатываемой транзакции), `apps/tenants/demo_kits.py::_hosts_to_structures`, `apps/tenants/demo_kits.py::_mark_legacy_groups`, `apps/core/object_structure.py::clone` ← `apps/promotions/tasks.py::_clone_structure` |
| `structure`, узкая правка «только сужение» | `apps/core/object_structure.py::patch_system` (`PATCH_CALLERS`) | `apps/core/banners.py::_drop_picks_in_structures` (banner_delete, веб), `apps/core/list_blocks.py::apply_type_scope_copies` (type_scope, веб), команды `apps/core/management/commands/detach_quick_links.py` и `apps/core/management/commands/drop_stray_site_search.py` (деплой) |
| `structure`, массовая пометка переноса | `apps/core/object_structure.py::mark_inherit_batch`, `apps/core/object_structure.py::unmark_batch` | `apps/core/structure_migration.py::_mark_mass`, `apps/core/structure_migration.py::_write_one`, `apps/core/structure_migration.py::_undo_objects` |
| `structure` клона ДО вставки | `apps/core/object_structure.py::prepare_clone` (присваивание на несохранённом экземпляре) | `apps/events/services.py::create_series` |
| строка `PromoGroupPage` | `apps/core/object_structure.py::_lock_object` (`create=True`) | писатели выше; витрина строку не создаёт |
| `page_override` (старое) | новым кодом не пишется: старый путь записи разделов (`_commit_object`/`_commit_sections`) снят стопкой 20 M7a — коды объектов идут своей структурой (`apps/core/aufbau_draft.py::is_own_code`) | — |
| старые свои хосты в `page_blocks` | новым кодом не пишутся; Студия обязана сохранять их из БД — `apps/core/object_structure.py::keep_structure_hosts` ← `apps/core/views.py::_studio_keeps_structures` | Save, автосейв, превью, откат версии Студии |
| `site_config` при «Speichern» своей страницы | `apps/core/aufbau_draft.py::_write_named_keys` — только пути `apps/core/aufbau_draft.py::OWN_CONFIG_KEYS` | `apps/core/aufbau_draft.py::_own_commit` |

Все пять мест записи колонки лежат в `apps/core/object_structure.py` (`_store`, `_lock_object`,
`mark_inherit_batch`, `unmark_batch`, `prepare_clone`). Любой `save()` колонку не пишет: примесь
вырезает поле в методе `_do_update` класса `apps/core/models.py::OwnStructureMixin`; явный
`update_fields` со `structure` — предупреждение в проде и ошибка в тестах
(`conftest.py::StructureSaveIsError`).

**Где писателей больше одного (осознанно):**
- общий хост в `page_blocks` — экран типа, Студия, киты, импорт, команды переноса (десятки мест,
  см. `uv run python scripts/codemap.py --key page_blocks`); копии от них не зависят, наследующие
  объекты меняются сразу;
- `promo_groups` — `apps/core/list_blocks.py::apply_type_scope`,
  `apps/core/list_blocks.py::apply_type_scope_copies`, экран типов акций, Студия, киты;
- части «не структура» при «Speichern» своей страницы — у каждой свой писатель: FAQ
  (`faq_content.put`), свои вопросы объекта (`apps/core/object_faq.py`), «Wo zeigen»
  (`window_banner.commit`), охват «Den ganzen Typ» (`apps/core/list_blocks.py::apply_type_scope`).
  Таблица допустимости — `apps/core/aufbau_draft.py::OWN_SIDE_PARTS`.

## 4. Читатели и резолвер

**Порядок в `apps/core/object_structure.py::page` (кто побеждает):**
1. черновик превью, если его `code` — код ЭТОГО объекта: `reset` → `inherit`; `copy` → `own`;
2. сохранённая копия (`own`) — мягкая проверка (`strict=False`) после
   `apps/core/object_structure.py::materialize`; битая копия → рисуется как `inherit`, 200,
   предупреждение один раз на процесс;
3. `inherit` — общая структура (`apps/core/object_structure.py::_shared_page`);
4. `legacy` — общая структура + старые отличия (`effective_hidden`, `effective_full_order`,
   `effective_layout`, `own_blocks`, старый хост категории и группы).

Внутри копии: раздел реестра, которого нет в `seen`, — скрыт (обязательные видны, решение 25);
`fixed_order` вида принудительно возвращает порядок реестра; настройка, которой нет в копии, —
общая (`apps/core/object_structure.py::_own_page`, `apps/core/object_structure.py::setting`).

**Точки входа рендера витрины:**

| Что | Где |
|---|---|
| вьюха детали берёт страницу (с черновиком превью и проверкой `may_view`) | `apps/core/detail_parts.py::object_page` |
| черновик превью из сессии (`?preview=1&aufbau=<код>`) | `apps/core/detail_parts.py::own_draft` |
| конфиг страницы для копии (раз на запрос) | `apps/core/detail_parts.py::request_page_config`, `apps/core/detail_parts.py::page_config` |
| порядок и якоря разделов | `apps/core/detail_parts.py::object_order`, `apps/core/detail_parts.py::own_anchors` |
| теги блоков | `apps/tenants/templatetags/siteui.py::page_blocks`, `apps/tenants/templatetags/siteui.py::object_blocks`, `apps/tenants/templatetags/siteui.py::category_blocks`, `apps/tenants/templatetags/siteui.py::promo_blocks`, `apps/tenants/templatetags/siteui.py::page_flow`, `apps/tenants/templatetags/siteui.py::list_block` |
| категория | `apps/catalog/catalog_parts.py::category_host`, `apps/catalog/catalog_parts.py::category_parts` |
| акция и группа | `apps/promotions/promo_parts.py::promo_detail_parts`, `apps/promotions/promo_parts.py::group_parts` |

**Читатели в кабинете:** `apps/core/aufbau_draft.py::own_saved` (строки экрана без черновика),
`apps/core/aufbau_draft.py::own_saved_i18n`, `apps/core/site_schema.py::own_plate`,
`apps/core/site_schema.py::gilt` и `apps/core/object_structure.py::counts` («Gilt für …»),
`apps/core/site_schema.py::own_filter` (один фильтр «своих»: копии плюс `{}` со старыми отличиями),
`apps/core/site_schema.py::own_picker_groups`, `apps/core/object_structure.py::page_row` (формы),
`apps/core/window_links.py::own_structure_code` (⚙ Студии), `apps/core/page_window.py::_category_rows`,
`apps/core/banners.py::_structures_with` (где выбран баннер).

**Пачкой, без выборки значения:** `apps/core/object_structure.py::states`,
`apps/core/object_structure.py::own_q`, `apps/core/object_structure.py::walk`. Массовые читатели
колонку откладывают (`defer("structure")` в `apps/catalog/google.py` и в листинге каталога
`apps/promotions/public_views.py`) — на таком экземпляре `state_of` бросает
`apps/core/object_structure.py::StructureDeferred`.

**Кэши и чем сбрасываются:**

| Кэш | Ключ | Сброс |
|---|---|---|
| кэш страниц витрины (главная, 404) | версия схемы | `apps/core/pagecache.py::bump_storefront_cache` в `on_commit` у `write`, `write_system` (кроме migrate), `patch_system`; при «Speichern» только частей — явно в `_own_commit`; перенос — раз на схему через `apps/core/config_migration.py::bump` |
| памятка `normalize` | поток, один слот: сам объект конфига + `id` значений верхних ключей (`apps/core/object_structure.py::_norm`) | переприсвоение верхнего ключа или новый словарь |
| памятка страницы на экземпляре (`obj._own_page`) | `id` конфига, значения поля, черновика | `refresh_from_db`, новый конфиг; наружу отдаётся копия (`apps/core/object_structure.py::_detached`) |
| `request._own_page_raw` | пара (конфиг, страница) | конец запроса |
| памятка «сохранённых» переводов (`_SAVED_I18N` в `apps/core/aufbau_draft.py`) | поток, один слот | новый конфиг, хост, флаг сброса |
| предупреждения чтения (`_WARNED`) | процесс | перезапуск |

### Ст.23 — новые имена (`map_drift`, закрытие 23st, 2026-12-13)

- `apps/core/banners.py::LISTING_PLACES` — места баннеров «Katalog» (`katalog:<код>` → url-name листинга и модуль; 23b), `OBJECT_PLACE_TYPES` — виды мест-страниц объектов.
- `apps/core/detail_parts.py::is_cart_summary, cart_summary_texts, cart_summary_shown, clean_cart_summary, put_cart_summary` + `CART_SUMMARY_REF`, `CART_SUMMARY_KEYS`, `CART_SUMMARY_MAX` — свои тексты итога корзины (23k): единственный писатель `put_cart_summary`, чистка в `normalize` и черновике, витрина — `cart_summary_shown`.
- `apps/core/site_schema.py::cart_summary_op, is_cart_summary_edit` — правка текстов итога в черновике (только `update` «Überschrift»/«Hinweis», прочее — отказ, § 312j BGB); `WINDOW_SERVICE_FIELDS` — служебные поля формы окна (`sprache`).
- `apps/core/object_structure.py::GroupCodeUnfit` — код шаблона группы акций строками не записать (23d, перенос `drop_legacy_page_keys`); `NAMES_INLINE_MAX` — до 3 имён строкой, длиннее — `<li>` (23o4, Y-8).
- `apps/core/object_faq.py::LINKS_SHOWN, LINKS_PER_KIND` — ссылки на формы объектов в подсказке общего FAQ: 8 сразу, остальное под «Alle N zeigen»; выборка вида ограничена 100 (23l).
- стенд `scripts/fb33_m6_struktur_stand.py` — сценарии 23st `gilt`, `picker`, `names`, `caps`, `parts`, `newsec` (18d-4).

## 5. Редактор

- **URL и вьюха.** `dashboard/site/aufbau/` (имя `site-schema`, `config/urls_tenant.py`) →
  `apps/core/site_schema_views.py::site_schema_view`. Страница выбирается `?seite=<код>`; код своей
  страницы — `<вид>@<старый хост>` (`apps/core/object_structure.py::code_of`), разбор —
  единственный: `apps/core/object_structure.py::ref_for_code` (точный префикс, объект жив, тип
  страницы активен). Виртуальные имена хостов остаются кодом страницы, параметром `von`, адресом ⚙
  и ключом черновика — хотя данных под ними у объекта с `v` уже нет.
- **Права.** GET страницы своей структуры — `apps/core/object_structure.py::may_view` (право списка
  вида, `Kind.list_route`), иначе 403 `templates/tenant/schema_no_access.html`. Запись — оба права:
  `site-schema` POST и маршрут формы вида (`Kind.edit_route`) —
  `apps/core/object_structure.py::require`; каждая точка входа черновика зовёт
  `apps/core/aufbau_draft.py::_require` первым действием. `force` снимает только конфликт
  отпечатка. Маршруты — `apps/core/view_perms.py`.
- **Черновик** (`apps/core/aufbau_draft.py`). Рабочий — `_own_working`: отпечаток поля (`base`,
  `apps/core/object_structure.py::fingerprint`) и общей структуры (`shared_base`,
  `apps/core/object_structure.py::shared_fingerprint`), строки редактора `items` от
  `apps/core/object_structure.py::candidate`. После каждой операции `_own_sync` переводит строки
  в копию (`_items_body`), сверяет «ничего не потеряно» (`_check_no_loss`), зовёт `validate`. Копия
  равна тому, что страница показывает без черновика, → `copy = None` (состояние A); первая копия →
  объявление A2 (`apps/core/aufbau_draft.py::a2_note`) и отметка «пропущено переносом»
  (`apps/core/object_structure.py::was_skipped`). Операции: `reset` (флаг, сайт не меняется до
  «Speichern»), `adopt` (только категория), настройка ★ (`_own_setting_op`), отмена окна
  (`_own_cancel`). Рабочий словарь редактора — без чужих своих хостов (`_own_config`).
- **Конфликты.** `write` сравнивает `base` с отпечатком поля под блокировкой; для первой копии —
  ещё `shared_base`. Расхождение — `apps/core/aufbau_draft.py::DraftConflict`. Ожидание
  блокировки вебом ограничено (`apps/core/object_structure.py::web_lock_timeout`, 3 с).
- **Экран.** Плашка A/B — `apps/core/site_schema.py::own_plate` →
  `templates/tenant/_schema_own.html` (включается из `templates/tenant/site_schema.html`). Сброс —
  ссылка `?seite=<код>&zuruecksetzen=1` → `templates/tenant/schema_reset.html` со списком потерь
  (`apps/core/site_schema.py::reset_confirm` → `apps/core/object_structure.py::losses`), POST
  `op=reset`. Панель настроек страницы — `apps/core/site_schema.py::own_settings_config`.
- **`static/js/aufbau.js`.** Улучшение поверх: ссылка сброса открывает нативный `<dialog>` с блоком
  `data-schema-reset-box` страницы подтверждения (текст один и тот же); объявления сервера
  с меткой `data-schema-say` (A2) повторяются в живой области и в окне блока; фокус после удаления
  — на «⋯» соседней строки; вопрос при уходе с несохранённым черновиком (`data-ps-leave`).
- **Без JS** работает всё: сброс — отдельная страница, операции — обычные POST с редиректом.
- **Форма объекта** структуру не пишет: строка «Seite im Shop» —
  `templates/tenant/_object_page_row.html`, данные — `apps/core/object_structure.py::page_row`
  (состояние, число своих блоков, ссылка только при праве). У нового объекта строки нет.
- **Студия.** ⚙ страницы со своей структурой ведёт в «Seitenaufbau» (`apps/core/window_links.py::own_structure_code`).

## 6. Перенос данных

Ядро — `apps/core/structure_migration.py`, команда —
`apps/core/management/commands/migrate_object_structures.py::Command`. Одна схема за вызов; схема
— сайт соединения.

**Стадии `apps/core/structure_migration.py::migrate_schema`:**
1. отказ внутри чужой транзакции (`_assert_outermost`); чтение конфига и памятки пропусков;
2. отчёт о хостах (`_scan_hosts`) и незнакомых версиях (`_unknown_versions`);
3. по каждому виду из `KINDS`: объекты `{}` (`_objects`; у товара и акции — вместе с корзиной,
   `TRASH_KINDS`); `lh` = `apps/core/structure_migration.py::legacy_hash`;
4. старых данных нет (`EMPTY_LH`) → массовая пометка `inherit` пачками ≤ `MIGRATE_BATCH` 500 со
   `skip_locked` (`_mark_mass`);
5. старые данные есть → `_one`: кандидат (`candidate`; равен общей → тоже `inherit`) → сверка
   `apps/core/structure_migration.py::signature` «до = после» → сверка HTML (`render_check`, не
   больше N объектов на вид) → запись своей внешней транзакцией `atomic(durable=True)` под
   блокировкой сайта с перепроверкой хэша конфига и `lh` объекта (`_write_one`);
6. в `finally` — памятка пропусков и один сброс кэша на схему.

**Причины «ПРОПУЩЕНО»** (константы `SKIP_*`): `signature`, `render`, `render_error`, `invalid`,
`busy`, `changed`, `unchanged` (памятка: с прошлого пропуска ничего не менялось), `error`.
Пропущенный объект остаётся `{}` и читается старым путём.

**Флаги команды:** `--schema S` (`public` — отказ); `--dry-run` (тот же отчёт без записи; сверка
HTML всё равно пишет копию в откатываемой транзакции); `--verify-render N|all` (по умолчанию
`VERIFY_RENDER_DEFAULT` 3 на вид); `--residue` (`apps/core/structure_migration.py::residue_schema`);
`--undo` (`apps/core/structure_migration.py::undo_schema`); `--max-seconds N` (O2: после срока
объекты и схемы не начинаются — начатый объект доигрывает, прочие объекты схемы — `left`, схемы —
«не дошли», код ≠ 0; срок идёт в `migrate_schema(deadline=…)`). «Готово» и код 0 — только без
пропусков, занятых строк, сбоев, остатка и заметки `version` (`FAILING_NOTES`; `overcap`/`ghost` —
сведения, код не меняют).

**Остаток (`--residue`):** объект `{}` со старыми данными (`legacy`) или с неразбираемыми
(`invalid`); объект с `v`, у которого старые данные есть и отпечаток не равен `lh` (`lh` — правка
старым web после переноса; `no_lh` — пометка без `lh`). Мёртвые хосты — только числом в заметках.

**Откат (`--undo`)** — новым кодом ДО отката кода: `inherit` от переноса — пачками в `{}`; копии
от переноса — по одной и только при совпавшем `lh` (системные страницы — `not_objects_q` — не
трогаются, O2; их копии — заметкой-сведением `NOTE system`, код не меняют); сброшенные владельцем, правленные и клоны остаются с `v`. Памятка пропусков снимается до и после прохода.

**`scripts/deploy.sh`:** функция `migrate_structures_step` — последним из переносов, после подъёма
нового web: `run_locked migrate_object_structures --max-seconds $STRUCTURES_MAX_SECONDS` (600, не
больше `OPS_LOCK_TIMEOUT`); остаток команда сверяет сама (по дошедшим схемам), `--residue` по всем
— при любом коде ≠ 0, для сведения, без второго WARN (O2, 18d-5); сбой и пропуски деплой не
останавливают (один `warn_step`). Сидер пишет структуры через `apps/tenants/demo_kits.py::_seed_write`
— с `lock_timeout` переноса и возвратом прежнего значения (O2, 18d-7); занятая строка — хост в
`busy` `apply_kit`, кит в сбоях без отпечатка; группы — строгим
`apps/core/object_structure.py::live_groups` (сбой БД роняет кит; единственный вход, M7a). Миграции схем идут под `PGOPTIONS=-clock_timeout=3000`.

**Флаги окружения.** Своего флага у M6 нет. `PAGE_LEGACY_READ` (настройка в
`config/settings/base.py`, читает `apps/core/page_axes_migration.py`) — откат FB-31.7 (старые коды
шаблонов); на объект с `v` не действует: `apps/core/object_structure.py::page_style` для него
пуст и при `PAGE_LEGACY_READ=1`. Шаг `materialize_page_axes` (FB-31.7) видит только объекты `{}`
(`apps/core/page_axes_objects.py::touched_q`, `apps/core/page_axes_objects.py::build_index`);
остаток FB-31.7 — `apps/core/page_axes_residue.py::tenant_residue`. В тестах — флаг модуля
`M6_LEGACY_OBJECTS = True` (`conftest.py::legacy_objects_seam`: вставленный объект получает `{}`).

**Сидер китов:** `apps/tenants/demo_kits.py::_hosts_to_structures` (хосты кита → структуры через `candidate(legacy=True)` и `write_system(caller="seed")`), `apps/tenants/demo_kits.py::_mark_legacy_groups`; хост `seite:<slug>` кита — в структуру своей страницы (`_host_ref`), мёртвый хост снимается, системный слаг не трогается; `SEEDER_VERSION` 27 — `apps/tenants/demo_fingerprint.py`.

**Рождённые копии `seite:` (M6g1).** Своя страница `ContentPage` с `structure` ровно `{"v":1}` и
непустым хостом `seite:<slug>` (страница создана после стопки 18, но хост писал старый web) —
`apps/core/structure_migration.py::_born`: копия хоста пишется `write_system(caller="migrate", lh=…)`,
отметка — `{"v":1,"lh":H}` без `src` (два прохода `_step`). `lh` у `write_system` разрешён только
для `caller="migrate"`, видов `BORN_KINDS` (`{"text"}`, признак `Kind.born_legacy` в `KINDS`) и пустого
поля. Пользователь, записав структуру вида из `BORN_KINDS`, тоже ставит `lh` (`_user_lh`) —
поэтому сброс владельцем не оживает при повторном переносе; `_marked_lh` считает `lh` без `src`.
Хосты для сверки — `_scan_text_hosts` (минус `text_system_slugs()`); адрес сверки HTML —
`reverse("storefront-content-page")`; `render_check(..., born=True)` без копии-блоков — ошибка.
Откат `--undo` возвращает рождённые копии в `{}` → шаг [8] после отката даёт WARN (остаток legacy).

**Старый хост читает ли объект** — одна функция `apps/core/object_structure.py::reads_old_host`
(витрина, вкладка «Blöcke», экран «Seitenaufbau», счёт «Seiten»; M6g2 H1).

## 7. Переводы блоков

- У общей страницы и у `{}` — позиционный оверлей `i18n.<язык>.page_blocks.<хост>` (i-й элемент
  — i-й блок хоста).
- У копии — по `id` блока в `structure["i18n"]`. Кандидат переводит позицию в `id`
  (`apps/core/object_structure.py::_overlay_by_id`); при рендере обратно в позицию — метод `overlay`
  класса `apps/core/object_structure.py::OwnPage`, его зовёт `page_config`.
- Окно переводов: `apps/core/block_i18n.py::_own_host` решает «страница своей структуры»;
  «сохранённое» берётся из `apps/core/aufbau_draft.py::own_saved_i18n`
  (`apps/core/block_i18n.py::_block_entry`); правки окна лежат в черновике под
  `apps/core/block_i18n.py::DRAFT_KEYS` (`btr`, `btr_base`) и вливаются в копию через
  `apps/core/block_i18n.py::apply_own` в `_own_sync`. Пишет их писатель копии, не `site_config`.
- `apps/core/block_i18n.py::apply` (оверлей хоста) для своих страниц тексты блоков не пишет.
- Проверка: язык должен быть включён у сайта, перевод — только у существующего `id`; потолки длины
  — как у поля блока (`apps/core/object_structure.py::_check_i18n`). Чтение мягкое: снятый язык
  копию не ломает.
- Сброс (`reset`) снимает и ключи `btr` черновика. Метка «не переведено» на витрине —
  `apps/tenants/templatetags/siteui.py::_untranslated_ids`.
- FAQ и заголовок FAQ — не часть копии: общие ключи `faq`, `section_titles.faq` (и их `i18n`),
  пишутся по `OWN_CONFIG_KEYS`.

## 8. Виды объектов

Реестр — `apps/core/object_structure.py::KINDS` (двенадцать видов: восемь стопки 18 и `combo`,
`blog_post`, `teacher`, `text` стопки 19). Поле `structure` и охрана `save` есть у двенадцати моделей.

| Вид (`KINDS`) | Модель | Миграция поля | Общий хост | Вьюха витрины (`object_page`) | Строка формы (`page_row`) |
|---|---|---|---|---|---|
| `product` | `Product` | `apps/catalog/migrations/0047_fb33_m6_product_structure.py` | `product_detail` | `apps/promotions/public_views.py::product_detail` | `apps/catalog/views.py::product_edit` |
| `category` | `Category` | `apps/catalog/migrations/0048_fb33_m6_category_structure.py` | по конфигу (`shared_category_host`) | `apps/promotions/public_views.py::product_list` | `apps/catalog/views.py::category_edit` |
| `service` | `Service` | `apps/booking/migrations/0046_fb33_m6_service_structure.py` | `service_detail` | `apps/booking/public_views.py::_service_rich_context` | `apps/booking/views.py::_service_structure_ctx` |
| `stay` | `StayUnit` | `apps/stays/migrations/0050_fb33_m6_unit_structure.py` | `stay_detail` | `apps/stays/public_views.py::unterkunft_unit` | `apps/stays/views.py::_structure_ctx` |
| `event` | `Event` | `apps/events/migrations/0040_fb33_m6_event_structure.py` | `event_detail` | `apps/events/public_views.py::veranstaltung_detail` | `apps/events/views.py::event_edit` |
| `tour` | `Tour` | `apps/events/migrations/0041_fb33_m6_tour_structure.py` | `event_detail` (делит с событием) | `apps/events/public_views.py::tour_detail` | `apps/events/views.py::tour_edit` |
| `promo` | `Promotion` | `apps/promotions/migrations/0038_fb33_m6_promotion_structure.py` | `promo_detail` | `apps/promotions/public_views.py::_detail_ctx` | `apps/promotions/views.py::promotion_edit` |
| `promo_group` | `PromoGroupPage` (новая таблица) | `apps/promotions/migrations/0039_fb33_m6_promo_group_page.py` | `promo_group` | `apps/promotions/public_views.py::promotion_list` | нет своей формы (право — форма акции) |
| `combo` | `Combo` | `apps/catalog/migrations/0049_fb33_m6_combo_structure.py` | `combo_detail` | `apps/orders/public_views.py::combo_detail_public` (поток разделов — `_combo_flow`, при сбое `_safe_combo_flow` → прежняя разметка) | `apps/catalog/views.py::combo_edit` |
| `blog_post` | `BlogPost` | `apps/events/migrations/0042_fb33_m6_blogpost_structure.py` | `blog_post` | `apps/events/public_views.py::blog_detail` | `apps/events/views.py::blog_edit` |
| `teacher` | `Teacher` | `apps/events/migrations/0043_fb33_m6_teacher_structure.py` | `teacher_detail` (новый хост и тип «Lehrerseite») | `apps/events/public_views.py::lehrer_detail` | `apps/events/views.py::teacher_edit` |
| `text` | `ContentPage` (только свои страницы; системные слаги — не объекты, `text_host`, `not_objects_q`) | `apps/core/migrations/0022_fb33_m6_contentpage_structure.py` | `textseite` (новый хост и тип «Textseite») | `apps/core/content_page_views.py::storefront_page` (`_text_blocks`, `apps/core/detail_parts.py::flow_ctx`) | `apps/core/content_page_views.py::_page_row` |

Свойства вида задаёт `apps/core/object_structure.py::Kind`: `object_page` (хост `<kind>:<hex>`),
`shares_sections`, `has_layout` (нет у акции, категории, группы), `orderable` (событие, тур,
услуга, Kombi, своя страница — `ORDERABLE_MODULES`; у Kombi и «Textseite» порядок двигается и в общей
странице — `apps/core/detail_parts.py::UNPINNED_MODULES`, зеркало `apps/tenants/siteconfig.py::UNPINNED_ORDER_MODULES`),
`fixed_order` (товар, номер, акция). У четырёх видов стопки 19 старого хранилища нет (`module` пуст,
`_has_override` — ложь), кроме хоста `seite:<slug>` своей страницы (переносит M6g1). Адрес группы — ключ (`Ref.key` — строка), у
остальных — pk. Корзину перенос видит только у товара и акции (`TRASH_KINDS`).

## 9. Замки, эталоны, стенды

**Тест-файлы области** — каталог `apps/core/tests/`, имена `test_fb33_m6<срез>*.py`: `m6a1` — поле
и охрана `save`; `m6a2`, `m6c2a` — ядро (писатель, читатель, реестр, группа); `m6b1`, `m6b1b` —
витрина и листинги; `m6b2` — обходчики и клоны; `m6b3`, `m6b3_1`, `m6b4_1` — перенос; `m6c1` —
Студия; `m6c2`, `m6c2b` — черновик и права; `m6c3`, `m6c4` — экран и формы. В других приложениях:
`apps/catalog/tests/test_fb33_m6c4_form_row.py`, `apps/tenants/tests/test_fb33_m6b4_seed.py`,
`apps/tenants/tests/test_fb33_m6b4_1_groups.py`. Общие помощники — `apps/core/tests/test_fb33_m6a2_support.py`.

**Сторожа, которые сработают у стопки 19 первыми:**

| Замок | Файл | Что держит |
|---|---|---|
| равенство шести списков видов выводу из `KINDS` | `apps/core/tests/test_fb33_m6a2_registry.py` | `site_schema.OBJECT_KINDS`, `_OBJECT_MODELS` — литералы; новый вид с `object_page=True` требует правки каждого (`aufbau_draft.OBJECT_EDIT_VIEWS` снят ревью M7a №6; маршрут формы — `KINDS[...].edit_route`) |
| `SYSTEM_CALLER_FILES`, `WALKERS`, `test_m6_system_callers_cover_walkers` | тот же файл | кто вправе звать `write_system` и `patch_system`; обходчик обязан иметь строку `PATCH_CALLERS`; лишних в перечне нет (M7a, 18d-9) |
| AST «колонку пишет только писатель» | тот же файл | присваивание и `update(structure=…)` вне ядра |
| `test_m6_do_update_signature_matches_django` | `apps/core/tests/test_fb33_m6a1_field.py` | закрытое API Django под охраной `save` |
| `test_m6_legacy_flag_modules_only_shrink` | тот же файл | список модулей с `M6_LEGACY_OBJECTS` только сокращается (сейчас 80 модулей) |
| `test_m6_readers_classified` | `apps/core/tests/test_fb33_m6b1_readers.py` | перечень читателей А / Б / В; xfail снят стопкой 19: строка А читает через `page()` или записана в `A_ENTRY` (свой вход) либо `A_RAW` (сырое поле) |
| `test_m6_side_parts_table_is_complete`, `test_m6_object_commit_writes_only_named_config_keys` | `apps/core/tests/test_fb33_m6c2_draft.py` | `OWN_SIDE_PARTS` и `OWN_CONFIG_KEYS` |
| `test_m6_walkers_cover_structures` | `apps/core/tests/test_fb33_m6b2_writers.py` | обходчики формата блоков доходят до копий |
| бюджет запросов экрана и строки объекта | тесты экрана M6c3 | подняты осознанно (передача 18c) |

**Эталоны.** Сторожа «до» без пересъёмки: `apps/core/tests/golden_fb31p5` (детальные со своей
схемой), `apps/catalog/tests/golden_fb3016`, `apps/promotions/tests/golden_fb31p3` — в двух
режимах (legacy с флагом шва и born через `candidate(legacy=True)` → `write_system`). Экран:
`apps/core/tests/golden_fb33m3` (M6c3 переснял 6 файлов разметки). Прогноз стопки 19 по плану
§12.2: M6e2 — 34 файла (новый пункт «Textseite» в выборе страниц). Модули эталонов рендера —
`apps/core/tests/test_fb31p5_detail_golden.py`, `apps/core/tests/test_fb31p5_object_golden.py`,
`apps/core/tests/test_fb32_s6_pages_golden.py`, `apps/core/tests/test_fb31p4_listing_golden.py`.

**Стенды:** `scripts/fb33_m6_struktur_stand.py` (экран: A2, сброс с JS и без, фокус, права),
`scripts/fb33_m6_form_stand.py` (семь форм, строка «Seite im Shop»), обход владельца
`scripts/fb33_m3_9_owner_stand.py`; каркас — `scripts/standlib.py`. Перенос — репетиция на копии:
`migrate_schemas` → `--dry-run` → `--verify-render all` → повтор (0 изменений) → `--residue` (код
0) → витрина; откат — `--undo`.

## 10. Ловушки

1. **`{}` и `{"v": 1}` — разные состояния.** Тест или сидер, создающий объект, получает `inherit`
   и старого хоста не видит; старое хранилище нужно — флаг `M6_LEGACY_OBJECTS` у модуля (а после
   `bulk_create` — явный `update(structure={})`: сигнал не шлётся).
2. **`save()` колонку не пишет никогда**, даже с `update_fields`. Запись «через экземпляр» молча
   пропадёт в проде и упадёт в тестах. Только входы писателя.
3. **Переименование или удаление `structure_born`** ломает двенадцать миграций, которые её
   импортируют.
4. **Новый вид в `KINDS`** без правки литералов `site_schema.OBJECT_KINDS`,
   `_OBJECT_MODELS` — красный замок реестра (рядом ещё литералы
   без замка: `_OBJECT_EDIT_URLS`, `OBJECT_WORDS`, `_OBJECT_PREVIEW_ROUTES`);
   `siteconfig.OBJECT_HOST_KINDS` и регулярка хоста выводятся из `KINDS` при импорте, то есть
   меняется и `normalize` (какие хосты считаются объектными и попадают под потолок 120).
5. **Порядок блокировок — `Tenant` → объект, режим `FOR NO KEY UPDATE`.** Обратный порядок или
   `FOR UPDATE` в той же транзакции — взаимоблокировка с писателем (ревью db-5).
6. **`rows` копии лежат под ключом ОБЩЕГО хоста.** Смена правил `normalize_page_blocks` для общего
   хоста (сжатие якорей, маркер списка, строки осей) меняет каноническую форму: сохранённые копии
   перестают проходить строгую проверку при записи и расходятся в «плашке» с кандидатом.
7. **Раздел, добавленный в реестр `detail_sections`,** у копий появляется скрытым (обязательный —
   видимым); раздел, убранный из реестра, читатель молча пропускает. `fixed_order` игнорирует
   `sections.order` копии.
8. **`patch_system` принимает только сужение.** Обходчик, который что-то добавляет в копию, получит
   `SchemaError("widen")` и откат пачки. Расширять копии можно только `candidate` + `write_system`
   (так сделали переводы китов).
9. **`_norm` помнит конфиг по идентичности верхних ключей.** Мутация вложенного словаря на месте
   без переприсвоения ключа даёт устаревшую нормализацию в том же потоке. Результат `_norm` не
   мутировать.
10. **Отложенное поле.** `.defer("structure")` или `.only(…)` + `state_of` или `page` =
    `StructureDeferred`. Старые функции (`_peek`) на таком экземпляре видят «не тронуто» — тихо
    неверный ответ.
11. **Кэш витрины сбрасывает писатель, а не запись поля.** Любой новый путь записи мимо `write` /
    `write_system` / `patch_system` оставит главную и 404 устаревшими; в тестах TTL 0 — дефект
    невидим. Перенос сбрасывает раз на схему, поэтому `write_system(caller="migrate")` сам не
    сбрасывает.
12. **Студия и хосты своих структур.** Любая запись `site_config` из собранного Студией конфига
    мимо `apps/core/views.py::_studio_store` затрёт старые хосты объектов `{}` (у них это
    единственные данные). Замок AST.
13. **«Speichern» своей страницы пишет в конфиг только `OWN_CONFIG_KEYS`.** Новая часть «не
    структура» (пример стопки 19 — SEO страницы `seite:`, `OWN_ONLY_PARTS`) без строки в `OWN_SIDE_PARTS` или `OWN_ONLY_PARTS` и пути в
    `OWN_CONFIG_KEYS` — молча не сохранится, плюс красный замок полноты таблицы.
14. **Репетиция R1 (закрыто):** кандидат категории «свои оси без своих блоков» уводил блоки общего
    хоста из положения над ★ под ★ — порядок блоков категории делится по маркеру списка, как на
    старой витрине (`apps/core/object_structure.py::_legacy_category_rows`). Сверка подписи этого
    не ловила — ловит только рендер; при правке кандидата гонять `--verify-render all`.
15. **Репетиция R2 (закрыто):** `--undo` не снимал памятку пропусков — повторный перенос писал
    «SKIPPED unchanged» по отметке до отката. Правка сверки (подписи, рендера) без подъёма
    `MEMO_VERSION` даёт то же залипание на 30 дней.
16. **Репетиции R3 и R4.** R3 (закрыто): перенос говорил «Готово», а `--residue` следом — «НЕ
    ГОТОВО»; теперь команда сама считает остаток после записи. R4: ключа кита `mode` нет, верный
    — `clothing` (ошибка сценария репетиции, не кода).
17. **Репетиция M6b4-2 (закрыто в M6b4.1):** после пересева демо у групп акций оставался остаток
    `no_lh`. `lh` группы = хост + переводы + `style`; `card` и `layout` записи `promo_groups` —
    текущие данные типа и в `lh` не входят. Добавление поля в `_legacy_data` меняет `lh` всех
    объектов: после первого боевого переноса формулу менять нельзя без версии.
18. **Слаг категории и «claimed».** Хост категории привязан к слагу, слаг мёртвой категории
    освобождается и занимается заново: перенос не копирует данные хоста, уже отданного помеченному
    владельцу (`CLAIM_KINDS`). Страницы `seite:<slug>` стопки 19 — тот же класс.
19. **Черновик приходит от клиента.** Код страницы и копия в сессии не доверенные: права — до
    чтения черновика, превью применяет черновик только к объекту с тем же кодом и только при
    `may_view`. Новая точка входа черновика без `_require` — дыра (ревью M6c2b).
20. **«Старые данные» — одно определение `apps/core/object_structure.py::legacy_data`** (отпечаток
    `lh` переноса; `has_legacy_data` — его `bool`, M7a 18d-2). **«Страница выглядит своей» —
    `looks_own`** (строка «Seite im Shop», клон серии): то же сравнение, что у переноса
    (`legacy_body` — его зовёт `structure_migration._prepare`): код шаблона и переводы без строк
    своей не делают (ревью M7a №1). Счёт `counts`/`own_filter`/`counted_own` — запрос: хосты со
    строками (`legacy_blocks` по нормализованному конфигу: пустой список и хост из одних
    выброшенных `normalize` блоков — общая) и `page_override` (`legacy_q`); замок равенства с
    `_prepare` — `apps/core/tests/test_fb33_s20_m7a.py::test_m7a_page_row_matches_own_filter`.
    **Остаток расхождения (осознанно):** счёт запросом кандидата не собирает — объект `{}` с
    no-op `page_override` (страница та же, что общая) и с хостом, равным копии общих блоков,
    он считает «своими», а перенос, строка и клон — «наследует»; замок, фиксирующий это, —
    `apps/core/tests/test_fb33_s20_m7a.py::test_m7a_noop_override_counted_own_but_inherits`.
    `looks_own` без старых данных (`legacy_data` пуст) — сразу «наследует», как `_step`.

### Точки стопки 19, которых нет в разделах выше

| Что | Где | Зачем знать |
|---|---|---|
| Код страницы объекта без запросов | `apps/core/aufbau_draft.py::object_code`, `apps/core/aufbau_draft.py::_text_page_code` | `text` и `text@versand` — хосты ТИПА, не объекты; объект — только `seite:<slug>` своей страницы |
| Право править страницу | `apps/core/aufbau_draft.py::may_edit` | то же правило, что у входов черновика; без права экран — «Nur ansehen» (`apps/core/site_schema_views.py::_read_only_rows`) |
| SEO своей страницы — часть черновика вне копии | `apps/core/aufbau_draft.py::OWN_ONLY_PARTS`, `apps/core/aufbau_draft.py::SEO_KINDS`, `apps/core/aufbau_draft.py::_own_seo_op`, `apps/core/aufbau_draft.py::OWN_HOST` | «Speichern» пишет только изменённые поля SEO и только хост открытой страницы |
| Закреплённые 🔒 разделы | `apps/core/detail_parts.py::locked_keys`, `apps/core/detail_parts.py::locked_in_place` | «Kontakt» у «Über uns», «Versandkosten» у «Versand» (PAngV) — не скрываются, стоят на месте реестра |
| Превью черновика не кэшируется | `apps/core/detail_parts.py::draft_applies` | ответ с применённым черновиком — `no-store`; условия те же, что у `object_page` |
| Параметр `von` | `apps/core/site_schema.py::path_page_visible`, `apps/core/site_schema.py::seen_objects` | страница должна существовать и быть видна посетителю; без второго запроса |
| Образец типа «Textseite» | `apps/core/site_schema.py::text_type_preview_url` | один запрос, зовёт только экран с выбранным типом (замки числа запросов) |
| Общие блоки типа на экране объекта | `apps/core/site_schema.py::_shared_rows_kind` | вид по префиксу хоста из `KINDS`, включая `seite:<slug>` |
| Системный слаг — не объект | `apps/core/object_structure.py::_system_text`, `apps/core/object_structure.py::text_host`, `apps/core/object_structure.py::not_objects_q` | запись копии на «Über uns»/«Versand» — отказ `gone` |
| «Старые свои» объекты | `apps/core/object_structure.py::legacy_q` | одно условие для счёта `counts` и выбора `site_schema.own_filter` |
| Маркер `lh` | `apps/core/object_structure.py::_lh_allowed`, `apps/core/structure_migration.py::_is_born` | `lh` без `src` — только у `BORN_KINDS`; иначе сброс владельца ожил бы на повторном переносе |
| Вид без читателя витрины | `apps/core/aufbau_draft.py::NOT_YET_EDITABLE` | сейчас пуст; новый вид в `KINDS` сначала ставится сюда (замок `test_m6d1_new_kinds_not_editable_until_readers`) |
| Вкладка «Blöcke» формы страницы | `apps/core/content_page_views.py::_own_tab_source` | читает ту же страницу, что витрина (`detail_parts.object_page`) |

## 11. Срезы стопки 19 (сделаны, 19a/19b; ветка `claude/fb33-stack19`)

Рамка — план §10, строки срезов — §11; свой план-док стопки 19 пишется в её начале. Ниже — какие
места этой карты тронет срез (файлы — из строки среза плана).

| Срез | Что делает | Места карты |
|---|---|---|
| M6d1 | виды `combo`, `blog_post`, `teacher`, `text` в `KINDS`; хосты `teacher_detail`, `textseite`; тип «Lehrerseite»; раскрепить порядок разделов Kombi и «Textseite» | §8 (реестр `Kind`), §9 (замок шести списков, `PAGE_BLOCK_HOSTS` в `apps/tenants/siteconfig.py`), `apps/core/detail_parts.py::FIXED_ORDER_MODULES`, `apps/core/detail_sections.py`, `apps/core/studio_pages.py`, `apps/core/content_pages.py`; ловушки 4, 6, 7 |
| M6d2 | витрина Kombi, блога, учителя читает через `page()` | §4 (точки входа): `apps/orders/public_views.py::combo_detail_public`, `apps/events/public_views.py::blog_detail`, `apps/events/public_views.py::lehrer_detail`; шаблоны `templates/storefront/combo_detail.html`, `templates/storefront/blog_detail.html`, `templates/storefront/lehrer_detail.html`; адрес блога и тура — по слагу (`_OBJECT_PREVIEW_ROUTES` в `apps/core/site_schema.py`); замок `test_m6_readers_classified` |
| M6e1 | «Textseite» на витрине: `ContentPage.structure` наследует `textseite` | `apps/core/content_page_views.py::storefront_page`, `templates/storefront/content_page.html`, теги `apps/tenants/templatetags/siteui.py`; `info` и `versand` — не строки моделей, остаются хостами типа |
| M6e2 | экран и черновик для новых видов, пункт «Textseite» в выборе страниц | §5: `apps/core/site_schema.py`, `apps/core/aufbau_draft.py` (`OWN_SIDE_PARTS`, `OWN_CONFIG_KEYS` + `seo.pages.<хост>`), `apps/core/site_schema_views.py`, `templates/tenant/site_schema.html`; эталоны — прогноз 34; ловушки 13, 19 |
| M6g1 | перенос `seite:<slug>` → `ContentPage.structure`; импорт CS-Cart через писателя | §6: `apps/core/structure_migration.py` (`_legacy_data`, `TRASH_KINDS`, `CLAIM_KINDS`), команда (`_ROUTES`, `_object_path`), `scripts/deploy.sh`, `apps/imports/cscart.py::apply_pages`; §3 (`SYSTEM_CALLERS`: импорт идёт из веба — по плану нужен `write` с правами, а не `write_system`); ловушки 15, 17, 18 |
| M6f1 | строка «Seite im Shop» в формах Kombi, блога, учителя, своей страницы | §5: `page_row`, `Kind.like_all`, `templates/tenant/_object_page_row.html`; формы `templates/catalog/combo_form.html`, `templates/events/blog_edit.html`, `templates/events/teacher_form.html`, `templates/tenant/content_page_form.html`; вьюхи `apps/catalog/views.py`, `apps/events/views.py`, `apps/core/content_page_views.py` |
| M6g2 | сидеры и стенд стопки 19 | §6: `apps/tenants/demo_kits.py::_hosts_to_structures`, `SEEDER_VERSION` в `apps/tenants/demo_fingerprint.py`; новый стенд по образцу `scripts/fb33_m6_struktur_stand.py` |

### Стопка 20 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/core/object_structure.py::applies_draft` — черновик превью применится к странице этого объекта (код совпал и несёт сброс или копию-словарь); одно правило для `apps/core/object_structure.py::page` и `apps/core/detail_parts.py`. `apps/core/object_structure.py::skipped_key` — ключ объекта в памятке пропущенных (`<вид>:<pk>`, у группы акций — md5 старого хоста); зовёт `apps/core/structure_migration.py`. `apps/core/object_structure.py::LOCK_TIMEOUT_CALLERS` — вызовы (`migrate`, `undo`), берущие блокировку тенанта с `lock_timeout` (истечение — `OperationalError` 55P03, а не вечное ожидание); сидер ставит свой (стопка 20 M7a).
- Снятие старых ключей шаблонов страниц (B4, команда `drop_legacy_page_keys`, ops владельца): `apps/core/page_axes_migration.py::drop_tenant` (расчёт `apps/core/page_axes_migration.py::drop_plan`, запись одной транзакцией со снимком; итог `apps/core/page_axes_migration.py::DropOutcome`; битые настройки — `apps/core/page_axes_migration.py::BrokenConfig`; запись не дошла до коммита — `apps/core/page_axes_migration.py::DropRolledBack`), откат `apps/core/page_axes_migration.py::drop_undo_tenant` (id снимка — `apps/core/page_axes_migration.py::drop_snapshot_id`). Адреса старых кодов — `apps/core/page_axes_migration.py::legacy_keys` (подпись `apps/core/page_axes_migration.py::key_label`), копия без ключа — `apps/core/page_axes_migration.py::without_legacy_key`, снятые, но не читавшиеся видом — `apps/core/page_axes_migration.py::unread_keys`, вложенные копии (черновик, история, переводы; не трогаются, только отчёт) — `apps/core/page_axes_migration.py::nested_legacy`, пометка битой копии `apps/core/page_axes_migration.py::NESTED_BROKEN`. Константы: `apps/core/page_axes_migration.py::SITE_KEYS` и `apps/core/page_axes_migration.py::SITE_DEFAULT_KEYS` (общие со сверкой остатка), `apps/core/page_axes_migration.py::DROP_TOUCHED` (тронутые ключи верхнего уровня), `apps/core/page_axes_migration.py::DROP_LABEL`, `apps/core/page_axes_migration.py::DROP_REASON`, `apps/core/page_axes_migration.py::DROP_AUDIT_ACTION` (`tenant.site_config_cleanup`), `apps/core/page_axes_migration.py::RACED` (настройки менялись все попытки). `apps/core/page_axes_residue.py::view_groups` — группы акций, чей вид сверяется (живые, со своей записью, без групп со своей структурой); зовут `drop_tenant` и сверка остатка.
- `apps/promotions/tasks.py::live_offer_q` — описано в карте `docs/codemap-deals-money.md` (раздел «Стопка 20»).
- `apps/tenants/management/commands/seed_demo_tenants.py::SeedIncomplete` — кит засеян не полностью (структура хоста не записана: строка занята, параллельный писатель, ошибка данных); `apps/tenants/management/commands/seed_demo_tenants.py::SEED_INCOMPLETE_NAMED` — сколько хостов назвать в строке «✗» (5).
- `apps/core/pagecache.py::NOT_FOUND_LOCK_TTL` — описано в карте `docs/codemap-storefront.md` (раздел «Стопка 20»).
- `apps/tenants/siteconfig.py::list_matches` — описано в карте `docs/codemap-i18n.md` (раздел «Стопка 20»).

### Стопка 21 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/core/object_structure.py::SECTION_VIEW_KEY` (21a2): необязательный ключ `dates_view` раздела копии события — явный вид «Weitere Termine» (нет ключа — общий вид сайта; в `SECTION_KEYS` не входит, формат v1 цел); `SECTION_VIEW_KINDS` — виды объектов с таким разделом (только `event`). Поле вида строки «на месте» — `apps/core/detail_parts.py`: `VIEW_ROWS` («zeilen» явно), `VIEW_SITE` («wie die Website», только у объекта, 21a3; `follows_site`), `section_views`, `clean_view`, `view_field(host, key)` (и `apps/core/detail_sections.py::view_field_of`), `view_row`/`put_row_view`/`row_choice`/`shared_view` (чтение и запись значения в строке), `in_place_op` — ОДНО правило, что можно строке «на месте» (скрыть/показать и `update` ровно поля вида). Поле и пункты в окне — `apps/core/site_schema.py::section_view_fields` и `section_view_options` («Darstellung»); `MODULE_BLOCKS` — блок → нужный модуль бизнеса (`rueckruf` → `jobs`); `GALLERY_VIEW_FIELDS`/`gallery_view_options` — «Fotos zeigen»/«Abstand» галереи.
- `apps/promotions/promo_parts.py::strip_data` (21d2): данные полосы акций — ОДНА функция для страницы `/aktionen/` и C-блока (выборка и цена как у карточки, `price_layer`); `STRIP_KEYS` (= `siteconfig.PROMO_STRIP_KEYS`), `STRIP_KIND` (вид по ключу), `strip_plan(rows)` — включённые полосы по порядку строк, `strip_sides(rows)` — над списком и под ним (до/после маркера ★), `upcoming_columns` — число колонок бакетов «Demnächst»; потолки выборок — `FEATURED_LIMIT`, `ENDING_DAYS`, `ENDING_LIMIT`, `UPCOMING_LIMIT`.
- `apps/core/aufbau_draft.py::FORM_ASK` и `form_spec_key` — описано в карте `docs/codemap-page-editor.md` (раздел «Стопка 21»); `apps/core/form_spec.py::ASK_KEY`, `split_type_changes`; `apps/core/block_window.py::felder_posted`, `felder_ask_anchor`, `felder_type_anchor` — описано в карте `docs/codemap-page-editor.md` (раздел «Стопка 21»).
- `apps/events/listing.py::event_dates`, `dates_view`, `calendar_months`, `DATES_FUTURE_LIMIT`, `DATES_PAST_LIMIT`, `SEATS_LOW`, `BERLIN`; `apps/events/public_views.py::EVENT_OVER_TAG` — описано в карте `docs/codemap-deals-money.md` (раздел «Стопка 21»).
- `apps/tenants/siteconfig.py::RUECKRUF_BLOCK` и `RUECKRUF_HOST`, `RUECKRUF_DEFAULT_ID`, `HOME_BANNED_BLOCKS`, `rueckruf_default_row`, `rueckruf_visible_row`, `PROMO_STRIP_KEYS`, `PROMO_STRIP_DEFAULT_ORDER`, `promo_strip_row`, `GALLERY_PHOTO_COUNTS`, `gallery_view_settings`, `LAYOUT_GAPS`, `LAYOUT_GAP_LABELS`, `CARD_COLUMN_HOSTS`, `EVENT_DATES_VIEW_KEY`, `EVENT_DATES_VIEWS`, `EVENT_DATES_VIEW_LABELS` — описано в карте `docs/codemap-storefront.md` (раздел «Стопка 21»).
- `apps/tenants/templatetags/siteui.py::photos_limit` и `gap_class`, `mosaik_big` — описано в карте `docs/codemap-storefront.md` (раздел «Стопка 21»).

### Стопка 33 (FB-33): новые имена

- `apps/core/page_axes_migration.py::DEADLOCK_DETECTED` (33g) — код взаимной блокировки: «занято» — только она и `lock_timeout`, прочая ошибка базы — «ОШИБКА».

## 12. Чего в карте нет и что не проверено

- Ничего не запускалось: ни тесты, ни стенды, ни команда переноса. Числа репетиций, стендов и
  прогноз эталонов — из передачи 18d и плана §12, не перепроверены; изоляция схем, нагрузка и
  время шага деплоя — тоже только со слов передачи.
- Замки плана §15 поимённо с кодом не сверялись. Из сторожей §9 по имени функции найдены семь
  (`test_m6_readers_classified`, `test_m6_do_update_signature_matches_django`,
  `test_m6_legacy_flag_modules_only_shrink`, `test_m6_side_parts_table_is_complete`,
  `test_m6_object_commit_writes_only_named_config_keys`, `test_m6_walkers_cover_structures`,
  `test_m6_system_callers_cover_walkers`); имена замка «AST: колонку пишет только писатель» и
  замков бюджета запросов не установлены — указан только файл или область.
- Большие файлы читались выборочно (M6-символы и докстринги): `apps/core/site_schema.py`,
  `apps/core/site_schema_views.py`, `apps/core/views.py`, `apps/core/aufbau_draft.py`,
  `apps/core/block_i18n.py`, `apps/tenants/templatetags/siteui.py`. Поведение `static/js/aufbau.js`
  описано по комментариям блоков, не по разбору кода; сценарии стендов — по плану, не по скриптам.
- Не разобраны внутри: `apps/core/object_structure.py::losses`,
  `apps/core/object_structure.py::counts`, `_legacy_object_rows` (вставка своих блоков между
  якорями), `_scrub` и `_narrows` (точное правило «только сужение»), `_check_rows` и
  `_check_settings` (полный перечень отказов), `_own_runs` и `_place_rows` в тегах витрины.
- Соседи, внутрь которых не смотрел: `apps/core/object_faq.py`, `apps/core/window_banner.py`,
  `apps/core/page_presets.py`, `apps/tenants/demo_i18n.py`, `apps/core/list_blocks.py` (кроме входа
  обходчика), `apps/core/banners.py` (кроме двух функций), шаблоны `templates/storefront/`.
- Раздел 11 — срезы стопки 19 по её плану и передаче; таблица «Точки стопки 19» перед ним сверена с кодом
  2026-12-04 по именам и докстрингам, поведение прогоном не проверялось. Импорт CS-Cart структуру не пишет
  (вывод плана стопки 19 §2а).
- Стопка 27 (FB-33): `apps/events/services.py::cancel_event_tickets_pass`, `finish_with_rest`, `code_prefix`, `REFUND_CALLS_MAX`, `CANCEL_PASSES_MAX`, `CANCEL_PASS_COUNTDOWN`, `CODE_PREFIX_LEN`, `CODE_ELLIPSIS` — массовая отмена события и сводка владельцу (подробно — карта deals-money «Стопка 27»).

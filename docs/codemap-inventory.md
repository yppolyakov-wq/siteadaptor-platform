# Карта области «склад и закупки»

Снято с кода 2026-12-02. Для исполнителя следующей задачи про остатки, партии, локации, закупки и
рекламации поставщику: где лежит, кто пишет, кто читает, что сломается. Правила «что звать и чего не
делать» — скилл `.claude/skills/sa-deals-money/SKILL.md`; единые точки истины —
`docs/project-memory.md` §3 (раздел apps/inventory); грабли — `docs/pitfalls.md` (строка «Склад:
счётчик = истина…» и VF-13); оглавление ядра — `docs/codemap-core.md`.

Ссылки: `файл::имя` — символ верхнего уровня файла; номеров строк нет намеренно. Справка по файлу —
`uv run python scripts/codemap.py apps/inventory/services.py`, по полю — `--field stock_quantity`.

## 1. За минуту

Склад — TENANT-приложение `apps/inventory/` (схема бизнеса). **Истина «сколько есть» — счётчик
`stock_quantity` у товара или варианта в каталоге** (`apps/catalog/models.py::Product`,
`apps/catalog/models.py::ProductVariant`); `None` = «без учёта», это не ноль. Всё остальное —
разбивка поверх счётчика, которая обязана с ним сходиться:

- леджер `apps/inventory/models.py::StockMovement` — журнал движений (только дописывается), Σ дельт = счётчик;
- партии `apps/inventory/models.py::Lot` — остаток по срокам годности (MHD), Σ `qty_remaining` ≈ счётчик;
- локации `apps/inventory/models.py::StockLocation` — баланс выводится из леджера, таблицы балансов нет.

**Запись (событие сделки):** вьюха/FSM сделки → под `select_for_update` строки товара или варианта
проверка и правка счётчика → в ТОЙ ЖЕ atomic `apps/inventory/services.py::record_movement` (леджер,
счётчик сам не трогает) → при наличии партий `apps/inventory/services.py::consume_fefo` либо
`apps/inventory/services.py::restore_fefo`.

**Запись (рука владельца, закупка, производство):** форма кабинета → разбор
`apps/inventory/book_views.py::parse` → `apps/inventory/services.py::apply_manual_movement` — единственная
функция, которая двигает и счётчик, и леджер сама (блокировка строки, кламп в ≥ 0).

**Чтение:** кабинет «Lager» (`apps/inventory/views.py::stock`) строит таблицу через
`apps/inventory/services.py::reconciliation_rows`; витрина читает только счётчик (свойство `in_stock`
моделей каталога, фасет «в наличии»); портал получает остаток снимком через сигнал на новое движение
(`apps/aggregator/stock_sync.py::resync_on_stock_movement`).

**Закупки:** `apps/inventory/models.py::Bestellung` (заказ поставщику) счётчик не трогает до приёмки;
приёмка строки `apps/inventory/purchasing.py::receive_po_line` идёт тем же ручным складским путём и
одновременно пишет расход в финансы.

## 2. Хранение

| Что | Где | Формат, потолки |
|---|---|---|
| Остаток (итого) | `Product.stock_quantity`, `ProductVariant.stock_quantity` | int или NULL (без учёта); у товара с вариантами учёт идёт по вариантам |
| Закупочная цена, пороги | `cost_price`, `reorder_point`, `reorder_target` у товара и варианта | Decimal(10,2) / int / int, все nullable; EK варианта с фолбэком на товар (свойство `cost_value`) |
| «Сегодня распродано» | `Product.sold_out_until` | дата; блокирует заказ даже без учёта остатка |
| Движение | `apps/inventory/models.py::StockMovement` | `kind` (10 видов: receipt, sale, adjustment, return, stocktake, commit, transfer_out, transfer_in, return_supplier, production), `delta` со знаком, `source` ≤ 20, `source_ref` ≤ 64, `note` ≤ 200, `actor` ≤ 150, `location` nullable (NULL = основной склад) |
| Идемпотентность движения | условный UNIQUE `stockmove_source_ref_uniq` | (`source`, `source_ref`, `kind`) при непустом `source_ref`; ручные (пустой ref) — без дедупа |
| Партия | `apps/inventory/models.py::Lot` | `lot_code` ≤ 64, `mhd` nullable, `qty_received`, `qty_remaining`; порядок FEFO — `mhd` по возрастанию, без даты в хвост. Поля локации у партии нет |
| Локация | `apps/inventory/models.py::StockLocation` | `name` ≤ 100, `is_default`, `is_active`; первая созданная = основная |
| Поставщик | `apps/inventory/models.py::Lieferant` | на него ссылаются расходы финансов и логистика событий |
| Заказ поставщику | `apps/inventory/models.py::Bestellung` + `apps/inventory/models.py::BestellPosition` | `reference` «BE-XXXXXX» (unique, 12); статус draft → ordered → received / cancelled; у строки `qty`, `unit_cost` (снимок EK), `qty_received`, `qty_returned`, `qty_replacement` |
| Рекламация | `apps/inventory/models.py::Maengelanzeige` + `apps/inventory/models.py::Mangel` | `reference` «MA-XXXXXX»; у строки `defect_types` (JSON-список кодов реестра `apps/inventory/maengel.py::DEFECT_TYPES`), `decision` (discount / replacement / return), `resolved_at` |
| Резерв сметы проведён | `Job.stock_committed` в `apps/jobs/models.py` | bool-гард «списано один раз» |
| Порог Meldebestand | `Tenant.site_config["low_stock_threshold"]` | int ≥ 0, умолчание `apps/inventory/services.py::DEFAULT_THRESHOLD` (5); в форме настроек потолок 99999 |
| Учёт партий включён | `Tenant.site_config["lots_enabled"]` | bool, умолчание выкл |

Ключи провенанса движений (`source` / `source_ref` / `kind`) — фактический договор между писателями:

| source | source_ref | kind | Кто |
|---|---|---|---|
| `order` | pk позиции заказа | sale | `apps/orders/services.py::create_order` |
| `order` | pk позиции | return (полная отмена) | `apps/orders/state_machine.py::_restore_stock` |
| `order` | `<pk позиции>:ret:<накоплено>` | return (поштучный возврат) | `apps/orders/returns.py::_restock` |
| `order_edit` | пусто (без дедупа) | sale / return | `apps/orders/editing.py::_move_stock` |
| `job` | pk строки сметы; возврат — `ret:<pk движения>` | commit / return | `apps/jobs/services.py::commit_stock`, `apps/jobs/services.py::release_stock` |
| `reservation` | pk резервации | sale / return | `apps/promotions/services.py::hold_product_stock`, `apps/promotions/services.py::release_product_stock` |
| `option` | md5 от вида, сделки и опции | sale / return | `apps/core/option_trackers.py::_commit_stock_option`, `apps/core/option_trackers.py::_release_stock_option` |
| `manual` | пусто | receipt / adjustment / stocktake | формы кабинета через `apply_manual_movement` |
| `catalog` | пусто | adjustment | `apps/inventory/services.py::log_catalog_change` |
| `purchase` | пусто | receipt / return_supplier | `apps/inventory/purchasing.py::receive_po_line`, `apps/inventory/purchasing.py::return_po_line` |
| `production` | пусто (PR-код акта в `note`) | production | `apps/inventory/services.py::produce` |
| `transfer` | пусто | transfer_out / transfer_in | `apps/inventory/locations.py::transfer` |

## 3. Единственные писатели

| Поле | Писатель | Кто зовёт |
|---|---|---|
| `StockMovement` (любая строка) | `apps/inventory/services.py::record_movement` | все строки таблицы выше; исключение — переброс (см. ниже) |
| Счётчик + леджер разом (ручной путь) | `apps/inventory/services.py::apply_manual_movement` | `apps/inventory/book_views.py::stock_book`, `apps/inventory/views.py::_handle_post`, `apps/inventory/services.py::receive_lot`, `apps/inventory/services.py::writeoff_lot`, `apps/inventory/services.py::produce`, закупки |
| `Lot` (создание) | `apps/inventory/services.py::receive_lot` | приёмка кабинета, приёмка закупки, производство; демо — `apps/tenants/demo_kits.py` |
| `Lot.qty_remaining` | `consume_fefo`, `restore_fefo`, `writeoff_lot` в `apps/inventory/services.py` | все писатели счётчика из сделок, каждый сам проверяет `apps/inventory/services.py::has_lots` |
| Стартовый остаток в леджер | `apps/inventory/services.py::record_opening_balance` | действие `reconcile` экрана склада |
| `Bestellung.status`, `ordered_at`, `received_at` | `apps/inventory/purchasing.py::set_po_status` | `apps/inventory/views_purchasing.py::purchasing_view` (через его `_handle_post`), авто-переход при полной приёмке; **второй писатель** — `apps/inventory/maengel.py::resolve` (внутренний `_reopen` возвращает received → ordered при замене) |
| `BestellPosition.qty_received` / `qty_returned` | `receive_po_line` / `return_po_line` | вьюха закупок; `return_po_line` зовёт ещё и `apps/inventory/maengel.py::resolve` |
| `Mangel.decision`, `resolved_at` | `apps/inventory/maengel.py::resolve` | вьюха закупок (ровно один раз, под блокировкой строки) |
| `site_config["low_stock_threshold"]`, `["lots_enabled"]` | `apps/inventory/views.py::_write_config_key` | `apps/inventory/views.py::stock_settings` и старые действия `threshold` / `lots_toggle` экрана склада |
| Расход по закупке (`ExpenseEntry`, source purchase) | `receive_po_line`, `return_po_line`, `apps/inventory/maengel.py::resolve` | ключи `<строка>:<накоплено>`, `<строка>:ret:<накоплено>`, `mangel:<pk>` |
| `cost_price` | форма товара; `receive_po_line` (флаг `update_cost`); `produce` (флаг `set_cost`) | три писателя, последний побеждает |

**Где писателей счётчика `stock_quantity` больше одного** (так устроено: событийные движки двигают
счётчик сами и рядом пишут леджер):

1. `apps/inventory/services.py::apply_manual_movement` — рука, закупка, производство, списание партии.
2. `apps/orders/services.py::_reserve_stock` (списание при создании заказа; леджер пишет `create_order` позже в той же atomic). Строки до списания берёт `apps/core/sale_locks.py::lock_for_sale` (34d1).
3. `apps/orders/state_machine.py::_restore_stock`, `apps/orders/returns.py::_restock`, `apps/orders/editing.py::_move_stock`.
4. `apps/jobs/services.py::commit_stock` / `apps/jobs/services.py::release_stock` (смета Handwerker); товары сметы — разом, `lock_for_sale` (34d2).
5. `apps/promotions/services.py::hold_product_stock` / `apps/promotions/services.py::release_product_stock`.
6. `apps/core/option_trackers.py::_commit_stock_option` / `apps/core/option_trackers.py::_release_stock_option` (опции брони, проживания, билета); строки до движения — `apps/core/option_trackers.py::lock_options` (34d2).
7. Каталог напрямую: `apps/catalog/forms.py::ProductForm`, вьюхи вариантов `apps/catalog/views.py::variant_add`, `apps/catalog/views.py::variant_generate`, `apps/catalog/views.py::variant_update`, слияние `apps/catalog/merge.py::merge_products`, ИИ-создание `apps/catalog/writers.py::after_product_created` — каждый после записи зовёт `log_catalog_change`.
8. **Импорт — мимо леджера:** `apps/imports/processors/product.py::ProductProcessor`, `apps/imports/processors/product.py::ProductVariantProcessor`, `apps/imports/cscart.py::_save_product`, `apps/imports/cscart.py::_save_variants` пишут счётчик и `log_catalog_change` не зовут (в `apps/imports/` нет ни одного импорта из inventory). Число остатка у мастера читает `apps/imports/processors/base.py::parse_count` (34e): непонятное — ошибка строки, остаток прежний.
9. Демо-киты `apps/tenants/demo_kits.py`.

**Второй писатель `StockMovement`:** `apps/inventory/locations.py::transfer` создаёт пару движений
напрямую через ORM, минуя `record_movement` (Σ = 0, счётчик не двигается).

Эффекты статусов (связь со сделками) — диспетчер `apps/core/status_effects.py::commit_stock_for` и
`apps/core/status_effects.py::restore_stock_for`; их зовёт `apps/core/status_effects.py::apply_custom_effects`
для кастом-статусов, встроенные переходы зовут те же функции из своих FSM (у заказа — метод
`on_transition` класса `apps/orders/state_machine.py::OrderSM`).

## 4. Читатели и точки входа

| Читатель | Что берёт | Порядок разрешения |
|---|---|---|
| Таблица склада | `apps/inventory/services.py::reconciliation_rows` → `apps/inventory/services.py::stock_entities` | варианты вариантных товаров + товары без вариантов; строка только при счётчике ≠ None |
| Сверка | `apps/inventory/services.py::reconciliation` | счётчик против `apps/inventory/services.py::ledger_balance`; уровень товара = движения с `variant IS NULL` |
| Порог | `apps/inventory/services.py::low_stock_threshold` | `reorder_point` сущности → ключ `site_config` → 5 |
| Bestellvorschläge | `apps/inventory/services.py::reorder_suggestions` (список) и `apps/inventory/services.py::reorder_count` (агрегат) | одна и та же граница «остаток ≤ порог»; две реализации держать в паре |
| Warenwert | `apps/inventory/services.py::inventory_value` | только сущности с EK и учётом |
| Баланс локации | `apps/inventory/locations.py::location_balance` | не основная: Σ её движений; основная: счётчик − Σ не основных |
| Мультисклад виден | `apps/inventory/locations.py::locations_enabled` | активных локаций > 1 |
| Матрица «размер × цвет» | `apps/inventory/matrix.py::product_matrix`, `apps/inventory/matrix.py::matrices` | нужны обе оси варианта |
| Скан SKU / GTIN | `apps/inventory/services.py::find_entity_by_code` | сначала вариант, потом товар |
| Истекающие партии | `apps/inventory/services.py::expiring_lots` | читает `apps/promotions/today.py::_rule_mhd` (подсказка акции; гейт — `lots_enabled`) |
| Главная кабинета | `apps/core/day_home.py::_low_stock` | `reorder_count`, только если экран `stock` открыт пользователю |
| Список продаваемого в кабинете | `apps/core/sellable_manage.py::sellable_manage_sections_for` | импортирует приватный `_threshold` из `apps/inventory/views.py` |
| Витрина | свойство `in_stock` моделей каталога; класс `apps/catalog/facets.py::CatalogFacets` (метод `_only_available`); фид `apps/catalog/feed.py::merchant_item_rows` | `None` = в наличии |
| Портал | `apps/aggregator/stock_sync.py::resync_on_stock_movement` → `apps/aggregator/stock_sync.py::touch_products` | post_save нового движения, кроме перебросов |
| Поставщик в чужих экранах | `apps/finance/entry_views.py`, `apps/finance/views.py`, `apps/events/views.py`, `apps/core/extras_pages.py` | читают `Lieferant` |
| PDF рекламации | `apps/inventory/pdf.py::build_maengel_pdf` | общий слой `apps/core/documents.py` |

Кэши: у самого склада кэшей нет. Единственный — окно дедупа синка портала в
`apps/aggregator/stock_sync.py` (`apps/aggregator/stock_sync.py::SYNC_BUCKET` = 30 с, ключ берётся в
момент коммита); сбрасывать нечем и не нужно. Сигнал подключается в `apps/aggregator/apps.py`.

## 5. Вход пользователя

| URL (имя маршрута) | Вьюха | Право чтения / записи |
|---|---|---|
| `/dashboard/stock/` (`stock`) | `apps/inventory/views.py::stock` | `lager.view` / `lager.edit` |
| `/dashboard/stock/buchen/` (`stock-book`) | `apps/inventory/book_views.py::stock_book` | то же; работает и страницей, и шторкой |
| `/dashboard/stock/einstellungen/` (`stock-settings`) | `apps/inventory/views.py::stock_settings` | то же |
| `/dashboard/purchasing/` (`purchasing`) | `apps/inventory/views_purchasing.py::purchasing_view` | то же |
| PDF рекламации (`purchasing-maengel-pdf`) | `apps/inventory/views_purchasing.py::maengel_pdf` | `lager.view` |
| мастер импорта (`imports:start`, `map`, `preview`, `status`) | `apps/imports/views.py::import_start` и соседи | те же права склада |

- Права — не декоратором, а реестром по имени маршрута: `apps/core/view_perms.py::rule_for`, проверяет
  `apps/core/middleware.py::CabinetOwnerAccessMiddleware`; ключи прав объявлены в `apps/core/permissions.py`
  (`lager.view`, `lager.edit`, `lager.export` — последний только у CSV-экспорта товаров каталога).
- Гейт модуля: пути склада и закупок входят в `url_prefixes` модуля каталога в `apps/core/modules.py`
  (`apps/core/middleware.py::ModuleGatingMiddleware`); навигация — три записи в `apps/core/nav_registry.py`
  (`stock`, `purchasing`, `stock-settings`), направление «waren».
- Валидация на границе: `apps/inventory/book_views.py::parse` (вид из `apps/inventory/book_views.py::ARTS`,
  количества 1…`apps/inventory/book_views.py::MAX_QTY`, причина из `apps/inventory/views.py::ADJUST_REASONS`,
  неизвестная локация — ошибка, а не тихий основной склад); сущность —
  `apps/inventory/views.py::_resolve_entity` (значение `p<uuid>` либо `v<uuid>`, мусор = «не найдено»);
  цена строки закупки — `apps/core/money.py::parse_amount`; коды дефектов —
  `apps/inventory/maengel.py::clean_defect_types`.
- Старый экран склада (`apps/inventory/views.py::_handle_post`) принимает те же действия с мягким
  разбором (`_int`, без ошибок по полям) — два входа на одни и те же сервисы.
- CSV-экспорт движений — параметр `export=csv` экрана склада (`apps/inventory/views.py::_export_csv`),
  значения проходят через `apps/core/csv_safe.py`.
- Шаблоны: `templates/inventory/stock.html`, `templates/inventory/stock_book.html`,
  `templates/inventory/_stock_book_form.html`, `templates/inventory/_stock_book_drawer.html`,
  `templates/inventory/stock_settings.html`, `templates/inventory/purchasing.html`,
  `templates/inventory/_maengel.html`.

## 6. Фоновые задачи, команды, deploy.sh

- У `apps/inventory/` нет ни `tasks.py`, ни команд управления, ни шагов в `scripts/deploy.sh`.
- Письмо «снова в наличии»: `apply_manual_movement` при положительной дельте ставит на коммит
  `apps/catalog/waitlist.py::notify_available_safe` (ошибка письма движение не роняет).
- Синк портала: задача `sync_aggregator_product` из `apps/aggregator/tasks.py`, ставится через
  `apps/aggregator/stock_sync.py::touch_products` с задержкой 30 с.
- Письмо поставщику с рекламацией — `apps/inventory/maengel.py::send_to_supplier` (синхронно из вьюхи).
- Импорт: задачи `apps/imports/tasks.py::preview_import`, `apps/imports/tasks.py::run_import`
  (пачки по `apps/imports/tasks.py::BATCH_SIZE`); команды `apps/imports/management/commands/import_cscart.py`,
  `apps/imports/management/commands/update_prices.py`, `apps/imports/management/commands/cleanup_import_files.py`.
- Миграции склада: `apps/inventory/migrations/` (в списке «к деплою» из CLAUDE.md §3 приложения нет).

### Стопка 20 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/core/csv_safe.py::csv_unsafe` — обратное к `csv_safe` для импорта: снимает защитный апостроф (`'=…`), чтобы CSV ходил туда-обратно; зовёт `apps/imports/processors/product.py`. `apps/core/csv_safe.py::DANGEROUS_PREFIXES` — префиксы, которые нейтрализует `csv_safe`.
- `apps/core/middleware.py::CSPNonce` и `apps/core/middleware.py::CSP_NONCE_IN_HEADER` (FB-33 E1) — описано в карте `docs/codemap-cabinet.md` (раздел «Стопка 20»).
- `apps/core/pagecache.py::NOT_FOUND_LOCK_TTL` — описано в карте `docs/codemap-storefront.md` (раздел «Стопка 20»).
- `apps/tenants/siteconfig.py::list_matches` — описано в карте `docs/codemap-i18n.md` (раздел «Стопка 20»).

### Стопка 21 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/tenants/siteconfig.py::RUECKRUF_BLOCK` и `RUECKRUF_HOST`, `RUECKRUF_DEFAULT_ID`, `HOME_BANNED_BLOCKS`, `rueckruf_default_row`, `rueckruf_visible_row`, `PROMO_STRIP_KEYS`, `PROMO_STRIP_DEFAULT_ORDER`, `promo_strip_row`, `GALLERY_PHOTO_COUNTS`, `gallery_view_settings`, `LAYOUT_GAPS`, `LAYOUT_GAP_LABELS`, `CARD_COLUMN_HOSTS`, `EVENT_DATES_VIEW_KEY`, `EVENT_DATES_VIEWS`, `EVENT_DATES_VIEW_LABELS` — описано в карте `docs/codemap-storefront.md` (раздел «Стопка 21»).

### Стопка 34 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/core/sale_locks.py::lock_for_sale, update_in_order` — порядок «акции → товары → варианты»; массовый `UPDATE` товаров в нём же.
- `apps/core/option_trackers.py::lock_options, lock_sold, change_options` — складские опции: захват, возврат нескольких сделок разом, правка состава из кабинета.
- `apps/imports/processors/base.py::parse_count, parse_flag, parse_moment, cell_text, MAX_COUNT, MAX_SMALL_COUNT` — разбор ячейки; `apps/imports/processors/base.py::cell_errors, count_errors, amount_errors, flag_errors, moment_errors, length_errors` — ошибки строки; `apps/imports/processors/base.py::i18n_lags` — перевод отстал.
- `apps/imports/tasks.py::PREVIEW_MARK, PREVIEW_FAILED, RUN_FAILED, I18N_LAGGED` — метка сопоставления, коды сбоя, пометка строки; `apps/imports/views.py::STARTED` — статусы, где превью уже не ждут.
- `apps/imports/xlsxutil.py::read_headers, read_rows` — имя колонки в обоих одно и то же (заголовок-дата, 34-Z): по нему хранится сопоставление.

## 7. Замки и эталоны

| Что стережёт | Файл |
|---|---|
| Массовый `update(stock_quantity=…)` обязан стоять в функции с `record_movement` (AST-сторож по всему дереву, входит в быстрый набор `scripts/preflight.py`) | `apps/aggregator/tests/test_stock_sync.py::test_every_mass_stock_update_sits_next_to_ledger_movement` |
| Движение, дедуп, сверка, стартовый остаток | `apps/inventory/tests/test_movement.py`, `apps/inventory/tests/test_ledger_wiring.py`, `apps/inventory/tests/test_stock_history.py` |
| Каталог пишет леджер | `apps/inventory/tests/test_catalog_sync.py`, `apps/catalog/tests/test_merge.py`, `apps/catalog/tests/test_writers.py` |
| Варианты, матрица, розница | `apps/inventory/tests/test_variant_stock.py`, `apps/inventory/tests/test_axis_matrix.py`, `apps/inventory/tests/test_retail_stock.py` |
| Партии и FEFO во всех писателях | `apps/inventory/tests/test_lots_fefo.py`, `apps/inventory/tests/test_fefo_wiring.py` |
| Локации и переброс | `apps/inventory/tests/test_locations.py` |
| Закупки, возврат поставщику, рекламации | `apps/inventory/tests/test_purchasing.py`, `apps/inventory/tests/test_purchasing_cabinet.py`, `apps/inventory/tests/test_erp5_returns.py`, `apps/inventory/tests/test_erp8_maengel.py`, `apps/inventory/tests/test_erp8_cabinet.py`, `apps/finance/tests/test_mx1_expenses.py` |
| Производство | `apps/inventory/tests/test_erp7_production.py` |
| Экраны кабинета, форма «Buchen», настройки | `apps/inventory/tests/test_stock_cabinet.py`, `apps/inventory/tests/test_d6_stock_book.py`, `apps/core/tests/test_d6_hotfixes.py` |
| Bestellvorschläge | `apps/inventory/tests/test_reorder.py` |
| Сделки ↔ склад | `apps/orders/tests/test_stock.py`, `apps/orders/tests/test_order_editing.py`, `apps/orders/tests/test_wr8_returns.py`, `apps/jobs/tests/test_stock_reserve.py`, `apps/promotions/tests/test_reservation_stock.py`, `apps/core/tests/test_option_trackers.py` |
| Импорт | `apps/imports/tests/test_processor.py`, `apps/imports/tests/test_variant_processor.py`, `apps/imports/tests/test_fb33_s34e_counts.py`, `apps/imports/tests/test_cscart.py` |
| Права маршрутов и навигация | `apps/core/tests/test_x0_x7_locks.py` (реестры экранов), сам реестр — `apps/core/view_perms.py` |
| Эта карта | `apps/core/tests/test_area_maps.py` |

Эталонов-снимков (golden) у области нет — переснимать нечего. Отдельного Playwright-стенда склада в
`scripts/` не найдено; экраны проверяются тестами вьюх. Локальный прогон:
`uv run pytest apps/inventory apps/orders/tests/test_stock.py apps/jobs/tests/test_stock_reserve.py --reuse-db`.

## 8. Ловушки

1. **Счётчик без леджера в той же atomic** — сверка на экране склада покажет расхождение, портал не
   узнает об изменении (сигнал висит на движении, не на счётчике). Сторож ловит только массовый
   `update(...)`; путь «`obj.stock_quantity = …` + `save()`» он не видит — сверять руками
   (`docs/pitfalls.md`, строка «Склад: счётчик = истина…»).
2. **`record_movement` счётчик не двигает.** Позвал только его — леджер ушёл, счётчик стоит. Счётчик
   двигает либо событийный писатель сам, либо `apply_manual_movement`.
3. **Нельзя звать `apply_manual_movement` из событийного пути, который уже сдвинул счётчик** — выйдет
   двойное списание.
4. **Дедуп по (`source`, `source_ref`, `kind`) возвращает `None`.** Порядок «сначала движение, счётчик
   только если движение создано» (`release_stock`, `release_product_stock`, опции) — это и есть защита от
   двойного возврата; поменяешь порядок — повторная отмена вернёт остаток дважды.
5. **Формат `source_ref` — договор.** Полная отмена заказа пишет ref = pk позиции, поштучный возврат —
   `<pk>:ret:<накоплено>`; `_restore_stock` вычитает уже возвращённое по `returned_qty`. Сменишь формат —
   вернётся дважды либо не вернётся совсем. Потолок 64 символа: два UUID не влезают (у опций — md5).
6. **Возврат резерва сметы — по леджеру, не по строкам** (строки сметы пересоздаются каждым Save, VF-13).
   `release_stock` ищет движения по `note = reference_code` — сменишь текст `note` в `commit_stock`,
   резерв перестанет возвращаться.
7. **Рёбер из роли cancelled не бывает** — возвраты склада не идемпотентны на уровне статусов; новый
   кастом-статус «обратно из отмены» = повторный резерв и двойной возврат (`docs/pitfalls.md`, SM-3).
8. **`None` ≠ 0.** Фильтры пишут `stock_quantity__isnull=False`; `apply_manual_movement` трактует `None`
   как 0 и после первого же движения товар становится учитываемым. Пустая ячейка матрицы — не ноль.
9. **Товар с вариантами учитывается по вариантам.** `stock_entities` и `reorder_count` счётчик самого
   товара тогда игнорируют; леджер товара — только движения с `variant IS NULL`.
10. **Партии — не источник истины.** `consume_fefo` молча списывает меньше, если партий не хватило;
    `restore_fefo` доливает не выше `qty_received`. Каждый новый писатель счётчика обязан сам позвать
    `has_lots` + FEFO, иначе Σ партий уедет от счётчика. Локации у партии нет.
11. **Клампы молчат.** `apply_manual_movement` не уводит счётчик ниже 0 и возвращает фактическую дельту
    (или `None`); `produce` и `return_po_line` специально сравнивают факт с запросом. Новый вызов без
    такой проверки «спишет» больше, чем было.
12. **Импорт переписывает счётчик мимо леджера** (CSV/XLSX и CS-Cart). После импорта сверка расходится
    до действия «Startbestand (Abgleich)»; портал об остатке узнаёт только через сохранение товара.
    Добавляя учёт в импорт, звать `log_catalog_change`, а не писать `StockMovement` руками.
13. **Переброс между локациями пишет леджер напрямую** и портал его пропускает по `kind`. Новый вид
    движения с нулевой суммой — добавить в исключение `resync_on_stock_movement`; новый вид, меняющий
    итог, — проверить, что `location_balance` и `ledger_balance` его учитывают как надо.
14. **Баланс основной локации — вычитанием.** Движение с ненулевой локацией в событийных писателях
    (продажа «с локации») сегодня никто не пишет: продажи всегда уменьшают основной склад. «Продажа с
    локации» открыта (`docs/project-memory.md`, Склад-2 v2).
15. **Ключи `site_config` склада писать только через `_write_config_key`** (блокировка строки тенанта,
    `auto_create_schema = False`, `update_fields`). Сборка конфига «с нуля» или потеря ветки в
    `apps/tenants/siteconfig.py::normalize` стирает `low_stock_threshold` и `lots_enabled` — уже было
    (`docs/pitfalls.md`, ST-1a / W7a).
16. **Приёмка закупки = расход в финансах.** Ключ `<строка>:<накопленный qty_received>`; правка
    `qty_received` мимо `receive_po_line` ломает идемпотентность расходов и сторно возврата.
17. **Решение по рекламации применяется один раз** (`resolved_at` под блокировкой). Замена
    переоткрывает принятый заказ в обход `set_po_status` — при правке статусов заказа смотреть оба места.
18. **Экран склада грузит весь каталог в Python:** `stock_entities` без лимита, `reconciliation_rows` —
    запрос агрегата на каждую сущность. На большом каталоге (импорт CS-Cart) это N+1; для счётчика на
    главной уже сделан агрегат `reorder_count` — список и агрегат обязаны давать одно число.
19. **Учёт остаётся на базовом языке:** `note`, причины и коды движений не переводятся при записи,
    переводится только показ (`docs/pitfalls.md`, строка «Переводится ПОКАЗ, а не запись»).
20. **`_threshold` и `_resolve_entity` из `apps/inventory/views.py` импортируют чужие модули**
    (`apps/core/sellable_manage.py`, `apps/inventory/book_views.py`) — переименование приватного имени
    ломает кабинетный список товаров.

## 9. Соседние области и их карты

- **Сделки и деньги** (карта codemap-deals-money): FSM, `apply`, роли статусов, возвраты денег, расходы
  и `ExpenseEntry`. Граница — диспетчер `commit_stock_for` / `restore_stock_for`: что происходит со
  статусом и деньгами — там, что происходит с остатком — здесь.
- **Витрина и кэш** (карта codemap-storefront): показ «в наличии», фасеты, корзина и чекаут до вызова
  `create_order`, кэш страниц. Склад отдаёт витрине только счётчик.
- **Городской портал и поиск** (карта codemap-portal): снимок листинга, `sync_aggregator_product`,
  ночная сверка. Граница — `apps/aggregator/stock_sync.py`.
- **Кабинет, навигация и права** (карта codemap-cabinet): `nav_registry`, `view_perms`, шторка, главная
  дня. Здесь — только какие ключи прав и записи навигации относятся к складу.
- **Переводы** (карта codemap-i18n): метки `KINDS`, причин и дефектов — `gettext_lazy`; правила каталогов
  переводов там.
- **Своя структура объекта** и **редактор страниц** (карты codemap-object-structure, codemap-page-editor)
  со складом не пересекаются; форма товара (`ProductForm`) пишет остаток и не пишет структуру страницы.

## 10. Чего в карте нет / что не проверено

- Тесты не запускались (кроме замка этой карты); поведение описано по чтению кода, не по прогону.
- Не проверено, сбрасывает ли изменение остатка кэш главной витрины (`apps/core/pagecache.py`) —
  связи со складом по grep нет, но сам кэш не читался.
- Не разобраны: проверка наличия в корзине до `create_order`, шаблоны экранов (вёрстка, шторка «Buchen»
  в браузере), JS пикера и сканера, `apps/catalog/picker.py`, состав демо-склада в `apps/tenants/demo_kits.py`.
- Импорт сайта (`apps/imports/site/`) и импорт акций / прайс-листа (`apps/imports/processors/price_list.py`,
  `apps/imports/processors/promotion.py`) не читались — пишут ли они остаток, не установлено; по
  `scripts/codemap.py --field stock_quantity` среди писателей их нет.
- Утверждение «импорт не пишет леджер» выведено из отсутствия импортов inventory в `apps/imports/`;
  намеренно ли это (решение владельца) — в `docs/project-memory.md` не найдено.
- Действия вьюхи закупок перечислены по именам `action`, тела веток (кроме разбора цены) не читались.
- Ночная сверка портала и письма о низком остатке владельцу: отдельной задачи «низкий остаток» в коде
  склада не найдено; настройки уведомлений (`apps/notifications/prefs.py`) не читались.
- Отдельного стенда и эталонов склада не найдено — если они есть под другим именем, в карту не попали.
- Число «10 видов движения» и список `source` сняты с кода на дату карты; в `docs/skill-feedback.md`
  находок именно по складу не найдено (поиск по «склад», «леджер», «закуп»).
- Стопка 27 (FB-33): `apps/core/money.py::FORM_ERROR` — скидка рекламации закупки при решении «Nachlass» разбирается `parse_amount`, мусор — эта ошибка формы (27e).

### ERP-9.0 (2027-01-02): новые имена
- `apps/inventory/services.py::correct_stock` — ручная корректировка и инвентура (счётчик + журнал + партии); `apps/inventory/services.py::move_lots` — партии при слиянии товаров.
- `apps/inventory/purchasing.py::LineChanged` — строка закупки уже не такая, как на экране; ничего не проведено. Порядок блокировок: заказ → строка → товар → партии.

# Карта области «кабинет, навигация и права»

Снято с кода 2026-12-02. Для исполнителя следующей задачи про экран кабинета, пункт меню, право
сотрудника, модуль или направление, «Verkäufe», строку фильтров, шторку: где лежит, кто пишет, кто
читает, что сломается. Правила «что звать и чего не делать» — скилл
`.claude/skills/sa-cabinet-screen/SKILL.md`; чеклист нового экрана — `docs/cabinet-screen-dod.md`;
контракт шторки — `docs/references/patterns/drawer.md`; слова — `docs/cabinet-glossary.md`; единые
точки — `docs/project-memory.md` §3; грабли — `docs/pitfalls.md` §3; оглавление ядра —
`docs/codemap-core.md`.

Ссылки: `файл::имя` — символ верхнего уровня; номеров строк нет намеренно. Справка по файлу —
`uv run python scripts/codemap.py apps/core/nav_registry.py`, по полю — `--field disabled_modules`,
по ключу — `--key sales_views`.

## 1. За минуту

Кабинет — всё под `apps/core/i18n_cabinet.py::CABINET_PREFIXES` (`/dashboard/`, `/catalog/`,
`/promotions/`, `/imports/`, `/crm/`) на схеме бизнеса. Маршруты — `config/urls_tenant.py`
(разделы подключены `include` приложений). Три независимых вопроса решают три реестра:

- **«Где пункт меню»** — `apps/core/nav_registry.py::ANCHORS` (7 якорей сайдбара, заморожены) и
  `apps/core/nav_registry.py::ENTRIES` (записи `apps/core/nav_registry.py::NavEntry`: хаб, `nav_key`,
  гейт). Сайдбар, подменю, палитра Ctrl+K, подсветка, `<h1>` — производные.
- **«Можно ли этому сотруднику»** — `apps/core/view_perms.py::RULES` (имя маршрута → право чтения и
  записи) поверх `apps/core/permissions.py::PERMS` и пресетов ролей.
- **«Есть ли эта функция у бизнеса»** — `apps/core/modules.py::REGISTRY` (модули) +
  `apps/core/directions.py::REGISTRY` («как продаёт») + потолок пакета
  `apps/core/packages.py::PACKAGES` + тип бизнеса.

**Запрос кабинета (ввод → проверка):** middleware по порядку из `config/settings/base.py`:
`apps/core/middleware.py::ModuleGatingMiddleware` (модуль пути выключен → 404) →
`apps/core/middleware.py::CabinetOwnerAccessMiddleware` (`__call__`: нет Membership → 403, префикс
`apps/core/roles.py::OWNER_FLOOR_PREFIXES` не владельцу → 403; `process_view`:
`apps/core/view_perms.py::allowed` по имени маршрута и методу → 403) →
`apps/core/middleware.py::PackageScopeMiddleware` (экран вне лёгкого пакета → 403-страница) →
вьюха с `@login_required` (+ опц. `apps/core/view_perms.py::perm_required`).

**Рендер хрома (хранение → логика → вывод):** `Membership.role/permissions` →
`apps/core/permissions.py::effective` (мемо на `user`) → `apps/core/nav_registry.py::hidden_for`
(всё, что `view_perms` закрыл бы) → `apps/core/modules.py::sidebar_nav` (якоря + подпункты
`apps/core/nav_registry.py::sidebar_children`, гейт `apps/core/nav_registry.py::entry_visible`) →
контекст-процессор `apps/core/context.py::modules_nav` → `templates/tenant/_base_dashboard.html`.
Палитра — тег `apps/core/templatetags/cabinet.py::nav_palette` →
`apps/core/nav_registry.py::palette_entries_for`. Подсветка — `nav` из контекста вьюхи →
`apps/core/nav_registry.py::ANCHOR_BY_NAV`. Заголовок — тег `apps/core/templatetags/cabinet.py::nav_title`.

**Включение функции (ввод → запись):** экран «Richtungen & Funktionen»
(`apps/core/views.py::modules_view`, POST одного ключа) → `apps/core/directions_screen.py::apply` →
`apps/core/directions.py::set_state` → `apps/core/modules.py::set_modules` → `Tenant.disabled_modules`.

**Права сотрудника (ввод → запись):** экран команды `apps/core/team.py::team_view` /
`apps/core/team.py::team_member` → `apps/core/perm_grants.py::set_member_permissions` /
`apps/core/perm_grants.py::set_member_role` / `apps/core/perm_grants.py::revoke_member` →
`Membership.permissions` (дельта) → сигнал → `apps/core/permissions.py::bump_generation`.

## 2. Хранение

| Что | Где | Формат | Потолки / заметки |
|---|---|---|---|
| Роль участника | `apps/core/models.py::Membership` `role` | `owner` · `admin` · `staff` | OneToOne к пользователю, схема бизнеса; owner не приглашается |
| Выданные права | `Membership.permissions` (JSON) | ДЕЛЬТА к пресету `{"add": [...], "remove": [...], "template": ""}`; `{}` = ровно пресет | `apps/core/permissions.py::_MAX_DELTA` = 200 ключей, `_TEMPLATE_MAX` = 40 символов; add ⊆ `apps/core/permissions.py::ROLE_LIMIT` − пресет |
| Реестр прав | `apps/core/permissions.py::PERMS` (из `_ALL`), группы `GROUPS`, пресеты `apps/core/permissions.py::PRESETS` | ключ `<раздел>.<действие>`, `requires`, `sensitive` | `apps/core/permissions.py::SENSITIVE` выдаёт только владелец; `team.edit/delete` у staff не бывает |
| Шаблоны ролей | `apps/core/role_templates.py::RoleTemplate` (код) | набор ключей для admin/staff | в БД — только имя в `permissions["template"]` |
| Приглашение | кэш, ключ `team_invite:<схема>:<sha256>` (`apps/core/team.py::issue_invite`) | `{email, role, v:2, inviter_pk, perms}` | TTL `apps/core/team.py::INVITE_TTL` 7 дней; одноразово через `apps/core/team.py::consume_invite` |
| Право экрана | `apps/core/view_perms.py::RULES` (код) | `"ns:name": Rule(read, write)`; маркеры `FLOOR` (только владелец), `OPEN` (все члены) | вкладки по query — `apps/core/view_perms.py::QUERY_RULES` |
| Owner-only пути | `apps/core/roles.py::OWNER_FLOOR_PREFIXES` | префиксы (`/dashboard/billing/`, `/dashboard/recht/`, `/dashboard/geschaeft/`, …) | до разрешения маршрута |
| Тариф (entitlement) | `apps/tenants/models.py::Tenant` `enabled_modules` (JSON list) | ключи premium-модулей | пишет биллинг/провижининг |
| Выключенные модули | `Tenant.disabled_modules` (JSON list) | ключи модулей | писателей много — §3 |
| Режим направления | `Tenant.site_config["directions"][key] = {"mode": ...}` | `apps/core/directions.py::MODES` (`zeigen`/`verkaufen`) | сам факт «направление активно» НЕ хранится — вычисляется |
| Ответ мастера «Wie verkaufen» | `site_config["onboarding"]["directions"]` | список ключей | пишет `apps/core/offer_batch.py::choose_directions` |
| Пакет | `site_config["profile"]` | `aktionen` · `eintrag` · иначе laden | читает `apps/core/packages.py::package_of` |
| Исключение из гейта продаж | `site_config["readiness"]["exempt"]` | bool | ставит `readiness_report --stamp-exempt --apply` |
| Вид вкладки «Verkäufe» | `site_config["sales_views"][kind]` | имя вида из `apps/core/sales_page.py::KIND_VIEWS` | ОБЩИЙ для всех участников; нормализует `siteconfig` |
| Пакет действий помощника | кэш задачи (TTL `apps/core/assistant_actions.py::ACTIONS_TTL` 30 мин) → `apps/core/models.py::AssistantChange` | снимки полей для отката | `MAX_ITEMS` 10, откат `UNDO_MINUTES` 10; хранение 90 дней |
| Мемо на запрос | `user._cab_perms`, `user._cab_membership`, `user._cab_nav_hidden`; `tenant._readiness_facts`, `_nav_has_products`, `_nav_has_reservations`, `_m1d_has_promos` | атрибуты объекта | живут один запрос — §4 |

## 3. Единственные писатели

| Поле / ключ | Писатель | Кто зовёт |
|---|---|---|
| `Membership.permissions`, `role` | `apps/core/perm_grants.py::set_member_permissions`, `apps/core/perm_grants.py::set_member_role`, `apps/core/perm_grants.py::revoke_member` (все под `@_audited`, блокировка `_lock_all`) | `apps/core/team.py::team_member` (через `_member_action`); шаблоны ролей — тем же `set_member_permissions` |
| новая строка Membership сотрудника | `apps/core/perm_grants.py::join_from_invite` (права — `apps/core/perm_grants.py::invite_perms`, область — `apps/core/perm_grants.py::scopes_for`) | `apps/core/team.py::team_join` |
| Membership владельца | `apps/tenants/services.py` (`get_or_create` при создании бизнеса), `apps/tenants/tasks.py`, миграция `apps/core/migrations/0006_backfill_owner_membership.py` | регистрация, провижининг |
| `Tenant.disabled_modules` (экран) | `apps/core/modules.py::set_modules` (проверка `apps/core/modules.py::module_switch_problem`, `select_for_update`, только перечисленные ключи) | `apps/core/directions.py::set_state`, `apps/core/directions_screen.py::apply` |
| направление (вкл/выкл, `site_config["directions"]`) | `apps/core/directions.py::set_state` (общий модуль другого активного направления не выключает; `FIXED` не выключаются) | `apps/core/directions_screen.py::apply`, `apps/core/offer_batch.py::choose_directions` |
| `site_config["sales_views"]` | `apps/core/views.py::verkaeufe_view_set` (POST `verkaeufe-view`) и первичная запись в `apps/core/views.py::verkaeufe` | кнопка вида на «Verkäufe» |
| `AssistantChange` и объекты из пакета | `apps/core/assistant_actions.py::apply` / `apps/core/assistant_actions.py::undo` (пишут ТЕМИ ЖЕ писателями, что экраны: `apps/catalog/writers.py`, `apps/booking/writers.py`, `page_settings`) | `apps/core/assistant_views.py` |
| счётчик поколения прав | `apps/core/permissions.py::bump_generation` | сигналы `post_save`/`post_delete` Membership в `apps/core/apps.py` |

**Где писателей больше одного (сознательно или нет):**
- `Tenant.disabled_modules` пишут ещё: `apps/core/modules.py::enable_module` (включение по ходу —
  мастер/дополнения), `apps/core/setup_steps.py::apply_business_type` (смена типа → пресет
  `apps/core/modules.py::default_disabled_for`), `apps/core/module_report.py::apply_for` (команда
  `modules_report`), `apps/tenants/services.py::_new_tenant` и быстрый провижининг,
  `apps/tenants/demo_kits.py::apply_kit`, команда
  `apps/promotions/management/commands/convert_lite_promotions.py`. Экран кабинета — только через
  `set_modules`; новый путь — тоже через него.
- `site_config["sales_views"]`: `apps/core/views.py::verkaeufe_view_set` берёт `request.tenant`
  БЕЗ блокировки и пишет весь `site_config` — чужая параллельная запись `site_config` может
  потеряться (в отличие от `set_state`, который блокирует строку).
- Membership владельца создаётся вне `perm_grants` (провижининг) — права владельца не хранятся,
  `apps/core/permissions.py::effective_from` даёт ему всё.

## 4. Читатели и точки входа

**Права (порядок разрешения):**
1. `apps/core/roles.py::has_cabinet_access` — есть ли Membership (fail-closed).
2. `apps/core/permissions.py::effective` — одна выборка `(role, permissions)` на запрос, расчёт
   `apps/core/permissions.py::effective_from`: owner → все `PERMS`; admin/staff → пресет ±
   дельта, замыкание по `requires`; повреждённая дельта → пресет минус `SENSITIVE` (fail-closed).
3. `apps/core/permissions.py::has_perm` (сервер, неизвестный ключ при `PERMS_STRICT` — исключение,
   иначе False + лог), `apps/core/permissions.py::chrome_allows` (для скрытия в UI: не член → True).
4. Экран: `apps/core/view_perms.py::allowed` (без правила: в тестах `ImproperlyConfigured`, на
   проде 403 + `logger.error`), для хрома `apps/core/view_perms.py::allowed_quiet`, ссылка по
   готовому адресу — `apps/core/view_perms.py::url_allowed` (НЕ кабинет или не член → True),
   вкладка — `apps/core/view_perms.py::query_allowed`.
5. Сводная проверка для ссылок/плиток/счётчиков — `apps/core/nav_registry.py::screen_closed`
   (`"" | "module" | "package" | "perm"`), `apps/core/nav_registry.py::screen_open`; в шаблонах —
   `apps/core/templatetags/cabinet.py::can_open`, `apps/core/templatetags/cabinet.py::pkg_allowed`.

**Кэши прав:** `user._cab_perms` с ключом `apps/core/permissions.py::memo_key` (схема, pk,
поколение); сброс — новое поколение по сигналу Membership или явный
`apps/core/permissions.py::forget` после записи в том же запросе. `user._cab_nav_hidden` сверяется
по идентичности объекта `effective(user)` — перезапись прав его сбрасывает. Мемо живут на объекте
запроса; процесса-кэша нет (`_GENERATION` — счётчик процесса, другим воркерам не виден, но им и не
нужен: мемо у них на запрос).

**Модули:** `apps/core/modules.py::is_module_active` = core → да; иначе entitlement
(`apps/core/modules.py::is_entitled`) ∩ пакет (`apps/core/packages.py::module_allowed`) −
`disabled_modules`, рекурсивно по `depends_on`. Причина — `apps/core/modules.py::inactive_reason`
(та же цепочка, замок паритета). По пути — `apps/core/modules.py::module_for_path` (для
`ModuleGatingMiddleware`). Метод `Tenant.is_module_active` — обёртка.

**Направления:** `apps/core/directions.py::is_active` / `apps/core/directions.py::active` —
предикаты `active_when` по типу, модулям и данным (`_has_products` мемо на тенанте). В навигации —
`apps/core/nav_registry.py::direction_active` (свои псевдо-направления `gastro`, `reservations`,
`waren|gastro`; fail-open). Выбор для мастера — `apps/core/directions.py::choices_for`.

**Видимость пункта:** `apps/core/nav_registry.py::entry_visible` (модуль, `modules_any`,
направление, `apps/core/nav_registry.py::allowed_for_business`, поздние акции при `menu=True`,
`owner_hidden`). У каждой записи обязан быть гейт — `apps/core/nav_registry.py::entry_gate` или
причина в `apps/core/nav_registry.py::UNIVERSAL`. Якорь — `apps/core/nav_registry.py::anchor_visible`
(условный «Finanzen» — при finance|analytics). Лёгкий пакет «Nur Aktionen» — свой плоский сайдбар
`apps/core/lite_cabinet.py::sidebar_items` (ветка `apps/core/lite_cabinet.py::is_lite` в начале
`sidebar_nav`).

**Готовность к продаже:** `apps/core/readiness.py::items_for`, `apps/core/readiness.py::missing`,
`apps/core/readiness.py::is_done`; факты — `apps/core/readiness.py::facts_for` (мемо
`tenant._readiness_facts`, сброс `apps/core/readiness.py::invalidate` — зовут онбординг,
`offer_batch`, `sell_questions`). Касса витрины — `apps/core/readiness.py::require_sell` →
`apps/core/readiness.py::SellBlocked`; при выключенном флаге `READINESS_SELL_GATE` (по умолчанию
False) `apps/core/readiness.py::sell_allowed` всегда True.

**«Verkäufe»:** `apps/core/views.py::verkaeufe` и `apps/core/views.py::dashboard` →
`apps/core/sales_page.py::body_context` (шаблон `templates/core/_sales_body.html`). Вид:
`apps/core/sales_page.py::resolve_view` (явный `?view=` → `sales_views` → архетипный
`apps/core/sales_page.py::default_view`), затем `apps/core/sales_page.py::view_for_filters`
(фильтр в адресе, который вид не исполняет, → «Liste»). Вкладки —
`apps/core/sales_page.py::tab_descriptors`, `apps/core/sales_page.py::visible_kinds`; «＋» —
`apps/core/sales_page.py::create_target` (скрыта без права POST); старые адреса —
`apps/core/sales_page.py::legacy_redirect` (302 с сохранением GET).

**Списки:** `apps/core/list_filters.py::build` → `apps/core/list_filters.py::ListFilters`
(шаблон `templates/core/_list_filter_bar.html`); белые списки значений — у вьюхи-владельца
списка; служебные параметры `apps/core/list_filters.py::DROP` не переносятся.

**Помощник:** `apps/core/assistant_actions.py::ACTIONS` — закрытый реестр «объект × действие»;
`apps/core/assistant_actions.py::allowed` повторяет гейты экрана (модуль, право, пакет, Mini App);
`apps/core/assistant_actions.py::from_plan` строит пакет; запрещённое — `FORBIDDEN_OBJECTS`,
`FORBIDDEN_VERBS`. Палитра и ответ «Wo stelle ich das ein?» читают одну
`apps/core/nav_registry.py::palette_entries_for`.

## 5. Вход пользователя

| Что | URL / вьюха | Проверка прав | Граница ввода |
|---|---|---|---|
| Любой экран под префиксом | `config/urls_tenant.py` | middleware: Membership → owner-floor → `view_perms.allowed` по `resolver_match.view_name` и методу | — |
| Команда | `dashboard/settings/team/` → `apps/core/team.py::team_view`; приглашение `team-invite`; участник `team-member` (`<uuid:pk>`) | `RULES["team"]` = `team.view`/`team.edit`; внутри — область выдачи актора (`scopes_for`), `PermsDenied` → журнал `team.perms_denied` после транзакции | pk — UUID; ключи прав — только из `PERMS`; лимиты `INVITE_RATE`, `JOIN_RATE` |
| Принятие приглашения | `team/beitreten/<token>/` → `apps/core/team.py::team_join` (ВНЕ кабинетных префиксов) | токен одноразовый; существующий аккаунт присоединяется только залогиненным собой | права перепроверяются при принятии (`invite_perms`) |
| Направления и модули | `dashboard/modules/` → `apps/core/views.py::modules_view` | `funktionen.view`/`funktionen.edit`; gated-подписка — read-only (`SubscriptionGatingMiddleware`) | `on` ∈ {"0","1"}, иначе 400; один ключ на POST; неизвестный ключ — `SET_UNKNOWN` до записи |
| Вид «Verkäufe» | `dashboard/verkaeufe/view/` → `apps/core/views.py::verkaeufe_view_set` | `verkaeufe.edit` (вид общий для всех) | вид ∈ `KIND_VIEWS[kind]`; `next` — только локальный |
| Шторка | любой экран с `?box=1` / заголовком `X-Sf-Drawer` | те же, что у страницы | `apps/core/drawer.py::drawer_next` → `apps/core/owner_login.py::safe_next`; `apps/core/drawer.py::drawer_aware` — внутренний декоратор |
| Помощник | `dashboard/assistent/…` (`apps/core/assistant_views.py`) | `assistant_actions.allowed` по каждому пункту ДО транзакции | POST меняет только значения и галочки по индексу; `MAX_PRICE`, `NAME_MAX` |

`next=` — только `apps/core/owner_login.py::safe_next` / `apps/core/owner_login.py::local_next`;
сумма — `apps/core/money.py::parse_amount`.

## 6. Фоновые задачи, команды, deploy

- Celery beat: `apps/core/tasks.py::purge_assistant_history` (обходит схемы, зовёт
  `apps/core/assistant_actions.py::purge` — журнал `AssistantChange` старше 90 дней).
- Команды: `apps/core/management/commands/readiness_report.py` (`--stamp-exempt --apply` —
  предусловие включения `READINESS_SELL_GATE`), `apps/tenants/management/commands/modules_report.py`
  (сверка `disabled_modules` с пресетом, `--apply` через `module_report.apply_for`),
  `apps/tenants/management/commands/package_report.py` (что отрезает потолок пакета),
  `apps/promotions/management/commands/convert_lite_promotions.py`.
- `scripts/deploy.sh`: своих шагов у области нет (строка «readiness» там — health-проверка
  `health/ready/`, не `apps/core/readiness.py`). Миграций у области не было со времён
  `Membership.permissions`.

### Стопка 20 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/core/deal_card.py::refund_open_flag` — описано в карте `docs/codemap-deals-money.md` (раздел «Стопка 20»).
- `apps/core/middleware.py::CSPNonce` и `apps/core/middleware.py::CSP_NONCE_IN_HEADER` (FB-33 E1) — nonce инлайн-скриптов ответа (`request.csp_nonce`); в заголовок CSP попадает, только если шаблон его вывел и флаг включён (по умолчанию выключен, политика прежняя); создаёт его CSP-middleware того же файла.
- `apps/tenants/siteconfig.py::list_matches` — описано в карте `docs/codemap-i18n.md` (раздел «Стопка 20»).

### Стопка 21 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/tenants/siteconfig.py::RUECKRUF_BLOCK` и `RUECKRUF_HOST`, `RUECKRUF_DEFAULT_ID`, `HOME_BANNED_BLOCKS`, `rueckruf_default_row`, `rueckruf_visible_row`, `PROMO_STRIP_KEYS`, `PROMO_STRIP_DEFAULT_ORDER`, `promo_strip_row`, `GALLERY_PHOTO_COUNTS`, `gallery_view_settings`, `LAYOUT_GAPS`, `LAYOUT_GAP_LABELS`, `CARD_COLUMN_HOSTS`, `EVENT_DATES_VIEW_KEY`, `EVENT_DATES_VIEWS`, `EVENT_DATES_VIEW_LABELS` — описано в карте `docs/codemap-storefront.md` (раздел «Стопка 21»).

## 7. Замки и эталоны

| Что стережёт | Тест |
|---|---|
| Состав и порядок якорей (мораторий) | `apps/core/tests/test_x0_x7_locks.py::test_sidebar_anchor_composition_is_frozen` |
| Каждый беспараметрный маршрут кабинета — в реестре или в `apps/core/tests/test_x0_x7_locks.py::EXPECTED_UNLISTED` | `apps/core/tests/test_x0_x7_locks.py::test_every_cabinet_screen_listed_or_consciously_excluded` |
| Адрес реестра резолвится, каждый `nav` имеет якорь, палитра без дублей | `apps/core/tests/test_w8_nav_registry.py` |
| У записи есть гейт, подменю ≤ `MAX_SUBMENU` (7) | `apps/core/tests/test_ka_w2_nav_locks.py` |
| Подпись пункта = `<h1>` | `apps/core/tests/test_menu_label_equals_h1.py` |
| Достижимость, хром | `apps/core/tests/test_nav_reachability.py`, `apps/core/tests/test_cabinet_nav.py` |
| Каждый экран в `RULES`, ключи существуют, `perm_required` = правило | `apps/core/tests/test_view_perms.py`, `apps/core/tests/test_orphan_decorators.py` |
| Меню сотрудника прячет ровно то, что закрыто | `apps/core/tests/test_staff_walk.py`, `apps/core/tests/test_perm_nav_hiding.py` |
| Пресеты = прежний доступ; замороженный снимок ролей | `apps/core/tests/test_perm_parity.py`, `apps/core/tests/legacy_role_gates.py` (НЕ дополнять) |
| Писатели прав, хранение дельты, приглашения, UI | `apps/core/tests/test_perm_grants.py`, `apps/core/tests/test_perm_storage.py`, `apps/core/tests/test_team_invite_perms.py`, `apps/core/tests/test_team_perms_ui.py`, `apps/core/tests/test_role_templates.py` |
| `@_audited` на писателях прав | `apps/core/tests/test_t135_repeat_pitfalls.py::test_audited_decorator_sits_on_permission_writers` |
| Ссылка по адресу без правила закрыта | `apps/core/tests/test_fb33_m5d2_review.py::test_target_without_a_rule_is_closed`, `apps/core/tests/test_fb33_m5d2_review.py::test_every_link_target_has_a_permission_rule` |
| Пакет | `apps/core/tests/test_package_gate.py` |
| Модули и направления | `apps/core/tests/test_modules.py`, `apps/core/tests/test_directions.py` (направление вне `directions.py` не вычислять) |
| Готовность | `apps/core/tests/test_readiness.py` |
| «Verkäufe» | `apps/core/tests/test_verkaeufe.py`, `apps/core/tests/test_w7_sales.py` |
| Фильтры | `apps/core/tests/test_flt4_list_filters.py` |
| Шторка | `apps/core/tests/test_drawer.py::test_drawer_aware_is_the_innermost_decorator` и весь файл |
| Помощник | `apps/core/tests/test_a4_actions.py`, `apps/core/tests/test_a4b_changes.py`, `apps/core/tests/test_a4c_pages.py`, `apps/core/tests/test_a4d_bulk.py` |

Эталоны (по `codemap.py`) у навигации — в тестах страниц-окон FB-33
(`apps/core/tests/test_fb33_m5d2_core.py` и соседи); переснимать при смене подписей/порядка пунктов.
Конвенции экрана ловит только полный прогон: `uv run pytest apps/core -q -n 4 --reuse-db -p no:cacheprovider`.
Стенды: отдельного стенда кабинета/шторки под ясным именем нет; шторку и сайдбар трогает
`scripts/assistant_a0_stand.py`; новый смок — через `scripts/standlib.py` (скилл sa-stand).

## 8. Ловушки

1. **Новый маршрут кабинета без строки в `RULES`** → на проде 403 всем (fail-closed), в тестах
   `ImproperlyConfigured`. Плюс обязательна запись в `nav_registry` или `EXPECTED_UNLISTED`, и
   `packages.py` для лёгких пакетов (`pitfalls.md` §3, GA-1).
2. **Новый корневой префикс вне `CABINET_PREFIXES`** (как `team/beitreten/`, `konto/`) — его не
   видят ни Membership-гейт, ни `view_perms`, ни язык кабинета: такой путь держит только сама вьюха.
3. **Меню прячет ≠ сервер закрывает.** `apps/core/modules.py::owner_hidden_for` при ошибке отдаёт
   пустое множество (fail-open хрома); `url_allowed` для не-кабинетного адреса и не-члена — True.
   Данные раздела закрывать на сервере (главная `/dashboard/` открыта `OPEN` и однажды рисовала деньги).
4. **Ссылка по готовому адресу** проверяется `nav_registry.screen_closed(..., target_url=)`, а не
   `url_allowed` напрямую — у цели без правила тот пускает любого (skill-feedback 2026-11-24).
5. **`requires`-замыкание:** снять `kunden.view`, оставив `kunden.edit`, — ничего не снимет;
   новый ключ в `PRESETS` ломает тесты отзыва (`for_role(...) - {…}`), искать `PRESETS["staff"]` в тестах.
6. **`PermsDenied` внутри `atomic()`** откатывает и журнал отказа — журналировать после выхода;
   вставка функции под `@_audited` вешает декоратор на чужую функцию (замок t135).
7. **`@perm_required` на вьюхе** ломает тесты, зовущие её без Membership; подмена
   `roles.is_owner` молчит — нужна реальная Membership или подмена `apps.core.permissions.effective`.
8. **Хелпер между декоратором и вьюхой** съедает `@login_required`/`@transaction.atomic`;
   `drawer_aware` — строго внутренний (иначе редирект на вход станет JSON).
9. **Якоря заморожены** — новая функция = подпункт существующего хаба; правка
   `ANCHORS` краснит замок и требует решения владельца. Подменю длиннее 7 — красный W2.
10. **`disabled_modules` мимо `set_modules`** (полный `save()` тенанта, без блокировки) затирает
    параллельный выбор владельца; на заблокированной копии ставить `auto_create_schema = False`.
11. **Направление вычислять только в `directions.py`** (замок `test_directions`); но в меню свои
    псевдо-направления `gastro`/`reservations` в `nav_registry.direction_active` — не путать с
    `directions.REGISTRY`; выключение направления не трогает модуль, общий с другим активным (`booking`).
12. **Пакет — потолок внутри `is_module_active`:** модуль «не активен» у лёгкого пакета, даже если
    не в `disabled_modules`; причину брать из `inactive_reason`, а не дублировать условия (A-0).
13. **Вид «Verkäufe» общий:** `verkaeufe_view_set` пишет `site_config` для всех участников и без
    блокировки; фильтр в адресе, который вид не исполняет, обязан переключить на «Liste».
14. **Шторка:** без `<script>`/`on…=` во фрагменте; без `X-Requested-With`; ответ без
    `X-Sf-Fragment` клиент не вставит; у `[data-drawer-refresh]` нужен id; после перерисовки
    слушать `sf:region-updated`; `next` без `box=1` (`static/js/cabinet.js::fragmentUrl` добавляет его сам).
15. **Строка фильтров** живёт в `static/js/portal.js`, а не в `cabinet.js`: правка поведения
    шторки фильтров — там; `DROP`-параметры (`box`, `drawer`, `next`…) ссылки не переносят.
16. **Контекст-процессор** `modules_nav` отдаёт `{}` на `public`; проверки прав в нём — в
    try/except: тестовый `SimpleNamespace` вместо пользователя ронял рендер.
17. **Подпись пункта = `<h1>`** через `nav_title`; строки — немецкие msgid в 5 каталогах;
    `HUB_TABS` — производная `legacy_hub_tabs`, своей правки не держит.
18. **Гейт продаж `READINESS_SELL_GATE`** выключен; включать только после
    `readiness_report --stamp-exempt --apply`, иначе существующие бизнесы перестанут продавать.

## 9. Соседние области

- deals-money (карта codemap-deals-money) — карточка сделки `apps/core/deal_card.py::card_context`,
  FSM и `transactions.apply_action`: кабинет только рисует кнопки и проверяет право экрана;
  смена статуса и деньги — там.
- storefront (codemap-storefront) — витрина вне кабинетных префиксов; общий `site_config`
  (`sales_views`, `directions`, `profile` нормализует `apps/tenants/siteconfig.py`).
- page-editor (codemap-page-editor) — Студия, «Seitenaufbau», окна блоков: их экраны
  регистрируются здесь (`RULES`, `ENTRIES`), логика — там.
- object-structure (codemap-object-structure) — формы объектов; ссылки «Inhalt bearbeiten» идут
  через `screen_closed`.
- i18n (codemap-i18n) — язык кабинета `apps/core/i18n_cabinet.py::resolve_cabinet_locale`,
  подписи меню в `.po`.
- inventory (codemap-inventory) — экраны склада под якорем «Sortiment» (`sidebar=False` у части).
- portal (codemap-portal) — бизнес-статистика портала в кабинете; Telegram Mini App
  (`TelegramLiteScopeMiddleware`) — белый список экранов поверх прав.
- Оглавление ядра — `docs/codemap-core.md`.

## 10. Чего в карте нет / что не проверено

- Тесты не запускались (кроме замка карты); поведение описано по коду и докам, не по прогону.
- `static/js/cabinet.js` прочитан выборочно (сайдбар, палитра, функции шторки `cabinetUrl`,
  `fragmentUrl`, перерисовка областей); остальные разделы файла (бейджи, тосты, стек подписей) не
  разобраны.
- Полный состав `RULES`, `ENTRIES`, `PRESETS`, `ACTIONS` не перечислен — смотреть в файлах.
- `apps/core/sales_page.py::body_context` по видам (доска, календарь, «Heute», «Kunden») и запросы
  списков на N+1 не разбирались.
- `apps/core/middleware.py::TelegramLiteScopeMiddleware` и `apps/core/lite_cabinet.py` описаны
  только по докстрингам; точный белый список экранов Mini App не сверен.
- `SubscriptionGatingMiddleware` (read-only кабинета при неоплате) — в `apps/billing`, не разбирался.
- Порядок `PackageScopeMiddleware` относительно `CabinetOwnerAccessMiddleware` в списке middleware
  не сверен построчно (видна только часть списка).
- Отдельного Playwright-стенда кабинета/шторки по имени не найдено — смоки, упомянутые в доках
  UX-D, могли жить под другими именами или быть удалены.
- `deal_card.py` и `transactions.py` отданы карте deals-money; `perm_ui.py` (подписи и формы
  прав) упомянут косвенно.
- Стопка 27 (FB-33): `apps/core/money.py::FORM_ERROR` — ошибка формы кабинета для мусорной суммы или лишних знаков (разбор — `parse_amount`/`parse_money`; карта deals-money).

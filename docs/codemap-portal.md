# Карта области: городской портал и поиск

Срез на 2026-12-02. Карта отвечает на «где лежит, кто пишет, кто читает, что сломается», а не
пересказывает код. Ссылки вида `путь::имя` стережёт замок `apps/core/tests/test_area_maps.py`:
переименовал функцию или файл — правь карту в том же коммите. Перед правкой конкретного файла —
`uv run python scripts/codemap.py` с путём файла (кто импортирует, тесты, находки).

## 1. За минуту

Портал — это **витрина-снимок в public-схеме**. Бизнес ведёт свои данные в своей схеме (акции,
товары, услуги, номера, события, наборы меню). Приложение `apps/aggregator/` копирует из них
денормализованную строку `AggregatorListing` в public и показывает её на трёх поверхностях:
хост портала (`config/urls_portal.py`), `/entdecken/` на хосте платформы (`config/urls_public.py`)
и машинные выходы (фид, `llms.txt`, MCP, бот портала, письма «Folgen»). Портал **никогда не ходит
в схемы бизнесов на чтении ленты** — только снимок плюс живые поля SHARED-модели `Tenant`.

```
ЗАПИСЬ (схема бизнеса → public)
  правка в кабинете ─ post_save/post_delete (apps/aggregator/apps.py, ~30 подписок)
  смена статуса     ─ FSM-хуки (apps/promotions/state_machine.py, apps/events/state_machine.py)
  остаток/места     ─ StockMovement, Ticket (apps/aggregator/stock_sync.py, окно 30 с)
  цены номеров      ─ сезоны/тарифы/брони (apps/aggregator/stay_reprice.py, окно 30 с)
        │  transaction.on_commit → Celery idempotent_task (dedupe_key)
        ▼
  sync_*_listing: schema_context(схема) → снимок → гейт visibility.listable
        ▼
  tasks._upsert_listing → AggregatorListing.save() → search_index.refresh_listing (та же транзакция)
  страховка: reconcile_schema (ночной beat, команда sync_aggregator, возврат бизнеса в каталог)

ЧТЕНИЕ (public)
  host → AggregatorPortalMiddleware → request.portal + urlconf портала
  portal_scope.pool(portal) → views.listings_for → AggregatorListing.objects.public()
        → search.parse_filters → search.execute (FTS → мягкий точный → trigram) → карточки
  вывод: HTML (cache_public_page, 120 с) · feed.json/feed.xml · llms.txt · MCP · бот · дайджест

ВВОД ЖИТЕЛЯ
  форма/кнопка → лимиты (IP, e-mail, глобальный) → DOI-токен → письмо → подтверждение
        → follow._upsert / auth.login / file_report / submit_review
```

Три инварианта, на которых всё держится:
1. **Один писатель снимка** — `apps/aggregator/tasks.py::_upsert_listing`.
2. **Одна точка видимости** — `apps/aggregator/visibility.py::withheld_reasons` (запись) и
   `apps/aggregator/visibility.py::withheld_schemas` (чтение, через `public()`).
3. **Одна точка охвата портала** — `apps/aggregator/portal_scope.py::pool`.

## 2. Хранение

Все модели — SHARED (public), файл `apps/aggregator/models.py`.

| Что | Где | Формат и ключ | Потолки |
|---|---|---|---|
| Снимок предложения | `apps/aggregator/models.py::AggregatorListing` | уникальность `tenant_schema + listing_kind + source_ref`; 7 видов (promotion, stay, event, menu, product, service, business) | — |
| Источник | поля `tenant_schema`, `source_ref`, `promo_uuid` | `source_ref` = id объекта; у групп событий `tour:` / `series:` + id; у акции = `promo_uuid` (выводится в `save()`) | 64 симв. |
| Тексты снимка | `title`, `teaser`, `item_condition_note` | JSON `{"de": …, "en": …}` (I18nMixin) | тизер — `apps/aggregator/tasks.py::TEASER_MAX` |
| Картинка | `image` | JSON, FileRef-конверт; демо — относительный `/medien/demo.svg` | — |
| Поля бизнеса (копия) | `tenant_slug`, `business_name`, `business_type`, `city`, `district`, `is_demo`, `latitude`, `longitude`, `fulfilment` | скаляры; `district` — slug из `apps/core/districts.py` | — |
| Каталог города | `city_category`, `city_tags` | ключи справочника `apps/core/city_categories.py`; теги — JSON-список | — |
| Поиск | `search_vector` (GIN), `search_text` (GIN trigram) | вектор с весами A–D по языкам; свёрнутый текст (ä→a, ß→ss) | набор полей — `apps/aggregator/search_index.py::INDEXED_FIELDS` |
| Списки для поиска и фильтров | `dish_names`, `variant_terms`, `diets`, `event_types` | JSON-списки строк | `apps/aggregator/tasks.py::VARIANT_TERMS_MAX` |
| Наличие и действие | `availability`, `remaining`, `action`, `is_new`, `is_surprise` | `sold_out` / `on_request` / пусто | — |
| Цена | `old_price`, `new_price`, `discount_percent`, `price_reference`, `price_condition`, `price_per_person`, `min_persons` | Decimal 10,2; условие цены — JSON | — |
| Платное продвижение | `featured_until`, `featured_payment_ref`, `featured_impressions`, `featured_clicks` | дата окончания + счётчики | — |
| Модерация | `hidden_at`, `hidden_reason` (пишут админка и порог жалоб); жалобы — `apps/aggregator/models.py::ListingReport` | авто-находки помечены `AUTO_MARKER` в `ip_hash` | сообщение 1000 симв. |
| Портал | `apps/aggregator/models.py::AggregatorPortal` | ключ — `host` (уникальный); охват: `city`, `business_type`, `theme_tags`, `theme_categories`, `show_demo`; бренд: `title`/`tagline`/`intro` (JSON i18n), `primary_color`, `logo_url`; `operator` → `PortalOperator` | хост 253 симв. |
| Оператор (Impressum портала) | `apps/aggregator/models.py::PortalOperator` | реквизиты, `reviewed_at` | — |
| Житель | `apps/aggregator/models.py::PortalUser` | `email` уникальный, **может быть NULL** (житель только из Telegram); `follow_token`, `locale`, `marketing_opt_out` | — |
| Подписка «Folgen» | `apps/aggregator/models.py::FollowSubscription` | `target_kind + target_key`; комбинация фильтров — JSON `query`; `frequency`, `channel`, `token` | `apps/aggregator/follow.py::MAX_FOLLOWS`; оси — `apps/aggregator/follow_query.py::MAX_KATS` и соседние |
| Журнал отправленных сводок | `apps/aggregator/models.py::FollowDigest` | уникальность `user + period_key`; `item_keys` — JSON | `apps/aggregator/follow_digest.py::MAX_ITEM_KEYS` |
| Избранное | `apps/aggregator/models.py::FavoriteListing` | `user + listing` | — |
| Отзывы и рейтинг | `apps/aggregator/models.py::BusinessReview`, `apps/aggregator/models.py::BusinessRating` | по `tenant_schema`; рейтинг — агрегат | оценка 1–5 |
| Бот портала | `apps/aggregator/models.py::PortalBot`, `apps/aggregator/models.py::PortalChat` | один бот на портал; чат жителя: `chat_id`, `blocked_at`, `paused_at` | — |
| Журнал поиска | `apps/aggregator/models.py::SearchQueryLog` | агрегат по дням, без ПДн; `filters` — JSON | `apps/aggregator/search_log.py::QUERY_MAX` |
| Учёт показов и переходов | `apps/aggregator/models.py::PortalStat` | агрегат день × бизнес × действие × канал | `apps/aggregator/portal_stats.py::MAX_BATCH` |
| Связь «чат владельца ↔ бизнес» | `apps/platform_bot/models.py::OwnerTelegramLink`, `apps/platform_bot/models.py::OwnerBotPrefs` | SHARED; зеркало в `site_config["notify"]` бизнеса | — |
| Бот бизнеса | `apps/telegram/models.py::TelegramBot`, `apps/telegram/models.py::TelegramLink` | TENANT (в схеме бизнеса) | — |

Живые поля `Tenant` (`apps/tenants/models.py`), которые портал читает **мимо снимка**:
`is_active`, `subscription_status`, `email_pending`, `in_city_catalog`, `is_internal`,
`published_at` (видимость); `opening_hours_structured`, `closure_ranges` («открыто сейчас»);
`city_category` (основная категория бизнеса — в снимок попадает при синке).

Redis (не база): карта хостов порталов, счётчики лимитов, ожидающие действия MCP
(`mcp:pending:`/`mcp:claim:`/`mcp:done:`), состояние кнопок бота, метки «уже посчитан сегодня».

Настройки — `config/settings/base.py`: `AGGREGATOR_SEARCH`, `AGGREGATOR_FOLLOW`,
`AGGREGATOR_SEARCH_LOG`, `AGGREGATOR_PORTAL_STATS`, `MCP_ENABLED` (+ `MCP_PORTAL_HOSTS`,
`MCP_ACTIONS_ENABLED`), `PUBLIC_PAGE_CACHE_TTL`, `AGG_RECONCILE_SPREAD_S`,
`PORTAL_DISTRICT_MIN_BUSINESSES`.

## 3. Единственные писатели

| Поле / объект | Писатель | Кто зовёт |
|---|---|---|
| Строка снимка (все поля из источника) | `apps/aggregator/tasks.py::_upsert_listing` — не пишет, если ни одно поле не изменилось (иначе ночная сверка сдвигала бы `updated_at`) | `apps/aggregator/tasks.py::sync_listing`, `apps/aggregator/tasks.py::sync_stay_listing`, `apps/aggregator/tasks.py::sync_event_listing`, `apps/aggregator/tasks.py::sync_event_group_listing`, `apps/aggregator/tasks.py::sync_menu_listing`, `apps/aggregator/tasks.py::sync_product_listing`, `apps/aggregator/tasks.py::sync_service_listing`, `apps/aggregator/tasks.py::sync_business_listing` |
| Поля бизнеса во всех листингах | `apps/aggregator/tasks.py::_tenant_base_defaults` (состав) | каждый `sync_*`; массово — `apps/aggregator/tasks.py::refresh_tenant_fields` |
| `city_category`, `city_tags` | `apps/aggregator/tasks.py::_city_fields` (порядок: своя → товара → бизнеса → по типу) | каждый `sync_*` |
| `search_vector`, `search_text` | `apps/aggregator/search_index.py::refresh_listing` (сырой UPDATE) | `AggregatorListing.save()`; `apps/aggregator/search_index.py::refresh` — из `refresh_tenant_fields` и команды `rebuild_search_index` |
| Удаление всех листингов бизнеса | `apps/aggregator/visibility.py::apply_visibility` (через `apps/billing/featured_terms.py::drop` — оплаченные дни на паузу); бизнес удалён — `apps/aggregator/visibility.py::forget_deleted_business` | `apps/billing/state_machine.py`, `apps/tenants/admin.py`, `apps/tenants/onboarding.py`, `apps/core/owner_login.py` |
| Удаление устаревших листингов вида | `apps/aggregator/tasks.py::reconcile_schema` (exclude по живым id) и сами `sync_*` при негодном источнике — всегда `apps/billing/featured_terms.py::drop` | beat, команда, `apply_visibility` |
| `featured_until`, `featured_payment_ref` | `apps/billing/featured_terms.py::pay`, `apps/billing/featured_terms.py::set_until`, `apps/billing/featured_terms.py::show`, `apps/billing/featured_terms.py::move` (отражение `FeaturedTerm`, 34c1, 34c2) | вебхук Stripe (featured-checkout, `apps/aggregator/featuring.py`); админка листингов |
| `featured_impressions`, `featured_clicks` | `apps/aggregator/views.py::split_featured`, `apps/aggregator/views.py::featured_click` (F-инкремент) | лента, клик |
| `fulfilment` | `apps/aggregator/tasks.py::refresh_fulfilment` | `apps/orders/shipping_admin.py` |
| `FollowSubscription` | `apps/aggregator/follow.py::_upsert` | `apps/aggregator/follow.py::confirm` (после DOI), `apps/aggregator/follow.py::follow_now` (вошедший житель и кнопка бота портала `apps/aggregator/portal_bot.py`) |
| `FollowDigest`, `last_sent_at` | `apps/aggregator/follow_digest.py::send` (строка вставляется ДО отправки) | `apps/aggregator/follow_digest.py::run_daily`, `apps/aggregator/follow_digest.py::run_instant` |
| `BusinessRating` | `apps/aggregator/reviews.py::recompute_rating` | `apps/aggregator/review_moderation.py`, `apps/aggregator/admin.py`, демо-киты |
| `SearchQueryLog` | `apps/aggregator/search_log.py::log` | только `apps/aggregator/search.py::record` |
| `PortalStat` | `apps/aggregator/portal_stats.py::record`, `apps/aggregator/portal_stats.py::record_machine` | вьюхи ленты/перехода/маячка, `apps/aggregator/conversions.py`, MCP |
| Привязка чата владельца + зеркало | `apps/platform_bot/links.py::bind`, `apps/platform_bot/links.py::unbind` (под замком строки бизнеса) | `apps/platform_bot/handler.py`, `apps/telegram/notify.py` |
| Вебхук бота портала | `apps/aggregator/telegram_bot.py::connect_bot`, `apps/aggregator/telegram_bot.py::disconnect_bot` | действия админки `apps/aggregator/admin.py` |
| Портал + строка `Domain` | команда `apps/aggregator/management/commands/create_portal.py`; правка — админка public | оператор |

**Где писателей больше одного (осознанно — не добавлять третьего):**

- **`hidden_at` / `hidden_reason`** — два места: действия админки (`apps/aggregator/admin.py`,
  скрыть/вернуть листинг и решить жалобу) и порог жалоб в `apps/aggregator/reports.py::file_report`.
  Авто-модерация `apps/aggregator/moderation.py::flag` карточку **не скрывает** — только пишет
  открытую жалобу-маркер (`AUTO_MARKER`) в очередь модератора. Все записи — `.update()` мимо
  `save()`; допустимо, потому что поля не входят в `INDEXED_FIELDS`. Синк их **не трогает**
  (скрытое переживает ресинк — замок в `apps/aggregator/tests/test_catalog_hygiene.py`).
- **Поля бизнеса** — `_upsert_listing` (по одному листингу) и `refresh_tenant_fields` (один
  `.update()` на все листинги схемы, затем явный `search_index.refresh`). У событий свой город:
  `refresh_tenant_fields` их город не переписывает.
- **`PortalUser`** — создают `apps/aggregator/auth.py::login` (magic-link),
  `apps/aggregator/follow.py::confirm`, `apps/aggregator/follow_center.py` и
  `apps/aggregator/portal_bot.py` (без e-mail). Слияния «чат ↔ почта» нет в коде, который я читал.
- **`PortalChat.blocked_at`** — `apps/aggregator/portal_bot.py` (событие my_chat_member) и
  `apps/aggregator/follow_digest.py` (отказ доставки).
- **Несохраняемый листинг** — `apps/promotions/lite_views.py::portal_listing` строит
  `AggregatorListing(...)` для превью акции в кабинете и никогда не зовёт `save()`.

## 4. Читатели и точки входа

Порядок разрешения запроса на хосте портала:

1. `apps/aggregator/middleware.py::AggregatorPortalMiddleware` (сразу после TenantMainMiddleware):
   `apps/aggregator/middleware.py::resolve_portal` — только на public-схеме, по карте хостов.
   Нашёл → `request.portal` и `request.urlconf = "config.urls_portal"`; портал с `show_demo`
   получает заголовок `X-Robots-Tag: noindex, follow` на все ответы.
2. Пул: `apps/aggregator/portal_scope.py::pool` → `apps/aggregator/views.py::listings_for` →
   `apps/aggregator/models.py::ListingQuerySet` метод `public()`. Тема портала накладывается
   `apps/aggregator/portal_scope.py::apply`; карточка компании входит в тему через свои предложения.
3. Фильтры: `apps/aggregator/search.py::parse_filters` → `apps/aggregator/search.py::SearchFilters`;
   намерение запроса — `apps/aggregator/search.py::resolve_intent` (`apps/aggregator/query_intent.py`).
4. Поиск: `apps/aggregator/search.py::execute` → `apps/aggregator/search.py::SearchOutcome`
   с режимом `none | fts | trigram | empty`. Слова и синонимы — `apps/aggregator/search_synonyms.py`.
5. Рендер: `apps/aggregator/portal_views.py::portal_home` (лента, район, фасет) и
   `apps/aggregator/portal_views.py::_render_home` (главная блоками из
   `apps/aggregator/portal_home_blocks.py`); шаблоны — `templates/aggregator/`, JS —
   `static/js/portal.js` (общий с витриной).

| Читатель | Что читает | Через что |
|---|---|---|
| Лента и главная портала | снимок | `portal_scope.pool` |
| `/entdecken/` платформы | снимок без портала | `apps/aggregator/views.py::discover_index`, `apps/aggregator/views.py::city_listing` |
| Страница предложения | один листинг в охвате | `apps/aggregator/views.py::offer_page` + `apps/aggregator/portal_scope.py::contains` |
| Страница бизнеса и отзывы | `Tenant` + листинги | `apps/aggregator/reviews_views.py::business_page` + `apps/aggregator/portal_scope.py::contains_tenant` |
| «Открыто сейчас» | часы на `Tenant`, один запрос на пул | `apps/aggregator/views.py::open_snapshot` |
| Фид JSON/Atom | пул с параметрами | `apps/aggregator/open_feed.py::feed_pool`, `apps/aggregator/open_feed.py::render_feed` |
| `llms.txt`, sitemap | пул | `apps/aggregator/llms.py`, `apps/aggregator/portal_views.py::portal_sitemap_xml` |
| MCP | пул портала | `apps/aggregator/mcp/handlers.py::search_offers`, `apps/aggregator/mcp/handlers.py::get_offer`, `apps/aggregator/mcp/handlers.py::get_business` |
| Бот портала | тот же движок поиска | `apps/aggregator/portal_bot.py` |
| Сводки «Folgen» | новинки с момента `since` | `apps/aggregator/follow.py::items_for`, `apps/aggregator/follow_query.py::queryset` |
| Кабинет бизнеса: «где видна акция» | снимок своей схемы | `apps/promotions/where.py`, `apps/core/diagnoses.py`, `apps/core/lite_cabinet.py` |
| Кабинет: статистика портала | `PortalStat` | `apps/aggregator/owner_stats.py` |
| Личный кабинет жителя: брони | **схемы бизнесов по e-mail** | `apps/aggregator/account_services.py::reservations_for_email` (кэш 60 с) |

Кэши и чем они сбрасываются:

| Кэш | Ключ и срок | Сброс |
|---|---|---|
| Карта хост → портал | `apps/aggregator/middleware.py::portal_host_map`, 300 с | сигнал post_save/post_delete портала → `apps/aggregator/middleware.py::clear_portal_cache`. `.update()` порталов сигнал не шлёт — ждать TTL |
| HTML страниц портала | `apps/core/pagecache.py::cache_public_page`: ключ хост + путь + язык, `PUBLIC_PAGE_CACHE_TTL` (120 с) | в ключе есть версия схемы (`sfver:public`), но синк портала её не поднимает — фактически **сброса нет, только TTL**. Мимо кэша: любой query-параметр, не-GET, непустая сессия |
| Охват в ключах блоков/счётчиков | `apps/aggregator/portal_scope.py::fingerprint` | смена темы, города, `show_demo` меняет ключ |
| Счётчик живых районов | `PORTAL_DISTRICT_COUNT_TTL` (300 с), `apps/aggregator/district_liveness.py` | TTL |
| Словарь разделов MCP | `apps/aggregator/mcp/handlers.py::CATEGORIES_TTL` | TTL |
| Брони жителя | `apps/aggregator/account_services.py::CACHE_TTL` | TTL |
| Настройки общего бота | в процессе, 30 с — `apps/platform_bot/config.py::reset_cache` | запись настройки |

Кэш витрины бизнеса (`bump_storefront_cache`) к порталу отношения не имеет: правка товара
сбрасывает витрину сразу, а портал обновится после задачи синка и истечения 120 с.

## 5. Вход пользователя

Маршруты портала — `config/urls_portal.py`; те же вьюхи под `/entdecken/…` — `config/urls_public.py`
(имена URL общие, `aggregator-…`). Catch-all сегмент фасета стоит **последним** — новый маршрут
портала добавлять выше него. Прав кабинета здесь нет: житель анонимен или вошёл по magic-link.

| Вход | Вьюха | Проверка на границе |
|---|---|---|
| Поиск и фильтры (`q`, `kat`, `merkmal`, `stadtteil`, `preis_von`…) | `apps/aggregator/portal_views.py::portal_home` | `parse_filters`; список параметров — `apps/aggregator/search.py::FILTER_PARAMS`; потолки `apps/aggregator/search.py::SEARCH_MAX`, `apps/aggregator/search.py::TERMS_MAX`, `apps/aggregator/search.py::MAX_DISTRICTS`; марка — `apps/aggregator/search.py::clean_brand`; лимит запросов — `apps/aggregator/views.py::SEARCH_RATE_LIMIT`; фолбэк опечаток под `statement_timeout` |
| Вход жителя | `apps/aggregator/account_views.py::login_view`, `apps/aggregator/account_views.py::login_verify` | `apps/aggregator/auth.py::issue_magic_link` (3 ссылки на адрес в час, токен 15 мин, хранится хэш); лимит по IP |
| Избранное, настройки уведомлений | `apps/aggregator/account_views.py::favorite_toggle`, `apps/aggregator/account_views.py::notifications_toggle` | POST + CSRF, сессия жителя (`apps/aggregator/auth.py::current_portal_user`) |
| Подписка «Folgen» | `apps/aggregator/follow_views.py::follow_page` → `follow_confirm` | `apps/aggregator/follow_views.py::FollowForm`; лимиты IP/адрес/сутки/вся платформа; цель — `apps/aggregator/follow.py::parse_target`; комбинация — `apps/aggregator/follow_query.py::canonical` (свободный текст чистится, даты/гео отбрасываются — `apps/aggregator/follow_query.py::DROPPED`); DOI-токен подписан, 7 дней |
| Отписка | `apps/aggregator/follow_views.py::follow_unsubscribe` | по токену, `csrf_exempt` (one-click из почтового клиента) |
| Центр подписок | `apps/aggregator/follow_views.py::follow_center_view` | `apps/aggregator/follow_center.py` |
| Жалоба «Melden» | `apps/aggregator/reports.py::report_listing` | причина из списка, хэш IP, порог авто-скрытия |
| Отзыв | `apps/aggregator/reviews_views.py::submit_review` | POST, вошедший житель, оценка 1–5 во вьюхе, бизнес в охвате портала |
| Переход к продавцу, клик featured | `apps/aggregator/views.py::outbound_click`, `apps/aggregator/views.py::featured_click` | листинг в охвате; чужой хост не получает служебные параметры (`apps/aggregator/models.py::_is_platform_host`) |
| Маячок показов | `apps/aggregator/views.py::impression_beacon` | тот же origin, тело ≤ 1 КБ, пачка ≤ `MAX_BATCH`, лимит |
| Фид | `apps/aggregator/portal_views.py::portal_feed_json`, `apps/aggregator/portal_views.py::portal_feed_atom` | `apps/aggregator/open_feed.py::parse_params`, `apps/aggregator/open_feed.py::rate_limited`, не больше `apps/aggregator/open_feed.py::MAX_ITEMS` |
| MCP `POST /mcp/` | `apps/aggregator/mcp/views.py::mcp_endpoint` | `apps/aggregator/mcp/views.py::mcp_available` (иначе 404), Origin, размер тела, лимиты IP и общий; схема аргументов — `apps/aggregator/mcp/tools.py::call_tool`; действия (бронь, купон) — `apps/aggregator/mcp/actions.py::precheck` + письмо-подтверждение, выключатель `MCP_ACTIONS_ENABLED` |
| Вебхук бота портала `tg/` + секрет | `apps/aggregator/telegram_bot.py::webhook` | только POST, бот только портала этого хоста (без портала — 404), заголовок `X-Telegram-Bot-Api-Secret-Token` сверяется с хранимым секретом, лимит; апдейт → `portal_bot_update` с дедупом `dedupe_key` |
| Вебхук общего бота, Mini App | `apps/platform_bot/webhook.py::webhook`, `apps/platform_bot/miniapp.py::app_auth` | секрет, подпись initData (`apps/platform_bot/webapp_auth.py`) |
| Админка порталов, ботов, модерации | `apps/aggregator/admin.py` | только public, staff; тема портала — `AggregatorPortal` метод `clean()` (неизвестный ключ = ошибка формы, а не пустая выдача) |

## 6. Фоновые задачи, команды, деплой

Задачи — `apps/aggregator/tasks.py`, расписание — `CELERY_BEAT_SCHEDULE` в `config/settings/base.py`.

| Задача | Когда | Что делает |
|---|---|---|
| `sync_aggregator_listing` / `_stay` / `_event` / `_menu` / `_product` / `_service` | on_commit из сигналов и FSM-хуков | один листинг; `idempotent_task` с `dedupe_key` |
| `apps/aggregator/tasks.py::reconcile_city_catalog` | импорт каталога, правка категории (окно 30 с), подтверждение актуальности | товары + услуги + карточка бизнеса одной схемы |
| `apps/aggregator/tasks.py::reconcile_aggregator_schema` | `apply_visibility`, массовые действия каталога | полная сверка схемы |
| `apps/aggregator/tasks.py::reconcile_aggregator_nightly` | раз в сутки | веер по всем активным схемам с разбросом, ключ на сутки |
| `apps/aggregator/tasks.py::reprice_stay_listings` | правка тарифов/броней | пересчёт «ab … / Nacht» номеров схемы |
| `apps/aggregator/tasks.py::roll_aggregator_event_groups` | раз в час | перекат групповой карточки на следующий заезд |
| `apps/aggregator/tasks.py::moderate_listing` | после записи акции (не демо), задержка 30 с | правила + ИИ-модерация |
| `apps/aggregator/tasks.py::send_follow_digests` / `send_follow_instant` | раз в час / раз в 15 мин | веер по жителям → `send_follow_digest_user` / `send_follow_instant_user` |
| `purge_search_log`, `purge_portal_stats`, `purge_follow_digests`, `purge_portal_chats` | раз в сутки | сроки хранения |
| `apps/aggregator/tasks.py::portal_bot_update` | вебхук бота портала | обработка апдейта |
| `apps/aggregator/tasks.py::apply_marketing_opt_out` | переключатель в кабинете жителя | разнос отказа по схемам бизнесов (`apps/aggregator/tasks.py::sync_marketing_opt_out`) |
| `apps/platform_bot/tasks.py::platform_bot_update`, `apps/platform_bot/tasks.py::purge_stale_links` | вебхук общего бота / раз в сутки | апдейт; сроки хранения связей |

Команды управления: `apps/aggregator/management/commands/sync_aggregator.py` (полная сверка всех
схем, синхронно), `apps/aggregator/management/commands/rebuild_search_index.py` (флаг `--schema`),
`apps/aggregator/management/commands/create_portal.py`,
`apps/aggregator/management/commands/search_log_report.py`,
`apps/aggregator/management/commands/mcp_smoke.py`,
`apps/platform_bot/management/commands/telegram_platform_setup.py`,
`apps/telegram/management/commands/telegram_resync_webhooks.py`.

**В `scripts/deploy.sh` шагов этой области нет.** После деплоя владелец руками:
`sync_aggregator` → `rebuild_search_index` → `seed_demo_tenants --group all --changed --jobs 3`
(`CLAUDE.md` §3). Сидер демо сам зовёт `reconcile_schema` по своей схеме. Смена правила индекса
(состав `_parts`, веса, свёртка) миграции не требует, но требует `rebuild_search_index` — писать
это в ops-строку инкремента. Миграция `aggregator/0023` ставит `pg_trgm` (роль с `CREATE EXTENSION`).

### Стопка 20 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/core/pagecache.py::NOT_FOUND_LOCK_TTL` — описано в карте `docs/codemap-storefront.md` (раздел «Стопка 20»).
- `apps/core/pagecache.py::CSRF_SLOT`, `NONCE_SLOT`, `SLOT_RE`, `PAGE_WARN_EVERY` — метки CSRF-токена и nonce в кэше портала и витрины (SE-5a.1); описано в карте `docs/codemap-storefront.md` (§4.3).

### Стопка 34 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/aggregator/admin.py::ListingAdminForm` — страница листинга, открытая до оплаты, прежний срок не возвращает: отказ, а не перезапись.
- `apps/aggregator/management/commands/orphan_listings.py::Command` — листинги без бизнеса, только чтение.
- `apps/billing/featured_terms.py` — сроки продвижения; имена — `docs/codemap-deals-money.md` (раздел «Стопка 34»).

## 7. Замки и эталоны

Тесты области — `apps/aggregator/tests/` (≈120 файлов), `apps/platform_bot/tests/`,
`apps/telegram/tests/`. Сторожа, которые ловят архитектурные ошибки:

| Замок | Что стережёт |
|---|---|
| `apps/aggregator/tests/test_theme_portal.py` (`test_portal_scope_single_entry`, AST) | никто, кроме `portal_scope`, не передаёт в `listings_for` город/тип/демо портала |
| `apps/aggregator/tests/test_catalog_hygiene.py` | негодный бизнес не получает листингов и не виден; скрытое модерацией переживает синк |
| `apps/aggregator/tests/test_demo_hygiene.py` | демо вне настоящих порталов, фидов, sitemap |
| `apps/aggregator/tests/test_nightly_reconcile.py`, `apps/aggregator/tests/test_reconcile.py` | beat есть, ключ на сутки, сверка чинит дрейф после голого `.update()` |
| `apps/aggregator/tests/test_stock_sync.py`, `apps/aggregator/tests/test_snapshot_availability.py` | остаток и места доходят до снимка |
| `apps/aggregator/tests/test_search.py`, `apps/aggregator/tests/test_unified_search.py`, `apps/aggregator/tests/test_query_intent.py` | единый движок, режимы, фолбэк |
| `apps/aggregator/tests/test_search_log.py` | журнал без ПДн, один вызов на запрос |
| `apps/aggregator/tests/test_follow.py`, `apps/aggregator/tests/test_follow_query.py`, `apps/aggregator/tests/test_follow_center.py` | DOI, лимиты, канон комбинации, «сводка ⊆ охват» |
| `apps/aggregator/tests/test_machine_readable.py`, `apps/aggregator/tests/test_open_snapshot.py` | фид, `llms.txt`, «открыто сейчас» |
| `apps/aggregator/tests/test_mcp_protocol.py`, `apps/aggregator/tests/test_mcp_tools.py`, `apps/aggregator/tests/test_mcp_actions.py` | протокол, охват портала в MCP, действия |
| `apps/aggregator/tests/test_portal_stats.py`, `apps/aggregator/tests/test_ratelimit_isolation.py` | учёт без ПДн, изоляция лимитов |
| `apps/aggregator/tests/test_home_blocks_ph6.py` | блок главной ⊆ ленты |
| `apps/aggregator/tests/test_portal_bot.py`, `apps/aggregator/tests/test_portal_bot_rights.py` | бот портала, права DSGVO |
| `apps/aggregator/tests/test_t835_portal_legal.py`, `apps/aggregator/tests/test_portal_seo.py` | Rechtliches оператора, canonical/noindex |

Эталонов-снимков вёрстки (файлов «переснять») у портала я не нашёл: вёрстку стерегут
строковые замки по фазам (`test_portal_mobile_ph13…`, `test_portal_header_ph11.py` и соседи) —
при редизайне они падают первыми, править вместе с шаблоном. Playwright-стендов портала в
`scripts/` нет (все `*_stand.py` — кабинет и редактор); новый — только через `scripts/standlib.py`.
Локально: `uv run pytest apps/aggregator --reuse-db`, финальный гейт — `scripts/preflight.py`.

## 8. Ловушки

1. **`.update()` и `bulk_*` по моделям-источникам не шлют `post_save`** — листинг молча
   устареет до ночной сверки. Рядом с таким `.update()` звать `apps/aggregator/stock_sync.py::touch_products`,
   `apps/aggregator/stock_sync.py::touch_promotion`, `apps/aggregator/stock_sync.py::touch_event`
   или `reconcile_city_catalog` (`docs/skill-feedback.md`, находка M6-0 от 2026-11-28).
2. **`.update()` индексируемых полей листинга обходит индекс поиска.** Поле из `INDEXED_FIELDS`
   менять только через `save()` или следом звать `search_index.refresh`. Добавил поле в индекс —
   обнови три места: `INDEXED_FIELDS`, `_parts`/`search_text`, список `only(...)` в `refresh`.
3. **Новый вид листинга** — это не только `sync_*`: ветка в `reconcile_schema`
   (иначе удалённые источники не чистятся), `_city_fields`, подписка в `apps/aggregator/apps.py`,
   таблицы видов в `apps/aggregator/search.py::DATED_KINDS` и соседних, `OFFER_KINDS`, MCP `_KIND_STEPS`.
4. **Новое условие «бизнес не в каталоге»** писать в двух местах `visibility.py` сразу:
   `withheld_reasons` (Python, запись) и `withheld_schemas` (SQL, чтение). Разошлись — бизнес
   либо висит до ресинка, либо пропадает без причины в помощнике (`docs/pitfalls.md`: диагностика
   зовёт настоящий гейт, а не копию условия).
5. **Чтение `AggregatorListing.objects.all()` или `.filter(...)` без `public()`** на любой
   публичной поверхности показывает скрытое модерацией, истёкшее и листинги приостановленных.
   Без `public()` читают только синк, админка и диагностика кабинета.
6. **Охват руками.** `listings_for(city=portal.city…)` уронит AST-замок; а обход замка
   (`AggregatorListing.objects.public().filter(city=…)`) протечёт темой и демо. Всегда `pool`,
   для одного объекта — `contains` / `contains_tenant`.
7. **`listings_for` строже `public()`**: начавшееся событие с концом в будущем есть в `public()`
   (страница бизнеса, избранное), но нет в ленте. Счётчик через `public()` и лента через
   `listings_for` дадут разные числа.
8. **Страницы портала кэшируются 120 с без сброса.** Тест «изменил → вижу» через `Client` на GET
   без параметров будет плавать; замок кэша обходить query-параметром нельзя — в бою он тоже мимо кэша.
9. **Маршрут портала ниже catch-all фасета недостижим**, а односегментный путь выше него
   перекрывает одноимённый фасет (тип бизнеса или город). Имена URL общие с `urls_public` —
   менять в обоих файлах, иначе `{% url %}` в общих шаблонах упадёт на одном из хостов.
10. **`Http404` на портале попадает в обработчик витрины** (`handler404` берётся из ROOT_URLCONF,
    `docs/pitfalls.md` §3, 2026-11-22) — правка 404 витрины задевает портал и платформу.
11. **Тесты с `ROOT_URLCONF`**: не смешивать декоратор `override_settings` и фикстуру `settings`
    — urlconf портала протечёт в соседние тесты (`docs/pitfalls.md` §6, падал `test_offer_page`).
12. **`_upsert_listing` сравнивает все поля defaults.** Недетерминированное значение в снимке
    (время «сейчас», порядок списка из множества) заставит ночную сверку переписывать каждую
    строку: сдвиг `updated_at` → lastmod sitemap, даты фида, сорт «новые», рост GIN-индексов.
13. **Синк пересоздаёт строки** (удалил-создал при выходе и возврате в каталог) — `pk` листинга
    нестабилен. Сводки «Folgen» дедуплицируют по `apps/aggregator/follow.py::item_key`, учёт — по
    `tenant_schema + listing_kind + source_ref`; избранное и жалобы привязаны к `pk` и уходят каскадом.
14. **`PortalUser.email` может быть NULL** (житель из Telegram). Любой код «отправить письмо
    жителю» обязан идти через выбор канала в `follow_digest`, а не читать `user.email` напрямую.
15. **Журнал поиска и учёт показов намеренно не получают `request`.** Добавить туда IP, сессию
    или сырой текст сверх нормализации — нарушение замков «без ПДн» и обещаний Datenschutz портала.
16. **Один Telegram-бот — один хозяин вебхука.** Токен бота портала, вставленный в бизнес (или
    наоборот), молча уводит вебхук; подключение обязано пройти `apps/telegram/ownership.py::owners_of`.
17. **Зеркало привязки владельца в `site_config["notify"]` — кэш доставки, не право.** Право
    проверять по таблице: `apps/platform_bot/links.py::is_owner`; зеркало может перезаписать
    устаревший Save кабинета.
18. **Поля `Tenant`, читаемые живьём** (`in_city_catalog`, `is_internal`, `published_at`,
    `opening_hours_structured`, `closure_ranges`): переименование или перенос в `site_config`
    ломает портал без единого упавшего синка — искать по `withheld_schemas` и `open_snapshot`.
19. **Смена `host` портала** рвёт: строку `Domain`, вебхук бота портала (URL содержит хост),
    `MCP_PORTAL_HOSTS`, `source_host` подписок, `portal_host` в журнале поиска (строка, не FK).
20. **Действия MCP живут в Redis** (ожидание, захват, итог). Сброс Redis = потеря неподтверждённых
    броней ассистента и счётчиков лимитов; переносить их в базу — отдельное решение, не правка по пути.

## 9. Соседние области и граница

| Сосед | Карта | Где граница |
|---|---|---|
| Витрина и кэш | codemap-storefront | Витрина рендерит из схемы бизнеса и имеет версионный кэш; портал — из снимка, кэш по TTL. Общие: `static/js/portal.js`, `static/css/app.css`, справочник `apps/core/city_categories.py`, `apps/core/districts.py`. |
| Своя структура объекта | codemap-object-structure | Структура карточки товара на снимок не влияет; влияет только то, что читают `_product_snapshot` и `_service_snapshot` в `apps/aggregator/tasks.py`. Массовая запись разделов через `.update()` — ловушка 1. |
| Редактор страниц | codemap-page-editor | Не пересекается: у портала нет черновика и блоков редактора; главная портала — `apps/aggregator/portal_home_blocks.py`. |
| Переводы | codemap-i18n | Снимок хранит i18n-JSON источника как есть (`title`, `teaser`); индекс поиска строится по всем языкам. Язык портала — общий переключатель платформы. |
| Сделки и деньги | codemap-deals-money | Портал сделок не создаёт: переход к продавцу, оплата featured — `apps/billing/featured_terms.py::pay`. Действия MCP создают бронь/купон через сервисы акций в схеме бизнеса после подтверждения письмом. |
| Склад | codemap-inventory | Склад пишет `StockMovement` → `apps/aggregator/stock_sync.py::resync_on_stock_movement` → `availability`/`remaining` снимка. Обратной связи нет. |
| Кабинет | codemap-cabinet | Кабинет читает снимок своей схемы (`apps/promotions/where.py`, `apps/aggregator/owner_stats.py`) и зовёт `refresh_tenant_fields` при правке адреса (`apps/core/lite_cabinet.py`). Согласие `in_city_catalog` правит кабинет, эффект — `apply_visibility`. |
| Ядро | `docs/codemap-core.md` | `apps/core/pagecache.py`, `apps/core/freshness.py::is_stale` («показано = проверено»), `apps/core/jobs.py` (`idempotent_task`). |
| ИИ | карты нет | `apps/aggregator/ai_search.py`, `apps/aggregator/ai_expand.py`, `apps/aggregator/ai_moderation.py` — потребители слоя `apps/ai/`; в этой карте только названы. |

## 10. Чего в карте нет / что не проверено

- **Тесты не запускались**, кроме замка карты; поведение описано по чтению кода и докстрингов.
- **Большие файлы целиком не читал**: `apps/aggregator/portal_bot.py`, `apps/aggregator/portal_views.py`,
  `apps/aggregator/portal_home_blocks.py`, `apps/aggregator/follow_center.py`, `apps/aggregator/ai_search.py`,
  `apps/aggregator/admin.py` — по ним только список функций и точки записи (бот создаёт подписку
  через `follow_now`; апдейт вебхука дедуплицируется ключом `apps/aggregator/telegram_bot.py::dedupe_key`
  по паре бот + `update_id`, сбой обработки снимает замок — это проверено; сценарии меню бота — нет).
- **Состав каждого снимка по полям** (что именно `_product_snapshot`, `_stay_snapshot`,
  `_event_snapshot`, `_menu_snapshot` берут из схемы) не расписан — смотреть функцию своего вида.
- **Веса и состав индекса** (`_parts`, `_labels` в `apps/aggregator/search_index.py`) и словари
  синонимов — не разобраны; указан только набор полей.
- **Гео и карта** (`apps/aggregator/geo.py`), **поиск отелей по датам** (`apps/aggregator/hotel_search.py`),
  **shortlist**, **Finder платформы** (`apps/aggregator/finder.py`), **рекомендации** — только названы.
- **Featured-checkout** прослежен до писателя `apps/billing/featured_terms.py::pay`; путь вебхука Stripe и
  `apps/aggregator/featuring.py` не читал — это область сделок и денег.
- **`apps/platform_bot/`** — это бот **владельцев бизнеса** и Mini App, а не жителей портала; с
  порталом его связывают только общий Telegram-слой и правило «один бот — один хозяин». Его сценарии
  (регистрация в чате, меню, профиль) в карте не разобраны. `apps/telegram/` — бот бизнеса в его
  схеме; из него в карте только `ownership.py` и `notify.py` как потребитель `links`.
- **Слияние жителя «Telegram ↔ почта»**, сроки хранения чатов (`purge_portal_chats`) и точные
  числа лимитов «Folgen» в бою — не проверял; числа в карте не привожу, кроме названных констант.
- **Точный список вызывающих `apply_visibility` в `apps/tenants/onboarding.py` и
  `apps/core/owner_login.py`** — по grep файлов, имена функций не выписывал.
- **Эталоны-снимки** у портала не найдены; если они есть под другим именем — карта их не называет.
- **Playwright-стенда портала нет** — приёмка вёрстки 1440/390 для портала ничем не автоматизирована.
- **`docs/pitfalls.md` не имеет отдельного раздела «портал»**: ловушки собраны из §3, §6 и
  докстрингов; ловушки 3, 7, 12, 13, 19 выведены из кода, прецедентов в журнале находок по ним нет.

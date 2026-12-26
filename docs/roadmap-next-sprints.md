# Roadmap — следующие спринты и Phase 2

Рабочий документ-чеклист. Один PR на задачу, CI зелёный → squash-merge → деплой
`./scripts/deploy.sh single`. Миграции последовательные; стек-ветки ребейзить на
свежий main перед PR. Паттерны: `docs/references/patterns/`.

**Зафиксированный порядок исполнения:** Track A (инструменты) → **Sprint 5 (биллинг)** →
**Sprint 4 (авто-публикация)** → **Sprint 6 (уведомления)** → Hardening (параллельно).
Биллинг раньше публикации — раньше появляется выручка.

---

## 0. Сделано
- [x] Phase 1 (мультитенантность, audit, soft-delete, пагинация, webhooks-scaffold, деплой Hetzner single).
- [x] Sprint 2: каталог (товары, категории, изображения, CSV/Excel-импорт).
- [x] Sprint 3: акции + резервирование (FSM, anti-oversell 50/50/0, beat, кабинет, витрина, письма, DSGVO-очистка).
- [x] Витрина 2.0: цены/скидки/медиа, редизайн, A11y, DE/EN, мобильный grid 1/2, импорт акций, настройки бизнеса + право, отписка.
- [x] QR: маркетинговый + канальный (атрибуция) + персональный + погашение в кабинете.
- [x] Инструменты: лист ожидания; ваучеры; лояльность; авто-погашение по скану.
- [ ] **В очереди на мерж** (готово локально): ваучеры (PR #42), лояльность, авто-погашение, этот документ.

---

## Track A — добить инструменты

### A3. Аналитика акций (последний инструмент)
- [ ] A3.1 Сбор: счётчик `views` на `promotion_detail` (атомарный `F()+1`); брони из `Reservation`; каналы из `source_channel`; waitlist/ваучеры/штампы — count.
- [ ] A3.2 Метрики на акцию: просмотры, брони по статусам, конверсия = брони/просмотры, выдачи (fulfilled) и % выкупа, топ-каналы.
- [ ] A3.3 UI: блок «Статистика» на форме акции + сводная страница **Analytics** в сайдбаре.
- [ ] A3.4 (опц.) `PromotionDailyStat` — дневные агрегаты + графики (7/30 дней).
- [ ] A3.5 Тесты: инкремент просмотров, конверсия, разбивки.
- **DoD:** на акции видно просмотры/брони/конверсию; сводная страница со всеми акциями.

---

## Sprint 5 — Биллинг и подписки (Stripe)   ⟵ первый крупный
Поля на `Tenant` уже есть: `stripe_customer_id`, `subscription_status`, `trial_ends_at`,
`subscription_ends_at`; индекс `tenant_substatus_trial_idx`.

- [ ] 5.1 dj-stripe: ключи (test/live), вебхук-эндпоинт, синк Product/Price (39 €/мес); маппинг тарифа → `enabled_modules`.
- [ ] 5.2 `SubscriptionSM` (state-machine.md): trial→active→past_due→suspended (+ trial→trial_expired→suspended); `suspended` = read-only, данные не удаляем.
- [ ] 5.3 Оплата: Stripe Checkout Session (онбординг/кабинет) + Customer Portal (карта/отмена/инвойсы).
- [ ] 5.4 Webhooks (идемпотентные, подпись по `event.id`): `checkout.session.completed`→active, `invoice.payment_failed`→past_due, `subscription.deleted/updated`→пересчёт.
- [ ] 5.5 Гейтинг: middleware/декоратор — suspended/trial_expired → блок записи + баннер; trial-баннер с днями.
- [ ] 5.6 Beat ежедневно по индексу `(subscription_status, trial_ends_at)`: trial→trial_expired (д.14)→suspended (д.21); напоминания д.11/13/14 c `dedupe_key`.
- [ ] 5.7 Тесты: переходы SM, идемпотентность вебхуков, гейтинг, beat-просрочка.
- **DoD:** триал истекает по cron; оплата активирует; неоплата → suspended (read-only); всё идемпотентно.

---

## Sprint 4 — Авто-публикация и локальный агрегатор   ⟵ текущий

Цель: акция, став `active`, автоматически попадает в **локальный агрегатор**
(городские страницы на основном домене) и — через расширяемый фреймворк
**каналов** — во внешние площадки; при завершении/паузе снимается. Всё через
очередь, идемпотентно.

Архитектура: агрегатор — встроенная SHARED-витрина (материализованные
`AggregatorListing` в public-схеме, т.к. акции живут в TENANT-схемах и кросс-
схемный запрос дорог). Каналы — расширяемый механизм для внешних площадок
(адаптеры Instagram/GBP — Phase 2).

Мульти-доменные порталы → **Phase 2 P2.1** (`AggregatorPortal`): супер-админ
управляет доменами-порталами (`kind` vertical/city/region + фильтры + брендинг +
SEO, middleware host→портал) **поверх того же пула** `AggregatorListing` — это и
есть «агрегатор агрегаторов». Поэтому страницы основного домена в S4.2 — «портал
по умолчанию», а выборку выносим в `listings_for(filters)` для переиспользования
порталами (без хардкода под основной домен).

### S4.1 — Агрегатор: модель + sync-задача + хук PromotionSM (бэкенд)
- [ ] `apps.aggregator` (SHARED): `AggregatorListing` (public-схема) —
  денормализованная активная акция: `tenant_schema`, `tenant_slug`,
  `business_name`, `business_type`, `city`, `promo_uuid`, `title`, `teaser`,
  ценовые поля, `starts_at`/`ends_at`, `image_url`, `detail_url`, `is_active`;
  `unique(tenant_schema, promo_uuid)`; индексы `(city, is_active)`,
  `(business_type, city)`.
- [ ] `sync_aggregator_listing(tenant_schema, promotion_id)` (idempotent_task): в
  `schema_context` читает акцию + контакты тенанта; `active` → upsert листинга в
  public, иначе → удаление.
- [ ] Хук `PromotionSM.on_transition`: `→active` → enqueue upsert;
  `→ended/paused/archived` → enqueue remove; `dedupe_key=agg:{promo}:{dst}`,
  схема из `connection.schema_name`.
- [ ] Settings: `apps.aggregator` в SHARED_APPS; миграция `aggregator/0001`.
- [ ] Тесты: active→листинг есть; ended→нет; идемпотентность; чтение из схемы.
- DoD: переход акции отражается в `AggregatorListing` (ещё без UI).

### S4.2 — Агрегатор: публичные страницы (видимый результат)
- [ ] Вьюхи на основном домене (public-схема, `urls_public`): `/entdecken/`
  (индекс городов), `/entdecken/<city>/`, `/entdecken/<city>/<business_type>/` —
  активные листинги, ссылка на акцию на субдомене бизнеса.
- [ ] Шаблоны: grid карточек (цена/скидка/город/бизнес), A11y, DE/EN, пустое
  состояние, cursor-пагинация (есть в `apps.core`).
- [ ] Тесты: фильтр по `city`/`business_type`, только активные (RequestFactory).
- DoD: `/entdecken/<city>/` показывает активные акции города; клик → акция.

### S4.3 — Фреймворк каналов: Channel + Publication + SM + задачи (TENANT)
- [ ] `apps.publishing` (TENANT): `Channel` (type, is_enabled, config),
  `Publication` (promotion, channel, status, external_ref, `dedupe_key` unique,
  last_error, ts), `PublicationSM` (queued→published→removed; failed→queued;
  published→removed).
- [ ] Задачи (idempotent_task, schema_context, ретраи+backoff):
  `publish_to_channel` / `remove_from_channel` — статус/last_error; встроенный
  адаптер `log` (внешние адаптеры — Phase 2).
- [ ] Хук `PromotionSM`: `→active` → publish во включённые каналы;
  `→ended/paused/archived` → remove; `dedupe_key=publish:{promo}:{channel}`.
- [ ] Settings: `apps.publishing` в TENANT_APPS; миграция `publishing/0001`.
- [ ] Тесты: SM-переходы, enqueue, идемпотентность, last_error.
- DoD: активация → Publication на канал; ended → removed; идемпотентно.

### S4.4 — Кабинет: тумблеры каналов + статус публикаций
- [ ] `/dashboard/channels/`: каналы с тумблером `is_enabled` + панель статусов
  Publication (последние/ошибки); пункт меню.
- [ ] Тесты: тумблер меняет `is_enabled`; панель показывает статусы.
- DoD: владелец включает/выключает каналы и видит статусы.

Порядок: S4.1 → S4.2 (рабочий агрегатор, точка деплой-проверки) → S4.3 → S4.4.
Миграции: `aggregator/0001` (public) + `publishing/0001` (tenant) — деплой
(`deploy.sh single`) применит во всех схемах. Один инкремент на подзадачу, ветка
`claude/<кратко>`, CI на git зелёный → мерж. **Тесты — на git; локально только при красном CI.**

---

## Sprint 6 — Зрелость уведомлений   ⟵ текущий

Цель: надёжные уведомления с гарантией без дублей. Единая модель `Notification`
(БД-dedup = гарантия, поверх Redis-lock = оптимизация) + FSM, рефактор писем
брони/waitlist через неё, Resend в проде, авто-уведомление листа ожидания при
возврате остатка.

Архитектура: `apps.notifications` (TENANT) — уведомления тенант-скоупные (клиенты/
брони в схеме арендатора). Триал-напоминания биллинга (Sprint 5, public) остаются
на Redis-dedup. Паттерн — `docs/references/patterns/notification-dedupe.md`:
unique `dedupe_key` в БД + проверка статуса перед отправкой = гарантия.

### S6.1 — Notification + NotificationSM (бэкенд)
- [ ] `apps.notifications` (TENANT): `Notification` — `dedupe_key` (unique), `type`
  (reservation_confirmed/cancelled/expired, waitlist_available), `channel`
  (email/whatsapp), `recipient`, `subject`, `payload` (JSON), `status`
  (pending/sent/failed), `scheduled_at`, `sent_at`, `attempts`, `last_error`,
  `priority`; `NotificationSM` (pending→sent/failed; failed→pending).
- [ ] Settings: `apps.notifications` в TENANT_APPS; миграция `notifications/0001`.
- [ ] Тесты: SM-переходы, дедуп (повтор dedupe_key → одна строка).
- DoD: уведомление с гарантией уникальности + управляемый статус.

### S6.2 — Диспетч-задача + рефактор писем брони
- [ ] `send_notification` (idempotent_task, schema_context): pending → рендер +
  отправка через адаптер канала → sent/failed (last_error, attempts++).
- [ ] Рефактор `apps.promotions.notifications` (confirmed/cancelled/expired):
  `get_or_create(Notification, dedupe_key=reservation:{res}:{status})` + enqueue
  вместо прямого письма + Redis-lock. Хук ReservationSM — точка постановки.
- [ ] Тесты: переход брони → одна Notification; двойной триггер → одна строка;
  send → sent; повторный send → skip.
- DoD: письма брони через Notification, дубль невозможен.

### S6.3 — Resend в проде + зрелые шаблоны
- [ ] Email-адаптер: anymail Resend при `RESEND_API_KEY` (иначе console).
- [ ] Зрелые HTML+text шаблоны (подтверждение брони код/QR/детали, отмена,
  waitlist-доступно), DE/EN; `DEFAULT_FROM_EMAIL` + домен (SPF/DKIM — Hardening H1).
- [ ] Тесты: рендер, выбор backend (в CI — console).
- DoD: в проде письма через Resend (после ключа); шаблоны зрелые.

### S6.4 — Waitlist: авто-уведомление при возврате остатка
- [ ] `WaitlistEntry.notified` (флаг) — миграция `promotions/0009`.
- [ ] Возврат остатка (ReservationSM cancelled/expired → anti-oversell) → для
  непрошедших entries в пределах вернувшегося qty: enqueue `waitlist_available`,
  `notified=True`, `dedupe_key=waitlist:{entry}:available`.
- [ ] Тесты: возврат остатка → уведомлён; идемпотентно (флаг + dedupe).
- DoD: освободилось место → ждущие получают письмо ровно один раз.

### S6.5 — (опц.) WhatsApp
- [ ] Адаптер канала WhatsApp (провайдер Twilio/Meta) + согласие
  `Customer.whatsapp_opt_in` + шаблоны; за флагом/config. Тем же ядром Notification.
- [ ] Опционально / по готовности провайдера (внешние блокеры: аккаунт, шаблоны
  Meta, opt-in, стоимость). Web-push — Phase 2 (низкий приоритет: бронь разовая).
- DoD: при согласии — уведомление в WhatsApp через тот же Notification.

Порядок: S6.1 → S6.2 (ядро+рефактор) → S6.3 (Resend) → S6.4 (waitlist) → S6.5 (опц.).
Миграции: `notifications/0001` + `promotions/0009`. H1 (Resend-ключ + SPF/DKIM) —
параллельно для боевых писем. Один инкремент = ветка → CI зелёный → мерж.
**DoD спринта:** письма брони/waitlist через Resend; дубли невозможны (БД-unique + Redis).

---

## Track B — Быстрые победы для DE-рынка   ⟵ после Sprint 6

Цель: дать малому бизнесу инструменты, которыми концерны пользуются через
агентства. Порядок утверждён владельцем (2026-06-09). Один кор — пресеты по
вертикалям (мы не только пекарни: business_type уже bakery/butcher/grocery/
clothing/restaurant/cafe/retail/tour_operator/hotel).

- [x] B1 **Google Business Profile** — первый внешний адаптер каналов (Google
  Posts API): локальный discovery в DE = Google Maps/Search. Каркас каналов
  готов (S4.3), нужен адаптер + OAuth-подключение в кабинете. ✅ ветка
  `claude/track-b1-gbp`: тип канала google_business, адаптер Google Posts
  (publish/remove, OAuth refresh-token из config), конфиг в кабинете канала,
  гайд `docs/gbp-setup.md`. Боевое — после выдачи Google API-доступа.
- [x] B2 **«Überraschungstüte» / анти-waste**: пресет акции «сюрприз-пакет» +
  позиционирование «Retten statt wegwerfen» в агрегаторе (наш ответ Too Good To
  Go без комиссии за пакет). Даёт потребителю причину ходить в /entdecken. ✅
  `Promotion.is_surprise` (миграция 0009) + бейдж на витрине/в агрегаторе
  (`AggregatorListing.is_surprise`, миграция aggregator/0002); поверх обычной
  брони, отдельной механики не нужно.
- [x] B3 **Recurring promotions** («Angebot der Woche») + **пресеты по
  вертикалям** (один клик). ✅ ветка `claude/track-b3-recurring`:
  - B3a `apps/promotions/presets.py` — `business_type → пресеты` (Bäckerei
    Feierabend-Tüte/Angebot der Woche, Metzgerei Grillpaket/Wochenangebot,
    Restaurant+Café Mittagstisch/Happy Hour, Grocery MHD-Rabatt, Mode/Retail
    Schlussverkauf, Hotel Last-Minute + общий Rabatt); `?preset=<key>` пред-
    заполняет форму из business_type тенанта, кнопки быстрого старта в форме.
  - B3b `Promotion.recurrence` (—/daily/weekly, миграция 0010) + beat
    `roll_recurring_promotions` (раз в час, все схемы): завершившаяся акция →
    ровно один scheduled-наследник со сдвигом окна на следующий будущий цикл
    (пропущенные циклы не догоняются); recurrence переходит к наследнику,
    у родителя гасится → цепочка не ветвится. Дальше его активирует штатный
    `roll_promotion_statuses`. Деплой: миграция 0010 + новый beat-джоб.
  - Покрытые вертикали (один кор): Metzgerei Grillpakete-Vorbestellung к
    праздникам (бронь), Mode/Retail waitlist по размерам (waitlist есть),
    Hofladen/Bio «frisch geerntet ab …» (scheduled), Hotel/Tour Last-Minute
    (бронь-заявка; полный booking — Phase 2/3).
- [x] B4 **QR-постер PDF (A4)** для витрины магазина («Scan & Angebote sichern»)
  — кнопка «Скачать постер» в кабинете; QR уже есть, добавить PDF-шаблон. ✅
  ветка `claude/track-b4-qr-poster`: `apps/promotions/poster.py`
  (`build_shop_poster_pdf` — segno QR в PNG + reportlab A4, слоган + название +
  URL + футер «без приложения»), вьюха `shop_poster_pdf` + `/promotions/poster/`,
  кнопка на странице акций. QR несёт `?ch=schaufenster` → сканы с постера идут в
  атрибуцию каналов. Зависимость `reportlab`.
- [x] B5 **Local SEO**: schema.org LocalBusiness/Offer + sitemap на витринах и
  в агрегаторе (вынесено вперёд из P2.2) — малые выигрывают локальную выдачу. ✅
  ветка `claude/track-b5-local-seo`: `apps/core/seo.py` (localbusiness_ld/
  offer_ld/itemlist_ld); B5a — LocalBusiness в `<head>` витрины (тег
  `{% localbusiness_jsonld %}`) + Offer на странице акции + `sitemap.xml`/
  `robots.txt` витрины; B5b — ItemList на городской странице агрегатора +
  `sitemap.xml`/`robots.txt` основного домена (без django.contrib.sites: домен
  из request, мульти-тенант-safe).

**UX-принципы конечного потребителя (зафиксировано владельцем): просто,
понятно, без навязчивости.**
- Бронь без аккаунта и без лишних полей (есть); подтверждение по коду.
- One-click отписка в каждом письме (есть, RFC 8058); waitlist — ровно одно
  письмо на запись (есть, S6.4).
- Частотные лимиты уведомлений (не чаще N в неделю на клиента) — когда появятся
  маркетинговые пуши по базе (B2/B3 потребителя не уведомляют: recurring и
  surprise-пакет планирует владелец, рассылок клиентам они не шлют).
- **Double-Opt-In (UWG §7) — ОБЯЗАТЕЛЕН до любых маркетинговых рассылок по
  базе** (транзакционные письма брони — ок без DOI). Сделать до promo-пушей.
- Никакого трекинга/cookie-баннера на витрине без необходимости (сейчас
  first-party счётчик просмотров — баннер не нужен).

---

## Hardening (сквозное, до боевого запуска)
- [ ] H1 Resend-ключ в проде (+ SPF/DKIM домена отправителя).
- [ ] H2 Отдельный Postgres (managed/VM), пул (pgbouncer), перенос данных.
- [ ] H3 Ротация секретов (SECRET_KEY/DB/API), инвалидация сессий.
- [ ] H4 Бэкапы (`pg_dump` cron + offsite) + регулярный restore-drill.
- [ ] H5 Sentry в проде (релизы/перформанс) + внешний uptime-чек + алерты.
- [x] H6 Нагрузочный тест anti-oversell: код ✅ в `main` (549bc9c+b6b84a4 — k6-скрипт
  `scripts/load/anti_oversell.js` + README + кейс конкурентности); сам прогон на железе — на владельце.
- [x] H7 DSGVO-ревизия: код ✅ в `main` (be36f06 — команда `dsgvo_customer` экспорт/удаление,
  `docs/dsgvo-review.md`); cookie-баннер не нужен (нет трекинга); AV-Verträge (Resend/Stripe/Hetzner) — на владельце.
- [x] H8 Rate-limit публичных эндпоинтов ✅ в `main` (8c43a43 — `apps/core/ratelimit.py`:
  бронь/waitlist на IP+акцию, QR-вьюхи кодов на IP → 429).

---

# Phase 2 — Мульти-доменные агрегаторы и рост

Цель фазы: из инструмента для одного бизнеса → в **сеть локальных порталов** (вертикальных
и городских) под нашими доменами, которые сводят предложения многих бизнесов и гонят им
трафик/лиды. Seam `AggregatorPortal` заложен в Phase 1 — здесь он становится мульти-доменным.

## P2.1 Мульти-доменные порталы

**Согласованный подход (2026-06-10):** мульти-домен на **поддоменах `*.siteadaptor.de`**
(DNS-wildcard уже есть). Custom-домены (`baeckerei.de`, `angebote-muenchen.de`) — поверх,
через готовый `internal/verify-domain` + Caddy on-demand TLS. Path-based вариант
(`/b/<vertical>/`, `/c/<city>/` на основном домене) рассмотрен и **отклонён** — нужны
отдельные брендированные хосты.

**Типы порталов (`kind`):** `city` (город), `vertical` (тип бизнеса), `combo` (город+тип).
**Фильтры выдачи:** `city` + `business_type` — переиспользуют сем
`listings_for(*, city, business_type)` (`apps/aggregator/views.py`), без новых кросс-схемных
запросов (читаем общий пул `AggregatorListing`).

**Модель `AggregatorPortal`** (SHARED, public; миграция `aggregator/0003`):
- `host` — полный хост, уникальный ключ резолвера; `kind`; фильтры `city` + `business_type`.
- Брендинг: `title`/`tagline`/`intro` (i18n-JSON), `logo_url`, `primary_color`; `is_active`.
- Индекс `agg_portal_active_idx`.

**Резолвер `AggregatorPortalMiddleware`** (сразу после `TenantMainMiddleware`): host → портал
на public-схеме → `request.portal` (или None). Карта `host→id` кэшируется в Redis (TTL 300 c
+ сигнал-сброс на save/delete портала). На основном домене и на субдоменах бизнеса
`request.portal = None` — поведение текущих страниц не меняется. Подмена
`request.urlconf → config.urls_portal` — в P2.1b.

**Провижининг:** на каждый портал — строка `Domain(host → public tenant)` (иначе
`TenantMainMiddleware` отдаёт 404). Команда `create_portal` (портал + Domain) и unfold-admin
— в P2.1d.

**Разбивка (инкременты; ветка → CI зелёный → чекпоинт):**
- [x] **P2.1a** — модель `AggregatorPortal` + миграция 0003 + резолвер-middleware
  (`request.portal`, кэш + сигнал-сброс) + тесты. _(✅ в `main`, 2d28be2, CI run 39 зелёный)_
- [x] **P2.1b** — `config/urls_portal.py` + `portal_home` (корень портала = листинги его фильтра)
  + уточнение по 2-й оси (город→тип / тип→город) + брендированный base-шаблон; подмена
  `request.urlconf`; health-пробы и media-фолбэк на хосте портала. _(✅ в `main`,
  4d09b76+c9f79b2, CI runs 42/43 зелёные; без миграций)_
- [x] **P2.1c** — SEO портала: meta + JSON-LD (CollectionPage/ItemList) + canonical + sitemap/robots
  по хосту портала. _(✅ в `main`, 18c1c09+5e27113, CI run 46 зелёный; без миграций)_
- [x] **P2.1d** — провижининг: unfold-admin + команда `create_portal` (+ `Domain`) +
  `docs/portal-setup.md` (DNS, Caddy on-demand TLS, custom-домены). _(✅ в `main`,
  223de16+c5f6e8c, CI run 50 зелёный; без миграций)_

## P2.2 SEO и контент порталов
- [x] Sitemaps, мета, **schema.org** — закрыто ранее (Track B5 + P2.1c). hreflang (DE/EN)
  сознательно не делаем, пока язык в cookie, а не в URL (см. §Отложено).

- **(2026-10-24, KA-12 E6.4b) Заметки к процедурам: срок хранения и данные о здоровье.** Сейчас
  удаляются только вместе с клиентом; салоны пишут «реакция на PPD» (Art. 9 DSGVO) — в v1 только
  подсказка под полем. Вопросы владельцу: В-4 отдельное поле аллергий с явным согласием, В-5
  шифрование текста, срок хранения `kind=service` (напр. 3 года после последнего визита, beat).
- **(2026-10-24, KA-12 E6.4a) Свой статус неявки не считается.** Счётчик неявок берёт только
  встроенный `no_show`; кастом-статус FB-3 с ролью cancelled («Nicht gekommen») молча не войдёт.
  При спросе — флаг `counts_as_no_show` в `status_defs` и `no_shows.NO_SHOW_STATUSES` из реестра.
- ~~**(2026-10-24, KA-12 E11.1) Счёт: НДС «из брутто» (Bruttomethode).**~~ ✅ 2026-10-25 (`finance/0018`, build-log). Осталось: подтвердить формат у Steuerberater (план §6); черновики, созданные до деплоя, остаются net.
- [x] SSR-листинги (были) + кэш (P2.2b: `apps/core/pagecache.py`, TTL 120с); canonical
  (P2.1c порталы + P2.2a городские страницы); OpenGraph (P2.2a); перелинковка
  город↔портал↔сеть порталов (P2.2a). _(✅ в `main`, a573b35+75ba11d, CI runs 64/65
  зелёные; без миграций.)_ Полноценные контентные SEO-тексты городов — §Отложено.

- **(2026-10-25, T-6b) § 25 UStG + Sicherungsschein для пакетных туров.** Флаг тура «Pauschalreise
  (§ 25 UStG)» (миграция) → счёт печатает «Sonderregelung für Reisebüros» без выделения НДС; поле
  загрузки Sicherungsschein (§ 651r BGB) + ссылка в письме. Ждёт формулировок Steuerberater'а и
  отмашки владельца; счёт по билету (T-6a) уже работает по обычной ставке.
- **(2026-10-25, T-5 ревью) Срок хранения анкет участников событий.** `Ticket.answers` и
  `TicketParticipant.answers` (возможны данные о здоровье, Art. 9) хранятся бессрочно; нужен beat,
  очищающий ответы через N дней после события, + срок в Datenschutzerklärung — решение владельца о N.

## Track C — витрина сайта, конструктор v1, CRM-минимум (решение владельца 2026-06-11)

Витрина бизнеса перестаёт быть только лентой акций — становится мини-сайтом.
Полный drag-and-drop конструктор остаётся Phase 3+ (vision Модуль 20), полный CRM
с лидами/воронками — Phase 2 позже (vision Модуль 9). Сейчас — прагматичный v1:
- [x] **C1 — витрина товаров:** публичный каталог на витрине (`/sortiment/` список
  с фильтром по категориям + страница товара), секция «Sortiment» на главной,
  товары в sitemap. Без корзины/заказов (покупка офлайн, бронь — только у акций).
  _(✅ в `main`, be17d17+d2ece12, CI run 77 зелёный; без миграций.)_
- [x] **C2 — конструктор витрины v1 (секции):** `Tenant.site_config` (JSON, миграция
  tenants/0006): порядок/видимость секций главной (hero / акции / товары / о нас /
  контакты+часы) + тексты hero/about; страница «Site» в кабинете (без drag-and-drop).
  _(✅ в `main`, ffe4628+c84a0b3, CI run 81 зелёный.)_
- [x] **C3 — CRM-минимум «Клиенты»:** отдельный блок ведения клиентов в кабинете,
  не привязанный к товарам/заказам: список с поиском (вкл. по тегу), карточка
  (контакты, теги, заметки), ручное добавление; история броней — readonly-справка.
  `Customer.tags` (promotions/0011) + `apps/crm` CustomerNote (TENANT, crm/0001);
  tags/crm_notes включены в DSGVO-экспорт/стирание. Лиды/воронки/канбан —
  следующий шаг (Модуль 9). _(✅ в `main`, 2d8f4ae, CI run 84 зелёный.)_

**Track C завершён (C1–C3).** Возврат к плану: P2.3d → P2.4 монетизация.

## P2.3 Клиентские аккаунты (cross-tenant)
Разбивка согласована (2026-06-11): a) magic-link идентичность → b) избранное →
c) история броней (email-связка с Customer) → d) настройки уведомлений.
- [x] **P2.3a** — `PortalUser` (public) + magic-link вход на порталах `/konto/`
  (паттерн magic-link-auth.md; анти-энумерация, rate-limit email/IP). _(✅ в `main`,
  5730386, CI run 68 зелёный; миграция aggregator/0004.)_
- [x] **P2.3b** — избранное: сердечки на карточках + `/konto/favoriten/` + раздел в /konto/;
  pagecache мимо непустых сессий. _(✅ в `main`, 6ac2af0+279b417, CI run 71; миграция aggregator/0005.)_
- [x] **P2.3c** — история броней по всем бизнесам (email-связка с per-tenant `Customer`,
  кросс-схемный сбор + кэш 60с). _(✅ в `main`, 2d97db7, CI run 72; без миграций.)_
- [x] **P2.3d** — настройки уведомлений: центральная (от)подписка в /konto/
  (`PortalUser.marketing_opt_out` → Celery-синк в per-tenant `Customer.unsubscribed`;
  транзакционные письма не затрагиваются). _(✅ в `main`, f61b35e, CI run 89 зелёный;
  миграция aggregator/0006.)_

**P2.3 завершён (a–d).** Дальше: P2.4 монетизация портала.

## P2.4 Монетизация портала
Разбивка (2026-06-11, с учётом Track D): сначала механика — продавать можно вручную,
самообслуживание оплаты — после D0 (впишется в Modul-Framework как модуль).
- [x] **P2.4a — featured-листинги (механика):** `AggregatorListing.featured_until`
  (aggregator/0007), закрепление сверху первой страницы выдачи (портал + /entdecken)
  с бейджем «★ Empfohlen», без дублей в keyset-ленте; админка листингов для ручной
  продажи (sync не трогает срок). _(✅ в `main`, c6ad8f9+2befa88, CI run 94 зелёный.)_
- [x] **P2.4b — самообслуживание (Stripe one-time Checkout):** кнопка
  «Bewerben/Verlängern» на странице активной акции → `/promotions/<pk>/feature/`
  (планы 7/14/30 дн., решение владельца — 9/15/25 €) → разовый Checkout
  (`mode="payment"`, inline `price_data` — без Price в Stripe-дашборде) → вебхук
  `checkout.session.completed` с `metadata.kind="featured"` ставит/продлевает
  `AggregatorListing.featured_until` (продление от `max(now, текущий)`). Цены —
  `apps/billing/featured.py`, env-оверрайд `BILLING_FEATURED_PRICES="7=900,…"`.
  Без миграций (поле из P2.4a). Гранулярность — на одну акцию (её листинг).
  _(✅ в `main` — заполнить commit/CI после пуша.)_
- Отложено: тарифные уровни видимости (вместе с тарифной сеткой), рекламные слоты
  (нужен спрос), lead-gen/комиссия (конфликтует с «39 € без комиссий» — не делаем).
- Отложено (P2.4b): featured хранится на строке листинга — если акцию завершить
  раньше срока, листинг удаляется (sync_listing) и оплаченное продвижение
  пропадает (срок featured ≈ срок акции). При спросе — хранить «оплаченное окно»
  отдельно от листинга и восстанавливать при ресинке.
- ✅ (Track D / D1, сделано): связь Voucher↔Customer — ваучеры в карточке 360°
  CRM (`Voucher.customer` SET_NULL, выдача из `/crm/<pk>/`, миграция
  promotions/0014). Также сделаны quick-wins: JSON-LD AggregateRating + Verified-
  бейдж отзывов (G8) и booking-полировка (авто-confirm по карте, party_size как
  места в группе, booking/0005). См. CLAUDE.md §3 «Отложенные quick-wins».

## P2.5 Платежи конечного клиента
- [ ] Онлайн-предоплата/депозит за бронь (Stripe), защита от no-show; возвраты.

## P2.6 Отзывы и рейтинги
- [ ] Отзывы по бизнесу/акции (модерация, анти-абьюз), агрегатный рейтинг в листингах.

## P2.7 Поиск и рекомендации
- [ ] Геопоиск «рядом со мной», фильтры, ранжирование; поисковый бэкенд (OpenSearch) при росте; рекомендации («скоро закончится», популярное).

## P2.8 Мобильный опыт
- [ ] PWA / нативное приложение, push-уведомления; Wallet-пассы (Apple/Google) для броней и карт лояльности.

## P2.9 Расширение каналов публикации
- [ ] Реальные адаптеры `Channel`: Instagram/Facebook, Google Business Profile, маркетплейсы.

## P2.10 Масштаб и инфраструктура
- [ ] Реплики/пул БД, очереди по приоритетам, медиа на CDN; многорегиональность (`Tenant.data_region` уже заложен).

## P2.11 Партнёрам и BI
- [ ] Публичное API/партнёрские интеграции, white-label порталы, реселлеры.
- [ ] Платформенная аналитика/BI: когорты, retention, выручка по тарифам.

---

## Рабочее соглашение
- Один инкремент на подзадачу; ветка `claude/<кратко>`; CI на git зелёный → мерж.
- **Проверки (pytest) — на git (GitHub Actions), НЕ локально** — экономим ресурсы
  Claude. Локальный прогон тестов — ТОЛЬКО если CI на git красный (воспроизведение/
  отладка). Локально допустимо лишь `makemigrations` (генерация миграции в коммит).
- Миграции последовательные; стек-ветки ребейзить перед PR.
- После пачки мержей с миграциями — `git pull origin main && ./scripts/deploy.sh single`.
- Тесты django-tenants: вьюхи — RequestFactory; новые TENANT-приложения видны в `config/settings/test.py` автоматически.

---

## ✅ Одобренный стек ТЗ (владелец, 2026-07-02) — очередь разработки

> Владелец одобрил ЦЕЛИКОМ три списка: `feature-ideas-2026-07-02.md` (A1–D3),
> втяжку U-E-пакетов в U-C (`uc-plan §11` п.13–14), `market-content-analysis-2026-07-02.md`
> (CM-1–CM-9). Сводная очередь (сверху вниз; правило прежнее: план-док до кода, батчи, CI-гейт):

1. **Волна U-C (В РАБОТЕ с 2026-07-02):** критпуть UC1-1′→UC1-2′→UC1-3→UC2-1→UC2-2/2-3 →
   UC2-4 → UC3-1/3-2 → UC4-3 → UC4-2-доводка → UC5-1; параллельные ветки в паузах CI:
   **E-2 правовой пакет**, **UE2-пакет «Стили скидки»** (UE2-1→UE2-2→UE2-3), **UE3-пакет
   «Промо на канве»** (UE3-1+UE3-2). Source of truth — `uc-plan §11`.
2. **Волна «Контент-хаб» (после критпутя U-C):** CM-1 блог всем архетипам → CM-2
   контент-календарь/отложенная публикация → CM-3 авто-посты из событий платформы →
   CM-4 медиа-библиотека → CM-5 AI-контент-пакет (= A2; ядро Pro-тарифа D1).
3. **Быстрые победы (S; вставлять между батчами):** A3 именованные версии сайта ·
   A4 share-ссылка на черновик · C1 утренний дайджест владельцу · C2 QR-печатка PDF ·
   B3 апселл на деталях.
4. **Средние (M; после контент-хаба, порядок уточним):** B1 Geschenkgutscheine на все
   архетипы · CM-8 карточка клиента 360° · CM-6 репутационный модуль · B2 напоминание о
   незавершённой корзине/брони · B4/CM-9 купоны-триггеры/кампании по сегментам.
5. **Платформа:** D1 Pro-тариф/премиум-модули (решение прайсинга при готовности AI/SMS) ·
   D2 self-serve featured+«Anzeige» (с E-2/E-11) · D3 партнёрка веб-студий (L, позже).
5а. **Порядок после контент-хаба/быстрых побед (владелец, 2026-07-03: «Так и делай»):**
   **UE1+UE4-1 ✅ (2026-07-03)** (промо-блок на канве главной + промо-шаблоны)
   → **правовой-языковой пакет ✅ (2026-07-03, 4 слайса)** — PAngV-ноты, Zusatzstoffe,
   LegalDoc+/agb/+кабинет Recht+засев права, L4-письма (DE=msgid + en.po писем;
   план/грабля de.po-хрома — `docs/legal-lang-package-plan-2026-07-03.md`).
   U-D — после, свежей сессией с ревизией ud-плана. Массовый de.po хрома —
   отдельное решение владельца (§2 плана пакета).
6. **External-gated (двигаются в `external-integrations-backlog.md`):** CM-7 Google-отзывы
   (Places API) · B5/E-8 SMS · LLM-ключ для CM-5/A2 · A5/C3/AB-план — уже в anti-bitrix-плане.

## Стопка 34 — «Подготовка к запуску» (FB-33 / 34; не FB-34 — та линия про дизайн)
Порядок — решения владельца и диспетчера №18.1 (2026-12-23/24). Подробности — в пунктах с теми же именами в «Отложено» ниже; срезы и проверка запуском — `docs/fb33-stack34-plan-2026-12-24.md`.
1. **Вебхук Stripe** (деньги, без миграции): `33-webhook-dedupe` и `33-webhook-order` одним срезом — отметка после успеха, перед записью перечитать подписку у Stripe; туда же список старого
   вебхука из 33-DR (в `33-webhook-order`).
2. **Вернуть оплаченные дни продвижения** (деньги, новая таблица — миграция): `33-d3-rest` (1).
3. **Взаимная блокировка продаж:** `33-deadlock-orders` — покупка и отмена, подарок к заказу, списание партии.
4. **Импорт:** предупреждение об отставшем переводе (`33h3-i18n-lag`); «12 Stk» — ошибка в превью, а не безлимит (`33-D-review-medium` (3)).
5. **Формы:** новый текст отказа «проверьте число и сохраните ещё раз» вместо «Seite neu laden» на 5 языках (`33s-reload-text`); серверный ключ отправки быстрой акции
   (`33s-quick-server-token`); кнопка ✨ на 390 px закрывает «Weiter» (`33s-fab-weiter`).
6. **Короткий CI для правок только в документах** — владелец согласен 2026-12-23; полный прогон для кода и перед `main` остаётся.

Далее — Stage 0 (`CLAUDE.md` §7): Stripe live, отдельный Postgres и бэкапы, `SENTRY_DSN`, право DACH, нагрузочный прогон.

## Отложено / заметки на будущее

- **FB-34.D8 (2026-12-24), найдено ревью, не в этом шаге.** (1) Тёмная тема: у дизайнов с белым фоном карточек
  (`--sf-bg`) `.sf-card` остаётся белой и прячет текст, в том числе форму заказа; исправлено только у «Katalog».
  (2) Большое фото товара (лайтбокс, `_media_gallery.html`): окно без имени, фокус внутрь не переносится — общее для
  всех дизайнов. (3) Полоса «Demo-Geschäft» в тёмной теме нечитаема. (4) Курьер с ценой по индексу: корзина показывает
  общую цену, заказ берёт цену зоны (было до FB-34). (5) Размеры товара — отдельного поля нет: «Länge/Breite/Höhe» —
  габариты посылки, владелец пишет размеры в «Zahlen zum Produkt».
- **FB-34.20–34.26 «Theke», отложено (2026-12-25):** «Wie letzten Samstag» и «jeden Samstag», изменение и отмена заказа клиентом,
  напоминание, полоса «сколько хранится», срок «накануне до 18 Uhr»; окно быстрого заказа (`_base.html`) не получает и не возвращает
  фокус; `reorder` кладёт товар без опций обязательной группы. Корзина с наборами читает каждый набор отдельно, теперь на всех страницах
  («Theke», шапка); отказ по времени при двух списках (дальние дни) не помечает поле; число в шапке до ответа считает удалённые товары.
- **FB-34.14, хвосты ревью (2026-12-24):** исправить надпись в кабинете нельзя (только удалить и добавить позицию заново); её не
  видно в карточке клиента (`crm/customer_detail.html`) и помощнику (`inbox/ai_facts.py` — только цитатой, это текст клиента);
  эмодзи в накладной теряется (шрифт); «2. Stück −50 %» считается по строке — два торта с разным текстом её не получают (так же у
  вариантов; решение владельца).

- FB-34.12: ранние отказы кассы (`redirect("storefront-cart")` — доставка, точка выдачи, пара оплаты) теряют введённое; «Heute
  ausverkauft» закрывает и заказ торта на будущий день; слияние товаров в варианты берёт срок только у главного.

- **FB-34.11, доступность ленты (2026-12-24, LOW).** Стрелки ← → при фокусе на ссылке внутри ленты листают её, и ссылка уезжает из
  вида (`templates/storefront/_slider_script.html`, оба `keydown`): слушать только саму ленту. Общий скрипт всех лент — отдельным шагом.
- **FB-34.11, форма ресурса (2026-12-24, LOW).** Любой отказ «Speichern» на странице ресурса теряет несохранённый ввод (redirect) —
  чинить всю форму разом, как `resource_new`.
- **29-A-review-medium** (ревью и стенд волны A стопки 29, 2026-12-15): (1) T-68.5 — рабочая сессия ниже 180 тыс. может сама вызвать `create_session` (одноразовую дочернюю) и до конца жить по T-47; признак выведен из журнала по решению владельца (вариант А) — если станет злоупотреблением, явный флаг диспетчера от родителя (переменная окружения), а не вывод из журнала (security); (2) стенд `fb33_s29b_photo_error_stand.py` на 390: длинная причина отказа в `#home-prev-alert` переносится на 4 строки и обрезается сверху в верхней панели Студии (раскладка 26d) — одна строка с `line-clamp`/всплывающей плашкой под панелью; (3) цели касания кабинета < 44 (сайдбар, ☰, 🔍, выбор языка) — стенд кабинета, мораторий якорей сайдбара (только размеры).
- **29-A-review-low** (ревью волны A стопки 29, 2026-12-15, LOW): (1) a11y — у полей фона C-блока (`_cb_row.html:263`) нет видимой подписи (только `title`), имена одинаковы во всех строках — видимый текст «Card background» и имя с заголовком блока; (2) a11y — на `md+` серая строка `#home-prev-status` и `sr-only` alert несут один текст: при чтении стрелками звучит дважды (`aria-hidden` у статуса на md+); (3) silent-failure — «bitte erneut versuchen» для ValueError «нет файла»/«неизвестная операция» вводит в заблуждение (повтор не поможет) — своя строка «Kein Bild ausgewählt.»; (4) django — нечисловой/не-UUID `pk` в патчах галерей даёт `ValueError`/`ValidationError` внутри `.get()` и уходит в `photo_error` (JSON с текстом Django «… is not a valid UUID»), а не пустой 400 «запись не найдена» — проверять pk до `try`; (5) django — «Kein Bild ausgewählt.» и 404 C-блока (`apps/core/views.py:4388`, `:4448`) пишут `JsonResponse` мимо `photo_error`; (6) тесты 29b для услуги/номера/события/C-блока — по исходнику, не по поведению; (7) `dispatcher_session` читает весь журнал на каждый вызов над потолком (замер 10 МБ ≤ 50 мс) — кэш по `transcript_path`+mtime при росте журналов.
- **31-details-base-overwrite — ✅ 32a, 2026-12-22** (`e05dfe8`; уже испорченное на сервере показывает `details_base_report`) (порча текста; 31-C2, 31-CR, 2026-12-22): кабинет не на немецком — форма события заполняется переводом (`events/landing.py::fill_initial` берёт `landing` с `details_i18n`), и Save пишет перевод в немецкую базу `details`. Найдено чтением кода, было и раньше — **сначала подтвердить запуском** (ru: открыть, сохранить без правок, сравнить `details`), затем замок и правка; проверить и тур (форма общая). `before`/`after` нет в `SKIP_KEYS`.
- **32-event-block-translations** (32-0R, 2026-12-22): форма события и тура на другом языке кабинета правит только немецкую базу; переводы блоков (`details_i18n`, кроме `faq`) пишет только демо — своих полей перевода нет; правка немецкого текста старый перевод не снимает, перестановка строк его сдвигает.
- **32-promo-title-base** (32-0R, 2026-12-22, LOW): новая акция («Wiederholen», «Heute») при пустой немецкой базе берёт в неё перевод на языке кабинета — `promotions/quick.py:421`, `promotions/today.py:124`; существующую запись не портит.
- **32-ceiling-t60** (32b1, 2026-12-22): два сторожа спорят — над потолком T-68 `agent-guard` не пропускает оба штатных пути T-60, которыми `push-burst-guard` разрешает второй пуш: отметку `PUSH_BURST_OK=1` в команде и `--amend` с `[skip ci]`. Сессия над потолком не может допушить документы закрытия. Предложение: пропускать над потолком пуш своей ветки с отметкой; перехватчики в 32b1 не менялись.
- **31-config-stale-writers — ✅ 32b1–32b4, 32-G3, 2026-12-23** (`config_write.update_config`, `_studio_update`; замок класса — `test_fb33_s31d_config_writers.py`; слепые пятна — `32-C-review-low`) (31-C, 31-CR, 2026-12-22): писатели `site_config` берут конфиг с начала запроса, мимо `_studio_write` — параллельная запись теряется: `_upload_cover_gallery`, `_upload_cover_hero`, `_delete_cover_image` (ещё и удаляет файл до записи), `set_presence_view`, `board_settings`, `verkaeufe_view_set`, `sortiment_view_set` (`core/views.py`), `status_labels.save_labels`, `transition_rules.save`, `setup_steps.*`. Образец — `sections_view` (31d): перечитать строку под `select_for_update`. Было и раньше.
- **31-plan-check-po-false — ✅ 32f, 2026-12-22** (`aaa0c28`) (31-Z, 2026-12-22): `scripts/plan_check.py::po_anchor_errors` — условие `startswith("locale/")` ловит и `locale/i18n-untranslated-baseline.json`: план без `.po` требует якорь, `--verify` стопки 31 красный (`stack_close` зелёный). Сузить до `.po` (и `.mo`), замок на JSON-базу.
- **32-AB-review-medium** (ревью 32-ABR, 2026-12-22; срочного нет, потерь сверх прежних не внесено):
  (1) **✅ 32-G3, 2026-12-23** — `page_settings.protect_owned` в главном Save и в автосохранении черновика зовётся под блокировкой, со свежей
  строкой (`stored=`), в Save — после `_studio_merge`: соседние поля `site_defaults` больше не берутся старыми;
  (2) одна вкладка правит немецкий текст ключа, другая — перевод ТОГО ЖЕ ключа: перевод теряется (и наоборот), проверено запуском на
  `section_titles`; было и до 32b2; лечится записью `site_inline_edit` через `_studio_update`, а не дроблением единицы слияния;
  (3) **✅ 32h, 2026-12-22** — `status_manager_save` удаляет свой статус, добавленный соседней вкладкой (нет ни в `custom_code`, ни в `del_<код>`): сделки в нём
  перестают занимать место (`booking/services.py`) — сохранять такой статус вместе с его рёбрами; (4) удаление и перестановка слайда не
  двигают `i18n.<язык>.heroes` — перевод садится на чужой слайд; (5) `config_write._write` берёт `FOR UPDATE`, хватит
  `select_for_update(no_key=True)` (вставки со ссылкой на бизнес не ждут); замок `test_fb33_s32b_config_write.py` ищет «FOR UPDATE»;
  (6) отказ правила фото на СВОЕЙ загрузке (`_upload_cover_hero`, слайд) показан вместе с успехом, файл — сирота; (7) удаление фото
  галереи не смотрит, занят ли файл версией, шаблоном или блоком (`media_registry.used_paths`) — **✅ 33f, 2026-12-24**;
  (8) `history`, `block_templates`, `page_templates`: две параллельные правки одного ключа — последняя победила; на `_studio_update`;
  (9) **✅ 32g, 2026-12-22** — **безопасность, код до стопки 32:** ссылка кнопки обложки раздела (`btn_url_<key>`, `archetypes.<key>.button_url`) пишется без
  проверки схемы и выводится в `href` (`_archetype_cover.html:23`) — `javascript:` проходит; правка — `_menu_href` в `normalize`,
  как у слайдов и CTA, и посмотреть тот же класс у остальных ссылок;
  (10) замок 30d (`_writes_photo_key`) не видит запись фото через `config_write.put(cfg, u, …, "hero_image")` — внесено 32b2, дыры сейчас
  нет (`_studio_update` проверяет адрес); первой правкой 32b3: в сканер — `put` с ключом из `_PHOTO_KEYS` среди аргументов после
  второго, две строки в `test_scanner_sees_every_write_form`, внутреннюю `change` в `_upload_cover_hero` назвать `put_hero`, в `_WRITERS`
  строку `_upload_cover_hero` заменить на `put_hero` (сканер берёт самую внутреннюю функцию; имя `change` не вносить — общее).
- **32-GH-low** (ревью security 32g, 2026-12-22): **✅ 32g2, 2026-12-23** — ссылка обложки без `/` в начале (`termin/`, `www.host`), `sms:`,
  `whatsapp:` больше не очищается: `siteconfig.cover_href` приводит её, список схем один (`siteconfig.HREF_SCHEMES`); пусто остаётся адрес
  с портом без схемы (`host:8080/x`) — считать записи до выката не нужно. Открыто: отказ не называет
  раздел и не предлагает адрес с `/` (нужен новый текст в пяти `.po`); обрезка адреса до 500 знаков без сообщения; видео с непринятым адресом
  сохраняется, но не показывается — без сообщения; CTA с плохой ссылкой в переводе — кнопка с `#`, лучше брать немецкую; узел меню
  `anchor` с `target` `//host` уходит в `href` (`tenants/menu.py`, код до стопки) — через `_menu_href`; сканер шаблонов
  `test_fb33_s32g_href.py` не видит новых имён полей, `{% with %}` и `{% firstof %}`.
- **32-preflight-area-maps** (32-C3, 2026-12-23): `preflight --slice` не выбирает `test_area_maps.py`, когда в коде переименована функция, названная в карте области, — красное видно только на CI. До правки — гонять этот тест отдельно.
- **32-cscart-orphan-files** (32-C4, 2026-12-23, LOW): перенос CS-Cart загружает файлы до записи; слайды, логотип и фото, на которые запись не сослалась (правка владельца победила, повтор переноса), остаются в медиа без ссылок. `cblock/`-уборка их не видит.
- **32-S-review** (сессия 32-S, 2026-12-23): (1) MEDIUM — `catalog/images.py::delete_stored_image` при уже оборванной внешней транзакции бросает `InternalError` (внешний `atomic` вне `try`), файл цел; раньше
  возвращалась молча, но файл удаляла; (2) LOW, есть и на `main` — страница акции `/p/<uuid>/`, 390 с JS: ссылка «← Zurück» высотой 20 px (порог 24) в ≈ 5 px от кнопки остановки отсчётов; плавающий.
- **✅ 33f, 2026-12-24 — 32-photo-delete-shared** (диспетчер №17.3, 2026-12-23; старое, не от стопки 32): удаление фото товара, категории, события, тура, номера и акции (`delete_stored_image`) не смотрит `media_registry.used_paths` — фото, выбранное из «Medien» ещё и в баннер или блок, пропадёт и там. Удалять файл, только если других ссылок нет.
- **32-E-review-medium — (1), (2) и (4): кандидаты первыми в стопку 33, решение владельца** ((1) и (2) ревьюер советовал закрыть до свода 32, диспетчер отложил: в `main` поведение то же) (ревью 32-ER, 2026-12-23; новое исправлено, здесь — код до стопки; первые два ревью оценило HIGH, подтверждены чтением кода, не запуском):
  (1) **HIGH, файлы живой акции**: `promotions/views.py` (быстрая акция, `except BaseException` после `quick.publish_built`) и `telegram_promo.py` (`except` вокруг `atomic`): акция
  закоммичена, `on_commit(sync_aggregator_listing.delay)` (`state_machine.py`) падает из-за брокера — и её фото удаляются; в первой ещё нет `atomic`, сбой `promo.save()` оставляет товар с битыми
  фото. Удалять, только если строки акции и товара нет в базе; `on_commit` — `robust=True`; сбой удаления не должен пропускать `telegram_promo.release`;
  (2) `quickstart_views.py::_publish`: подпись `photos_kept` живёт час, защита от повтора — 10 минут: «Назад» и новое фото через 10–60 минут удаляет фото уже опубликованной акции;
  (3) `delete_stored_image` внутри внешней транзакции или до `save()` (галереи Студии, `catalog/views.py`, `events/views.py`, `stays/views.py`, `promotions/views.py`, `collections/`): сбой записи
  оставляет ссылку без файла — файл удалять в `on_commit(robust=True)` после `save()`, как у галереи сайта;
  (4) админка бизнеса: `changed_data` сравнивает форму со СВЕЖЕЙ строкой — форма, открытая до оплаты, вернёт `subscription_status="trial"` (и телефон, адрес): `show_hidden_initial=True` полям, проверить
  вывод в unfold;
  (5) мастер: `create_offer`, `load_demo`, `clear_demo`, `offer_*` из старой вкладки уводят на шаг мастера, а не формы; на «Firma» с Google live-сохранение цепляется к форме поиска Google
  (`setup.html`, селектор берёт первую форму) — брать форму с `setup_step`.
- **33-publication-requeue** (33-0R, 2026-12-23): отказ брокера при публикации акции оставляет `Publication` в `QUEUED` навсегда (Google, Facebook, Telegram-канал) — повторной постановки нет, только кнопка
  «Jetzt überall veröffentlichen»; beat, который переставляет `QUEUED` старше N минут (захват строки в `_do_publish` держит от дубля). Рядом: отказ брокера в `start_quick_provisioning` — бизнес записан, задача не ушла.
- **33-A-review-medium** (ревью 33-AR, 2026-12-23; CRITICAL нет, HIGH один — общий файл двух бизнесов, закрывает 33c, до него 33b2 в `main` не выпускать):
  (1) **✅ 33b3, 2026-12-23** (`telegram_promo.claim` / `note_attempt` / `settle`, `quick.recorded`) — **вторая акция после записи — один механизм, чинить вместе** (`promotions/views.py::promotion_quick`, `telegram_promo.py::_confirm`, `quick.py::drop_unpublished`):
  а) `SystemExit` (таймаут gunicorn 180 с при зависшем брокере; `robust` его не ловит) после коммита: в вебе `raise` стоит раньше `mark_done`, в Telegram `BaseException` доходит до `release`;
  б) `mark_done` бросил (Redis лежит вместе с брокером) — `_confirm` освобождает черновик записанной акции; в) база не ответила (`False` = и «нет», и «неизвестно»; запуском: повторное ✅ → 2 акции).
  «pending» до 180 с дубль только откладывает. Правка: известный `promo.pk` хранить рядом с «pending» и при следующем захвате спросить базу, `drop_unpublished` — три исхода, `mark_done` до `raise`;
  (2) **✅ 33b3, 2026-12-23** — `aggregator/stay_reprice.py::schedule`: окно занимается в `post_save`, до коммита: откат публикации (в вебе — новое с 33b2) или отказ брокера съедает его, повтор в те же 30 с пересчёт цены номера не ставит, догонит
  ночная сверка. Перенести `cache.add` в `send`, при отказе постановки снять ключ и пробросить;
  (3) `where.py::_catalog_state` обещает «wird gerade aufgenommen (wenige Minuten)» и после отказа брокера, хотя листинг добавит ночная сверка — вместе с `33-publication-requeue`;
  (4) регистрация (старое): акция не собралась — `provision_quick_logic` не доходит до `send_confirmation`, а бот пишет «Bitte bestätigen Sie Ihre E-Mail»; сбой самого письма — без журнала;
  (5) фото теряется без следа (старое): `except Exception` вокруг `save_photos` в `telegram_promo.py` и `platform_bot/signup.py`, пропуск в `quick.copy_images` — без журнала; в вебе при повторе нет и предупреждения.
- **33-A-review-low** (ревью 33-AR, 2026-12-23):
  - `on_commit` без `robust` вне пути быстрой акции — отказ брокера даёт 500 на записанном объекте: `aggregator/tasks.py` (номер, событие, набор, категория), `aggregator/stock_sync.py` (правка товара с активной акцией — план 33 §7 тут
    обещал больше кода), `events/state_machine.py` (листинг события);
  - `provision_quick` сам не повторяется (проверено), но ручной запуск после сбоя создаст акцию с битыми фото (запуском) — перед `attach_product` отбросить `images`, которых нет в хранилище; докстринг «ретрай брокера» неверен;
  - веб: сбой хранилища в `save_photos` (не `ValidationError`) или исключение при скачивании фото держит черновик до 180 с («Wird gerade gespeichert …») — один `try` от захвата до конца;
  - веб снимает замок черновика без проверки значения: работа дольше 180 с сотрёт чужой «pending» или готовый pk;
  - `logger.exception` в `quick.drop_files`/`drop_unpublished` печатает и цепочку исходной ошибки (текст акции в «Failing row contains») — путь и тип ошибки без трейсбэка, поправить `_logged_stuck`; «error after commit» в регистрации — наоборот, без места сбоя;
  - `quickstart_views.py::_drop_photos` — без защиты от сбоя хранилища (500 на публичной форме), заменить на `quick.drop_files` (по пути в 33c); невалидная акция регистрации оставляет фото сиротами;
  - `attach_product`: два Save сразу с одной новой категорией — второй ждёт и падает `IntegrityError` (данные целы);
  - обрыв связи во время COMMIT: новый запрос может ответить «нет» раньше конца коммита — файлы живой акции удалятся; окно очень узкое;
  - **сделано 2026-12-23 (33-CR)** — `test_connection_patch_guard`: ловит любое имя заплатки и `модуль.connection`;
  - замки 33b2: Telegram со сбоем активации, строки `MediaAsset` после отката, номер внутри `atomic`.
- **33-B-review-medium** (ревью 33-BR, 2026-12-23; CRITICAL нет, HIGH один — сверка соседних полей оплаты, исправлен):
  (1) **сделано 2026-12-23** (решение владельца «Да, делай, подтверждаю») — `enabled_modules` не в `TenantAdminForm.PAYMENT_FIELDS`: оплата записала набор (`activate_subscription`), оператор правил модули на старой странице → его набор затирает оплаченный без сообщения (запуском);
  рекомендация — добавить поле в список; сейчас `premium`-модулей нет, доступ не страдает;
  (2) **сделано 2026-12-23 (33d2)** — старое, деньги: `billing/state_machine.py::on_transition` + `fsm.py::_lock_and_refresh` — под блокировкой перечитывается только статус, `is_active` — из раннего чтения: админка записала `suspended` и `is_active=False`, пока вебхук ждал, →
  `active` при `is_active=False`, витрина платящего закрыта, повтор события не лечит (двумя соединениями у ревьюера); перечитывать `is_active` под той же блокировкой;
  (3) старое: у бизнеса без схемы (регистрация идёт или упала) любой `save()`, в том числе в админке под блокировкой, создаёт схему внутри запроса — `obj.auto_create_schema = False` в `save_model`;
  (4) `aggregator/stay_reprice.py::schedule`: при отказе брокера каждая из N правок номера в одной транзакции пробует постановку заново (50 правок — 50 попыток; зависший брокер — N ожиданий) — одна попытка на транзакцию или короткая метка отказа.
- **33-B-review-low** (ревью 33-BR, 2026-12-23):
  - `stay_reprice.py`: сбой `cache.delete` подменяет исходную ошибку (и `SystemExit`), окно занято до 30 с — обернуть с журналом;
  - `quickstart_views.py`: `_drop_photos` в двух местах → `quick.drop_files` (33c обещал «по пути», не сделано; `33-A-review-low`); прежние фото удаляются до проверки новых; разовый сбой хранилища при копировании не возвращает `kept` в форму, файлы — сироты;
  - `telegram_promo.claim`: отказ Redis между захватом и вопросом о прошлой попытке — 500 и «pending» до 180 с; база молчит — владельцу «Wird gerade gespeichert …», хотя ничего не идёт;
  - публикация дольше 180 с может дать дубль (старое; таймаут gunicorn тот же): повтору брать сохранённый pk попытки — вторую вставку отсечёт первичный ключ;
  - веб-форма с истёкшим (24 ч) черновиком публикует без фото из Telegram и без предупреждения;
  - `TenantAdminForm`: хватит `select_for_update(no_key=True)`, как в `config_write.py` — `FOR UPDATE` держит и вставки со ссылкой на бизнес; сброс кэша витрины идёт под блокировкой;
  - ✅ `activate_subscription`: статус и дата — одной транзакцией (33d3);
  - `QuickPromotionForm.description` — без `max_length`.
- **33f-low** (33-D1b, 2026-12-24; потерь фото нет, остаются лишние файлы или редкие случаи):
  (1) **Корзина без окончательной очистки:** товар, категория, набор и акция после «удалить» остаются в базе навсегда и держат свои фото (так и задумано: возврат даёт целую
  картинку). Кнопки возврата и очистки в кабинете нет, `hard_delete()` зовёт только демо, и файлов он не убирает. Нужен срок хранения или кнопка: `hard_delete`, затем после
  коммита `delete_stored_image` по фото;
  (2) **пачка файлов — проверка на каждый:** `_drop_unused`, `promotions/quick.py::drop_files` (сбой записи, фото сверх потолка) — 8 файлов на 2 000 товаров ≈ 1,6 с и 904 запроса;
  одно фото — 178–233 мс и 108 запросов. Вариант: один проход на всю пачку (`is_path_used` по списку имён) либо задача Celery после коммита;
  (3) **нет замка «один бизнес не удаляет файл другого»:** проверка смотрит только свою схему; общего пути у двух бизнесов по чтению кода нет (имя — uuid, быстрая регистрация
  копирует файлы). Дешёвого замка нет: нужен обход всех схем или имя схемы в пути файла;
  (4) не видны: черновик Студии в сессии, «Teilen» в кэше, выбор фото из «Medien» в миллисекунды между проверкой и удалением.
- **33-webhook-dedupe** (33-DR, 2026-12-24; деньги; старое, чтением кода). **Решение: вариант (а), первым в стопке 34** (ответ владельца передан диспетчером №18.1, 2026-12-24): `billing/webhooks.py::stripe_webhook` ставит отметку «обработано» на 3 суток до обработки; убитый
  процесс (таймаут, память, деплой) её не снимает — повтор Stripe получает 200, оплата не записана, журнала нет. Правка: короткая отметка «в работе», длинная — после успеха; повтору — не 2xx.
- **33-webhook-order** (33-DR; деньги; старое, чтением кода). **Решение: вариант (а) «спрашивать Stripe» перед записью, без миграции; одним срезом с предыдущим** (ответ владельца передан диспетчером №18.1, 2026-12-24): события подписки не по порядку. Поздний `updated(active)` после `deleted` снова включает модули и витрину, поздний
  `payment_failed` ставит оплатившему `past_due`, дата конца может стать более ранней; `active` с прошедшей датой проход не проверяет. Прочее старое про вебхук, туда же:
  `account.updated` неизвестного аккаунта — 200 без журнала; оплата подписки включает её без даты и без журнала, `customer.subscription.created` не разбирается; отказ брокера после записи — 500, повтор
  листинги не вернёт до ночной сверки; `featured_payment_ref` помнит один платёж (A, B, повтор A без Redis снова добавит дни).
- **34-webhook-rest** (ревью плана 34-0, 2026-12-24; чтением): `account.updated` не по порядку меняет `payments_enabled`; поздний `unpaid` после зачисления SEPA снова вешает «платёж в пути», `payment_holds.release_after_failed` не сверяет платёж;
  письмо о переплате доплаты теряется при обрыве. Обрывы Mehrfachkarte, рассрочки, поздней оплаты и сметы — сделаны в 34b2. Там же найдено (чтением, не чинилось):
  обычная отмена с возвратом (`refunds.refund_payment` из кабинета) при убитом процессе оставляет «возвращено» без ответа Stripe — отметки у неё нет, повтора тоже; Stripe сутки повторяет сохранённый отказ на тот же ключ,
  а все четыре попытки повтора укладываются в ≈ 4 ч; второй платёж к оплаченной неотменённой смете перезаписывает номер первого.
- **34-A-review-medium** (ревью волны A, 34-AR, 2026-12-25; первое — запуском, остальное чтением): (1) ✅ сделано в 34b3 — отсрочка после отказа при продлении начинается на период позже: `updated/active` сдвигает
  `subscription_ends_at` на конец нового, ещё не оплаченного периода, и `mark_past_due` дату не трогает: месячный бизнес закрывается на 38-й день, годовой — через год с лишним (было и до 34b). Правка: при `past_due`/`unpaid` — `min(дата, начало
  неоплаченного периода)`; у `canceled` дату не резать. (2) Бизнес, чьего клиента Stripe не знает (например, `cus_…` тестового режима после перехода на live), не закрывается и в письмо «оплачен без подписки» не попадает — только ERROR каждый день; нужна строка в
  письме. (3) ✅ 34b3 (паузы 15 мин · 2 ч · 24 ч) — автоповторы возврата — 4 за два часа тем же ключом, а Stripe хранит ответ не меньше 24 ч (и 500): на сохранённый отказ повторы холостые; одна попытка нужна позже 24 ч. (4) Поздняя оплата старше 3 суток (стоял beat) выпадает из повтора молча — нужны ERROR и
  письмо. (5) Новые деньги к возвращённой смете без номера платежа — только WARNING (`jobs/payments.py::_known_payment`). (6) Истёкший пробный при живой подписке у Stripe больше не закрывается, но и не открывается сам — WARNING; решить, открывать ли проходом.
  (7) Созданный возврат может позже стать `failed` (`refund.failed`) — событие не слушаем, в кабинете останется «возвращено».
- **34b3-rest** (срез 34b3, 2026-12-25; чтением): (1) процесс убит между записью «отменена» и захватом возврата (миллисекунды): сделка «отменена · оплачена», ложного «возвращено» нет, но и повтора нет — кроме заказа; отличить от
  «nicht erstatten» нечем. (2) Частичный возврат и возврат по шкале Stornogebühr (`refund_partial`): сумма пишется в книгу до ответа Stripe — та же ложь при убитом процессе; по заданию не трогали. (3) Заявка, оплаченная до
  строк дат (B2-8d), строки книги не имеет — отметку ставить некуда, WARNING. (4) Письма бизнесу о неоплате продления нет, даты закрытия в кабинете тоже: показан только статус. (5) Просроченный сам отменил подписку, а дата в базе
  прежняя, далёкая, — пересчёта нет: Stripe говорит «отменил сам». (6) Таймаут главного платежа при живом процессе по-прежнему снимает «возвращено» и пишет владельцу (`refund_payment`), хотя деньги могли уйти.
- **34-A-review-low** (там же, чтением): `active` без даты конца не видит ни один проход; письмо «подписки нет» не отличает `past_due` у Stripe; проход закрывает и при свежем `incomplete` (клиент как раз платит — откроет событие); `paused` рядом с `past_due` — «не решено»;
  роль своего статуса сменили после отметки «вернуть» — возврата нет и молчок; `installments.create_plan` глотает `IllegalTransition` без журнала; `_late_candidates` режет на `EXTRA_SCAN_MAX` молча; нечисловой `client_reference_id` → 500 и повторы; поиск по
  `tenant_id` спутает две базы на одном аккаунте Stripe; «бизнес не найден» и «клиент одного, метка другого» — только журнал; подписка по SEPA у Stripe `active` до зачисления — открываем до денег (комментарий SEC-D3 в `webhooks.py` говорит обратное); занятый замок
  платформы считается неответом Stripe; автоповтор заказов (`_refund_retry_state`) по-прежнему пишет владельцу на каждую попытку.
- **34-stage0** (34-0): что может сделать сессия до запуска (порядок переезда Postgres, проверка бэкапа, тест Sentry, k6 для корзины) — таблица §10 `fb33-stack34-plan-2026-12-24.md`, отдельной малой стопкой.
- **33-deadlock-orders** (33-DR; продажи; старое; бывший `33-C-review-medium` (4), подтверждён запуском на двух соединениях). **Малый срез стопки 34, вариант (а), вместе с подарком** (диспетчер №18.1, 2026-12-24): покупка берёт акция → товар, отмена и возврат
  (`orders/state_machine.py`), правка позиции (`orders/editing.py`) — товар → акция: один из двоих получает 500, данные целы. Правка: везде сначала акция. По чтению — подарок к заказу
  (списать лимит до резерва товаров); запуском — `inventory/services.py::writeoff_lot` (партия → товар) против продажи и форма акции со сменой товара против правки позиции.
- ✅ сделано 34e · **33h3-i18n-lag** (33-DR). **Решение: оставить, но предупредить — вариант (б), малым срезом стопки 34** (ответ владельца передан диспетчером №18.1, 2026-12-24): импорт с новым немецким текстом без колонки перевода оставляет прежний перевод. Нужна строка в итоге импорта: «у N позиций изменён немецкий текст, переводы прежние» (5 языков); запись не меняется.
- **33-D-review-medium** (ревью 33-DR, 2026-12-24; CRITICAL и HIGH в диффе нет; три MEDIUM исправлены; остаток старый, чтением кода):
  (1) `materialize_page_axes`: «занят» и `render-failed` дают код выхода 0 — сводка `deploy.sh` чистая; обрыв базы при расчёте (`renderer`, `_object_index`) назван «вид изменился бы».
  Соседние команды при занятом сайте выходят с ошибкой — сделать так же;
  (2) портал до ночной сверки показывает удалённое фото: событие (`updated_at` не меняется, ключ задачи тот же), тур (сигнала нет), обложка бизнеса из `site_config`;
  (3) ✅ сделано 34e — импорт: остаток «12 Stk» или «abc» не число → товар становится безлимитным без ошибки в превью.
- **34b4-rest** (34b4, 2026-12-25; чтением кода и документации Stripe):
  - ✅ 34-BR: кнопка оплаты спрашивает Stripe — портал или новая подписка;
  - экран «Abo & Rechnung» показывает статус кодом (`past_due`, `canceled`) — давно, нужны слова на пяти языках;
  - Stripe молчал три ночи подряд перед закрытием и ответил в саму ночь — закроем без второго письма (первое ушло — без него не закрываем, 34-BR);
  - письмо, которое почта приняла не с первого раза, может уйти в течение суток после оплаты (в тексте — «Haben Sie inzwischen bezahlt?»).
- **34-BR-rest** (ревью срезов 34a, 34b3, 34c1, 34c2, 34b4; 2026-12-25; чтением, если не сказано иначе):
  - две подписки разом (`past_due` и отменённая с оплаченным вперёд сроком): `_unpaid_since` не учитывает оплаченный срок отменённой, закроем раньше его конца (запуском; второй подписки кнопка больше не создаёт);
  - клиента Stripe удалили в Dashboard: `ensure_stripe_customer` отдаёт мёртвый `cus_…` — кнопка просит написать нам, ERROR в журнале; если письмо уже ушло, проход не закроет и не сообщит (только ERROR); нового клиента автоматически не заводим (так же выглядит чужой ключ);
  - дни на паузе не видны оператору: нет админки `FeaturedTerm`, `FeaturedPayment` (только чтение); ручная дата заменяет остаток паузы — след в журнале `featured.set`, `left_seconds`, форма не предупреждает;
  - оплата продвижения без зачисления (бизнес удалён, план убран) видна только в журнале: нужно письмо владельцу платформы; `charge.refunded` и споры дней не снимают;
  - прерванный возврат старше 3 суток (`EXTRA_RETRY_DAYS`, beat стоял) выпадает из повторов без письма; второй платёж той же сделки, исчерпавший попытки, занимает место прерванной отмены (`_late_candidates`);
  - массовый `UPDATE` листингов (настройки, счётчик показов) и `drop` берут строки в разном порядке — возможна взаимная блокировка: блокировать по `pk`;
  - `canceled` без даты (правка в админке) не закроется; `canceled` не виден на главной админки; лимиты бесплатной ступени при немедленной отмене действуют в ещё оплаченный срок;
  - подписка числится `active`, а у Stripe закончилась (событие потерялось): экран даёт только портал, пока решение не примет владелец платформы;
  - ссылка в письме строится из `Tenant.slug`, а не из `Domain`;
  - `push-main-guard` (обе версии) не видит `bash -c`, `env`, `timeout`, `/usr/bin/git`, `--all`, `--mirror`, перевод строки вместо `;`; отказ «документы вдогонку» для `docs/**` и `CLAUDE.md` больше не нужен (их пуш полный прогон не вытесняет) —
    для остальных `*.md` нужен; снять — решение диспетчера;
  - событие об оплате потерялось совсем, а бизнес на истёкшем пробном сроке: Stripe отвечает «платит», но кабинет остаётся только для чтения — открывает лишь событие (34-AR). Открывать ли по кнопке — решение владельца;
  - бизнес отменил подписку в те секунды, пока идёт ночной проход, — закроем без его 7 дней (`_time_is_up` смотрит строку начала прохода);
  - `incomplete` и `paused` ведут в портал: можно ли там доплатить, проверить в тестовом режиме Stripe;
  - `FeaturedTerm.tenant`: лишний индекс (покрыт уникальным ключом); `pause_lost` обходит только открытые бизнесы.
- **34-S-rest** (стенд 34-S, 2026-12-26; всё старое, видно в браузере, если не сказано иначе):
  - CSP `form-action` (чтением) разрешает из Stripe только `checkout.stripe.com`; сейчас режим кабинета — только отчёт. Перед включением блокировки добавить `billing.stripe.com` и `connect.stripe.com`, иначе «Zahlungsdaten» и Connect перестанут открываться;
  - около 50 полных экранов кабинета не выводят сообщения (`messages`): «gespeichert» или отказ показывается позже на чужом экране. Сканер: шаблон на `_base_dashboard.html`, где ни он, ни его включения не содержат `in messages`; лучше — вывод один раз в базовом шаблоне;
  - статус импорта в списке — кодом («completed», «uploaded»); номер строки ошибки — без шапки (в Excel на 1 больше);
  - покупатель при лимите заказов с одного адреса (429) видит пустую страницу браузера;
  - телефон, ru: «OK» у сортировки (`core/_list_filter_bar.html`, `data-lf-sort`) обрезана на 30 px, «Open QR» в форме акции (`#ch-link`) — на 2 px; у обеих строк нет переноса. Стенд 34-S эти два места пропускает — после правки снять исключение в `CUT`;
  - быстрая акция, шаг 3 (`promotions/_text_check.html`, D2a): ответ проверки текста приходит после показа шага и вставляет подсказки над «Veröffentlichen» — кнопка уезжает из-под пальца, нажатие теряется (акции нет, ошибки нет; второе нажатие срабатывает).
    Воспроизведено: название с номером телефона. Правка — место под подсказки ниже кнопок либо отложить вставку, пока палец на экране, и держать кнопку на месте;
  - у закрытого бизнеса с незакрытой подпиской кнопка «Abonnement aktivieren – 39 €» ведёт в портал, а не на новую подписку: подпись уточнить.
- **34-CR-rest** (ревью срезов 34d1, 34d2, 34e, 34f; 2026-12-26; чтением, если не сказано иначе; всё, кроме отмеченного, — старое):
  - (остаток 34g) убитый процесс быстрой акции держит «ещё идёт» до 3 минут; завершённую за эти 10 минут акцию повтор показывает без пояснения; у черновика Telegram в вебе текст прежний («Wird gerade gespeichert …»);
  - (34g) причины отказа строк в превью — по-английски с именем поля, как у соседних (34e);
  - (34g, решение нужно) «Inhalt» варианта «250.000» (так пишут складские программы) — ошибка, а не 250; обычный «CSV» немецкого Excel (не UTF-8) — понятный отказ, а не чтение;
  - (ревью 34g, старое) варианты с одинаковым размером и разными названиями («100 g Dose», «100 g Beutel»): вторая строка переписывает первую — поиск идёт сначала по размеру; опечатка в `product_sku` варианта при верном имени — родитель молча по имени;
  - (ревью 34g) импорт сорвался на середине, владелец вернулся назад и сопоставил колонки снова без «обновлять» — уже записанные товары создаются ещё раз (карточка об этом предупреждает);
  - (34g) Excel портит штрихкод до «4,00638E+12» — в `gtin` такая запись ещё принимается;
  - (старое) после «Run import» страница статуса обновляется сама, только если задача уже началась;
  - (34d1) при активном подарке корзины витрины идут по одной: запираются все подарки, даже ниже порога. Внутри нет внешних вызовов; станет узким местом — отбрасывать подарки с порогом выше суммы корзины;
  - (запуском) корзина из 300 разных товаров держит блокировки 2,3 с: нужен потолок строк; `lock_timeout` на веб-запросах нет;
  - `catalog/merge.py`: остаток пишется из объекта, прочитанного без блокировки; `publishing/tasks.py`: акция заперта, пока отвечает внешняя сеть;
  - правка проживания берёт состав допов из открытой страницы, а не из строки под блокировкой (`change_options` — только запись и билет).
- **34c2-rest** (34c2, 2026-12-25; чтением кода):
  - страница продвижения события из тура или серии показывает дни карточки группы, но купить продвижение группе нельзя (как и до 34c2: листинга у самого события нет) — подсказка при этом говорит «только опубликованные»;
  - все даты серии вошли в тур — листинг серии уходит, её остаток стоит на паузе (на другое предложение не переносится — решение владельца);
  - листинги бизнесов, удалённых ДО 34c2, остаются в портале: связи нет, чистить их надо один раз отдельным решением;
  - модуль выключили — листинги вида уходят только ночной сверкой, до неё дни идут (предложение в портале и правда стоит).
- **33-D-review-low** (ревью 33-DR, 2026-12-24; чтением кода):
  - снимок настроек держит файл, только если по нему можно откатить сейчас: после отката позднего ранний снова обратим, а его фото уже могло уйти;
  - «Medien» считает занятость по `used_paths`, удаление — по `is_path_used`: «свободный» файл не удаляется; сбой проверки показан тем же «File is still in use»;
  - файл, который держали только черновик или история, после их вытеснения сам не удаляется (виден в «Medien», но там лишь 200 строк); фото из поста держится, пока есть пост;
  - `delete_stored_image` сам не зовёт `is_safe_path` (живого пути с вводом не найдено); фото, выбранное из «Medien» или скопированное `catalog/merge.py` в миг удаления, останется без файла;
  - отказ по остатку варианта теряет прочий ввод строки; отказ формы товара теряет выбранные фото (акция их сохраняет);
  - отметки есть только у остатка: цена и «Aktiv» из старой вкладки товара возвращают прежнее;
  - `promotion_image_delete`, `_primary`, `views.py:106`, `publishing/tasks.py:81` — полный `FOR UPDATE` акции: заказ ждёт, взаимной блокировки нет; для единообразия `no_key`;
  - `aggregator/tasks.py::sync_listing` решает по бизнесу, прочитанному без блокировки: миг включения бизнеса и оплаты продвижения может снять листинг с оплаченным сроком — деньги закрыты в 34c2 (дни на паузе, листинг вернёт сверка);
  - замена фото варианта не удаляет прежний файл;
  - `conftest.py`: при исключении в разборке фикстур чистка хранилища пропускается (`try/finally`).
- **33-C-review-medium** (ревью 33-CR, 2026-12-23; CRITICAL и HIGH нет; гонки — чтением кода):
  (1) ✅ закрыто срезом 33h (форма акции: остаток, начало, конец, повтор, статус; импорт акций).
  (2) ✅, (3) ✅ закрыты срезом 33d3 (модули, дата и листинги — по строке `Tenant` под блокировкой; подтверждено запуском).
  (4) → `33-deadlock-orders` (подтверждено запуском 33-DR).
  (5) `images.delete_after_commit`: у S3 в журнале нет ни пути, ни схемы — свой `logger.exception`, ошибку пробросить.
  (6) остаток 33e3: `_handle_uploads`, `_handle_promo_uploads` — сбой хранилища на втором файле оставляет первый сиротой, 500.
  (7) старое: `_add_event_photos`, `_add_tour_photos` — сбой и лишние файлы (сверх 12 и 24) молча; образец `stays/photos.py`.
  (8) старое: `_delete_event_photo` без `updated_at` — портал может показывать удалённое главное фото до сверки.
  (9) старое: импорт (`site/apply.py`, `cscart.py`) затирает фото, добавленное владельцем во время скачивания.
- **33-d3-rest** (33d3, 2026-12-23; чтением кода; деньги):
  (1) (**стопка 34**, срез 2) листинг удаляется целиком при приостановке, снятии с каталога и конце акции — вместе с `featured_until`; после оплаты он создаётся заново без оплаченных дней. Хранить срок
  отдельно от листинга (новая таблица);
  (2) `ensure_stripe_customer` по прочитанному раньше объекту: два чекаута разом создают двух клиентов Stripe, в базе остаётся последний (событие первого найдёт бизнес по `metadata`);
  (3) `billing/tasks.py::roll_subscription_lifecycle`: даты читаются в начале прохода — срок, продлённый оператором во время прохода, не учтётся; оплаченных защищает машина статусов;
  (4) → `33-webhook-order` (не только дата, но и статус).
- **33-stale-product-stock** — ✅ закрыто срезом 33h2 (товар и вариант; подтверждено запуском).
- **33-import-product-quantity**, **33-import-promo-quantity** — ✅ закрыто срезом 33h3 (подтверждено запуском; остаток и прочие поля без колонки прежние).
- ✅ сделано 34f · **33s-fab-weiter** (33-S, 2026-12-24; старое): на 390 px плавающая кнопка ✨ закрывает середину «Weiter» на шаге 2 быстрой акции.
- ✅ сделано 34f · **33s-reload-text** (33-S): отказ 33h/33h2 просит «Seite neu laden», хотя повторный Save на той же странице уже сохраняет; перезагрузка теряет прочие правки. Нужен другой текст (`.po`).
- ✅ сделано 34f · **33s-quick-server-token** (33-S): второй тап в быстрой акции держит только скрипт; без JS повтор по-прежнему создаёт вторую акцию — серверный ключ отправки, как `_claim_submit` у быстрой регистрации.
- **33h3-low** (33h3, 2026-12-24; чтением кода): остаток из файла импорт пишет поверх без блокировки и без движения склада (продажа в миг импорта теряется, леджер расходится);
  файл только с одной осью варианта («size» без «color») ищет вариант с пустой второй осью — заведёт второй вариант; повтор `slug` категории, которой нет, снимает категорию.
- **33-C-review-low** (ревью 33-CR, 2026-12-23):
  - `gallery_add`, `gallery_replace`: отказ `save()` оставляет новый файл без ссылки; фото подборки и `*_photo_edit` держат строку на время
    хранилища (таймаут S3 не задан).
  - полный `save()` в импорте, `write_back_alt`, `convert_lite_promotions` могут вернуть удалённое фото — окно короткое.
  - `collections/pages.py`, `collections/views.py`: «photo» без файла → 500.
  - `promotion_quick`: Save после ✅ не говорит, что правки формы не сохранены.
  - запись галереи без `id` больше не удаляется; в коде таких нет.
- **33-admin-empty-modules** (33-0R, 2026-12-23, запуском): админка бизнеса с пустым `enabled_modules` (или `enabled_locales`) не сохраняется — «Pflichtfeld» (`blank` не задан); снять `required` у поля формы, без миграции.
- **32-E-review-low** (ревью 32-ER, 2026-12-23): перенос осей «занято» — **✅ 33g, 2026-12-24**;
  - `audit_event`: обрыв между точкой сохранения и концом вставки помечает внешнюю транзакцию на откат без исключения — после ошибки пробрасывать, если `connection.needs_rollback`;
  - `drop_stray_site_search`: событие журнала — без `strict=True` (снимок для отката есть);
  - слабая проверка `next` (`/`, но не `//`; пропускает `/\host`): 9 мест `core/views.py` (в том числе `deal_unlink`), `stays/views.py`, `aggregator/account_views.py` — заменить на `safe_next` одним проходом;
  - мастер: «Später fertigstellen» не несёт шаг; «Weiter» не прерывает идущий live — поздний ответ вернёт недопечатанный текст; нет замка на подделанный `setup_step=done` у неопубликованного v4;
  - `TenantAdmin`: `schema_name` только для чтения и при создании;
  - `media_registry.delete_unused` удаляет файл раньше строки; `banners._drop_file` строку реестра не удаляет. **✅ 33f, 2026-12-24.**
- **32-C-review-medium** (ревью 32-CR, 2026-12-23; CRITICAL нет, HIGH исправлен — шаг мастера в форме):
  (1) ✅ 32e (2026-12-23): `cscart.py::apply_legal` — «только если пусто» решает свежая строка внутри `update_config`;
  (2) `demo.py::load_demo` — двойной «Demo laden»: второй запрос падает 500 на уникальном слаге категории; тот же порядок (товары, затем бизнес)
  даёт взаимную блокировку с помощником и писателями «бизнес → товар» (воспроизведено; данные целы, одна сторона откатывается) — взять бизнес первым
  и повторить `has_demo`, но посев пишет фото: сначала вынести файлы из транзакции;
  (3) замок `test_fb33_s31d_config_writers.py`: устаревший конфиг, который возвращает `change` в `_studio_update`, не виден — первый параметр `change` считать
  свежим, возврат другого — нарушением; то же `_studio_merge(…, {}, свежее)`: требовать базой `_studio_config(...)`; живых мест нет.
- **32-C-review-low** (ревью 32-CR, 2026-12-23):
  - замок класса не видит псевдоним с голым `save()`, `**kw`, `update_fields=COLS`, `setattr` с именем-переменной, `bulk_update`; живое место (`tenants/admin.py`) исправлено в 32e, слепота замка остаётся;
  - `OWN_WRITE` для `site_preview_draft`: причина неточна — основа `_draft` — конфиг начала запроса, свежее только опубликованное;
  - `cscart.apply_design`: сбой `_order_categories_by_menu` или `banners.import_legacy` после записи — повтор их не доделает; слайды и логотип, не понадобившиеся из-за правки владельца, — файлы-сироты без заметки;
  - `imports/views.py`: `apply_items` применён, `apply_profile` упал — 500, профиль повторить нельзя;
  - `setup_steps.save_hero`: сбой загрузки фото — без записи в журнал;
  - `design_page._save_design_settings`: цвет соседней вкладки, записанный между чтением и блокировкой, перекрывается нетронутым цветом формы — писать, только если форма цвет меняла;
  - `media_registry.write_back_alt`: фото, добавленное в галерею товара во время записи alt, теряется;
  - `tenants/apps.py::bump_storefront_cache` — Redis под блокировкой бизнеса без `socket_timeout`;
  - `config_write`: в докстринг — внутри внешнего `atomic` блокировка живёт до его конца, «бизнес первым» обеспечивает вызывающий;
  - `onboarding.save_state` (зовут только тесты) и `telegram/notify.py::_save_notify_node` (мёртвый писатель) — удалить вместе с правкой тестов и строк `OWN_WRITE`; `back`/`mark_complete` — в `WRITERS` замка;
  - откат демо не снимает `i18n.<язык>.hero_title/about_*`: русская витрина показывает текст снятого демо — снимать перевод вместе с откатившимся полем;
  - 32h: форма заново создаёт статус, удалённый соседом (принимать только коды из сохранённых; проверить тесты, шлющие `custom_code`); ребро, добавленное соседом между показанными статусами, стирается; `no_refund` снимается без права `geld.richtlinie` сменой роли или регистра кода;
  - якорь меню с целью `//host`, `/\host` — через `_menu_href` (дополняет `32-GH-low`); видео галереи — только `http(s)` и путь; `info@host.de` без `mailto:` — отказ с подсказкой; остальные свои проверки `next` свести к `owner_login.safe_next` (чужой сайт они не открывают);
  - сканер `test_fb33_s32g_href.py` — перевернуть: любой `{{ }}` в начале `href`/`action` витрины либо `safe_href`, либо в перечне.
- **32-AB-review-low** (ревью 32-ABR, 2026-12-22): удаление и перенос уже удалённого слайда — без сообщения; `_fresh_slide_index` при той же
  длине списка может указать на соседний слайд, а номер относится к открытой странице, не к началу запроса (нужен id слайда); до `cap`
  файлов грузятся, даже если место одно, сбой записи оставляет их сиротами; дубликат `id` фото — файл удаляется только у последнего;
  «Template inserted.» ставится до записи;
  `next` проверяется вразнобой: часть вьюх `core/views.py`, `stays/views.py`, `aggregator/account_views.py` смотрит только на первый `/` и
  `//`, POST `deal_link` (`core/views.py`) не проверяет его совсем — свести к `owner_login.safe_next`; новый статус с занятым кодом отброшен молча; `details_base_report`: перевод-строка вместо
  словаря не отмечен, `venue` и пара коротких слов дают ложное «испорчено» (2 из 2) — помечать «под вопросом» при менее чем 4 парах;
  `_LOCALE_JSON` пропускает любой `locale/<имя>.json`, хватит имени базы долга; `audit_event` глотает ошибку без savepoint — внутри
  `update_config` это 500, а с `auto_create_schema = False` стало бы молчаливым откатом под «Gespeichert.» (не добавлять без savepoint);
  Redis без `socket_timeout` держит строку бизнеса; главный Save не знает 40P01 (`config_migration.is_lock_timeout`); откат версии пишет в
  историю снимок начала запроса; докстринг `update_config` — про откат внешней транзакции; обратный порядок блокировок (страница, потом
  бизнес) в `content_pages.py:113` и `content_page_views.py:350`; `tenants/admin.py` сохраняет бизнес целиком и затирает `site_config`.
- **32-cblock-deferred** (владелец, 2026-12-22, «Отложить этап D»): срезы 32c (удалять только сироту двух прогонов подряд, `--allow-mass-delete N`) и 32d (отметка использования фото, `31g`) сняты из стопки 32. Причина: на сервере 3 сироты, уборка ни разу не запускалась, риск — удалить нужные фото. Дизайн с внесённым ревью — `docs/fb33-stack32-plan-2026-12-22.md` §2, волна D. **Условие возврата — сирот стало много** (`cleanup_cblock_orphans --dry-run`, только чтение). До возврата `cleanup-cblock-orphans` выключена, ручной `--apply` не запускать.
- **31g — отложен, слова владельца не было** (2026-12-22): отметка использования фото (`MediaAsset.updated_at`) при записи черновика Студии — фото из «Medien» в несохранённом черновике уборка `cblock/` в редких случаях не видит (план стопки 31 §1, волна E). Вместе с ним — **удалять только сироту двух прогонов подряд**: закрывает и остаток частичного ответа базы (`31-CR2-review` (1)), и окно «второй сбор → удаление».
- **31-AB-review-medium** (1) ✅ 31d (`bd85381`); **открыто (2)** (ревью 31-ABR волн A и B стопки 31, 2026-12-22; HIGH и прочие MEDIUM закрыты там же): (1) `sections_view` (`apps/core/views.py:4745-4768`) пишет весь конфиг из начала запроса без блокировки и мимо `_studio_store` — параллельное сохранение теряется, хосты своих структур не берегутся: перечитать строку под `select_for_update` и писать `_studio_write` (место — 31d); (2) откат версии кладёт без проверки `gallery[*].url`, `archetypes[*].gallery[*].url` и фото в оверлеях `i18n.<язык>` (`hero_image`, `testimonials[*].photo`, `before_after`) — адрес должен уже лежать в снимке, прямого ввода нет; галереи в `_LISTED_PHOTOS` добавлять вместе с проверкой, что свежая загрузка на S3 проходит `photo_url_ok`.
- **31-AB-review-low** (то же ревью): (1) `ci_state.runs_state` без фильтра ветки, `cancelled` поверх `success` того же sha — один ложный отказ; `last_completed` — `cancelled` прячет `failure`: `per_page=10`, пропускать `cancelled`, если есть другой итог; (2) `agent-guard.git_only` не помнит разделители (`cd <корень> | npm …`, `|| …` из подпапки) — засчитывать `cd` только первым и перед `&&`; (3) в `agent-guard.jsonl` нет ряда `worker_near` при слиянии с отказом и при сбое порога; (4) `stop-guard`: журнал не прочитан — тишина (запасной источник — `last_assistant_message` входа, наличие не проверено); `_ASK` ловит только точное «своди»; без замка — нечитаемый план в `_close` и при двух активных стопках, `main` при сбое fetch; (5) `push-burst-guard`: два пуша в ветки стопок одной строкой — до 20 с при таймауте 15 с, подсказка теряется; (6) сбой хранилища отклоняет новый свой S3-адрес с «Ungültige URL.» — отличать «не проверить» от «чужой»; (7) «Ungültige URL.» не говорит, какое фото снято (новый msgid), и повторяется при каждом открытии Студии, пока старый `_draft` не перезаписан; (8) откат отката теряет сохранённое внешнее фото из списков (в истории адрес цел) — следствие решения «откат — новая запись»; (9) гонка внутри запроса: `_studio_write` пишет конфиг из начала запроса, фото, заменённое за это время, теряется (было и раньше); (10) `select_for_update` в `_studio_write` без замка; параметр `normalize=False` никто не передаёт — снять.
- **31-CD-review-medium** (1) ✅; **(2) → `31g`, (3) → `31-config-stale-writers`** (ревью волн C и D стопки 31, 2026-12-22): (1) ✅ 31-CR2 — предохранитель уборки `cblock/` по объёму (`_guard`: ни одного занятого файла, либо сирот больше 5 и больше 25 %, либо больше 50; обход — `--allow-mass-delete`); (2) окно «второй сбор → удаление» и фото, выбранное из «Medien» в открытую форму, — 31g; обход всех моделей делает окно длиннее; (3) `_upload_cover_hero`, `_upload_cover_gallery`, `_delete_cover_image` (`core/views.py`) пишут конфиг из начала запроса — параллельное сохранение теряется; `_delete_cover_image` удаляет файл до записи; образец — `sections_view` (31d); было и раньше.
- **31-CR2-review** **(1) → `31g`** (ревью предохранителя уборки `cblock/`, 2026-12-22): (1) остаток частичного ответа базы: до 5 живых файлов на маленькой папке и до 50 (не выше 25 %) на большой за прогон — закрывает удаление только сироты двух прогонов подряд, вместе с 31g; (2) площадка, где в папке нет ни одного занятого файла, держит задачу красной до ручного `--apply --allow-mass-delete` — осознанно (`project-memory.md` §2); (3) `--allow-mass-delete` без числа: база опустела между dry-run и `--apply` — удалится всё; вариант — `--allow-mass-delete N`; (4) нет локальной папки (том не смонтирован) — «0 файлов», задача зелёная (было раньше).
- **31-CD-review-low** **(7) → `31-details-base-overwrite`** (то же ревью): (1) уборка: обрыв листинга S3 и отсутствующая локальная папка — SUCCESS без признака в результате; (2) ссылка «Teilen» живёт в кэше 7 суток и уборке не видна: снятое с сайта старое фото — битая картинка в превью; (3) журналы (`AuditEvent`, `Notification`) теперь держат файл — безопасно, счёт сверить `--dry-run`; (4) `delete_stored_image` и `_register_asset` (`catalog/images.py`) глотают сбой строки реестра без журнала; порядок «строка, потом файл»; (5) отказ СВОЕЙ загрузке баннера — INFO, а не ERROR, как у `site_cblock_photo_edit`; (6) исключение не `ValueError` при записи баннера оставляет файл в `hero/` (виден в «Medien»); (7) сохранение события на ru пишет перевод `details_i18n` в немецкую базу (`fill_initial` берёт `landing` с переводом), `before`/`after` нет в `SKIP_KEYS`; адрес из текста перевода считается сохранённым — пока это пишет только демо; (8) `TenantAdmin` сохраняет полным `save()` и может вернуть старый `site_config`; (9) замок писателей: правило — на функцию целиком, вторая запись без правила пройдёт; причина `apply_kit` не говорит о фото; (10) у «Foto» преподавателя нет образца `/media/…`.
- **31-CR, не доделано** — ✅ (1)–(4) в 31-CR2: dry-run старой (`2f7cc40`) и новой команды на китах bakery и retreat (старая называла сиротами живые фото события, правил проживания и рассылки, новая — только настоящую сироту), `preflight.py --slice`, докстринг, `exc_info`. Осталось: (5) перед включением задачи на сервере — `migration_state`: бизнес `ready` без схемы теперь блокирует уборку.
- **30-AB-review-medium** ✅ закрыто в стопке 31 (31a, 31b, 31c1, 31d; 2026-12-22) (ревью 30-ABR волн A и B стопки 30, 2026-12-18; HIGH закрыты в `10059da`): (1) `stop-guard._count` (`.claude/hooks/stop-guard.py:463-475`): ошибка `git rev-list` → `ahead=0` → «своди» без проверок — возвращать `None` и пункт «состояние ветки не определить (git)», fail-closed; (2) `_gather_stack` не смотрит код `git fetch` — при сбое сети проверки по старым `origin/*`; пункт «fetch не удался»; (3) `ci_state.runs_state` → `None` (нет `gh`/сети) не держит остановку молча — честная пометка «CI не узнать» в `problems`; `any(success)` по sha — брать `runs[0]` по `workflow=ci.yml`; (4) `agent-guard._worker_near` без `try` после `_decide_rest`: сбой чтения журнала теряет уже вынесенный отказ (`no_verify`/`wide`) — обернуть, `near=None`; (5) доводка над потолком: `cd docs/x && uv run python scripts/preflight.py --fast` / `npm run build:css` исполняет подложенное в `docs/` — требовать папку оболочки ровно корнем проекта (`agent-guard.py:856-893`); (6) тот же класс внешнего пикселя вне 29h: фото отзывов `photo` (`siteconfig.py:~4442`), картинка пункта меню `image` (`_menu_href`, `~4109`), `before_after` — подвести под `photo_url_ok`; (7) сканер записи ключей фото — только `views.py` и по имени функции: сменить подход (T-70) — замок по точкам записи `site_config` (`_studio_write`/`site_config =`/`save(update_fields=["site_config"])`) во всех `apps/**` с обязательным `guard_photo_urls`/`keep_photo_url` или строкой белого списка.
- **30-AB-review-low** ✅ закрыто в стопке 31 (31a, 31b, 31c1, 31c2; (10) — строка ops в `project-memory.md` §2) (то же ревью): (1) `ci_state.runs_state` без `if not sha: return None` — пустой sha даёт последние прогоны всего репозитория; (2) напоминание порога 150 теряется, если тот же вызов отклонён другим правилом — дописать в `permissionDecisionReason`; (3) `push-burst-guard.py:293` красным считает только `failure` — `timed_out`, `startup_failure` тоже; подсказка берёт `origin/<ветка>` без fetch; (4) `stop-guard._active_plan` берёт первую стопку «в работе»; (5) `main_contexts` читает журнал до трёх раз за вызов; (6) `heroes[]` при отказе подставляется адрес слайда того же места — при перестановке это фото соседа (пусто безопаснее); (7) guard черновика и шаблона сверяется со снимком начала запроса, не со строкой под `select_for_update`; (8) черновики `_draft`/сессии, записанные до деплоя, показываются в превью и «Teilen» без guard до следующего автосейва; (9) `_storage_origin` зовёт `default_storage.url` на каждый внешний адрес; сбой хранилища для владельца выглядит как «Ungültige URL.», число подавленных WARNING за окно не пишется; (10) при переходе медиа на S3 старые `/media/…` своего хоста начнут отклоняться при откате/шаблоне — строкой в ops; (11) слабые ассерты: `test_fb33_s30d_photo_writers.py` `p1 is None or …`, `b2` проходит без guard (блок снимает merge), тест сбоя удаления — любая запись с `exc_info`.
- **29h → стопка 30** (решение владельца 2026-12-18, закрытие стопки 29): проверка адреса фото при записи у прочих писателей — черновик `site_preview_draft`, обложки разделов `site_sections`/`hero_{key}`, `use_block_template`, восстановление версии, действия помощника — через `siteconfig.keep_photo_url` (одно правило с C-блоком и `hero_image`, 29g); вывод уже закрыт фильтром `css_url` (29g). Источники — `29-B-review-medium` (1) и `29-G-review` (1), (2) ниже; LOW `29-G-review` (3)–(6) и `29-B-review-low` (1) — тем же срезом по возможности.
- ✅ (1) частично — баннер/`hero_image` (29g `8067dc1`/`25a6f08`), остальное → **29h, стопка 30** **29-B-review-medium** (ревью волны B стопки 29, 2026-12-15): (1) другие писатели адреса фото мимо `photo_url_ok` — баннер/`hero_image` (`normalize_heroes` только `_s`; `_block_banner.html:30` выводит `url` в `style="background-image:url('…')"`: `&#x27;` в атрибуте декодируется в `'` — CSS-инъекция и тот же внешний пиксель, до диффа), черновик/автосейв (`item["data"]` как есть — видно в `shared-preview`), `use_block_template`, восстановление версии, действия помощника — провести через тот же помощник (security, django Q49).
- **29-B-review-low** (ревью волны B стопки 29, 2026-12-15, LOW): (1) любой путь своего хоста (`/u/<token>/`, выход) проходит как фото — GET от каждого посетителя; префиксы `MEDIA_URL`/`STATIC_URL`/`/medien/` закрыли бы (демо `/medien/demo.svg` учесть); (2) http-эндпоинт S3 (MinIO стенда) — свои загрузки C-блока отклоняются с ERROR: строка в ops `project-memory.md` §2; (3) у полей адреса фото `_cb_row.html:79,189` нет `maxlength="500"` (у кнопки есть); (4) версия кэша от времени: чаще раза в секунду между заведением и вытеснением ключа — возможен повтор `vN`; `RedisCache.incr` = `exists`+`INCR` — вытеснение между ними даёт v1; (5) `delete_stored_image` при отказе адреса может дать 500 на сбое хранилища, владельцу — «Ungültige URL.» вместо серверной причины; (6) `_storage_origin` — WARNING на каждый вызов без окна журнала; (7) `test_photo_patch_checks_the_url_through_the_one_helper` — по исходнику, не по поведению.
- **29-C-review-medium** (ревью волны C стопки 29, 2026-12-17): (1) ссылки на `cblock/` из своей структуры, `ContentPage`, `LegalDoc` и описаний на S3/CDN `media_registry` разрешает только по строке `MediaAsset` (её могут удалить в «Medien», `_register_asset` глотает сбой) — прогнать `_names_in` и по этим текстам (security, silent-failure); (2) гонка «библиотека → товар» в окне одного прогона: перед удалением перечитать `used_paths` схем из `assets[path]` (порог возраста 29-CR окно сузил, не закрыл); (3) решение 4 плана перечисляет `MediaAsset` среди ссылок, а строка реестра — не ссылка (неиспользуемое фото C-блока уходит из «Medien»): одна формулировка в плане §1.3 и в тесте `test_library_usage_keeps_file`.
- **30-C-review-medium** ✅ (1), (3) закрыты в стопке 31 (31e); **открыто (2) → `31g`** (ревью волны C стопки 30, 2026-12-18): (1) `_text_names` и `_photo_field_names` тянут все тексты/структуры/поля фото всех схем без отбора — фильтр в SQL `Cast(col, TextField())` + `__contains="cblock/"` (НЕ `__contains` по JSONField — это `@>`, отсеет ссылки и удалит файлы; замок на ссылку внутри JSON); `structure` читается дважды за сбор (`_block_image_refs` и `_text_names`), при втором сборе — четыре раза (database); (2) фото старше суток, выбранное из «Medien» в несохранённый черновик сессии (`site_preview_draft`), уборка не видит — после публикации битая картинка: свежая отметка использования у `MediaAsset` или решение владельца + строка в `pitfalls.md` (security, django — окно между вторым сбором и удалением тот же класс); (3) замки-тавтологии по исходнику `test_media_asset_rows_selected_by_folder` (часть `getsource`) и `test_content_page_and_legal_doc_read_only_text_columns` → поведенческие (`CaptureQueriesContext`); `test_content_page_read_failure_deletes_nothing` падает в `media_registry`, не в `_text_names` (изолированный замок добавлен в 30-CR).
- **30-C-review-low** ✅ закрыто в стопке 31 (31e, 31f); **открыто в (3): MinIO вживую не проверен** (2026-12-18): (1) превью кабинета `banners.safe_image_url` после отказа «Ungültige URL.» показывает набранный внешний адрес (только формат) — грузится лишь в браузере владельца, XSS нет; закрыть — превью только при `photo_url_ok` или для сохранённого; (2) `media_registry.ContentPage/LegalDoc` — `.only()` без курсора и с сортировкой `Meta.ordering` → `values_list(...).iterator()`; (3) `_listing` S3: нет тестов на несколько страниц и запись без `LastModified`; WARNING при `IsTruncated` без маркера (обрыв — в безопасную сторону); приватные `_normalize_name`/`connection.meta.client` сверены с `S3Storage.listdir` django-storages 1.14.6 (с `location` префикс тот же) — при обновлении пакета перепроверить — MinIO вживую не проверен (dry-run уборки на стенде MinIO — до перехода медиа на S3); (4) сбой одного `_delete` — команда и задача с кодом 0 (ERROR в журнал): поднимать в задаче при `delete_failed > 0`; (5) бизнес `pending`/`failed` с частично мигрированной схемой (`ProgrammingError`) читается только по `site_config` — шире после 30f; (6) `MediaAsset` с путём `cblock/…` и иным `folder` останется в «Medien» после удаления файла — на стенде `filter(path__startswith="cblock/").exclude(folder="cblock").count()` по схемам; (7) ветка `ValueError("url")` при возврате в «Seitenaufbau» (`banner_views.py:200`) без теста; (8) загрузка файла в `_raw` до проверки адреса — при отказе файл-сирота в `hero/` (уборка туда не смотрит).
- **29-C-review-low** (ревью волны C стопки 29, 2026-12-17, LOW): (1) `MediaAsset` по `path__startswith` без `text_pattern_ops` — добавить `folder=CBLOCK_FOLDER` (индекс); (2) `ContentPage`/`LegalDoc.objects.all()` в `used_paths` — `.only(...)`; (3) `SiteConfigSnapshot` без срока хранения — таблица растёт; (4) серверные курсоры `iterator()` при pgbouncer transaction — `DISABLE_SERVER_SIDE_CURSORS` (ops); (5) сбой самого `schema_exists` скрывает исходную ошибку в логе; замков на сбой чтения снимков и `schema_exists` нет; (6) `_url_to_path` молча пропускает `ValueError`; (7) задача без `dedupe_key` — ручной и плановый прогоны могут пересечься (безвредно); (8) `get_modified_time` на S3 — HEAD на каждый файл (можно брать `LastModified` из листинга); (9) сканер `css_url` ловит только `url('{{` — не `url('/x/{{`, `{% if %}`, `image-set(`, `<style>`; (10) цвета в `style` без фильтра (`_variant_picker.html:44`, `_catalog_filters.html:116`, `_catalog_quick_filters.html:44`, `_section_block.html:10`, `_base.html:52`) — источники нормализуются, защита в глубину — `css_color`; (11) `test_cblock_folder_constant_is_the_one_source` — по исходнику; (12) `site_config` разбирается дважды (`_names_in` и `_block_image_refs`); (13) beat — интервал, а не ночной `crontab`.
- **29-D-review-medium** (ревью волны D стопки 29, 2026-12-18): (1) `_countdown_script.html` читает reduced-motion один раз — reduce выключен на лету → старый тикер пишет «–», `_base.html` цифры: секунды мигают (django, silent-failure); правка в сегментном скрипте — 54 эталона, слово владельца; (2) светлый сайт + тёмная секция со своим `--sf-bg`: признака нет, `#5b6472` на тёмном ≈ 3:1 (a11y M1, вторая половина; первая — `section_inks` 29-DR); (3) `muted_ink_on` на средних светлых фонах (`#9ca3af`, `#f59e0b`) — `#5b6472` 2,3–2,8:1, нужен тёмный (a11y M2); (4) замки 29e текстовые (`js.count("try {")`) — поведение только стендом `scripts/fb33_s29d_stand.py`; (5) тёмный `card_bg` (Studio разрешает любой `#rrggbb`) не меняет основной текст карточек: заголовки `#111827` на `#1f2937` 1,21:1, цифры акцента 2,93:1 (стенд 29-DR, до 29f) — чернила карточки от `colors.ink_on(card_bg)`.
- **29-D-review-low** (ревью волны D стопки 29, 2026-12-18, LOW): (1) корзина: «нет имени» отвечает до `form_spec.missing` — ошибки вопросов вторым кругом; (2) `allowed` в `cart_view` и `err` в `_checkout_fields` — двойной расчёт; (3) кнопка паузы прячется с фокусом на ней → фокус на body; (4) печать: `[data-cd-nojs]` скрыт скриптом — на бумаге нет срока; (5) NaN в `data-countdown` — кнопка без отсчёта, без `console.warn`; (6) CSP: флаг включён, nonce некуда — тихо Report-Only без WARNING; `'strict-dynamic'` отключил бы хосты; дубль `script-src` получает nonce зря; (7) старые msgid «Zeitanzeige …» (замок 28 P0); (8) `cd_deadline` в кэше через Новый год; (9) чекбокс-вопрос с ошибкой — «Please confirm: …» вместо «Please fill in» (решение владельца).
- → **29h, стопка 30**: **29-G-review** (ревью security 29g `25a6f08`+`348c8c2`, 2026-12-18, CRITICAL/HIGH нет; стопка 30): MEDIUM (1) `site_sections` (`apps/core/views.py:4675`, `archetypes[key].hero_image`) пишет `hero_<key>` без `siteconfig.keep_photo_url` — внешний https-пиксель на витрине (`_archetype_cover.html:16`, `core/context.py:429`), XSS/CSS-выхода нет (`css_url`); (2) `site_preview_draft` (`views.py:4287`) кладёт `hero_image` в черновик без проверки — внешний адрес видят получатели share-ссылки (дополняет 29-B-review-medium (1)); LOW (3) свой путь `/…` любой — уходит на портал (`aggregator/tasks.py:245,1553`, `open_feed.py:214`, `structured.py:136` через `build_absolute_uri`) и разрешается от хоста портала — ограничить `MEDIA_URL`/`/medien/` (как 29-B-review-low (1)); (4) `%2f`/`%5c` в пути бакета проходят (`siteconfig.py:733`) — fail-closed отказ; (5) `site_home.html:354` поле `hero_image` без `maxlength="500"`, `placeholder="https://…"` вводит в заблуждение (внешний https отклоняется); (6) тест ветки S3 только подменой `_storage_origin` — сверить покрытие.
- ✅ (стопка 29, 29a `928ae91`, ревью `17b3773`) **T-68.5 — первой в очереди стопки 29** (решение владельца 2026-12-15, закрытие стопки 28): сессии-диспетчеры работают под потолком координатора 250 тыс., который снимает «продолжай» (T-47), а не под потолком рабочей сессии 180 тыс. (T-68) — диспетчер стопки 28 упирался в 180 тыс. как рабочая сессия. Перехватчик `agent-guard`/`stop-guard`: признак сессии-диспетчера → правило координатора; замок в тестах перехватчика.
- ✅ (стопка 29, 29d `d391d6b`, ревью `6df2147`; ops dry-run — `project-memory.md` §2) **28h-cblock-orphans** (`26d-review-low` (3), решение 6 плана стопки 28, 2026-12-15; **следующей стопкой**): файл фото C-блока, загруженный на канве в неопубликованный черновик, остаётся в `media/cblock/`, если черновик сбросили или блок удалили до публикации. Уборка сирот `media/cblock/` по ссылкам `site_config` и `_draft` (всех бизнесов; файл старше суток без ссылки — удалить, счёт в лог), командой и шагом beat; в 28h без кода.
- ✅ (1) (стопка 29, 29b `9df2f37`); (2) принято как допустимое **28-C-review-medium** (ревью волны C стопки 28, 2026-12-15): (1) патч фото товара (`apps/catalog/views.py:1041`) отдаёт ошибку проверки простым текстом (`HttpResponseBadRequest`), а `postPhoto` Студии ждёт JSON `{error}` — владелец видит общий текст вместо причины (формат файла); то же сверить у события/номера/услуги; (2) правило `url == url0` (28g) не отличает «не трогал» от «вернул исходный адрес вручную в той же вкладке» — при чужой замене фото победит свежий адрес (пограничный случай, допустимо).
- ✅ (1)–(7) (стопка 29: 29b (5), (7) `9df2f37`; 29c (1)–(4), (6) `a72745a`); (8) открыт — сайдбар под мораторием, отдельной стопкой «a11y кабинета» **28-C-review-low** (ревью волны C стопки 28, 2026-12-15): (1) `pagecache.bump_storefront_cache` — вытеснение ключа между `add` и `incr` даёт ValueError (лог есть, сброс пропущен); версия `sfver` без TTL после вытеснения снова идёт с 1 и может совпасть со старыми страницами `…:v1` (было и до 28h); (2) `pagecache._sf_version` глотает исключение без лога; (3) сигнал сброса кэша (`apps/tenants/apps.py:44`) — при сбое только WARNING без повтора; (4) INFO-лог «stale photo … kept fresh» без схемы и адресов старого/нового фото; (5) `_PHOTO_CBLOCKS` повторяет кортеж `("image", "image_text")` из `_patch` патча фото — второй список; (6) адрес фото C-блока без проверки схемы/хоста (`siteconfig.py:741,745`; внешний пиксель-трекер на витрине) и без потолка длины у `image` (`siteconfig.py:648`); (7) ошибка патча фото — `role=status` без связи с контролом (можно `role=alert`); (8) стенд `scripts/fb33_s28c_stand.py`: фоновые a11y Студии — поля `visual_bg_on_cb_*`/`visual_bg_cb_*` без подписи, контраст `#9ca3af` («Unsaved preview», «Free building blocks»), цели сайдбара < 44 (12 ✗, к волне C не относятся).
- ✅ (стопка 29, 29e `48a12ad`) **28b-a11y-low** (ревью a11y 28-A, LOW, 2026-12-14): (1) имя кнопки паузы «Zeitanzeige …» не называет, что это отсчёты акций — уточнить подпись (новый msgid); (2) пауза не переживает переход — `sessionStorage`; (3) после fetch-свопа листинга без отсчётов кнопка остаётся — прятать, если `[data-cd], [data-countdown]` нет; (4) при reduced-motion колонка «sec» сегментов остаётся с «–» — скрывать колонку; (5) смена `prefers-reduced-motion` на лету (`matchMedia change`) не подхватывается; (6) печать: кнопка паузы в `@media print` — скрыть.
- ✅ (1), (2), (4) (29e `48a12ad`), (5) (29f `18595ae`); (3), (6) не делаем (решение владельца 2026-12-15) **28b-review-low** (ревью django/security 28-A2, LOW, 2026-12-14): (1) reduced-motion — «1 days» без множественного числа (подписи `days/hrs/min` из `#sf-cd-labels`, нужен plural в JS); (2) срок `d.m. H:i` без года — для акции до следующего года неоднозначен; (3) кнопка паузы в начале `<main>` после первого тика — сдвиг вёрстки и далеко от чипа внизу; (4) на паузе истёкший отсчёт держит остаток до возобновления, правка `ends_at` в Студии на паузе не перерисуется; (5) сторож 28a обходит только литеральные include/extends — партиал вне `templates/storefront/`, выбранный Python (`buybox_selector`, `SECTION_TEMPLATES`), пропустит; (6) Mini App — `window.confirm` зависит от WebView (`Telegram.WebApp.showConfirm`).
- ✅ частично (стопка 28: контраст «✓ Verfügbar» и подпись сортировки `/aktionen/` — 28d; «← Zurück» 64×20 → `28-B-review-low` (5); ru «2 дней» → `28b-review-low` (1); шапка группы `promo_group/_header.html` — стенд 24a, стопка 29 `a44884b`, 776 ✓ 0 ✗) **28b-stand-finds** (стенды 28b сессий 28-A и 28-A2, 2026-12-14, вне среза; **волна B (28d/a11y)**): цель «← Zurück» 64×20 px на 390 (меньше 24×24, WCAG 2.5.8); контраст «✓ Verfügbar» (#059669 на белом 3.77 < 4.5) на детали акции — проверить в 28d (контраст слоем CSS); `select#id_listing_sort` на `/aktionen/` без подписи (390 js); ru «2 дней» — нет склонения единиц при reduced-motion; шапка группы `promo_group/_header.html` стендом не покрыта (у тенанта стенда нет страницы группы).
- ✅ (1)–(4) (стопка 29, 29f `4a1330b`, `903ea4b`, `8c55c47`, `f09db6f`); (5) исключение 2.5.8, оставлено **28-B-review-low** (ревью волны B стопки 28, 2026-12-15, LOW): (1) `_strip_unsafe_inline_script` не снимает `'unsafe-inline'` из `script-src-elem`/`-attr`, если их допишут в env; (2) замок nonce у `tg_start`/`owner_start` — по тексту, не рендером; (3) 28d: под тёмным `--sf-bg` карточки #5b6472 даёт ≈ 3:1 (был #9ca3af ≈ 6:1); `#047857` на `#e5e7eb` 4,43:1; (4) 28e: ветка «нет имени» теряет ответы своих вопросов; свои вопросы «Felder» (`q<N>`) без `aria-invalid`/связи с ошибкой (MEDIUM a11y — принято в roadmap); пустой обязательный e-mail получает текст «gültige E-Mail-Adresse»; рамка поля с ошибкой серая; ветка оффера `/o/<token>/` без связи поля и ошибки; (5) цель «← Back» 64×20 на детали акции — разметка в охраняемых `golden_fb31p3`, по 2.5.8 проходит исключением отступа; (6) MEDIUM 28c из `28a-review-rest` закрыт в `f2ac381`.
- ✅ (3) MEDIUM (стопка 28, 28c `f2ac381`: nonce у `tg_start`/`owner_start`); (1) LOW открыт **28a-review-rest** (ревью 28-A, сводка диспетчера, 2026-12-14): (1) LOW — подтверждение удаления данных konto без JS fail-open (как до среза; защита — POST+CSRF); при желании — серверный второй шаг DSGVO Art. 17; (2) LOW проверено, не дефект: кавычка в msgstr не ломает `data-confirm`/`data-pause` — `{% trans %}` экранирует вывод (`render_value_in_context`); (3) **MEDIUM → волна B (28c)**: `account/tg_start.html:16` и `account/owner_start.html:18` — голый инлайн-скрипт автоотправки входа на хосте бизнеса (`/tg/start/<token>/`, `/start/<token>/`); область флага блокирующей CSP задавать по признаку вьюхи/шаблона витрины либо дать им nonce + замок.
- ✅ **27c-checkout-500** (подписка — 34-BR; продвижение — 34-S) (ревью silent-failure 27-A2, MEDIUM, 2026-12-14): `StripeError` из подписки платформы (таймаут клиента, ответ без url) не ловят `billing/views.py` checkout/portal, `promotions/views.py:1288`, `aggregator/featuring.py:90` — владелец видит 500; нужно WARNING + `messages.error` + redirect. Было и до 27c (раньше — зависание без таймаута).
- **27d-dup-chain** (ревью security 27-A2, MEDIUM, 2026-12-14): повторная доставка задачи `cancel_event_tickets` даёт две цепочки проходов; возвраты не двоятся (блокировка + условный UPDATE), но сводка одна по `dedupe_key` — «manuell prüfen» второй цепочки владелец не увидит. Вариант: один замок цепочки на событие (Redis) или `manual` итоговой сводки из БД. Вместе с «вторым шансом» beat (страховочный проход по отменённым событиям с активными билетами — на случай SIGKILL воркера посреди прохода) — следующей стопкой.
- **27a–27d-low** (ревью 27-A2, LOW, 2026-12-14): (1) `ensure_stripe_customer` без ключа идемпотентности — два клика/таймаут дают лишнего Customer (было и до 27c); (2) `connect.py:389` `session["url"]` в checkout рассрочки — через `_val`; (3) `connect.py:446` WARNING «legacy plan, accepted» пишется и перед mismatch; (4) `billing/services.py` любой `InvalidRequestError` логируется как «partner coupon refused»; (5) доля в `IN_FLIGHT` (SEPA processing) — без письма владельцу; (6) `_offline_too_long` внутри `except` — сбой откатит `NO_ANSWER`; (7) 27d: падение прохода теряет счётчики самого прохода в сводке; JSON-сериализация kwargs с UUID через kombu не проверена замком; (8) `_touch` пишет `updated_at` через `update()` мимо писателя плана — отметить в карте.
- **27e-job-total-cap** (ревью security 27-B, MEDIUM, было до среза, 2026-12-14): итог сметы `qty ≤ 9999 × цена ≤ 1e6` до 1e10 на строку, а `Job.net/gross` — (10,2): переполнение — DataError (500) при корректных по отдельности полях; проверять итог против потолка поля до `set_lines` → `FORM_ERROR`.
- **27g/27k-low** (ревью 27-C, LOW, 2026-12-14): (1) ссылка причины блокера DSGVO на тред проверяет право, но не включён ли модуль inbox (выключен — переход на заглушку гейта); (2) `purge_notification_payloads` теряет счётчик стёртого по упавшей схеме (сбой логируется); (3) два ручных билета одного события с одинаковым префиксом в сводке неразличимы (решение 7-A, поиск найдёт оба); (4) обёртка `_log_checkout_error` в `orders/public_views.py` ради ленивого импорта billing.
- **27-ceiling-gh** (закрытие стопки 27, 2026-12-14): три рабочие сессии стопки (27-A, 27-B, 27-C) упёрлись в потолок T-68 (176–185 тыс.); 27-C над потолком не смогла взять номер CI-прогона — `gh api` закрыт. Предложение (задача T-68.x): в белый список над потолком `agent-guard` добавить только чтение `gh api "repos/{owner}/{repo}/actions/runs?…"` (GET, без `-X`/`-f`/`--input`), чтобы сессия после пуша могла отдать номер прогона диспетчеру.
- **27e/27f-low** (ревью 27-B, LOW, 2026-12-14): (1) `inventory/maengel.py:128` `resolve` — `except Exception: discount = 0` (вьюха уже даёт Decimal; другой вызывающий снова получит тихий 0) → `parse_amount` или проверка типа; (2) скидка рекламации не ограничена суммой позиции (было и до среза); (3) ошибка сметы не называет строку; (4) AST-сторож ловит только `replace(",", ".")`, не `Decimal(str(raw))`/`float(raw)` из формы; (5) мусорная ставка НДС — прежняя тихо, без лога (по плану — защита от подмены).
- ✅ (T-46.6, 2026-12-14: `queued_command` от человека засчитывается; слово в журнале — без отметки; ожидание слова — без пуша) **26-guard-word** (закрытие стопки 26, сессия 26-Z, 2026-12-14; предложение — следующая задача T-46.x): (1) слово владельца «эталоны меняй», присланное посреди хода рабочей сессии (26-C), перехватчик T-46 (`owner_word.py`) не засчитал — пришлось просить повторно; (2) коммит `GUARD_DIGEST` с `COORDINATOR_GUARD_OK=1` в 26-C2 отклонил классификатор авто-режима — понадобилось отдельное разрешение владельца; (3) перехватчик стопа требует промежуточный пуш, пока сессия ждёт слова владельца, — отсюда красный промежуточный прогон `85ce8ec` (эталоны тура ещё не пересняты). Нужны: слово посреди хода засчитывается, отметка в команде с ним — без второго согласия, ожидание слова — законная остановка без пуша.
- **26c-review-low** (ревью волны C, сессия 26-C2, 2026-12-14, MEDIUM/LOW вне среза): (1) KDS — итог действия («Bestellung X angenommen / fertig») не объявляется в `[data-kds-live]`, ответ 4xx/5xx действия без обратной связи (`htmx:responseError`), нет `hx-disabled-elt` против двойного нажатия (FSM гасит повтор, `IllegalTransition`); (2) `except IllegalTransition: pass` в `kitchen_action` без JS — редирект без сообщения; (3) поведение KDS-скрипта (фокус, live-строка, пропуск пустого поллинга) держат строковые замки и смок-стенд в scratchpad сессии — сценарий в `scripts/fb33_d2_kds_stand.py` (новый заказ поллингом → одна фраза; Annehmen → фокус по id; Fertig → `#kds-title`).
- ✅ (стопка 28, 28d `9766e2f`/`16c3b53`: слой контраста витрины, стенд 24a 576 ✓ 0 ✗) **26j-contrast-rest** (стопка 28, 28d; стенд 26j + ревью a11y 26-C2, 2026-12-14): стенд `fb33_s24a_stand.py` — 20 ✗ вне 26j: главная магазина «Wochenangebote» `text-[10px]` `#9ca3af` на белом 2,54:1; кейтеринг `text-gray-500` на кремовом 4,40:1; корзина «2» `#6b7280` на `#e5e7eb` 3,90:1; ревью a11y — `templates/storefront/_sellable_card.html` (длительность, дата, ночи, описание, `price_display`: `text-gray-400/500` на кремовом), `_header_icons.html:33` (`text-gray-400` подписи языка).
- ✅ (T-68.3, 2026-12-14: `_split_commands` режет вне кавычек) **T-68.2-segments-quotes** (ревью security T-68.2, LOW, 2026-12-14): `.claude/hooks/agent-guard.py::_segments` режет команду по `;`/`&&`/`|` без учёта кавычек — `;` внутри кавычек (сообщение коммита) дробит сегмент; ложный разбор сегментов (оценка LOW в повторе ревью §51). Резать по `_quote_state` (как `_executes`), когда дойдут руки.
- **T-46.6-low** (ревью T-46.6, LOW, 2026-12-14): `owner_word._dialog` принимает любой `toolUseResult` с `answers`+`questions`, не сверяя, что инструмент — AskUserQuestion (MCP-инструмент с таким ответом засчитался бы); слово «своди» с условием («своди, когда CI зелёный») регэксп не отличает; формы журнала (`queued_command`, пометки таймера) выведены из строк клиента — сверить на живом журнале при следующем слове посреди хода.
- **T-70-low** (ревью security T-70, LOW, 2026-12-14): (1) `git -C <проект> log | grep x` при папке оболочки вне проекта — ложный отказ (`-C` не ставит `here`); (2) относительный путь фильтра с симлинком наружу читается (`resolve` не делаем); (3) сбой `_launch` координатора пропускает — задумано (модель угроз `project-memory.md` §1).
- ✅ (T-70, 2026-12-14: оба пункта сделаны — фильтры только в проекте, `--no-index` — отказ; сбой над потолком — отказ) **T-68.3-low** (ревью security T-68.3, LOW, 2026-12-14): (1) фильтры и `git diff --no-index` над потолком читают любой файл (`cat /etc/passwd`, чужой `.git/config`) — исполнения нет, допущение; при желании — абсолютные пути вне проекта в аргументах фильтров и `--no-index` — отказ. (2) `agent-guard.main()` при исключении пропускает команду (`return 0`); над потолком (петля симлинков → `RuntimeError` в `resolve()`) правильнее отказ.
- ✅ (сверено планом стопки 27 §1.4, 2026-12-14: закрыт 26a `94b4ee2`, 26b `37d057f`) **25a-stripe-get-rest** (25a-stripe-get, 2026-12-14; ✅ часть «`.get` на ответах SDK» закрыта 25a — `connect._val`, сверено 2026-12-14 планом стопки 26 §1.4; остаток — срезы 26a/26b): ответы Stripe SDK вне вебхука читаются `.get` — держится только на shim dj-stripe (`djstripe/_stripe_compat.py`); уйдёт dj-stripe или shim — упадут: `apps/billing/connect.py:133` (`session.get("id")`), `:202` (`retrieve(...) or {}).get("status")`), `:357` (`pi.get("customer")`, `pi.get("payment_method")`). Перевести на `[...]`/`in` или `.to_dict()` (после свода стопки 25 — рядом с хелпером `connect._val` из 25a); `isinstance(..., dict)` на ответах SDK в `apps/` нет (сверено grep). Там же (ревью silent): `:133` пустой id → сессию нельзя истечь (`_remember_session`) без лога; `webhooks.py` `current_period_end` с API `2025-03-31.basil` живёт в `items.data[]` — при новой версии эндпоинта `subscription_ends_at` не обновится молча (сверить версию в Dashboard); план рассрочки без мандата (теперь с логом) — нет пути дозаполнения и уведомления владельца.
- ✅ (24o, 2026-12-13: сбой `git diff` — отказ с отметкой/словом владельца; cwd/`git -C`, `merge`/`cherry-pick` мимо `_COMMIT` — остаются) **T-61-guard-rest** (ревью T-61, MEDIUM/LOW, было до T-61): перехватчик `.claude/hooks/guard-digest.py` — сбой `git diff` (нет HEAD, вне репозитория) даёт пустой дифф и пропуск (задумано «сбой не блокирует»; решить, отказывать ли); pathspec `*.py` и репозиторий берутся от cwd перехватчика, а не от `git -C X`/`cd X &&` команды; `git merge` с автокоммитом, `cherry-pick`, `rebase`, `commit-tree` мимо `_COMMIT`; два файла с отпечатком, взятым с разных сторон слияния, — ложный отказ. Предохранитель для честного исполнителя, не защита от злоумышленника.
- ✅ (24o, 2026-12-13: полный preflight исполнителю — база `origin/main` или `origin/claude/…`, иначе отказ `agent-guard`) **T-66-preflight-base** (ревью T-66, LOW): полный `preflight.py` исполнителю `agent-guard` пропускает с любыми аргументами — `--base <старый коммит>` или `PREFLIGHT_BASE=…` раздувают набор почти до всех приложений (тот широкий прогон, что съел 254/325 тыс. в 20d и 21-1). Решение владельца: пускать `--base` только с `--slice` или ограничить базу веткой стопки/`origin/main`.

- ✅ **S23w-type-screen-standard** (закрыто PT-5.1, 2026-12-13, вариант B) (ревью 23w MEDIUM-2, решение владельца 2026-12-11 «тип хранит Standard»): экран «Aktionstypen» (`promotions/views.py::_promo_type_rows`, пикер `tenant/_cardform_picker.html`) у типа с `card: standard` не отмечает ни одной плитки и не подписывает сводку — значение переживает сохранение (скрытое поле шлёт его как есть, замок `test_type_screen_save_keeps_standard_and_reset_drops_it`); своя плитка «Standard» рядом с «как на сайте» — на утверждение владельцу (канвас).
- ✅ **S23w-type-screen-word** (закрыто PT-5.1, 2026-12-13, вариант B) (ревью 23w, database MEDIUM-1): на экране «Aktionstypen» плитка «Standard» = `""` (как в Design), в окне блока «Standard» = базовая форма — одно слово, два смысла; разделить как в окне («Wie im Design (X)» + «Standard»), канвас владельцу.
- **PT51-type-screen-leave** (a11y MEDIUM-3, ревью PT-5.1): ссылки «im Design ändern» и «Im Seitenaufbau bearbeiten» стоят внутри формы всех типов и уводят со страницы без предупреждения о несохранённых правках — оговорка «Erst speichern» или `beforeunload` при изменённой форме; решение владельца.
- **PT51-cardform-picker-a11y** (a11y LOW-3/LOW-4, ревью PT-5.1): общий `tenant/_cardform_picker.html` — плитки с `aria-pressed` вместо радиогруппы со стрелками, без JS выбор недоступен, у `.cf-tile` нет своего `:focus-visible`; задевает экран Design — отдельной задачей.
- **PT51-type-screen-own-note** (django LOW-5, ревью PT-5.1): у типа со своей формой строка «Wie im Design: X» показывается как есть; в окне блока к ней добавляется «Eigene Einstellung …» — по желанию владельца.
- **S23w-was-nojs** (решение владельца 2026-12-11, вопрос 23w №3): на «Was zeigen» без JS набранное теряется при переходе — подсказка оставлена, чинить отдельным срезом.
- ✅ (24p, 2026-12-13: `conftest.pytest_configure` — выход до первого теста) **S23c-regen-mo** (журнал 23c, LOW): пересъёмка эталонов (`FB33_M32_REGEN`, `FB33_M33_REGEN`, `FB33_M3_REGEN` и соседи) не проверяет свежесть `.mo` — без `msgfmt` эталоны de молча получают английские msgid; замок «REGEN только при `.mo` новее `.po`» в общем conftest.
- ✅ 2026-12-12 · срез 23v · **S23k-legal-note** — «Hinweis» поднят над «Subtotal», подсказка окна «erscheint über der Zwischensumme – keine Preis- oder Pflichtangaben»; готовый вид владелец покажет юристу. Было: (ревью 23k, security M1 — решение владельца/юриста): «Hinweis» итога стоит между «inkl. MwSt.» и кнопкой § 312j и набран заметнее строки PAngV; бизнес может написать «zzgl. MwSt.»/«unverbindlich». Варианты: поднять над «Subtotal»; набирать не заметнее PAngV; подсказка в окне «keine Preis- oder Pflichtangaben» (новый msgid).
- ✅ (24-C `1ab7b99`, слово владельца 2026-12-13) **24e-guarded** (preflight 24-A, 2026-12-13): в корзине «+ Add more» (24 px, цвет `var(--accent)` — на светлом акценте < 4,5:1; надо `min-h-[44px]` и `--accent-text`) и 🛒 пустой корзины без `aria-hidden` — обе строки в охраняемых эталонах `golden_fb31p5/cart-upsell-on|off.html` (`GUARD_DIGEST`); делать по слову владельца «эталоны меняй» вместе с 24d-required-mark.
- ✅ (24-C `1ab7b99`, слово владельца 2026-12-13) **24d-required-mark** (сверка 24d, 2026-12-13): у брони события имя `required` и у листа ожидания e-mail `required` без «*» (`_required_mark.html`, правило 22f) — правка меняет 19 охраняемых эталонов `golden_fb31p5` (`GUARD_DIGEST`); делать по слову владельца «эталоны меняй».
- **24C-review-rest** (ревью волны C стопки 24, 2026-12-13, MEDIUM/LOW): (1) замок FAQ-ссылок через `object_faq.panel` с 9+ ссылками (сейчас `_render` теста собирает словарь сам); (2) `guard-digest`: cwd для git из payload, коммит в чужой репозиторий/без HEAD — не отказ; (3) `agent-guard`: база подстановкой (`$(git merge-base …)`) — отказ, сказать «литералом» в `EXECUTOR_RUNS`; (4) `stale_mo` по mtime — после checkout ложная остановка пересъёмки (безопасная сторона).
- **24B-review-rest** (ревью волны B стопки 24, 2026-12-13, всё давнее, не регрессии): (1) патч фото ищет блок только в опубликованном — image-блок, который есть лишь в черновике, получает 404, а клиент (`site_home.html` `if (!r.ok) { status = "" }`) глотает 404/400 без текста — искать и в черновике, ошибку тостом; (2) `sitetemplates._apply_bundle_axes` сортирует `sections` без `realign_block_overlays(new_sections=…)` — переводы C-блоков главной садятся на чужие; (3) сброс кэша витрины в `post_save` до коммита `atomic` — окно старого кэша (`transaction.on_commit`); (4) Save старой вкладки после патча фото возвращает старое фото (`sections[].data.url` из формы); (5) KDS: после «Ready» фокус теряется, новые заказы читалке не объявляются, `hx-post` без `action`; (6) кнопка видимости плашки Студии — статичное имя без `aria-pressed`; (7) `context.py` — неиспользуемые `_INK_DARK`/`_INK_LIGHT`.
- **24A-stand-contrast** (стенд `scripts/fb33_s24a_stand.py`, 2026-12-13, давнее; сверено 2026-12-14: отдельного поля `q` у туров нет — это поле шапки `_header_icons.html:13`, срез 26j): `text-gray-500` на кремовых фонах Look (`#f6f2e7`, `#f2f5f0`) — 4,3–4,4:1 (деталь и листинг тура, отзывы кейтеринга); `text-gray-400` цен/подписей на главной магазина (2,5:1); поле поиска туров `q` только с placeholder.
- 🟡 (24e, 2026-12-13: `cart_summary_op` отмечает обрезку `cap_note`; остальное в строке — открыто) **S23k-low** (ревью 23k, LOW): обрезка немецкого текста в `site_schema.cart_summary_op` без `cap_note` (как у `title_op`); `apply()` корзины переписывает итог в `aria-live` при загрузке — писать только при изменении; «Versandkosten (Link)» в окне и без доставки; `<ul>` закрытых строк `_bw_pinned.html` без `aria-labelledby`; `break-words` у заголовка/подсказки итога; `h2` итога — первым в карточке `aside`; подсказка у «Überschrift»; потолки окна в `block_window.py` — по `detail_parts.is_cart_summary(host, …)`, а не по имени ref; пустой перевод `csum` — «—» в `lang="de"` (`block_i18n._empty_text`); комментарий `legal_buttons.py:107` про msgid «Versandkosten»; замки XSS текстов итога, `f_tr_*` без своих полей, `delete`/`move` по `summary`, «Abbrechen» с `csum`; один перечень служебных полей окна (`site_schema.WINDOW_SERVICE_FIELDS` и кортежи с `sprache` в `site_schema_views.py`, `faq_content.py`, снятие `scope` в `aufbau_draft.op`); замок `localize` в `test_fb33_s23k` — по поведению, а не по `co_varnames`.
- 🟡 (24e, 2026-12-13: серые 400/300 → 500, цели ≥ 44 px, эмодзи `aria-hidden`, подпись поля кода; **остаток** — шаги воронки `_funnel_steps.html` (`text-gray-400`, номер 3,9:1 на `bg-gray-200`) — в охраняемых эталонах fb31p5; перевод `cart_title`/`cart_note`/`cart_upsell_title` во вьюхе) **S23k-cart-a11y-old** (ревью 23k, вне среза): в `cart.html` `text-gray-400` (35, 37, 54, шаги воронки), ✕ `text-gray-300`; цели < 44 px (✕, «Remove», «Apply», «Add more»); нескрытые эмодзи 🪑🍔📍🛒; `cart_title`/`cart_note`/`cart_upsell_title` во вьюхе корзины не переводятся (брать из `localize`).
- ✅ (24g, 2026-12-13: подпись из «+ Block», иначе «Block» — решение владельца 4) **S23a-bar-label** (ревью 23a, django MEDIUM, класс давний): плашка действий Студии (`site_home.html` `syncBar`) без `.blk-edit[data-key]`/`[data-cb-title]` показывает технический ключ (`product_reviews`, `items`, `summary`) — подпись брать из реестра разделов (`detail_sections`) через JSON страницы Студии. Не в 23a: правка JS Студии и данных страницы вне контракта среза.
- **S23a-low** (ревью 23a, LOW): (1) пустая обёртка `product_trust`, когда фактов нет (`product_detail.html:113`) — «Vorschau» прокручивает к пустому месту; якорь внутрь `_trust_strip.html` нельзя — партиал общий для всех деталей; (2) подтверждения брони/номера/события/билета (`booking_`, `stay_`, `event_confirmation.html`, `confirmation.html`) без якоря `summary` — «Vorschau» и Студия читают `confirmation_preview.html`, где он есть; (3) замок рендерит не все разделы товара (`info`, `sizes`, `trust`, `anprobe`, `waitlist`, `instore`, `question`, `related`, `recent`) и не рендерит `confirmation_preview` — сейчас покрыто сканом шаблонов без комментариев; (4) попап настроек детали в Студии теперь открывается только кликом по buy-box (отзывы/вкладки ведут ⚙ в свою строку) — показать владельцу на чекпоинте; (5) стенд `e2e-runner` якорей «Vorschau» и клика Студии по вложенным якорям не гонялся.
- **S23o3-category-n1** (ревью 23o3, database MEDIUM, давний дефект): `category_pages` не передаёт объект в `SubPage.obj`/`_row(obj=)` (`site_schema.py:3099-3101`, `aufbau_draft.py:2240`), `_is_host_object` знает только `text` — запрос на строку категории в списке страниц.
- ✅ (24m, 2026-12-13: сверено — подписи R8 живы у отката битой своей структуры и legacy `seite:`, оставлены; комментарии по коду) **S23o3-dead-r8** (ревью 23o3 круг 2, LOW): после 18c-3 подписи разделов R8 (`site_schema._mark_sections`, `:4078-4094`), их msgid и ветка `detail_parts.object_edit_rows` в `site_schema.load_items` нужны только откату битого кандидата и legacy `seite:` со старым хостом — снять мёртвое отдельным срезом.
- ✅ (24m, 2026-12-13) **S23o3-window-parts-comments** (ревью 23o3, django MEDIUM-3): устаревшие комментарии `window_parts.py:515`, `:953` (про подписи R8 в состоянии A) — поправить в срезе 23e (файл за 23e, в 23o3 не трогали).
- **S23o4-names-format** (ревью 23o4, django LOW-2): строчный вывод имён в `_schema_reset_text.html` повторяет правила `object_structure.names_text` («„“», «, », хвост) — второй источник формата; замка «рендер строкой == `text`» нет. Свести (например, имена-строкой рендерить из одного помощника).
- **S23o4-quotes-name-lang** (ревью 23o4, a11y LOW, давнее): кавычки „“ имён зашиты для всех языков кабинета (`_schema_reset_text.html`, `names_text`); имя объекта в первой фразе (`#schema-reset-desc`) без `lang`, тогда как в крошках `schema_reset.html` — с ним; блок без `menu_label` показывает технический ключ (`_block_title`).
- ✅ (24c, 2026-12-13: фон без запасного цвета под правилом DL-5, подписи — чернилами акцента, ссылка/кнопка — `--accent-text` = `colors.readable_on_white`) **S23n-band-accent-contrast** (ревью 23n, a11y MEDIUM, давнее): полоса заявки `_anfrage.html:12` — `style="background: var(--accent, #4f46e5);"` с запасным цветом не ловится правилом DL-5 `_base.html:114` (`[style*="background: var(--accent)"]`), заголовок и подписи жёстко белые; текст ссылки и кнопки `color: var(--accent)` на белом — на светлом акценте (лайм, янтарь) ≈ 1,2–1,6:1. Свести: убрать запасной цвет или расширить селектор DL-5, `--accent-text` через `apps/core/colors.py:readable_on_white`; пересъёмка эталонов полосы (`golden_fb33m2i*/band-*`).
- ✅ (24c, 2026-12-13) **S23n-band-submit** (ревью 23n, a11y LOW): кнопка submit слим-полосы `_anfrage.html:44` ≈ 40 px и без своего фокуса — дать классы ссылки полосы (`min-h-[44px]`, двойное кольцо фокуса); меняет эталоны полосы.
- **S23o3-own-copy-refusal** (ревью 23o3 круг 2, LOW): отказ несимметричен — битый кандидат в A мягко откатывается на R8, а битая своя копия (`ValueError` в `aufbau_draft._body_items`) даёт 500 на GET (закреплено `test_own_copy_screen_is_not_caught`); по замыслу, пересмотреть вместе с честной ошибкой экрана.
- **S23o3-own-code-tenant** (ревью 23o3, заметка): `aufbau_draft.is_own_code` (`:245`) зовёт `object_structure.text_host` без `tenant` — передавать явно, как `text_reads_old_host`.
- **S23o3-promo-own-saved** (ревью 23o3, заметка): у акций (`promo:`) `own_saved` объекта не находит — `detail_parts.object_kind` не знает `promo`; экран A акции идёт прежним путём.
- ✅ (24n, 2026-12-13: `list_blocks._good_card`) **S23x-broken-card-scope** (ревью 23x, LOW ×2): `type_scope_kind` (`apps/core/list_blocks.py`) считает своей осью любую непустую `card`, включая битую, — окно блока предлагает «Den ganzen Typ», а Save типу ничего не отдаёт, лишь снимает мусор у блока; то же у копий (`apply_type_scope_copies` снимает сырые оси, отдаёт канонические). Вреда данным нет (битые значения и так не рисуются); при случае — одно условие «годная ось» для `type_scope_kind` и `_scope_items`.
- **S23w-liste-aendern** (решение владельца 2026-12-11, вопрос 23w №4): вид «Liste» у товаров главной и «ändern» у типа акции из макета S23Wie — вне 23w.
- ✅ частично (24n, 2026-12-13: `next()` с запасным значением; сентинел `card` в `resolve_section` — сверено, оставлен; стенд s21f и `_tab_key` — остаются) **S23w-low** (ревью 23w круг 2): `block_card.py:158` `next(...)` без значения по умолчанию; `resolve_section()["card"]` отдаёт сентинел сырым (`list_blocks.py:1032`); стенд `fb33_s21f_stand.py:23` меряет сетку «Ansicht» вместо «Karte»; `block_window._tab_key` зовётся извне (сделать публичным).
- **26b-mandate-tails** (ревью 26-A, LOW, 2026-12-14): (1) `apps/billing/webhooks.py::_period_end` — `int()` на мусорном `current_period_end` даёт 500 вебхука (Stripe повторит; данные Stripe, не пользователя) — разбор с WARNING; (2) вебхук `customer.subscription.updated` со статусом `past_due` и пустым `subscription_ends_at` — без WARNING; (3) продукт: владелец узнаёт о нехватке мандата рассрочки только в день второй доли (проход `charge_due_installments`) — проверять мандат при создании плана (вебхук) и писать сразу; (4) план без первой доли (`sequence=1` нет) — проход каждый день пишет WARNING `marked=False`, отметки нет (не встречается: `create_plan` создаёт долю 1 всегда); (5) проверочный круг: «вечные» повторы (intent ещё не `succeeded`, отозванный доступ, сломанный шаблон письма) тратят потолок `MANDATE_CALLS_MAX` каждый проход — при ≥ 20 таких планах в бизнесе здоровые не дочитываются (сейчас — ERROR в логе); счётчик попыток на первой доле или такие планы в конец очереди; (6) `connect.mandate_from_payment_intent` не сверяет `metadata.tenant_schema`/`kind` — граница сейчас connect-аккаунт; общий `connect_id` у двух бизнесов её снимет.
- **26c-portal-rule** (ревью 26-A, LOW): `apps/aggregator/tasks.py:565` (`starts_at < now`) — отдельное правило «прошло» портала вне замка 26c (`test_fb33_s26c_one_rule.py`); свести к `events.services.has_started`/`not_over_q` или внести в белый список с причиной.
- ✅ (стопка 28, 28g `d3752f0`, правки ревью 28-C `a44e3b7`) **26d-stale-tab-photo** (стопка 28, 28g; 24B (4), разведка волны B, 2026-12-14): Save Студии из ЧУЖОЙ устаревшей вкладки (открыта до патча фото на канве другой вкладкой) пишет старый `cb_<pk>_url` формы и откатывает фото — `site_schema.structure_hash` фото не включает («тексты, фото и стили в него не входят»), `stale_tab`/`keep_data` его не ловят. Не латать JS: отдельный срез с ревью черновика — отпечаток данных C-блоков (url) в сверке Save или серверный «url из свежей строки, если форма несёт прежний». Своя вкладка синхронизирует поле по ответу (`postPhoto`).
- ✅ (стопка 28, 28h `785589b`: (1), (2), (4)–(6); (3) → `28h-cblock-orphans`) **26d-review-low** (стопка 28, 28h; ревью волны B, LOW, 2026-12-14): (1) патч фото: 400 «missing pk/image» — английская техстрока к пользователю, 404 «bitte erneut versuchen» вводит в заблуждение (нужна фраза «Block nicht mehr vorhanden — Seite neu laden», новый msgid); (2) `dict(sess)` — мелкая копия, `_patch` меняет вложенные секции до `atomic` (deepcopy); (3) файл-сирота при устаревшем/неопубликованном черновике; (4) `pagecache.bump_storefront_cache` — get+set не атомарно (`cache.incr`); (5) полный `save()` Tenant без `update_fields` кэш витрины не сбрасывает — сверить писателей `codemap.py --field site_config`; (6) `aria-pressed="true"` в разметке до первого `syncBar` (безвредно, плашка скрыта).
- ✅ (26c `c8b4353`, сверено планом стопки 27 §1.4) **21i-one-rule** (ревью 21i, MEDIUM): «событие прошло» решают двумя способами — `events.services.is_over` (бронь, лист ожидания, `ticket_pay`, `notify_event_waitlist`) и сравнение по `starts_at`: `apps/core/balance_pay.py:51-57` (`_not_past`), `apps/events/tasks.py:132`, `apps/events/participants.py:54`, `apps/events/services.py` (перенос, ~753), `apps/events/views.py:1245,1279`, `apps/events/listing.py:164-172`. Свести к одному правилу (по каждому месту решить: конец или начало); пока список — в `docs/codemap-deals-money.md` п.21.
- ✅ (FB-33 26k, 2026-12-14: покрыто middleware — правило маршрута `site-banner-delete`/`site-banner-new` `_r(WE, WE)` закрывает и GET; второй рубеж `@perm_required("website.edit")` на вьюхах, замок `apps/core/tests/test_fb33_s26_waveC.py`) **S18-M6b1b-banner-get** (ревью security M6b1b, LOW): экран удаления баннера (`apps/core/banner_views.py::banner_delete`, GET) — только `login_required`, а `banners.places()` теперь показывает и места своих структур; повесить на GET право `website.view`, как у формы.
- **S18-M6b1b-lang-partial** (ревью a11y M6b1b, LOW; было с M6b1a): `siteui._untranslated_ids` считает блок копии переведённым, если переведено хоть одно поле — немецкие поля такого блока без `lang="de"`; сравнивать по полям.
- **S18-M6b1b-listing-defer** (замер §6.4 M6b1b): листинг каталога без `defer("structure")` — пересмотреть замером на стенде 18c (риск `StructureDeferred` в общих путях карточек).
- **S18-M6b1b-born-tenant** (ревью silent-failure M6b1b, LOW): обвязка «born» (`conftest._born_tenant`) проверяет копию со всеми языками и модулями — мягче боевой проверки.

- **FB-33 M3-2 (решение владельца 2026-11-20):** без скриптов переход по вкладке окна блока — обычная
  ссылка `?tab=`, набранный, но не отправленный текст теряется. Принято; решить в M3-5a
  (автосохранение при уходе со вкладки или предупреждение «Änderungen nicht gespeichert»).
- **FB-33 — отложено (по классам; M7-0, 2026-11-24).** Один список вместо блоков «FB-33 стопка N — отложено»
  стопок 1 (2026-11-20) … 12 и передач `fb33-next` §5-old/§5-old2/§5-old3/§5. Статусы и доказательства (file:line,
  коммит) — сверка `docs/audit/fb33-2026-11-24/roadmap-stacks-2-7.md` (номера `1.x`…`6.x`) и
  `roadmap-stacks-8-12.md` (`8.x`…`12.x`, `F*`, `G*`, `H*`, `I*`); `7.x` — бывшие строки стопки 7 (в сверку не
  входили), `S13-*` — новые строки плана `fb33-stack13-plan-2026-11-24.md`. Знаки: ⏳ открыто · ❓ чтением не
  проверить (стенд, сервер, владелец) · 🔁 дубль (номер дописан к основной строке) · «→ ст.13 Dn» — берёт стопка 13
  (✅ ставит координатор после свода). Новое отложенное — строкой в свой класс, не новым блоком стопки.
  - **Решение владельца:**
    - ⏳ ст.4 · 4.8 — M4: «Speichern und öffnen» у ⚙ Студии при несохранённых правках (отложено владельцем 2026-11-21).
    - ✅ (ст.16, 2026-11-27) ст.4 · 4.13 — подпись «Grundtext» → «Ausgangstext»? (`project-memory.md`, стопка 4). — сделано T5: «Deutsch (Ausgangstext)».
    - ✅ ст.5 · 5.2 — M3-7: `allow-scripts` в кадре «Vorschau» (`aufbau_preview.js:140`; рекомендация — без скриптов). — сделано: allow-scripts в кадре «Vorschau» — static/js/aufbau_preview.js (sandbox="allow-same-origin"); замок test_fb33_m37_preview.py::test_frame_sandbox_has_no_scripts_forms_or_top_navigation.
    - ❓ ст.6 · 6.4 — C5: строка про столик у любого бизнеса с `orders` — печатал ли владелец QR.
    - ⏳ ст.6 · 6.6 — M2i-7b: остальные онлайн-оплаты (запись, билеты, Mehrfachkarte, сертификат, доплата остатка, номера) требуют e-mail до оплаты и не берут адрес из вебхука (`booking/public_views.py:257-263`; перенос `orders.payments._adopt_payer_email` в core при втором потребителе).
    - ⏳ ст.6 · 6.7 — M2i-7: принятый риск — письма на непроверенный адрес из Stripe и «старейший клиент» по e-mail; задача «адрес не подтверждён».
    - ⏳ ст.3 · 3.1 — M3-4b: путаница «Kompakt mit Foto» (форма, `card_forms.py:34`) и «Kompakte Zeilen» (вид, `siteconfig.py:4807`).
    - ⏳ ст.3 · 3.2 (🔁 2.2) — форма карточки «Nur Text» (строка без фото): рендер-шаблон + LAY-4 замки, макет за владельцем.
    - ❓ ст.3 · 3.17 — подтвердить текст плашки «Kaufen».
    - ⏳ ст.1 · 1.7 — M3-3 (M0-9): новые виды Team «Raster/Karussell/Liste», Galerie «Mosaik/Karussell», «Fotos zeigen», «Abstand».
    - ⏳ ст.8 · 8.2 — M5a: заголовок «Beliebt» у набора «Hauptmenü» на любой странице (`_block_quick_links.html:2`).
    - ⏳ ст.8 · 8.7 — M2i-6: владелец, сбросивший все поля, при смене типа получит пресет снова (`anfrage_presets.py:108-109`).
    - ⏳ ст.8 · 8.10 (🔁 9.2) — контраст неактивной точки слайдера / обложки `bg-white/50` (~1,5:1) — меняет вид.
    - ⏳ ст.8 · 8.11 — серые ссылки подвала `text-gray-400` (`_base.html:400`) — меняет вид.
    - ✅ ст.10 · 10.1 — M5b-2: «in ★ bearbeiten» ≠ доступному имени (2.5.3; `page_window.py:105-110`) — принятый остаток по V4. — закрыто без кода (стопка 22 §11 №6, 2026-12-08).
    - ❓ ст.10 · 10.2 — M5b-2: с JS «Übernehmen» формы заголовка на «Seite» остаётся видимой.
    - ⏳ ст.11 · 11.3 — M5c: новый блок получает `CBLOCK_DEMO_DATA` (`siteconfig.py:1232`).
    - ⏳ ст.12 · 12.2 — M5d-4a: «In der Anprobe zurücklegen» — ключ `site_config["anprobe"]` без экрана в кабинете (→ M5d-7).
    - ❓ ст.12 · 12.7 — en «%(all)s wird dieser Block nicht gezeigt.» — вычитать носителем.
    - ❓ ст.12 · 12.8 — переводы tr/uk стопки 12 — без носителя.
    - ⏳ ст.7 · 7.9 — M2i-7.1: брошенные онлайн-заказы С e-mail висят бессрочно (одно напоминание) — отменять ли через 72 ч после напоминания.
    - ⏳ ст.7 · 7.10 (🔁 F18) — M2i-7.1: лимит пересоздания неоплаченных заказов (удержание товара серией брошенных).
    - ⏳ ст.7 · 7.15 — M2i-7.1: повтор возврата покрывает и «владелец отменил оплаченный заказ, Stripe отказал» — сообщить владельцу как улучшение.
    - ⏳ S13-D5-event-cancel — сводка владельцу «Veranstaltung abgesagt» (`events/services.py:607`, ключ `event-cancel:…:owner`) несёт коды билетов клиентов; по Art. 17 не стирается (`crm.dsgvo.OWNER_MAIL_EXEMPT`, ревью §10.6) — стирать ли и её (тогда коды билетов клиента — в префиксы).
  - **Код-редактор:**
    - ✅ ст.18 · M6c2b-1 — ★ настройки на странице объекта: писатель `_own_setting_op` готов, `site_schema.setting_codes`/`row_settings` для кода объекта отдают `[]` (замки `test_fb29_object_blocks.py::test_object_page_has_no_type_settings`, `test_tour_object_blocks…`; `settings_groups`/`related_view` читают тип, а не копию) — M6c3/M6c4 с переписью этих замков. — сделано: ★ настройки на странице объекта (setting_codes/row_settings отдавали []) — apps/core/site_schema.py::_own_setting_codes / row_settings (M6c3/M6c4).
    - ⏳ ст.18 · M6c2b-2 — `object_structure.write`: перепроверка `_type_active` под блокировкой (LOW, гонка «модуль выключен между разбором и записью»); откат — краснит `test_fb33_m6a2_writer.py` (пишут событие при выключенном events).
    - ⏳ ст.18 · M6c2b-3 — семантика «сброс → набран перевод → Speichern» пишет копию (первая правка, решение 9), а не сброс; §7.3 буквой говорит `write(None)` — сверить на обходе владельца.
    - ⏳ ст.18 · M6c2b-4 — `code_for_path` без пользователя (`_page_path` «von», `window_links`) не фильтрует неактивные объекты по `may_view` (sec L-4).
    - ✅ (ст.16, 2026-11-27) ст.4 · 4.1a — M3-5c: переводы USP (полоса доверия) в окне (`_bw_usp.html`; `block_i18n.py` usp не знает). — сделано T1a (вид `usp` в `block_i18n`), «Übersetzen» — T3b.
    - ✅ (ст.16, 2026-11-27) ст.4 · 4.1b — M3-5c: переводы SEO страницы в окне (`_bw_seo.html`). — сделано T1b (вид `seo`, `page_seo(locale=)`), «Übersetzen» — T3b.
    - ✅ (ст.16, 2026-11-27) ст.4 · 4.2 — «Deutsch (Grundtext)» и язык бизнеса первым во вкладке «Felder» (`block_i18n.py:787`; в `form_spec.py` нет). — сделано T2 (`i18n_input.window_langs`).
    - ✅ (ст.16, 2026-11-27) ст.4 · 4.5 — «🌐 Übersetzen» для «Texte» и свой `id` вместо единственного `id="i18n-ai-note"` (`_bw_formfields_ai.html:2,4`). — сделано T3 (id блока языков по `ns`).
    - ✅ (ст.16, 2026-11-27) ст.4 · 4.6 — M2i-5c: перевод формы заявки частями (> 60 текстов / 6000 знаков — `i18n_translate.py:36,38,155`). — сделано T4 (части по потолкам сервера одним нажатием).
    - ✅ ст.4 · 4.11 (🔁 F29) — «Auf der Seite bearbeiten» ведёт на образец типа, а не на объект (`site_schema_views.py:696-699`). — сделано: «Auf der Seite bearbeiten» вело на образец типа — apps/core/site_schema_views.py (E1: `von` → preview_url объекта).
    - ✅ ст.4 · 4.12 (🔁 F29) — «Seitenaufbau öffnen» у баннера не на главной — голый экран (`_cb_row.html:196`). — сделано: «Seitenaufbau öffnen» у баннера не на главной — голый экран — apps/core/views.py (E2, ст.14); замок apps/core/tests/test_fb33_e2_studio_links.py.
    - ✅ ст.5 · 5.10 (🔁 F28) — M4b: ссылка «Liste» блока страницы (не главной) на окно (`_cb_row.html:154-155`). — сделано: Ссылка «Liste» блока страницы (не главной) на окно — apps/core/views.py (E2, ст.14); test_fb33_e2_studio_links.py.
    - ✅ (ст.23 P0, 2026-12-10) ст.6 · 6.17a — ~80 видов блоков без окна: остаток вне M5d — главная, листинги, категории (`scripts/fb33_m5d_inventory.py`). — закрыто числом перепрогона: 3 вида без окна / 86 с окном, строк 15 / 910, пропущено 0 (`docs/fb33-m5d-inventory-2026-11-23.md`).
    - ⏳ (ст.23 P0, перепрогон 6.17a) 23-promo-window — блоки акций стопки 21 `promo_ending` / `promo_featured` / `promo_upcoming` на главной без окна (по 5 строк на 5 китах).
    - ⏳ (ст.23 P0, перепрогон 6.17a) 23-textseite-editor — `window_parts` пишет ERROR «no page editor for 'textseite' (textseite/pagetext) - no link» (`apps/core/window_parts.py:1052`) на страницах-текстах китов: у кода `textseite` нет редактора страницы — ссылки в окне нет.
    - ⏳ (ст.23 P0, ревью LOW) 23-darstellung-ru — «Darstellung» и «Ansicht» в ru/uk/tr переведены одинаково («Вид»/«Вигляд»/«Görünüm»): в форме «Darstellung» 23w legend «Ansicht» даст «Вид» внутри «Вид» — решить в 23w.
    - ⏳ (ст.23 P0, ревью LOW) 23-uk-tablet — uk «Tablet» без контекста = «Таблетка» (`templates/tenant/site_home.html:65`, `site_preview.html:15`); у новой записи `device` — «Планшет».
    - ⏳ (ст.23 P0, ревью) 23h-devices-join — `auf %(devices)s ausgeblendet`: соединителя списка устройств (запятая или «und») своим msgid нет — решить в 23h.
    - ✅ ст.3 · 3.4 — M2b-2b: форма события/тура перезаписывает прочие ключи `details` (сверка отпечатка `details` целиком). — сделано: Форма события/тура перезаписывает прочие ключи details — apps/events/views.py::_save_form_fresh (details_base, E4); apps/events/landing.py::fingerprint.
    - ✅ ст.3 · 3.5 (🔁 2.13, 1.6b) — «Überschrift» блока FAQ в окне (`_bw_faq.html`; `section_titles.faq` черновик не держит). — сделано: «Überschrift» блока FAQ в окне, черновик её не держал — templates/tenant/_bw_faq.html (faq_title); apps/core/aufbau_draft.py (FAQ_TITLE_KEYS, E5).
    - ✅ (ст.23 P0, 2026-12-10) ст.3 · 3.6 — переводы своих вопросов объекта в окне (`_bw_faq.html:45`). — сделано: `apps/core/block_i18n.py` (`ofaq.<i>.q/a`), тест `test_fb33_m35c_review.py`; остаток — текст подсказки `_bw_faq.html` — срез 23e.
    - ✅ (ст.20, ED) ст.3 · 3.7 — `aufbau_draft.info` не показывал конфликт своих вопросов. — сделано: `aufbau_draft.ofaq_conflict` (отпечаток `ofaq_base`) в `info` и `_own_info`; замок `test_fb33_s20_ed.py::test_s20_ed_37_info_shows_own_questions_conflict`.
    - ✅ (ст.23 23l, 2026-12-11) ст.3 · 3.8 — ссылки на формы на общем хосте — первые 8 без поиска (`object_faq.py:645` `LINKS_MAX`). — сделано: `object_faq._links` (по видам поровну, `LINKS_SHOWN`, `LINKS_PER_KIND`), `_bw_faq_links.html` («Alle N zeigen» в `<details>`); потолок выборки при переполнении — вопрос владельцу (передача §24).
    - ❓ ст.3 · 3.9 — общий хост: «Eigene Fragen jeder Seite» без правки списка (`object_faq.py:1023`).
    - ✅ ст.3 · 3.10 — M3-6: ось «Breite der Seite» на одну страницу (`_schema_settings.html:58`). — устарело: Ось «Breite der Seite» на одну страницу — строки «Breite der Seite» в коде нет.
    - ⏳ (→ стопка 23, нужен макет; разбор стопки 20) ст.3 · 3.11 — виды мест «Katalog»/«Seite» в «Wo zeigen» и «Wo zeigen» у слайдера (`window_banner.py:6-7`).
    - ✅ (ст.20, ED) ст.3 · 3.12 — снимок `show_on` был общий: «Abbrechen» возвращал и места второго баннер-блока. — сделано: снимок и откат — по баннерам блока (`_banner_pks`, `_revert_show_on`; старый формат снимка в сессии откатывается как раньше); замки `test_s20_ed_312_abbrechen_keeps_places_of_the_other_banner_block`, фиксирующие `test_s20_ed_312_old_format_snapshot_reverts_places_whole`, `test_s20_ed_312_abbrechen_after_pick_change_drops_places_of_the_new_banner`; блок-место (`from_page`) своих баннеров не несёт — `test_s20_ed_312_from_page_block_has_no_banners_of_its_own`. **Ops:** откат кода после выката — прежний `_revert` прочитает снимок нового формата (`show_on` с `pks`) как целые словари: «Abbrechen» в открытом окне сотрёт места баннеров других блоков.
    - ❓ ст.3 · 3.13 — «N Seiten» считает и текущий блок (`window_banner.py:135`).
    - ⏳ ст.3 · 3.14 — тексты итога корзины (Überschrift / Zeile für die Summe / Hinweis) — M2i-3.
    - ❓ ст.3 · 3.15 — свой вид товаров одной категории в окне (плитки у ★ категории; `page_window.py:293-316`).
    - ❓ ст.3 · 3.16 — `category_page_style` виден в «Seite» у category@… (`page_window.py:301`).
    - ⏳ ст.2 · 2.3 — явный «Standard» поверх формы из Design (`block_card.py:143-147`).
    - ⏳ ст.2 · 2.4 — значок ✓ на выбранной плитке (`_view_tiles.html:6,8`).
    - ❓ ст.2 · 2.5 — асимметрия смены вида: «Liste» сбрасывает форму (M1c), встроенный список главной — нет.
    - ❓ ст.2 · 2.6 — ★-строка каталога (форма), related/upsell, «Karte (bei Kacheln)» категорий (M0-3).
    - ⏳ ст.2 · 2.9 — «Wie anordnen» без JS: две формы, набранное при уходе теряется (`_block_window.html:8`).
    - ❓ ст.2 · 2.10 — после отказа (небезопасная ссылка) без JS введённое не возвращается.
    - ❓ ст.2 · 2.14 — канва Студии не шлёт `faq_base` (правка из устаревшей вкладки — в соседний вопрос).
    - ❓ ст.1 · 1.3c — новый вопрос получает поля перевода только после «Übernehmen».
    - ⏳ ст.1 · 1.6c — «Erste Frage geöffnet» у FAQ (строки нет в коде).
    - ⏳ ст.1 · 1.8 — M3-3a: плитки вида у about/process/cta/testimonials/trust/reviews/contact (`_style_thumb.html`).
    - ⏳ ст.1 · 1.9 — M3-3c: одна группа «Darstellung» вместо двух осей (`_schema_list_field.html:3`); вид «Liste» товаров главной; «ändern» у типа акции.
    - ⏳ ст.1 · 1.10 — подсказка «Regale» у «Liste» с source=categories (`block_views.py:173-178`).
    - ⏳ ст.1 · 1.13 — плитки смены вида в две колонки, в макете M0-9 — три (`_view_tiles.html:4`).
    - ⏳ ст.8 · 8.1 — M5a: `site_search` ограничен хостом `not_found` только в «+ Block»; `normalize` принимает на любом (`siteconfig.py:174`).
    - ⏳ ст.8 · 8.8 — M2i-6: язык, включённый позже, не получает перевод подписи пресета (`anfrage_presets.py:107-108,120-121`).
    - ⏳ ст.10 · 10.4 — класс `ui-tone-run` («запущено») у плашки «Hauptliste» (`site_schema.html:201`, `_cb_row.html:17`).
    - ✅ ст.10 · 10.5 — имя главного списка в `blocks_for` без тенанта («Sets & Pakete» у гастро; `site_schema.py:1380`). — сделано: Имя главного списка в blocks_for без тенанта («Sets & Pakete» у гастро) — apps/core/site_schema.py::main_list_name(host, tenant); blocks_for передаёт tenant.
    - ❓ ст.11 · 11.4 — сводки «тип · параметры» не у всех строк схемы (`_schema_row.html:13`; прогон `fb33_m5d_inventory.py`).
    - ✅ (ст.23 P0, 2026-12-10; сделано стопкой 14 E6 — `detail_sections.py` «Beispiele unserer Arbeit», `nav_registry` `site-home`) ст.12 · 12.1 — M5d-4e: «Beispiele unserer Arbeit» без ссылки — нет записи `nav_registry` галереи (`detail_sections.py:755-757`; M5d-6).
    - ✅ ст.12 · 12.3 — M5d-4a: «Woher» — одна подпись вкладки, не из нескольких полей (`detail_sections.py:143-145`; M5d-8). — сделано: «Woher» — одна подпись вкладки, не из нескольких полей — apps/core/detail_sections.py (M5d-8, E7).
    - ✅ (ст.23 23e, 2026-12-11) ст.12 · 12.4 — M5d-4b: «— ausgefüllt. / — leer.» для галочки «Video-Beratung» (`window_parts.py:145-146`).
    - ✅ (ст.23 23e, 2026-12-11) ст.12 · 12.5 — M5d-3: фраза про «Versandarten…» в `note` до «Er gehört fest…» (`_bw_inhalt.html:2-3`).
    - ✅ (ст.23 23e-po, 2026-12-11, слово владельца «убрать сейчас») ст.23 · 23e-po — мёртвый msgid «Hier steht der Text der Hauptsprache. Übersetzungen ändern Sie im Formular des Angebots.» во всех пяти `.po` (ревью 23e django-reviewer MEDIUM, a11y LOW): `.po` — общий файл координатора; владелец 2026-12-11: убрать на верхушке стопки (координатором при закрытии).
    - ⏳ ст.23 · 23e-uk — uk «nicht aktiviert» = «вимкнено», в ru/en/tr «не включено» — по желанию «не увімкнено» (ревью 23e a11y LOW).
    - ⏳ ст.7 · 7.1 (🔁 F16) — M4c: блок только с `card` при охвате «Den ganzen Typ» снимает `layout` типа; раздельного охвата по осям нет.
    - ⏳ передача · G10 — `page_row_ref(None, code)` отвечает `__page` для любого типа (`site_schema.py:4152-4166`).
    - ✅ ст.15 · S15-draft-fp (стопка 20d, 2026-12-06) — восстановленный черновик Студии теперь несёт отпечаток текстов секций главной: автосохранение пишет `_draft_htx` из `htx_base_*` формы, восстановленная вкладка сверяется с окном (STALE); старый `_draft` без ключа принимается как раньше; ветка `claude/fb33-stack20d-S15-draft-fp`.
    - ✅ (ст.16, 2026-11-27) ст.15 · S15-item-i18n — переводы пунктов «Schritt», команды и отзывов только в Студии; в окне «Texte» полей перевода у них нет (M5e-1b, §14.5). — сделано T6: поля перевода у шагов (Titel, Text), команды (Rolle), отзывов (Zitat) во «Texte» окна, имена не переводятся.
    - ⏳ ст.15 · S15-vorher — «Vorher & nachher» без экрана правки; отдельный пункт (решение владельца 2026-11-25).
    - ✅ (ст.16, 2026-11-27) ст.15 · S15-versand — ⚙ Студии на `/versand/` открывает схему «Über uns». — сделано E10: ⚙ ведёт на хост, что рисует вьюха (`text@versand`).
    - ✅ (ст.16, 2026-11-27) ст.15 · S15-versand-gear — страница-слаг `versand` при выключенных заказах теряет ⚙ (ContentPage). — сделано E10 + T1b (`content_pages.schema_ref("versand")` без заказов — `seite:versand`).
    - ✅ (ст.16, 2026-11-27) ст.15 · S15-upper-slug — страницы с заглавными буквами в слаге не получают ⚙ (`_CONTENT_PAGE_HOST_RE`). — сделано E10: один регэксп хоста `siteconfig.CONTENT_PAGE_HOST_RE` по алфавиту `SlugField`, адреса не меняются (решение владельца).
    - ✅ (ст.23 23u, 2026-12-11) ст.15 · S15-usp-wie — у `usp_bar` «Wie anordnen» по-прежнему ссылками, без JS набранное теряется (§14.5; отступление от §4 плана). — не воспроизводится: с «Texte» вкладка — `<button form="bw-form-usp" name="zu_tab">`, набранное переживает переход (стенд `scripts/fb33_s23_usp_stand.py` 104 ✓); закрыто замком `apps/core/tests/test_fb33_s23u_usp.py`, шаблон не правился.
    - ⏳ ст.23 · 23l-16-low — LOW ревью 23l (№16): (1) django: товар ведёт на общий «Sortiment» (до 50 на вид) — давать `sellable-manage?art=product` и подпись вида (`object_faq.py:78`); (2) a11y: при отсутствии записи навигации подпись — сырой ключ вида (`object_faq.py` `entry.label if entry else kind`) — ссылку не давать и писать в лог; (3) a11y: право на экран списка не сверяется `nav_registry.screen_closed` (сейчас совпадает с правом формы — `_r(S, SE)`); (4) замок `test_panel_passes_the_list_line` — по исходнику, заменить вызовом `panel`; (5) a11y AAA: имя ссылки вне контекста («Sortiment») и ширина короткой ссылки ≈ 44 px; (6) django: при `NoReverseMatch` у `list_url` лог «links of … unavailable», хотя ссылки на месте.
    - ⏳ частично (24q: (1) сделан) ст.23 · 23u-low — LOW ревью 23u: (1) `test_fb33_s23u_usp.py:43-45` `if tabs:` молча пропускает `bw_tabs` — сделать безусловным; `:47` `zu_tab=wie` брать у самой кнопки; (2) стенд `fb33_s23_usp_stand.py:92,114` — вид кнопки вкладки (`form=`) только наблюдением, не проверкой; `:67-72` `_typed_kept` не считает пункты (n+1, введённое ровно раз); (3) с JS правка уходит дважды (автосохранение по `change` + клик вкладки) — общий механизм окна, решить по вопросу 19 чеклиста; (4) контраст 11 элементов окна на «Texte» не измерен («за краем экрана»); (5) вне среза: `_block_window.html:2` скрытая кнопка `data-window-default` с `aria-hidden="true"` против вопроса 22 и комментария `_schema_usp.html:8`.
    - ✅ ст.15 · S15-von — параметр `von` принимает несуществующую текстовую страницу (LOW, ревью E1t). — сделано: стопка 19.
  - **Код-витрина:**
    - ✅ (сверено 24-A, 2026-12-13: `_refuse` → `_event_anchor` с `#buchen`, `apps/events/public_views.py:651-662`) ст.13 · S13-event-anchor — без JS после ошибки брони события редирект без `#buchen`: гость видит верх страницы (итоговое ревью стопки 13).
    - ✅ (сверено 24-A, 2026-12-13: все ранние отказы — `_refuse` со слотом `_keep_event_input`) ст.13 · S13-event-early — ранние отказы брони события (нет имени, 429, нет мест, промокод) теряют ввод — тот же слот сессии D6.
    - ⏳ ст.14 · S14-E4-route-fp — маршрут тура и разделы структуры формой тура пишутся без своей сверки: чужая правка маршрута в окне перетирается формой, открытой до неё (ревью E4 L2).
    - ⏳ ст.14 · S14-E4-compat — после выката убрать ветку «нет `details_base` в POST — без проверки» в `events/views.py::_save_form_fresh` (ревью security E4 L1).
    - ⏳ ст.14 · S14-E4-photos — при отказе формы события/тура загруженные фото и `delete_image` не сохраняются до повтора (решение владельца 2026-11-24: пока — просьба в сообщении).
    - ✅ ст.14 · S14-E3-wie — «Wie» без JS у блоков с видом в форме `fields` (FAQ, USP, CTA, «Über uns», отзывы) по-прежнему ссылками: набранное теряется при смене вкладки (решение владельца 2026-11-24 — только списки в стопке 14). — сделано ст.15: M5e-1b (ст.15): «Wie» у FAQ, CTA, «Über uns», отзывов — кнопкой вкладки; `usp_bar` — ссылками (§14.5).
    - ✅ ст.14 · S14-E2-ghost — ссылка Студии на окно блока строится по коду хоста без проверки, что страница есть: хост удалённой категории/группы ведёт на `SchemaError`; нет сквозного теста «адрес окна открывает окно этого блока» (ревью E2 LOW). — сделано ст.15: M5e-3 (ст.15): проверка через `host_for(known_slugs=)`.
    - ✅ ст.14 · S14-E8-cleanup — старый `site_search` вне 404 снимается при чтении, лог `info` на каждый запрос; нужна разовая чистка конфигов (команда шагом `deploy.sh`) и `bump_storefront_cache` после деплоя (ревью E8). — сделано ст.15: E8c (ст.15): команда `drop_stray_site_search` шагом `deploy.sh`.
    - ✅ ст.14 · S14-catalog-500 — `/catalog/` на тенанте попадает в `storefront-content-page` (`<slug>/`), у которого нет правила `view_perms`: 500 `ImproperlyConfigured` на стенде (находка исполнителя E7; до стопки 14, маршруты стопка не трогала). — сделано ст.15: K0 (ст.15): `/catalog/` → экран «Produkte», `/imports/` → «Import starten».
    - ⏳ ст.14 · S14-a11y-targets — 16 целей < 44 px вне схемы «Seitenaufbau»: сайдбар, «Öffnen/Speichern/Verwerfen» (`.ui-btn` 40 px, `static/src/app.css:1884`); AA (24 px) соблюдён, планка проекта — AAA → стопка 22.
    - ✅ ст.14 · S14-E1-text — `site_schema.code_for_path` для своей текстовой страницы с собственными блоками (`seite:<slug>`) даёт общий `text` («Über uns»): ⚙ Студии на такой странице открывает схему «Über uns»; в стопке 14 `von` для неё не принимается (запасной вариант), правильно — `text@seite:<slug>` (ревью E1 MEDIUM). Черновые собственные блоки (только в черновике) проверка не видит. — сделано ст.15: E1t (ст.15): своя текстовая страница `seite:<slug>`, ⚙ открывает её схему; призрак — без ссылки.
    - ✅ ст.14 · S14-E1-L6 (стопка 23, срез 23s, 2026-12-10: `settings_url(..., von=)`, замок `test_fb33_s23s_von.py`) — ⚙ на ключ страницы (`window_links.py::settings_url`) `von` не несёт: окно «Seite» правит настройки типа (решение исполнителя E1 по плану L6).
    - ✅ ст.13 · S13-d8-meta (стопка 23, срез 23m, 2026-12-10: мета `noindex,nofollow` в `aggregator/_base.html` и `portal_base.html` по флагу `storefront_personal_noindex`, замок `test_fb33_d8_personal_pages.py`) — страницы платформы и портала по токену получают только заголовок `X-Robots-Tag` (их шаблоны не на `storefront/_base`).
    - ⏳ ст.23 · 23s-von-low — LOW ревью 23s: `von` считается от кода канвы, экран сверяет со `seite` типа-хозяина (`window_links.py:306`, расхождение у подстраниц `text@…` — экран молча отбросит `von`, безопасно); переадресация старой ссылки `offen` (`site_schema_views.py:802`) теряет `von`.
    - ⏳ ст.23 · 23m-signup-meta — подтверждение регистрации бизнеса (`business-signup-confirm`, шаблоны `tenants/signup_confirm_*.html` на `base.html` платформы) получает только `X-Robots-Tag`, мета `robots` в `base.html` не ставится (вне строки среза 23m). Ревью security 23m: риск низкий — заголовки `X-Robots-Tag`/`Referrer-Policy` есть на всех ответах; мету добавить при ближайшей правке `base.html`.
    - ⏳ ст.23 · 23m-full-stack — LOW ревью 23m (django, security): замок меты портала рендерит `follow_invalid.html` с подставным `resolver_match`; добавить сквозной запрос клиентом на хост портала (`folgen/verwalten/<битый>/` → 400, `konto/login/verify/?t=x` → 400, один маршрут `urls_public`) с проверкой одной меты и обоих заголовков. Комментарии «`modules_nav` → {}» в `test_stu13_canvas_parity.py:190`, `test_list_blocks.py:56`, `apps/orders/tests/test_wishlist_promos.py:86` устарели (поведение тестов не задето).
    - ✅ (23r2, 2026-12-13: подсказка ведёт к `product_card_form` в Design, у групп акций — к `promo_card_form`) ст.23 · 23r-regale-card — MEDIUM ревью 23r (django, было до среза): полки «Regale» рисуют товары формой карточки сайта (`storefront_card_style`, `context.py:674`; `_categories.html:17`, `_block_list.html:50`), а не формой строки «Produkte» (`row_card`, `_products.html:37`) — подсказка «…sehen aus wie im Block „Produkte“» и «dort ändern» неверны, если у «Produkte» своя форма; 23r распространил текст на «Liste». Варианты: (а) полки берут форму строки «Produkte» страницы; (б) подсказка ведёт к форме карточки в Design (`product_card_form`, как `block_card._inherit`).
    - ✅ (23r2: `block_views.SHELF_VIEW` — в `block_views`, не в `siteconfig`, по строке плана; ссылка в Design есть на любой странице) ст.23 · 23r-low — LOW ревью 23r: пара «источник categories + вид regale» литералами в третий раз (`block_views.py:174-177`) — константа вида полок в `siteconfig`; «Liste» с «Regale» вне главной — подсказка без ссылки (строки `products` нет; ★ тоже неверна — см. 23r-regale-card).
    - ✅ (23r2: `tenant=` в двух скриптах, AST-сверка снята — возвращена в 23q по решению владельца 2026-12-13; черновики при выключенном типе — как есть) ст.23 · 23y-low — LOW ревью 23y (django): выключение модуля снимает несохранённые черновики страниц его объектов при заходе на экран (`aufbau_draft.prune`, как у типов и `seite:`; сохранить их и так нельзя); замок `test_every_screen_caller_passes_the_tenant` — сверка текста (AST), поведение держат соседние тесты; `scripts/fb33_m5d_inventory.py:148` и `scripts/fb33_m3_9_owner_stand.py:168` зовут `object_row` без арендатора (тип проверяет следующий `resolve`).
    - ⏳ частично (24q: `blocks` у `decorate` снят) ст.23 · 23r2-low — LOW ревью 23r2: параметр `blocks` у `block_views.decorate` больше не читается (снять вместе с вызовом `site_schema_views.py:979` и тестами, что его передают); `test_fb33_m3_3_wie.py:569` рендерит подсказку со старым входом `link="main"` и ищет «Produkte» — переписать на адрес Design; a11y: sr-only подписи «dort ändern» без слова «Design» («– Design: Kartenform …»), `min-w-[44px]` для единообразия с «ändern»; выбор плитки без «Übernehmen» пропадает при переходе по ссылке (как у соседних «ändern»); замок групп акций — без сквозного прохода окна `?seite=aktionen&block=groups`.
    - ⏳ ст.23 · 23t-low — LOW ревью 23t (django, a11y): сохранённый вид вне списка рисует схему «Standard» (подпись своя, картинка та же) — нейтральная схема для неизвестного ключа; глифы “ ★ внутри схем под `aria-hidden` (старые движки могут взять их в имя радио) — заменить фигурами из `span` и замок «в схеме нет текста»; выбранная плитка в forced-colors отличается только рамкой 1→2 px (было до среза, все плитки `_view_tiles.html`) — галочка или `forced-colors:` обводка; схемы `quotes`/`list`/`single` у testimonials и reviews одинаковы — общий include с префиксом.
    - ⏳ частично (24q: литерал `8` → `links_first`/`links_more`) ст.23 · 23l-low — LOW ревью 23l (django, a11y): литерал `8` в `_bw_faq_links.html` повторяет `object_faq.LINKS_SHOWN` (держит замок; лучше отдавать `links`/`more` из `_links`); выборка тянет целые строки до 100 на вид (`.only` с полями `display_name`, иначе deferred N+1); `DatabaseError` одного вида без савепоинта гасит второй вид (было и до среза); хвост по `id(link)` читается хуже среза по глубине; после перерисовки окна раскрытый `<details>` сворачивается (`aufbau.js` не хранит `open`); два списка подряд («8», потом «3») под «Alle 11 zeigen» — возможно «Weitere 3 zeigen» (решение владельца).
    - ⏳ ст.23 · 23h-label-no-widths — строка с сохранённым `hidden_on` без ширин (баннер главной `_FULL_BLEED_SECTIONS`, значение старой группы «Feinschliff» Студии): метка «скрыт на …» в строке схемы есть (правда о витрине), части «Zeigen auf» нет — снять значение негде (решение координатора 23h №6). Решить: часть у таких строк или перенос «показать везде».
    - ⏳ ст.23 · 23h-low — LOW ревью 23h (a11y, e2e, django, silent-failure): итог «Übernommen.» берёт msgid мастера (ru/uk «Перенесено.», en «Taken over.») — свой `pgettext("geraete", …)` «Применено/Applied»; подсказка «Erst mit „Übernehmen“ gespeichert» — «in den Entwurf übernommen» и одни кавычки с «Platz» («»); видимый фокус у fieldset-цели `#schema-tab-geraete` (`focus-visible:ring-2`, как у `schema-title`; у «Wo zeigen» то же); разовое пояснение Студии «inzwischen geändert»/`stale_tab` у вкладки, открытой до выката, на сайтах с уже непустым `hidden_on` (Л61, только окно деплоя); вне среза — uk-перевод msgid «Tablet» без контекста = «Таблетка» (`locale/uk/LC_MESSAGES/django.po:10829`).
    - ⏳ ст.23 · 23i1-low — LOW ревью 23i1: (a11y) `break-words` и `max-w-2xl` у восьми `<p>` интро (длинное слово на 390 px, центр многострочного текста — дизайн-решение); первое интро `booking_index.html:11` без `data-edit`; (security) `\x00`/управляющие и bidi-символы проходят `page_title._lines`/`_s` (NUL → 500 на JSON-правке канвы; одно правило для текстов `site_config`, как `aggregator/search.py::_RE_CONTROL`). MEDIUM django — до 23i2/23i3: у всех `<p data-edit="page_titles.*.intro">` нужен `whitespace-pre-line` (иначе правка на канве стирает переносы), 23i1 в `main` только вместе с ними.
    - ✅ 2026-12-12 · срез 23v · ст.23 · 23i2-contrast — вступления 20 абзацев (19 шаблонов) на `text-gray-600`. Было: MEDIUM a11y ревью 23i2 (было до среза; **решение владельца**): серое вступление `text-gray-500` на светлых фонах Look (`page_bg` в `apps/tenants/sitetemplates.py:286,325,359,377,432,484,529`) даёт 4,2–4,49:1 (< 4,5:1) — перевести вступления 20 шаблонов на `text-gray-600` (≥ 6,5:1); меняет внешний вид и эталоны (в т.ч. охраняемые `golden_fb31p5`, если заденет) — только по слову владельца.
    - ✅ 2026-12-12 · срез 23v · ст.23 · 23i3-promo-head — слой `bg-gradient-to-t from-black/70 via-black/35 to-black/10` между фото и текстом (только при фото, `aria-hidden`); проверка `page_bg` вынесена строкой `23v-page-bg` ниже. Было: MEDIUM a11y ревью 23i3 (было до среза): шапка «Titelbild» страницы акций — белый текст над фото `opacity-60` без затемняющего слоя, на светлом снимке ≈ 2,3:1 (`templates/storefront/promo_page/_head.html:4-7`); вариант — слой `bg-gradient-to-t from-black/70` между `img` и текстом. Там же MEDIUM: `page_bg` принимается любым hex без проверки контраста с серым текстом (`templates/storefront/_base.html:50`, `apps/tenants/siteconfig.py:3010-3013`).
    - ✅ (24c, 2026-12-13) ст.23 · 23v-anfrage-section — LOW a11y ревью 23v: вступление секции «Anfrage» `templates/storefront/sections/_anfrage.html:55` осталось `text-gray-500` (≈ 4,2:1 на `page_bg` `#f6efe1`); это не вступление страницы (вне решения `23i2-contrast`) — перевести на `text-gray-600` с пересъёмкой эталонов секции.
    - ⏳ ст.23 · 23v-page-bg — отложено решением владельца 2026-12-12 (из `23i3-promo-head`): `page_bg` принимается любым hex без проверки контраста с серым текстом витрины (`templates/storefront/_base.html:50`, `apps/tenants/siteconfig.py:3010-3013`); вариант — порог яркости в `normalize` или подсказка в Студии.
    - ⏳ ст.23 · 23i23-low — LOW ревью 23i2/23i3: (1) потолка числа строк во вступлении нет (`page_title._lines`: до ≈ 130 строк при 400 символах — столбик в шапке акций), предложено 8–10; (2) `ref_label` из GET `label` (`apps/inbox/public_views.py:157`) теперь показывает `%0A` переносом внутри `<p>` pre-line — схлопывать `" ".join(label.split())` в `_ref`; (3) эмодзи «📅» ссылки iCal между H1 и вступлением без `aria-hidden` (`event_calendar.html:9-11`); (4) общий скан вступлений смотрит только `<p>`; (5) `sections/_block_list.html:40` (`lb.intro`) и `_archetype_cover.html:21,34` — другие вступления без pre-line (если нужны переносы — отдельной задачей); (6) канва `site_preview.html:84-86` — нет сообщения об ошибке сохранения и `aria-live`.
    - ⏳ ст.23 · 23t-hint — решение владельца 2026-12-11: отдельной задачей (новые строки на пять языков). Макет `S23Plitki` предлагает пояснение под «Standard» («weiße Karte», «Akzentband», «Karten mit Kreisen»…); в контракте среза и в `.po` их нет — новые строки на пять языков отдельным пунктом.
    - ⏳ (ст.23 23a, 2026-12-12, ветка `claude/fb33-stack23-23a`: код готов, ждёт пересъёмки охраняемых `golden_fb31p5` по «эталоны меняй») ст.5 · 5.1a, 5.1b, 5.1c (🔁 F30) — M3-7: якоря `data-sf-section` у разделов детали товара (`product_detail.html:21,175`), корзины, подтверждения.
    - ✅ (ст.23 P0, 2026-12-10; сделано D1 стопки 20 — `form_answers.py` пометка `stale`, вызовы в `orders`/`jobs` `public_views.py`) ст.5 · 5.3 (🔁 F25) — M2i-34: ответы на вопросы, удалённые до POST, теряются молча (`form_answers.py:161-168`) → ст.13 D1.
    - ⏳ ст.5 · 5.4 (🔁 F24) — KDS: расшифровка `custom_answers` на каждый поллинг, без лимита (`orders/views.py:132-149`) → ст.13 D2.
    - ❓ ст.6 · 6.8a (🔁 7.16) — ratelimit писем и страниц (отложено координатором стопки 7).
    - ✅ ст.1 · 1.3a — перевод закреплённых подписей заявки («What do you need?», «Name» — хардкод `_anfrage_form.html:10`). — сделано: Перевод закреплённых подписей заявки («What do you need?») — templates/storefront/_anfrage_form.html ({% trans %}); msgid в 5 .po (ru «Что вам нужно?»).
    - ⏳ ст.1 · 1.3b — полоса главной: textarea однострочно, choice/bool не рисует (`sections/_anfrage.html:41`).
    - ✅ ст.8 · 8.6 — M5a: превью подтверждения несёт JSON-LD (`_base.html:30`) → ст.13 D7. — сделано: Превью подтверждения несёт JSON-LD — templates/storefront/_base.html:30 (storefront_personal_noindex скрывает localbusiness_jsonld; D7).
    - ✅ ст.9 · 9.11 — M5a-2: JSON-LD на выдаче `?q=` (`_base.html:30`, `products.html:16`) → ст.13 D7. — сделано: JSON-LD на выдаче ?q= — templates/storefront/_base.html:30 (storefront_search_noindex; D7).
    - ✅ ст.9 · 9.3 — «Slide» → «Banner-Slide» у фото категории (`_category_header.html:24`). — сделано: storefront/_category_header.html (подпись точки — «Foto N», msgid уже есть; A1 стопки 20).
    - ⏳ ст.9 · 9.8 — query и cookie обходят кэш 404 (`pagecache.py:154-156`) — принято.
    - ⏳ ст.9 · 9.9 — поля Tenant на 404 устаревают до 60 с (`pagecache.py:118`) — принято.
    - ⏳ ст.9 · 9.10 — прогрев кэша 404 без блокировки (`pagecache.py:141`).
    - ❓ ст.9 · 9.12 — порядок токенов `Vary` на хите ≠ промаху.
    - ✅ ст.7 · 7.14 (🔁 F19) — M2i-7.1: «Jetzt bezahlen» видна за минуты до отмены / при оплате «в пути» (`order_confirmation.html:69-71`) → ст.13 D4a. — сделано: «Jetzt bezahlen» видна за минуты до отмены / при оплате «в пути» — apps/orders/payments.py::pay_window_closed / payment_processing; templates/storefront/order_confirmation.html (D4a).
    - ⏳ S13-§9.9 — D7: настоящие подтверждения `/bestellung/<code>/` несут LocalBusiness и без `noindex` — после мнения `seo-specialist`.
    - ⏳ S13-§10.2-L7 — D7: FAQPage на выдаче `?q=` — вопрос `seo-specialist`.
    - ✅ (сверено 25-A, 2026-12-13: закрыт K — `orders/views.py:132 _kds_unpaid_online_q`, хвост доски) S13-§10.2-L6 — D2: неоплаченные `new` (онлайн-оплата не дошла) стоят в голове доски KDS.
    - ⏳ ст.15 · S15-intro-nl — вступления листингов схлопывают переносы строк; сохраняет их только каталог (`whitespace-pre-line`); голден M2d.
  - **Деньги:**
    - ✅ (сверено 25-A, 2026-12-13: закрыт D1 — `finance/advance.py:255` → `settle_late_safely`, замок `test_fb33_d1_advance_late.py`) ст.13 · S13-advance — `finance/advance.py:254` зовёт `settle_late_payment` без защиты (`settle_late_safely`).
    - ✅ (основная часть — D1; остаток — 25b, 2026-12-13) ст.13 · S13-notify-pending — `notify` при сбое постановки в очередь оставляет строку с `dedupe_key`: повтор письма не создаётся; проверить подбор pending.
    - ✅ (закрыт как неактуальный по слову владельца 2026-12-13, план стопки 25 §3.1 п.6: Stripe повторяет событие не дольше 3 суток, выкат с D4b — 2026-12-02 `e1bba30`) ст.13 · S13-replay — повторённые Stripe СТАРЫЕ события второго платежа после деплоя D4 станут «новым вторым платежом» (граница по дате).
    - ✅ (сверено 25-A, 2026-12-13: закрыт D3 — `payment_holds.refund_open`, `deal_card.refund_open_flag`) ст.13 · S13-refund-open — пометка «Rückerstattung offen» в карточках записи, номера, билета (сейчас — письмо и повтор).
    - ✅ (25a, 2026-12-13: остаток — рассрочка, мандат, OAuth на своих клиентах с таймаутом; основная часть — D1) ст.13 · S13-timeouts — таймаут и `max_network_retries` у `connect.refund` и создания Checkout (сейчас только у `expire`/`retrieve`).
    - ✅ ст.6 · 6.8b — M2i-7: `mark_order_paid` → False = 200 без заказа молча (`billing/webhooks.py:217-219`) → ст.13 D3. — сделано: mark_order_paid → False = 200 без заказа молча — apps/billing/webhooks.py::_money_not_booked (D3).
    - ✅ ст.6 · 6.18c (🔁 F22) — лишний лог и запрос на повтор вебхука («`catch_up` при «same»») → ст.13 D3. — сделано: Лишний лог/запрос на повтор вебхука (catch_up при «same») — apps/orders/payments.py::mark_order_paid (missing_customer_mails, D3).
    - ✅ ст.7 · 7.11 (🔁 F17) — M2i-7.1: `Session.expire` в Stripe при автоотмене не зовётся (сессия моложе 45 мин живёт без своего срока) → ст.13 D4a. — сделано: Session.expire в Stripe при автоотмене не зовётся — apps/orders/payments.py::expire_open_sessions; apps/orders/tasks.py (D4a).
    - ✅ ст.7 · 7.12 (🔁 F20) — M2i-7.1: «второй intent» у брони/номера/билета (`mark_deposit_paid`, `mark_stay_paid`, билеты) → ст.13 D4b. — сделано: «Второй intent» у брони/номера/билета — apps/booking\|stays\|events/payments.py (payment_holds.is_extra_payment/record_extra_payment, D4b).
    - ✅ (25d, 2026-12-13: `orders.notifications.notify_owner_order` — «Bestellung automatisch storniert» и «Verspätete Zahlung erstattet», одно письмо на заказ; замок `test_fb33_25d_owner_mails.py`) ст.7 · 7.13 — M2i-7.1: писем владельцу «заказ отменён автоматически» и «поздняя оплата возвращена» нет (карточка и лог).
    - ✅ передача · F21 — два платежа на НЕотменённом заказе (решение владельца: вернуть второй сразу) → ст.13 D4a. — сделано: Два платежа на неотменённом заказе (вернуть второй сразу) — apps/core/payment_holds.py::is_extra_payment; apps/orders/payments.py::_is_late_new_payment (D4a/D4b).
    - ⏳ S13-§9.12 — D3: автовозврат оплаты без сделки (Connect, аккаунт сверен); сейчас письмо владельцу «Zahlung nicht verbucht» (сделку могли удалить намеренно).
    - ✅ (сверено 25-A, 2026-12-13: закрыт D2 — `orders/payments.py expire_sessions_after_cancel`, замок `test_fb33_d2_cancel_expire.py`) S13-§9.5 — D4a: `Session.expire` и при ручной отмене заказа владельцем (сейчас — только автоотмена; поздняя оплата и так возвращается).
  - **ПДн:**
    - ✅ ст.5 · 5.5 (🔁 F23) — `Notification.payload` с ответами владельцу — в DSGVO-карту (ретеншн 30 дней есть, `notifications/tasks.py:136-151`; `dsgvo-review.md:13` — только `recipient`) → ст.13 D5. — сделано: Notification.payload с ответами владельцу — в DSGVO-карту — docs/dsgvo-review.md:14 (payload, срок 30 дней); apps/notifications/tasks.py::purge_payloads.
    - ✅ ст.12 · 12.11 — K: `registration.collect` не сверяет select со списком (формула `=…` в CSV; `registration.py:101`) → ст.13 D6. — сделано: registration.collect не сверяет select со списком (формула в CSV) — apps/events/registration.py::invalid_selects (D6).
    - ✅ (D4/D5, сверено планом стопки 27 §1.4: `crm/dsgvo.py:57,106,114,543`) S13-D5-offer — предложение без FK на клиента (только `Offer.customer_email`) при удалении по Art. 17 сохраняет `customer_name`/`customer_email`/`note`: `ERASURE_POLICY` идёт по FK, в `_email_linked` оферт нет (письма владельцу о нём D5 уже стирает по адресу).
  - **a11y:**
    - ✅ ст.18 · M6c2b-5 — без права просмотра страницы объекта — голый 404; с JS `aufbau.js:245,1238` пишет «nicht gespeichert … neu laden» (a11y M2) — честная короткая страница в M6c3 (шаблон). — сделано: Без права просмотра страницы объекта — голый 404 — templates/tenant/schema_no_access.html (M6c3, 44c1661b5).
    - ✅ ст.18 · M6c2b-6 — отмена, вернувшая страницу к общей структуре, не объявляется; подписи «eigene Struktur» у живых групп в выборе; абзац `skipped` над кнопками (решение 26) — M6c3 (a11y L1–L3). — сделано: Отмена, вернувшая к общей структуре, не объявляется; подписи «eigene Struktur» — apps/core/site_schema_views.py (текст «Diese Seite zeigt wieder die gemeinsame Struktur.»); M6c3 (5891189b3, 792bf95a0).
    - ✅ ст.13 · S13-base-role — роль сообщения об ошибке в `storefront/_base.html` (`status` → `alert`). — сделано: storefront/_base.html (role=alert у ошибки; A1 стопки 20).
    - ✅ (24l, 2026-12-13) ст.13 · S13-kds — доска KDS: `text-gray-400` (контраст 2.54), кнопки 36 px.
    - ✅ (сверено 24d, 2026-12-13: `<label>`, `autocomplete`, `maxlength` у брони и листа ожидания уже есть; замок `test_24d_*`. Остаток — «*» у обязательных имени/e-mail через `_required_mark` — меняет охраняемые эталоны fb31p5, строка **24d-required-mark** ниже) ст.13 · S13-event-form — имя/e-mail/телефон брони события только с placeholder (без `<label>`, `autocomplete`), без `maxlength` (эталоны).
    - ✅ (сверено планом стопки 28 §1.4: все `<script>` `storefront/event_detail.html` с nonce, замки `apps/events/tests/test_fb33_e1_event_page.py:46-70`) ст.13 · S13-csp — инлайн-скрипты страницы события без nonce (CSP пока report-only).
    - ✅ (24b, 2026-12-13: двухцветное кольцо `[data-sf-section]`/`[data-faq-list] summary:focus-visible` в `app.css`, замер стенда — контур 2px #111827 + белая подложка; эталоны не тронуты) ст.1 · 1.5 — видимый фокус `<summary>` FAQ (`sections/_faq.html:56`, `_faq_own.html:50`) — меняет эталоны главной.
    - ⏳ ст.1 · 1.11 — `_schema_catalog_view.html:12,21`: рамка `border-gray-200` < 3:1, устаревший текст про Seitenvorlage.
    - ❓ ст.2 · 2.8 — две группы радио одного имени (прогнать a11y-architect).
    - ✅ (сверено планом стопки 28 §1.4: `_hero_tiles.html:11` — `text-amber-700`) ст.2 · 2.15 — контраст `text-amber-600` ≈3,2:1 (`sections/_hero_tiles.html:11`, `_hero_widget.html`) — эталоны многих сайтов.
    - ✅ ст.5 · 5.6 — «Name *» в корзине без sr-only «(Pflichtfeld)» (`storefront/cart.html:129`). — сделано: storefront/cart.html («Name» + sr-only «(Pflichtfeld)»; A1 стопки 20).
    - ✅ ст.8 · 8.12 — плавная прокрутка слайдера без `prefers-reduced-motion` (`_slider_script.html:50,55`). — сделано: `static/src/app.css` (`scroll-behavior: smooth` у `.sf-slider-strip` только под `prefers-reduced-motion: no-preference` — JS `behavior:"auto"` наследует CSS) + storefront/_slider_script.html (motion(); A1 стопки 20, ревью).
    - ✅ (сверено планом стопки 28 §1.4: 22a — обложка на общем слайдере, управление скрыто до скрипта `sections/_banner_slider_controls.html`, шапка категории `!hidden`/`hidden`) ст.9 · 9.4 — без JS точки обложки и шапки — мёртвые кнопки (`_archetype_cover.html:26`).
    - ✅ (сверено планом стопки 28 §1.4: 22a — обложка `data-hero-auto="0"`, `_archetype_cover.html:12`, пауза общего слайдера) ст.9 · 9.5 — автоход обложки 6 с без кнопки паузы, WCAG 2.2.2 (`_archetype_cover.html:57`).
    - ⏳ ст.9 · 9.6 (🔁 F4) — прочие кандидаты мелких целей: `_fulfillment_choice:72`, `products:144`, `lookbook:34`, `wishlist:30,76`, `finder:43`, `offer:105`, `termin_manage:32`, `sections/_cta:19`, `menu/_panel_columns:15`, `booking_index:39`.
    - ⏳ ст.10 · 10.3 — плашка «Hauptliste» + фраза «Die Hauptliste …» — повтор слова (`site_schema.html:201`).
    - ✅ (сверено планом стопки 28 §1.4: 22g — вкладки-ссылки `?tab=`, `site_menu.html:30-38`) ст.11 · 11.5 — «Menü» без JS не переключает вкладки (`site_menu.html:32-34`).
    - ✅ ст.11 · 11.6 (стопка 20d, 2026-12-06) — `<noscript>` у вкладок экрана «Menü»: три ссылки `?tab=top|bottom|footer` существующими msgid; ветка `claude/fb33-stack20d-A1-11.6`.
    - ✅ (сверено планом стопки 28 §1.4: 22g — tablist по APG, ←/→/Home/End) ст.11 · 11.7 — стрелки между вкладками «Menü» (APG).
    - ❓ ст.11 · 11.10 (🔁 H4) — горизонтальная прокрутка 104 px шапки кабинета на 320×568 при 200 %.
    - ✅ (ст.23 P0, 2026-12-10; сделано стопкой 14 E9 — `site_schema_views.py`, тест `test_fb33_e9_cancel_anchor.py`) ст.12 · 12.6 — M5d-2b: без JS после «Abbrechen» скрытой строки нет якоря `#schema-row-…` (`site_schema_views.py:430-434`).
  - **Стенды и процесс:**
    - ❓ ст.5 · 5.1d — у подтверждения адрес «Vorschau» есть (`urls_tenant.py:985`) — проверить стендом, не хватает ли только якорей.
    - ❓ ст.5 · 5.7 (🔁 F14) — ЛК клиента (konto) с ответами стендом не гонялся — нужен вход magic-link.
    - ❓ ст.6 · 6.3 (🔁 F13) — C5: подсказка про Stripe/e-mail во «Felder» корзины стендом не проверена.
    - ❓ ст.3 · 3.19 — отчёт database-reviewer по catalog/0046, stays/0049 не найден.
    - ⏳ ст.8 · 8.3 — замки превью 404 подменяют `_may_preview` (`test_fb33_m5a_not_found.py:588`).
    - ⏳ ст.8 · 8.4 — замки 404 (R7) без `resolver_match`.
    - ❓ ст.8 · 8.5 — правка блоков 404 из Студии не проверялась.
    - ⏳ ст.8 · 8.13 — `LB4C_WRITE` пишет даты маской (`test_lb4c_section_parity.py:52`).
    - ✅ ст.8 · 8.14 (🔁 F8) — стопка 20 T2: на свежей БД тенанта m35b нет → шапка и `--setup` стенда C5 называют первым `fb33_m35b_stand.py --setup` (без READY — подсказка); `--setup` кладёт товар для корзины; проверка «без пресета» устарела (у корзины кафе пресет есть с M2i-6, `test_fb33_m2i6_checkout_preset.py:288`) — стала «пресет есть, событий нет». Прогон 149 ✓, 0 ✗.
    - ❓ ст.8 · 8.15 — демо-киты без подвала в колонках.
    - ⏳ ст.10 · 10.7 — замки-«грепы» в `test_fb33_m5b2_review2.py:173,180,198,207`.
    - ❓ ст.10 · 10.8 (🔁 G1) — `fb33_m35c_i18n_stand.py` 2 ✗ «живая область окна — снятый перевод» (и на базе).
    - ❓ ст.10 · 10.9 (🔁 G2) — Студия на 390 и без JS новым стендом не проверена.
    - ❓ ст.10 · 10.10 (🔁 G2) — метка на `anfrage` и бросок на promos не проверены.
    - ❓ ст.10 · 10.11, ст.11 · 11.9, ст.12 · 12.12 (🔁 F5, G5, H3) — Firefox / Safari / iOS не проверены (стенды — Chromium).
    - ❓ ст.11 · 11.11 — порог 1280 px и 35 % полосы черновика — по макету, не замером (`aufbau.js:917`).
    - ❓ ст.12 · 12.9 — в стенд-БД обхода нет тура — случаи одного тура «пропущено» (добавить тур в сидер стенда).
    - ❓ ст.12 · 12.10 — окна «Gutschein» и «Finder» стенд «Inhalt» пропускает (`fb33_m5d_inhalt_stand.py:658,719`).
    - ✅ ст.7 · 7.7 — Студия (`studio_pages`) и прочие списки страниц вне `site_schema` — гейт «Versand без заказов» не проверен. — сделано: замок стопки 20 T1 (`test_fb25_site_schema.py`, шесть поверхностей; меню — 20-t1-locks).
    - ❓ передача · F3 — разовые 395 ✗ «панель блока с заголовком» — причина не выяснена.
    - ❓ передача · F7 — бизнес без адреса поиска в браузере не открывался (стопка 8).
    - ❓ передача · G3 — подсказка `data-window-hint` без JS (`_block_window.html:8`).
    - ✅ передача · G4 — стопка 20 T2: `m3d1` ставит `fb33_m3_3d_text_source_stand --setup`, но шапка M3-7 его не называла → по умолчанию `st35c` (ставит `fb33_m35c_i18n_stand --setup`), `m3d1` — через `STAND_REF=m3d1`; `--setup` стенда кладёт товар ptx (детали товара) и при отказе даёт код 1; оба варианта и строки в шапке. Прогон 33 ✓, 0 ✗.
    - ⏳ передача · G11 — оракул подписи ★ в `test_fb33_m5b_page_row.py:129` — регэксп.
    - ❓ передача · H2 — ECC-прогоны: что не закрыто к мержу (журнал `skill-feedback.md`).
    - ✅ передача · I1 — итог обхода верхушки стопки 12 в `build-log.md` не записан. Закрыто стопкой 20 (2026-12-04): исходных данных обхода нет ни в коде, ни в передаче — запись невосстановима.
    - ✅ (T-19, 2026-11-26) ст.15 · S15-slice-view — `preflight --slice` сравнивает с `origin/main`, а не с P0 стопки, и не выбирает тесты, которые идут через вьюхи (пример: `test_fb27_r7_category`); инструмент T-13.
    - ✅ (ст.16, 2026-11-27) ст.16 · S16-hook-redis — хук сессии `.claude/hooks/session-start.sh` экспортировал `REDIS_CACHE_URL=…/1` — базу кэша pytest (`cache.clear()` = FLUSHDB): стенды и инвентарь на ней теряли сессию (находка K1). Решение владельца — править сразу: хук больше не экспортирует `/1`, стенду своя база `REDIS_CACHE_URL=…/<N>`, по умолчанию `/2` (ветка `claude/fb33-stack-16-hook`, замок 38d3ae0, хук 82c04eb).
    - ⏳ ст.16 · S16-hreflang — переводы SEO страницы (T1b) отдаются на одном адресе по языку посетителя; поисковик видит немецкий; языковые адреса и hreflang — отдельной задачей (решение владельца 2026-11-26).
    - ⏳ ст.16 · S16-realign-dup — `realign_list_overlays` и `remap` в `realign_block_overlays` сводят пункты с одинаковым ключом на первое вхождение (`setdefault`) — путь сохранения на немецком (находка D9; на языке перевода закрыто `_match_items`).
    - ✅ ст.16 · S16-hook-redis — хук сессии `.claude/hooks/session-start.sh` экспортирует `REDIS_CACHE_URL=…/1` — это база кэша pytest (`cache.clear()` = FLUSHDB): стенды и инвентарь на ней теряют сессию; не экспортировать `/1` или дать стендам свою базу — решение владельца (находка K1). — дубль ✅-строки выше (ст.16, 2026-11-27), ведётся там.
    - ✅ ст.16 · S16-m2i5c-stand — стопка 20 T2: дефект окружения, не стенда: на свежей стенд-БД после `text_pages_stand --setup/--jobs` и `fb33_m2i5c_translate_stand --setup` (форма заявки ptx — шапка стенда) `--only-t4` даёт 184 ✓, 0 ✗; у БД среза T3 не хватало `--setup` стенда. Было: стенд `scripts/fb33_m2i5c_translate_stand.py --only-t4` на стенд-БД среза T3 не находит кнопку «Übersetzen» — проверить: дефект стенда или окружения (T3 стенд m2i5c не гонял).
  - **Ops:**
    - ✅ ст.3 · 3.18 — `lock_timeout` для `migrate_schemas` (AddField с `db_default` на 130+ схемах; `run_locked.py:48` — не БД). — сделано: lock_timeout для migrate_schemas — scripts/deploy.sh (PGOPTIONS=-clock_timeout=3000 у migrate_schemas --tenant; M6a1).
    - ⏳ ст.1 · 1.1 — снять позиционный `legacy_event_i18n` после `form_i18n_realign` и `--residue` на сервере (до 2026-12-15; `siteconfig.py:5688`, `form_spec.py:848`, `jobs/views.py:195`, `demo_i18n.py:289-290`).
    - ⏳ ст.9 · 9.7 — кэш 404 не заменяет лимит частоты.
    - ⏳ ст.7 · 7.4 — одна блокировка на весь отрезок миграций деплоя (сейчас по шагу; пересев между «shared» и «tenant»).
    - ⏳ ст.7 · 7.5 — `seed_demo_tenants`: код выхода ≠ 0, если часть китов упала.
    - ⏳ ст.7 · 7.6 (🔁 F26) — WARNING «блокировку держит родитель» на каждый кит при `--jobs` — одной строкой.
    - ❓ передача · F6, F15, G7 — деплой стопок 6–12 на сервере; пересев, `sync_aggregator`, `rebuild_search_index`; лог «renamed/merged» `__title`.
    - ❓ передача · F9 — `deploy.sh` на сервере (самоперезапуск, `run_locked`, чистка образов) не запускался.
    - ❓ передача · F10 — автоотмена брошенных заказов на живых данных не наблюдалась.
    - ❓ передача · F11 — возвраты и «платёж в пути» на test-ключах Stripe.
    - ⏳ передача · F31 — нет защиты от ручного `migrate` в обход `run_locked`.
    - ❓ передача · F32 — диск сервера (`docker system df`).
  - **Уборка:**
    - ✅ ст.18 · M6c2b-7 — мёртвый старый путь коммита объектов `aufbau_draft._commit_object`/`_commit_sections`/`OBJECT_EDIT_VIEWS` (недостижим: `is_own_code` покрывает `OBJECT_KINDS`); держат замки `test_fb33_m2b2b_review.py::test_commit_is_called_with_the_request_user`, `test_fb33_m6a2_registry.py:46` — снять вместе (стопка 20). — сделано: стопка 20 M7a (вместе с `OBJECT_EDIT_VIEWS` и замками).
    - ✅ ст.18 · 18c-1 — экран «Seitenaufbau» без права на объект: «только чтение» сейчас у одной плашки (Y-11), «⋯», «Block hinzufügen», «Speichern» видны (сервер отказывает). **Решение владельца 30 (2026-12-01): прятать весь набор правок** — «только чтение» экрана целиком; стопка 19, срез M6e2 (план §1 №30). — сделано: стопка 19, M6e2.
    - ✅ ст.18 · 18c-2 — замки M6c3 91/92/93 и часть замков ревью проверяют подстроки `aufbau.js`; поведение (живая область, фокус, окно сброса 844×390 / 400 %, липкий подвал) — стенд `scripts/fb33_m6_struktur_stand.py` (следующая сессия). — сделано: Замки M6c3 91/92/93 проверяли подстроки aufbau.js — стенд — scripts/fb33_m6_struktur_stand.py; коммиты 448dbfbff, 24477eda8.
    - ⏳ ст.18 · 18c-3 — состояние A страницы объекта показывает строки общей структуры, а не строки кандидата (§7.2): нужен `_own_rows`/`aufbau_draft.own_saved` для наследующего состояния (срез-владелец `aufbau_draft.py` — M6e2); ★ `layout` в «Einstellungen der Seite» (§3 №6) — писатель `_own_setting_op` отказывает коду `layout`.
    - ✅ ст.18 · 18c-4 (сделано срезом 23o4 стопки 23, 2026-12-13: `losses()` отдаёт начало, имена и хвост, имя бизнеса — `<span lang>` внутри `<li>`, больше трёх — `<li>` на имя) — `losses()` отдаёт готовые строки: Y-8 «каждое имя — отдельный `<li>` при перечне длиннее трёх» и `lang` у имён в списке потерь требуют структурного вывода (`object_structure.py`).
    - ⏳ ст.18 · 18c-5 — LOW M6b3: md5 ключа памятки пропусков (`was_skipped` и `structure_migration`, текст ключа группы в Redis); `overcap`/`version`/`ghost` не влияют на код выхода; шаг `deploy.sh` без таймаута; изоляция схем — стенд ≥ 2 схем и прогон на копии прода (следующая сессия).
    - ⏳ ст.18 · 18c-6 — LOW M6c4: обёртка `apps/events/views.py::_page_row` (замок `test_fb29_object_kinds.py:119` держит её текст); `deviations()` без боевых вызовов; `site_schema.category_code` и `object_structure.code_of` — два способа; мёртвые msgid снятой вкладки (15 шт., список — передача 18c) — P19.
    - ✅ ст.18 · 18c-7 — текст `data-ps-leave` «Ungespeicherte Änderungen gehen verloren.» у «Gemeinsame Struktur bearbeiten»: черновик остаётся в сессии — сверить формулировку с владельцем; FAQ товара переехал в панель «Marketing» (обнаруживаемость строки «Seite im Shop» у товара). **Решения владельца 31–32 (2026-12-01): текст «…bleiben als Entwurf erhalten…» у `_schema_own.html` (у формы объекта прежний — поля формы теряются); строка у товара — вкладка «Basics» внизу — срез M6c4.1 (18d).** — сделано: Текст data-ps-leave у «Gemeinsame Struktur bearbeiten»; строка «Seite im Shop» у товара (решения 31–32) — коммиты 29d9efdb9, 9791ad518, 6fde38925 (M6c4.1).
    - ✅ ст.18 · 18c-8 — один фильтр «своих»: `object_structure.counts` дублирует условие `site_schema.own_filter` (держит замок паритета `test_own_lists_follow_counts_with_legacy`) — `counts` звать `own_filter` (срез-владелец `object_structure.py`); метка заметки A2 в `aufbau_draft.a2_note()` вместо сравнения текста в `site_schema_views._note`; `plate.reset_url` без `ansicht`; двойной `span lang` в крошках `schema_reset.html`. — сделано: стопка 19 (`legacy_q`).
    - ✅ ст.18 · 18d-1 — шаблон группы акций без хоста (`style`, напр. «regale») не переносится: `object_structure.candidate()` (`object_structure.py:2192-2198`) код шаблона не читает, сверка «наследует» HTML не гоняет (`structure_migration.py:597`) — расхождение с планом §8.1 №9. Витрина читает `style` только при `PAGE_LEGACY_READ=1` (`config/settings/base.py:342-344`, по умолчанию 0) — при 0 посетитель ничего не теряет. Стопка 19 (P19): кандидат группы без хоста переводит код в строки (как `pp.rows_with`, FB-31.7), сверка «до» с чтением старых кодов; владельцу — `PAGE_LEGACY_READ` в `.env.prod` до выката. — сделано: стопка 23, срез 23d (`object_structure._with_group_code`: кандидат группы `{}` переносит код шаблона группы в строки; `drop_legacy_page_keys` снимает ключ помеченной группы только при виде страницы = старому, иначе «шаблон группы не в строках», код ≠ 0). Остаток — `23d-marked`, `23d-seed`, `23d-a2`, `23d-low`.
    - ✅ (23q, вариант (б), решение владельца 2026-12-13: флаг `drop_legacy_page_keys --drop-marked` — «решено, снять»; без флага — как было; `--undo` возвращает. До `--apply --drop-marked` на проде — посчитать такие группы сухим прогоном на копии БД) ст.23 · 23d-marked — **решение владельца:** группы акций, помеченные переносом стопки 18 до 23d (на проде — «наследует» `{"v":1,"lh":EMPTY_LH}` или копия без кода в строках), код шаблона группы в строках не несут: `drop_legacy_page_keys` оставляет их ключ строкой «шаблон группы не в строках её страницы», код ≠ 0 (ревью 23d HIGH-1). Сравнение видов не отличает «код не записан до 23d» от «владелец сайта сам правил копию после переноса» (ревью-2 MEDIUM-3) — такой ключ стоит навсегда. Варианты: (а) повторный перенос помеченных «наследует» с несовпавшим видом (`candidate(legacy=True)` → `write_system`); (б) флаг команды «решено, снять»; (в) метка версии переноса в отметке. До `--apply` на проде — посчитать такие группы на копии БД.
    - ⏳ ст.23 · 23d-seed — сидер `demo_kits._mark_legacy_groups` (`apps/tenants/demo_kits.py:~25162-25220`) помечает группы с кодом без хоста «наследует» и убирает код из записи кита (напр. «Tagesdeal»: «countdown») — 18d-1 до демо не дотягивается; звать `os_.legacy_body`/`candidate(legacy=True)`, как перенос; меняет вывод китов → `SEEDER_VERSION` и пересев (ревью 23d security MEDIUM-1).
    - ⏳ ст.23 · 23d-a2 — «своя копия» группы (A2) при `PAGE_LEGACY_READ=1`, когда код шаблона группы не укладывается в строки (`rows_with` → None), сохраняет копию без кода — вид у посетителя меняется после первого сохранения, след только `WARNING` в журнале (`object_structure.py` `_with_group_code`); отказ записи или предупреждение в окне, как у потерь `losses` (ревью 23d MEDIUM, окно переходное — только при `=1`).
    - ⏳ ст.23 · 23d-low — LOW ревью 23d: `_groups_not_in_rows` падает целиком по сайту на одной битой группе (изоляция по группе); guard снятия сверяет `PromoGroupPage.structure` без `select_for_update` строк групп (тот же класс, что `_drop_objects`); `candidate(legacy=True)` под `objects_blind()` молча без кода (вызовов нет — запереть); имя группы в журнале `_warn_once`; `looks_own` для группы со `style` строит полный кандидат (дорого в списках); нет теста текста лога `GroupCodeUnfit`; строка сироты в отчёте команды одна на всех («перенос такие группы не переносит») — у помеченной группы без акций неточна (ревью-3 LOW-A); нет замка «помеченный `sys:*` без акций — сирота» (LOW-B).
    - ⏳ ст.23 · 23p-low — ревью 23p (LOW): нет замка «на опубликованной записи блога у вошедшего нет запроса Membership» (держится порядком условий в `blog_detail`); вошедший без права по времени ответа отличает черновик от несуществующего слага (+1 запрос); `events/views.py::blog_edit` не зовёт `bump_storefront_cache` — снятая с публикации запись до конца TTL видна карточкой на закэшированной главной (ссылка в 404); `von` со страницы черновика отбрасывается (`path_page_visible` → `_object_live`, замок S15-von) — ⚙ Студии на черновике показывает образец. ✅ `23p-perm` (23q, решение владельца 2026-12-13): черновик открывают `website.edit` ИЛИ `marketing.edit`; остальное в пункте открыто.
    - ⏳ ст.23 · 23dr-low — ревью 23dr (LOW): браузер восстанавливает значения полей после «Назад»/перезагрузки до DOMContentLoaded — они попадают в снимок, уход по ссылке «Im Seitenaufbau» не спросит (было и до 23dr; `pageshow.persisted` → «грязно»); текст вопроса «Ungespeicherte Änderungen gehen verloren.» — утверждение, не вопрос (WCAG 3.3.2; новый msgid «… Trotzdem zum Seitenaufbau wechseln?» в 5 `.po`); у товара формы вариантов, осей и групп модификаторов вне `#product-form` (`templates/catalog/product_form.html:218-406`) вопросом не покрыты — `data-ps-scope` как у Kombi; замки 23dr на скрипт — текстовые, поведение держит ad-hoc стенд среза (передача §42) — перенести сценарии в стенд 23st.
    - ⏳ ст.18 · 18d-2 — `has_legacy_data` (`object_structure.py:2261`) — второе определение «старые данные», без `style` групп; свести к одному (стопка 19, M6d1).
    - ✅ (сверено 24-A, 2026-12-13: `_DE_MONTHS` нет, месяц — ленивый `django.utils.dates.MONTHS`, `apps/events/public_views.py:236`) ст.18 · 18d-3 — календарь событий на ru показывает месяц по-немецки («MÄRZ 2027»): жёсткий список `_DE_MONTHS` (`apps/events/public_views.py:222`); старый дефект, вскрыт обходом 18d (4 ✗ retreat `/veranstaltung/kalender/`) — локализованное имя месяца.
    - ⏳ ст.18 · 18d-4 — сценарии плана не покрыты стендом `fb33_m6_struktur_stand.py`: gilt, picker, names, caps, parts, newsec; остаются 7 подстрочных замков `aufbau.js` (A2 в окне, gemeinsam, фокус после удаления, склейка `aufbauSay`, relay copy, reset low, apply speaks) — перевести в стенд (продолжение 18c-2).
    - ⏳ ст.18 · 18d-5 — остаток переноса обходится в деплое дважды-трижды: команда после переноса считает `residue_schema` (M6b3.1 R3), затем шаг `deploy.sh` `--residue`; два `warn_step` (+6 с) — оставить один обход.
    - ✅ (24m, 2026-12-13: шапка; хрупкий `split` теста — остаётся) ст.18 · 18d-6 — шапка-комментарий `_object_page_row.html` про Kartenform у товара устарела после M6c4.1; хрупкий `split` в `test_m6c4_1_product_page_row_in_basics`.
    - ⏳ ст.18 · 18d-7 — сидер (M6b4): запись структур без `lock_timeout`; объекты с `src` вне индекса сидера (смена шаблонов в спеке кита не обновит посеянные); у выключенного типа блоки хоста кита теряются; приватный вызов `group_page_for_host` из `demo_kits` — публичный вход.
    - ✅ ст.18 · 18d-8 — стопка 20 T2: сверено, правка не нужна: Студия (`site_home.html:1960` `LEAVE_MSG`) по-прежнему спрашивает старым текстом, пару замыкает `test_studio_asks_before_leaving_with_unsaved_edits` (текст в стенде = в отрисованной Студии); стенд Студии 28 ✓, 0 ✗. Было: старый текст вопроса «Ungespeicherte Änderungen gehen verloren.» в `test_fb33_m4_window_links.py` и `scripts/fb33_m4_studio_settings_stand.py` (Студия, решение 31 их не касается) — сверить, нужен ли там новый.
    - ⏳ ст.18 · 18d-9 — `SYSTEM_CALLER_FILES` содержит `demo_i18n.py`, хотя вызовов писателя там больше нет (стык `ade2973`) — убрать из перечня.
    - ✅ ст.18 · 18d-10 — `test_m6_readers_classified` красный: `structure_migration.py` не в перечне читателей — стопка 19. — сделано: стопка 19 (P19).
    - ✅ (T-37, 2026-12-05) ст.18 · 18d-11 — `plan_check`: не знает удалённых файлов (обозначение «удалён срезом») и коммитов `.po` координатора в worktree среза; формат «ветка → ветка стопки» в колонке «Ветка» не читался.
    - ⏳ ст.19 · 19-screen-inactive-type — экран «Seitenaufbau» открывает страницу объекта при неактивном типе (группа «Nur diese Seite», `site_schema.object_row` тип не проверяет), а сохранить её нельзя (`aufbau_draft._own_target` → `ref_for_code` → `SchemaError("page")`); форма ссылку не даёт (M6f1 F2) — экрану то же правило (LOW, повторное ревью M6f1).
    - ⏳ ст.19 · 19-f7-locks — замок порядка M6f1 F7 ищет любую `ui-btn-primary` после строки, а не кнопку отправки той же формы; замок полноты `_form_kinds` пропускает вид с общим маршрутом формы молча — сверять маршрут (LOW, повторное ревью M6f1).
    - ⏳ ст.19 · 19-claim-kinds — `structure_migration.CLAIM_KINDS`/`BORN_KINDS` — локальные списки видов со слаговым хостом (вывести из `KINDS`); остаток `lh` у записи владельца (`{"v":1,"lh"}` без `src`) после смены старых данных нечем закрыть; «claimed» + `_Stale` идёт в `failed` (G16); `_undo_objects` без `not_objects_q` — копия на ставшей системной «Versand» уходит в `left`; «claimed» по равенству `lh`, а не по хосту (LOW, ревью M6g1, G10).
    - ⏳ ст.19 · 19-say-alert — экран «Seitenaufbau» после «Speichern»: `role="alert"` снимается при `defer` — Chrome+JAWS может объявить отказ дважды (живая область + alert); проверить вручную, при повторе — отказ только alert-ом (LOW, a11y M6g2, H8).
    - ✅ ст.19 · 19-dirty-rte — (сделано 23dr, 2026-12-13: снимок полей при загрузке и сверка при клике) партиал «Seite im Shop» (`templates/tenant/_object_page_row.html`) метит форму изменённой только по `input`/`change`; правки редактора текста не набором (фото, выравнивание — `templates/catalog/_richtext_editor.html::sync`) событий не шлют — уход без вопроса; снимок `FormData` при загрузке и сверка при клике (LOW, a11y M6f1, F8).
    - ✅ ст.19 · 19-dirty-combo — (сделано 23dr, 2026-12-13: `data-ps-scope` на колонке Kombi) форма Kombi: вопрос об уходе следит только за главной формой, правки групп и опций на той же странице теряются молча; `data-ps-scope` на общей колонке (LOW, a11y M6f1, F9).
    - ⏳ ст.19 · 19-cscart-lock — `apps/imports/cscart.py::apply_design` пишет `site_config` копией без блокировки `Tenant` (`:1414, 1547-1549`); вход только из команды `import_cscart`, LOW (план стопки 19 §2а).
    - ⏳ ст.19 · 19-cscart-web — если импорт CS-Cart появится в кабинете: создание страниц и правка `info` — через `write` с правами импортирующего, не `write_system` (план стопки 19 §2а).
    - ⏳ ст.19 · 19-cap-order — потолок 120 объектных хостов в `siteconfig.normalize` общий на все виды, хосты по алфавиту: при переполнении `blog_post:`/`combo:` вытеснят `product:` молча (LOW, ревью M6d1 R8).
    - ⏳ ст.19 · 19-ast-readers — замок `NOT_YET_EDITABLE` (`test_fb33_m6d1_kinds.py::STRUCTURE_READS`) ловит только `X.f()` из набора; вызов через `from … import object_page` или другие читатели `detail_parts` (`:389`, `:491`) пройдёт мимо; набор снимается координатором после волны M6d2/M6e1/M6e2 (LOW, ревью M6d1 круг 3).
    - ⏳ ст.19 · 19-fb25-owner — `test_fb25_site_schema::test_text_type_offers_each_page_with_its_own_preview` подменяет `view_perms.allowed` на True целиком; дать настоящего владельца, как в замках прав (LOW, ревью M6d1 круг 3).
    - ⏳ ст.19 · 19-text-flow — `content_page_views._text_flow` дублирует `detail_parts.flow_ctx` (порядок из `full_order`); свести, когда у модуля `page` появится второй раздел (LOW, ревью M6e1 E5).
    - ⏳ ст.19 · 19-blog-draft-preview — превью черновика неопубликованной записи блога в «Seitenaufbau» даёт 404: `events/public_views.blog_detail` показывает только опубликованные (превью по слагу опубликованной — починено в M6e2).
    - ✅ (ст.20, ED) ст.19 · 19-seo-seite-tr — переводы SEO своей `seite:` страницы (btr `SEO_NS`) путь своей структуры не сохранял. — сделано: `_own_commit` зовёт `block_i18n.apply` после `page_window.commit`; замок `test_s20_ed_19_seo_translation_of_own_page_is_saved`.
    - ⏳ ст.19 · 19-ro-fields — экран «Nur ansehen»: текстовые поля окна блока `readonly` вместо `fieldset disabled` (фокус и выделение длинного значения с клавиатуры; ревью a11y M6e2 E-2).
    - ✅ (сверено 25-A, 2026-12-13: закрыт D3 — `payment_holds.mark_deal_paid`) ст.13 · S13-mark-paid — тело `mark_*_paid` трижды (`booking`, `stays`, `events/payments.py`) и второй платёж заказа inline в `orders/payments.py:592-633` рядом с `payment_holds.is_extra_payment/record_extra_payment` — свести в один помощник (итоговое ревью стопки 13).
    - ⏳ ст.1 · 1.6a — старый конструктор (`site_home.html`) подписывает виды FAQ по `SECTION_STYLE_LABELS`, не по `faq_views` (`siteconfig.py:4766`).
    - ⏳ ст.1 · 1.12 — `media_registry` не учитывает фото блоков (при сборке мусора медиа — `INACTIVE_FIELDS`).
    - ⏳ ст.4 · 4.10 — `aufbau_url` в контексте Студии шаблоном не читается (`core/views.py:3540`).
    - ⏳ ст.5 · 5.11 (🔁 F28) — мёртвый JS «Liste»: остался `site_home.html:2869-2870` `[data-lb-source]`.
    - ⏳ ст.5 · 5.12 — «Im Kabinett ändern» / «🖼 Manage slides» — старые области Студии (`site_home.html:313`, `_stu19_summary.html:9`).
    - ✅ ст.3 · 3.3 — мёртвые msgid «Kompakte Zeile», «Preis-Etikett» сняты из пяти `.po` (M7c стопки 20, 2026-12-05; grep: 0 использований в коде, тест `test_fb33_m3_4b_card_labels.py` держит их только в запретном списке имён).
    - ⏳ ст.2 · 2.7 — мёртвая ветка `f.name == "card"` (`_schema_list_field.html:3,14`).
    - ⏳ ст.8 · 8.9 — `i18n_input.extra_locales` глотает исключение без лога (`i18n_input.py:25-26`).
    - ⏳ ст.9 · 9.1 — общий JS «точка + `aria-current`» в трёх шаблонах (`_archetype_cover.html:51`, `_category_header.html:43`, `sections/_banner_slider_script.html:28`).
    - ✅ ст.9 · 9.13 — `site_schema._default_rows` кэширует dict (`lru_cache`; в тестах — `cache_clear`). — сделано: _default_rows кэширует dict — apps/core/site_schema.py::_default_rows (lru_cache, возвращает tuple).
    - ⏳ ст.10 · 10.6 — двойной расчёт `page_row_ref`/`pseudo_row` во вьюхе (`site_schema_views.py:530,538,665`).
    - ✅ ст.11 · 11.8 — миниатюры строк схемы (`_schema_thumb.html`) сняты: стопка 23, срез 23c (ответ владельца №10).
    - ⏳ ст.7 · 7.2 — вызовы `list_blocks.apply_type_scope` в Студии (`views.py`: Save и `site_preview_draft`) только чистят случайный ключ — снять.
    - ✅ ст.7 · 7.3 (🔁 F27) — msgid «Den ganzen Typ» (без имени) снят из пяти `.po` (M7c стопки 20; «Den ganzen Typ: %(typ)s» живой — `list_panel.py`).
    - ⏳ ст.20 · 20-m7c-rest — выписка M7c (эвристика по литералам): ≈498 msgid без использований в коде и тестах (старый хвост: «Homepage builder», «Simple mode», «Merkzettel / Stadtkatalog», группы «Aktionen: Raster…» и др.), 59 — только в тестах; однословные («Board», «Einfach», «Style»…) — сомнительны. Снимать отдельным срезом i18n с ручной сверкой, не пачкой.
    - ⏳ S13-D6 — три копии CSV-помощника рядом с `apps/core/csv_safe.py::csv_safe`: `aggregator/admin.py:202` `_csv_safe`, `catalog/views.py:1635` `_csv_safe`, `core/legacy_redirects.py:209` `_safe_cell` (без `\t \r`) — свести на ядро.
  - **✅ Сделано или закрыто решением (для истории; доказательство — строка сверки):**
    - ✅ ст.4 · 4.3 — перевод вопроса при «Trotzdem speichern» ложится поверх (`faq_content.py:168-171`; `roadmap-stacks-2-7.md` 4.3).
    - ✅ ст.4 · 4.4 — у нового C-блока поля перевода сразу — заметка о поведении, не долг (`roadmap-stacks-2-7.md` 4.4).
    - ✅ ст.4 · 4.7 — лимит `max` для меток ≤ 500 (`_i18n_translate_js.html:109`, `_bw_formfields.html:28,35,48,58`; сверка 4.7).
    - ✅ ст.4 · 4.9 — M4b: дубли старой панели Студии сняты (стопка 5, `test_fb33_m4b_studio_dupes.py`; сверка 4.9).
    - ✅ ст.5 · 5.8 — подсказка «Felder» корзины про e-mail при онлайн-оплате — C5, стопка 6 (`test_fb33_m2i34_c5_window.py`; сверка 5.8).
    - ✅ ст.5 · 5.9 — M4b: пустой темп «Liste» не очищается — принято как есть (сверка 5.9).
    - ✅ ст.6 · 6.1 — C5: «Übernehmen» без JS 44 px (стопка 8, M3-9c; отмечено ранее).
    - ✅ ст.6 · 6.2 — C5: строка cart/form в матрице M3-0 (`test_fb33_m3_window_before.py:60`, `golden_fb33m3/panel.json`; сверка 6.2).
    - ✅ ст.6 · 6.5 — M2i-7: брошенный онлайн-заказ держит склад — M2i-7.1 (`ORDERS_ABANDONED_HOURS`, `test_fb33_m2i71_abandoned.py`; сверка 6.5).
    - ✅ ст.6 · 6.8c — `folio.record_online` внутри `transaction.atomic()` (`orders/payments.py:361…389`, M2i-7.1; сверка 6.8c).
    - ✅ ст.6 · 6.9 — M3-9 №1 превью «Kategorie» 404 (`site_schema.py:615`, `test_fb33_m39a_links.py:39`; сверка 6.9).
    - ✅ ст.6 · 6.10 — M3-9 №2 «Team» без команды (`page_settings.py:552-557`, `test_fb33_m39a_links.py:54`; сверка 6.10).
    - ✅ ст.6 · 6.11 — M3-9 №3 «Versand» без заказов (`test_fb33_m39a_links.py:73,80`; сверка 6.11).
    - ✅ ст.6 · 6.12 — M3-9 №4 кнопки без JS 40 px (стопка 8, M3-9c; отмечено ранее).
    - ✅ ст.6 · 6.13 — M3-9 №5 `/p/<uuid>/` ru 390 скролл (M3-9a `min-w-0`, `test_fb33_m39a_links.py:130`; сверка 6.13).
    - ✅ ст.6 · 6.14 — M3-9 №6 мелкие цели (стопка 8, M3-9c; отмечено ранее).
    - ✅ ст.6 · 6.15 — M3-9 №7 «Button-Lösung» в ru (`test_fb33_m39a_links.py:109`; сверка 6.15).
    - ✅ ст.6 · 6.16 — M3-9 №8 `blocks_for(summaries=False)` и combos (`test_fb33_m39a_links.py:96`; сверка 6.16).
    - ✅ ст.6 · 6.17b — правило `__page` → `site_schema.page_row_ref` (M5b-1, стопка 9, `test_fb33_m5b_page_row.py`; сверка 6.17b).
    - ✅ ст.6 · 6.18a — защита от одновременного деплоя и пересева (M3-9b `ops_lock`/`run_locked`, `test_ops_lock.py`; сверка 6.18a).
    - ✅ ст.6 · 6.18b — автоочистка образов Docker в `deploy.sh` (M3-9b; сверка 6.18b).
    - ✅ ст.2 · 2.1 — подписи форм карточек по M0-2 (M3-4b, стопка 3, `test_fb33_m3_4b_card_labels.py`; сверка 2.1).
    - ✅ ст.2 · 2.11 — M3-5c переводы текстов блока в окне (стопка 4, `test_fb33_m35c_*`; сверка 2.11).
    - ✅ ст.2 · 2.12 — переводы вопросов FAQ и подписей плашек (`block_i18n.py:17,770-775`; сверка 2.12).
    - ✅ ст.2 · 2.16 — стенд `fb33_m3_window_stand.py`: `&tab=wie`, ожидание ответа (`:351,355-357`; сверка 2.16).
    - ✅ ст.1 · 1.2 — M2i-5c «Übersetzen» во «Felder» (стопка 4, `test_fb33_m2i5c_translate.py`; сверка 1.2).
    - ✅ ст.1 · 1.4 — `role=status` сброшенного перевода (`_bw_formfields.html:12`; сверка 1.4).
    - ✅ ст.7 · 7.8 — M3-9 №4/№6 (указатель «стопка 8») — сделано стопкой 8 (= 6.12, 6.14).
    - ✅ ст.8 · 8.16 — M3-9c остаток №6 (точки обложки, «Rückruf anfordern», «Alle Fotos →») — стопка 9, M3-9d (отмечено ранее).
    - ✅ ст.8 · 8.17 — M5a кэш 404 — стопка 9, M5a-2 (отмечено ранее).
    - ✅ ст.8 · 8.18 — `archetype_cover` на 404 — стопка 9, M5a-2 (отмечено ранее).
    - ✅ ст.8 · 8.19 — `noindex` листингов при `?q=` — стопка 9, M5a-2 (отмечено ранее).
    - ✅ ст.8 · 8.20 — M3-9c мелкие цели вне №6 (`_event_thematic.html:52`, «✎» `products.html:115`, `_schema_pick.html`) — стопка 9, M3-9d (отмечено ранее).
    - ✅ ст.8 · 8.21 — «Закрыто стопкой 8»: C5 40 px, M3-9 №4, №6 блока стопки 6 (отмечено ранее).
    - ✅ ст.9 · 9.14 — `preflight.py` сравнивает `DB_NAME` чужого pytest (`scripts/preflight.py:205-230`, коммит 71d2047; `roadmap-stacks-8-12.md` 9.14).
    - ✅ ст.10 · 10.12 — M5c: «＋ Block» под выбранной и в конце, фокус на ⚙ (стопка 11, `_schema_add.html`; сверка 10.12).
    - ✅р ст.11 · 11.1 — «Felder» у Kontaktformular — нет, ответ владельца: только `anfrage` (сверка 11.1).
    - ✅р ст.11 · 11.2 — плашка «neu» / «— noch leer» — не берём, ответ владельца (сверка 11.2).
    - ✅ ст.11 · 11.12 — M5d-1: «Inhalt» у G3/G1/G4 — стопка 12, M5d-2…5 (`detail_sections.py` `ContentSource`, `test_fb33_m5d3_text.py`, `m5d4a…e`, `m5d5_checkout.py`; сверка 11.12).
    - ✅ ст.11 · 11.13 — варианты select «Ernährung» и др. через `pgettext_lazy` (Kindermenü; 10606fe, `registration.py:27-28`; сверка 11.13).
    - ✅ передача · F1 — полный обход на верхушке стопки 9 — стопка 10: 63 525 ✓ / 0 ✗ (сверка F1).
    - ✅ передача · F2 — стенд целей ru и hotel/restaurant/retreat после ревью — перекрыт обходами стопок 10–11 (сверка F2).
    - ✅ передача · F12 — полный обход на верхушке стопок 6–7 — обходы стопок 8–11 (сверка F12).
    - ✅ передача · G6 — замер «до» P0 скриптом — `scripts/fb33_m5c_measure.py` (стопка 11; сверка G6).
    - ✅ передача · H1 — обход верхушки стопки 11 (2 ✗ Kindermenü) — закрыт 10606fe; база стопки 12 59 643 ✓ / 0 ✗ (сверка H1).
    - ✅ передача · H5 — патчи `docs/wip/` сняты: каталога `docs/wip/` нет (сверка H5, 2026-11-24).
  - **FB-33 стопка 20, сессия 20a (2026-12-04; передача `fb33-handoff-2026-11-24.md` §9):**
    - ⏳ ст.20 · 20-refund-record — явная запись о сбое возврата вместо вывода «Rückerstattung offen» и автоповтора из писем владельцу (D3: три редакции за срез) — **вопрос владельцу, новый срез**.
    - ⏳ ст.20 · 20-dsgvo-deadlock — блокер стирания по открытому предложению без FK может стать тупиком: предложение не видно на карточке, причина его не называет, при `valid_until=NULL` и `conversation=NULL` отозвать неоткуда — номер/ссылка в причине или отзыв с DSGVO-экрана (MEDIUM, ревью D4 круг 4) — **вопрос владельцу, новый срез (UI)**.
    - ✅ (25h, 2026-12-13: `payment_holds._mail_not_refundable` — письмо «Zahlung nicht erstattet» `reason=manual`, пометка `refund_open` и без платежа Stripe; срок возврата клиенту — за юристом; замок `test_fb33_25h_refund_none.py`) ст.20 · 20-refund-none-mail — поздняя оплата при возврате `NONE` без Connect и банковский аванс по отменённой сделке: денег не вернули, владельцу ни письма, ни пометки, только WARNING (ревью D1, D3) — **вопрос владельцу, новый срез**.
    - ⏳ ст.20 · 20-no-owner-email — без `owner_email` или при сбое постановки письма свой статус отмены с возвратом после отказа Stripe не помечается и не повторяется (MEDIUM, ревью D3 круг 3) — решение владельца.
    - ⏳ ст.20 · 20-extra-kinds — `EXTRA_FLAGGED_KINDS=("order",)`: второй платёж у других видов; рассрочка билета без пометки (ревью D3) — решение владельца.
    - ✅ (сверено планом стопки 27 §1.4: `webhooks.py:477-484` `json.loads(payload)` после `construct_event`, сторож `test_25a_stripe_event_dict.py`; в `main` `70042de`) ст.20 · **25a-stripe-get (CRITICAL, давнее, вне волны 25-A)** — в stripe 15.4 (`uv.lock`) у `StripeObject` нет `.get`: `billing/webhooks.py::stripe_webhook` зовёт `event.get("id")`/`event.get("account")` у результата `construct_event` → `AttributeError` на ЛЮБОМ настоящем событии (проверено `construct_event` с подписью); объект `data.object` в `handle_event` — тоже `StripeObject` (~87 `.get` в `webhooks.py`). Тесты подают `dict`. В `connect.py` исправлено в 25a (`_val`). Чинить отдельным срезом: привести событие к `dict` (`event.to_dict()` / `json.loads(payload)` после проверки подписи) + замок на настоящем `construct_event` — **решение диспетчера/владельца**.
    - ✅ (26b `37d057f`, `3381cca`, `1f26e3f`; остаток — `26b-mandate-tails` → срез 27a) ст.20 · 25a-mandate-owner — мандат рассрочки не прочитан (сбой Stripe при создании плана) — план без мандата, доли молча пропускаются beat-ом; повтор вебхука мандат не дописывает (`create_plan` возвращает существующий) — письмо/пометка владельцу и дозапись мандата (MEDIUM ревью 25a).
    - ⏳ ст.20 · 25a-offline-owner — доля рассрочки, на которой Stripe «не отвечает» сутками, остаётся в графике без счётчика и без письма владельцу (только WARNING) — после N суток или к дате события писать владельцу (MEDIUM ревью 25a).
    - ⏳ ст.20 · 25a-rest — подписка платформы (`billing`) всё ещё на общем клиенте Stripe; поздний возврат держит вебхук до ~31 с — вынести в Celery (остаток 20-stripe-client после 25a).
    - ⏳ ст.25 · 25B-booking-time-flake — локально (прогон ~07:33 UTC, сессия 25-B) красные и без правок волны: `booking/tests/test_public.py::test_slots_page_renders_and_selects`, `::test_group_slots_page_shows_spots`, `test_services.py::test_service_slots_empty_state_offers_next_free`, `test_buybox_parity.py::test_no_slot_selected_hint_not_form`; на CI `0b8280a` зелёные — похоже, зависят от времени суток (слоты «сегодня»). Закрепить время в тестах (freeze) и сделать замок.
    - ✅ ст.25 · s25-tails (2026-12-14, ветка `claude/s25-tails`) — повторное ревью §50: T-68.2 (белый список `git_only` над потолком) и два MEDIUM денег (сбой `adopt_payer_email` не держит авто-confirm; пометка «Bezahlt — Bestätigung nicht gesendet» при несостоявшемся письме).
    - ⏳ ст.25 · 25B2-deposit-text — пометка «Bezahlt — keine E-Mail-Adresse» показывается и при `payment_state=deposit` рядом с «Rest offen» (a11y MEDIUM 25f): свой текст «Anzahlung bezahlt — …» (msgid в 5 `.po`) или флаг с видом; порядок пометок как у заказа (LOW).
    - ⏳ ст.25 · 25B2-unsubscribed — `adopt_payer_email` переносит `unsubscribed` с клиента того же адреса: транзакционное подтверждение оплаты не уходит, а `paid_without_contact` пометки не ставит (silent MEDIUM; правило заказа — решение владельца).
    - ⏳ ст.25 · 25B2-checkout-log — `except StripeError` в покупке Mehrfachkarte и сертификата без лога; IDN-адрес из `validate_email` Stripe может отклонить (25g) — WARNING с `exc_info` и, возможно, повтор без `customer_email` (silent MEDIUM).
    - ⏳ ст.25 · 25B2-rest (LOW) — `should_catch_up` без tenant (своя роль отмены); `customer_mailed` грубее `missing_customer_mails` заказа; отказ рассрочки только по пустому полю (не `clean_payer_email`, шире реального пути); у доплаты нет `warn_paid_without_contact`; лог `adopted` с видом/id для разбора владельцем (security LOW).
    - ✅ (25b, 2026-12-13: сироты → FAILED `tasks._fail_orphans`, окно `ENQUEUE_FAILED` от `created_at`, WARNING-счётчик старых pending, честный `requeued`; замок `test_fb33_25b_pending.py`) ст.20 · 20-d1-pending — старые PENDING-строки писем до D1 никто не шлёт (предложение: WARNING-счётчик в `retry_failed`, сироты `ENQUEUE_FAILED` → FAILED); окно повторов `ENQUEUE_FAILED` считать от `created_at`; счётчик `requeued` врёт при лежащем брокере (LOW, ревью D1 круг 2).
    - ✅ (25a, 2026-12-13: `charge_off_session`, `mandate_from_payment_intent` — `_payment_client`, `complete_oauth` — `_platform_client`; пустой `connect_id` — `InvalidRequestError` без сети; обрыв и `IdempotencyError` доли рассрочки — «не ответил», без попытки и письма. Остаток — подписка платформы на общем клиенте и поздний возврат из вебхука в Celery — новой строкой **25a-rest**) ст.20 · 20-stripe-client — PaymentIntent/mandate/OAuth/подписка на общем клиенте Stripe (до 80 с × 2); `ValueError` при пустом `connect_id`; ключ при «неоднозначной публикации»; `IdempotencyError` (409) трактуется как «не вернули»; вебхук держится до ~31 с — поздний возврат вынести в Celery (ревью D1).
    - ⏳ ст.20 · 20-mass-cancel — общий потолок вызовов Stripe при массовой отмене; beat-проход «второй шанс» при недоступном брокере (ревью D2).
    - ⏳ ст.20 · 20-d3-rest — литералы `_CLOSED`, `pay_state`; ложная пометка у номера при раньше проведённой выручке; повторный поиск тенанта (`orders/views.py:314`); ключ `once` при повторном сбое; `guest_cancel` (except-ветка) пишет письмо `cancel` → ложная пометка; LIKE по `dedupe_key` при не-C collation; `templates/…/_booking_card.html` никто не рендерит; правка роли статуса не требует права `geld.erstatten`; ручной возврат в Stripe пометку не гасит; запись/номер/билет — поздняя первая оплата к отмене «ohne Erstattung» при отказе Stripe не помечается; у билета нет `:retained`; нет надёжного `cancelled_at` у сделок (ревью D3).
    - ⏳ ст.20 · 20-d3-tests — характеризация вебхука не покрывает свои статусы, `payer_email`, SEPA тем же intent, Gruppenanfrage, `amount_total=0`, логи; pytest в транзакции идёт savepoint-веткой `settle_late_safely`, а не продовой (ревью D3).
    - ⏳ ст.20 · 20-d4-rest — `inbox.Message` анонимного треда без FK не стирается по Art. 17; анонимный тред без карточки + непринятое предложение — связи нет, `note` переживает стирание; `OfferLine.title`; гонка `accept_offer` в окне стирания и проверка блокера в CLI вне atomic (гипотезы); двойной счёт `notifications.offer`; вернуть предусловие в `test_public_expired_offer…`; замки: `valid_until=None` блокирует, двойник с FK не блокирует, пустой адрес не блокируется (ревью D4).
    - ✅ (25c, 2026-12-13: `orders.payments.awaiting_online_payment_q`, KDS и напоминание зовут его; замок `test_fb33_25c_await_q.py`) ст.20 · 20-await-q — общий Q «онлайн не оплачен, Checkout не завершён» в трёх копиях (`orders/views.py:141`, `orders/tasks.py:64`, `payments.payment_processing`) → `payments.awaiting_online_payment_q()` (ревью K).
    - ⏳ ст.20 · 20-type-active-log — `page_settings.type_active`: `except` → True без лога (ревью S1 security).
    - ⏳ ст.20 · 20-cscart-tenant — `cscart.apply_about` (~:1003) пишет `site_config` без блокировки; вторая запись полей `Tenant` в cscart без блокировки (S2).
  - **FB-33 стопка 20, сессия 20b (2026-12-05; передача `fb33-handoff-2026-11-24.md` §10):**
    - ✅ A1b (сессия 20c) — сообщения листа ожидания и 429 — в карточке `#buchen` (блок `flash_messages` пуст у `event_detail`), `join_waitlist` с e-mail длиннее поля — отказ у формы; было: ст.20 · 20-e1-msgs — сообщения листа ожидания и 429 без cookie выводятся `_base.html` над якорем `#buchen` (нужен вывод сообщений в карточке — срез A1); `join_waitlist` без проверки длины e-mail → 500 (`apps/events/services.py`, было до среза); тариф из слота не отмечен → шаг 2 закрыт; ссылка на первое поле в блоке ошибки (GOV.UK).
    - ✅ A1b (сессия 20c) — `CSP_NONCE_IN_HEADER = True`; nonce в `_base.html`, `_media_gallery.html`, `_point_map.html`, `_action_bar`, `_grid_view_script`, `_option_picker_script`, `_slider_script`; остальные инлайн-скрипты витрины (≈30 частичных шаблонов) без nonce — отчёты CSP (report-only) до переноса, см. `20-csp-rest`; было: ст.20 · 20-e1-csp — nonce у инлайн-скриптов `_base.html`, `_media_gallery.html`, `_point_map.html`; затем `CSP_NONCE_IN_HEADER = True` и снять strict xfail `test_event_page_rendered_inline_scripts_all_carry_nonce` — срез A1.
    - ✅ (стопка 28: 28a `42a4ebe` nonce у всех инлайн-скриптов, 28c `f2ac381` флаг `CSP_ENFORCE_STOREFRONT`, стенд 212 ✓; включение — ops `project-memory.md` §2) (стопка 28, 28a + 28c; предусловие pagecache закрыто SE-5a.1 — `test_se5a1_csrf_slot.py:456`) ст.20 · 20-csp-rest — nonce у инлайн-скриптов остальных шаблонов витрины (`_detail_tabs_script`, `_modal_script`, `_price_book_script`, `cart.html`, `product_detail.html`, `sections/*`, `promo_page/*` и др.: `grep -rn "<script" templates/storefront templates/community/space.html templates/konto/login.html | grep -v nonce` — `space.html` и `login.html` наследуют `_base.html`) до блокирующего режима CSP; замок — исходник каждого без `<script` без nonce. **Предусловие блокирующего режима:** `pagecache` хранит тело с nonce первого посетителя (`apps/core/pagecache.py` `_pack`/`_unpack`, `cache_storefront_page`) — на хите заголовок без этого nonce (или с новым), скрипты тела перестанут выполняться; до enforce — подменять nonce в теле на хите или не кэшировать тела с nonce; замок «хит кэша: nonce тела == nonce заголовка». **Вопрос владельцу:** задан ли `CSP_REPORT_URI` в `.env.prod` — с nonce в заголовке ≈33 инлайн-скрипта без nonce шлют отчёты нарушений со всей витрины (расход квоты Sentry).
    - ✅ ст.20 · 20-a1b-scroll (стопка 20d, 2026-12-06) — `scroll-mt-24` у `<section id="buchen">` события, 29 эталонов пересняты (прогноз 25 — grep показал 29), `GUARD_DIGEST` пересчитан координатором с пометкой «решение владельца», strict xfail снят; ветка `claude/fb33-stack20d-scroll`. Остаток — 20d-termine-scroll.
    - ⏳ ст.20 · 20-a1b-rest — лист ожидания после отказа не сохраняет введённое и не ставит `aria-invalid`/`aria-describedby` (было до среза); формат e-mail не проверяется; NUL в полях → `DataError` 500 (было до среза); все flash-сообщения на странице события выводятся в `#buchen` (вне экрана, если пришли без якоря); успех `role="status"` без фокуса.
    - ⏳ ст.20 · 20-s3-rest — галереи читаются через `objects` (корзина); `write_back_alt` читает строки целиком; «Medien» только `@login_required` без права; PDF в `<a href>` HTML не защищён; старые записи `MediaAsset` из прежнего `backfill` по `<img src>` (возможен чужой путь) — **вопрос владельцу**: разовая сверка командой `--dry-run` отдельным срезом.
    - ⏳ ст.20 · 20-o1-rest — общие миграции без `lock_timeout`; сканер `atomic=False`; грабля `idle_session_timeout`; `python -m django` обходит сторож; осиротевшие воркеры пула; `--stamp` с неизвестной группой → 0; текст WARN шага [8] при коде 70; подпись «жду» без имени при пробах.
    - ⏳ ст.20 · 20-e2-form-save — `form.save()` пишет столбцы вне формы и отпечатков из устаревшего экземпляра: у события `status` (публикация в другой вкладке → форма вернёт `draft` мимо FSM), `was_published`; `_LOCKED_COLUMNS` — список вручную (системно: брать у заблокированной строки всё, что не поле формы); комментарий `itinerary_i18n` «окно переводов» неточен (пишет только сидер).
    - ⏳ ст.20 · 20-o2-order — перенос: не дошедшие по сроку схемы — первыми (после замера на копии).
    - ⏳ ст.20 · 20-t1-locks — 10.7: путь живой группы акций в выборке `page_code_of_host`; 7.7: пункт меню/подвала (`apps/tenants/menu.py`, гейт `shipping`); 8.13: проверка самих дат карточек акций («bis dd.mm.» = `ends_at`).
    - ⏳ ст.20 · 20-m7b-csv — `search_log_report --format csv` пишет запрос посетителя без `csv_safe` (MEDIUM, было до среза); DATEV «Belegfeld 1» после апострофа 37 символов (`apps/finance/exports.py:75` — снимать опасный символ, не ставить апостроф).
    - ✅ ст.20 · 20-m7b-dead — M7d: `site_schema.url_for_path` снят (звали только тесты; адрес строит `window_links.page_url`). Ветка `rows is None` в `apply_type_scope` снята вместе с `_list_blocks_of`: наблюдаемого эффекта у неё не было (`detail_parts.own_draft` передаёт `cfg={}` — обход пустой; в путях `aufbau_draft` после `store_items`/`overlay` строки всегда список; достижима лишь формально при `host == ""` не главной, где строк «Liste» нет); `rows` теперь обязателен, семантика «нет строк — делать нечего» закреплена замком `test_type_scope_without_rows_touches_nothing`.
    - ✅ ст.20 · M7d · второй писатель `usp_bar` — снят: форма Студии поля `usp_text` не рисует и не шлёт; убраны разбор в `parse_content_sections`, `usp_to_text`/`text_to_usp`, контекст `usp_text`, возврат пунктов у устаревшей вкладки.
    - ✅ ст.20 · M7d · 1.6a `SECTION_STYLE_LABELS` — без правки: у старого конструктора подписи видов FAQ не рисуются (`window_owned.style` истинно у всех `STYLE_SECTIONS`; без окна остаётся одна секция `anfrage`, её вид «Farbband» в словаре есть). Словарь остальные места ещё читают.
    - ✅ ст.20 · M7d-rest (стопка 20d, 2026-12-06) — решения владельца 2026-12-06: снят `promo_grouping` («Nach Zeit»; сохранённое «time» гасит normalize, обзор — по группам; `GUARDS` 49→44, `GUARD_DIGEST` — координатор), снята группа «Feinschliff» Студии и действия шаблонов страницы (`use_page_preset:`/`add_type_block:`); сохранённые значения Feinschliff живут и при Save не сбрасываются; подпись «Kartenform» — закрыта решением владельца (общая подпись); ветки `claude/fb33-stack20d-M7d-fs`, `-M7d-pg`.
    - ⏳ ст.20 · 20-t2-standlib — стенды `fb33_m37_preview_stand.py` и `fb33_m2i34_c5_window_stand.py` — свой `sync_playwright` и счётчик мимо каркаса `standlib` (в `LEGACY_STANDS`); перенести на каркас при следующей правке продукта под них (ревью T2).
    - ⏳ ст.20 · 20-m7b-dead — после M7b мертвы ветка `rows is None` в `list_blocks` (≈1388, только тесты) и `site_schema.url_for_path` (только тесты) — срез M7d.
    - ✅ (ст.20, ED) ст.20 · 20-m7a-r8 — ветка превью R8 в `aufbau_draft.overlay` недостижима. — сделано: ветка снята (достигал её один старый замок с черновиком без `sv`, он удалён); замок поведением `test_s20_ed_r8_old_form_draft_of_object_is_not_shown` (черновик без `sv` не отдаётся, `overlay` не кладёт `object_structure.DRAFT_KEY`). Остаток — строка 20-ed-r8-dead.
    - ⏳ ст.20 · 20-ed-banner-edge — края снимка «Wo zeigen» по баннерам блока (ревью ED, было до среза): один баннер в двух блоках — «Abbrechen» одного возвращает места общего баннера и для второго; черновики главной без `data` у hero (до FB-29.2) — баннеров блока не видно, снимок мест пуст.
    - ⏳ ст.20 · 20-ed-r8-dead — после снятия R8 мертвы `object_structure.DRAFT_KEY`/`_state`/`schema_value` (≈336-358), перенос `DRAFT_KEY` в `norm` (≈2703-2707), `object_lift` в `site_schema.store_items` (≈4905-4909) и `detail_parts.object_lift` — кандидаты следующей стопки (сверить grep-ом перед снятием).
    - ⏳ ст.20 · 20-promo-empty-host — пустой сохранённый хост группы акций по R6 значит «без блоков», а перенос стопки 18 помечал такие группы «наследует» массово без сверки — **ops владельцу**: проверить на проде `promo_group:<md5>: []` в `site_config`.
    - ⏳ ст.20 · 20-m7e-undo-keys — `drop_legacy_page_keys --undo` после любой правки сайта отвечает «changed» (сравнение хэша всего конфига); откат «по адресам» (`--undo --keys-only`: вернуть только снятые ключи, если их адреса с тех пор пусты) — отдельным срезом; сейчас — id снимка в сообщении и ручное восстановление (ревью M7e №6); и `--undo`/перенос (`config_migration.undo`, `materialize_page_axes`) не считают несброшенный кэш витрины (ревью M7e круг 2, N6).
    - ⏳ ст.20 · 20-m7e-locks — ревью M7e круг 4 (LOW): нет замка на сверку встроенных типов под блокировкой (`guard` с `_live_builtins` — подмена второго вызова → RACED, ключ цел) и на «акции любого статуса» (тип только с черновиком → «встроенный тип», флаг не снимает); `live_builtin_keys` дважды на схему — можно одним агрегатом.
    - ⏳ ст.20 · 20-m7e-sys-style — стиль встроенного типа акций (`promo_groups["sys:*"].style`) перенос FB-31.7 не переносит (`migrate_groups` берёт группы только из `Promotion.group`): у типа с акциями `drop_legacy_page_keys` ключ не снимает — строка «встроенный тип — перенос не поддерживает (B3)», код ≠ 0; нужен перенос встроенных типов в хост `promo_group:<md5>` (вместе с 18d-1, стопка 23); тип без своих акций — сирота как у переноса (`orphan:`), снимается `--drop-orphans` (ревью M7e круг 3, №2).
    - ⏳ ст.20 · 20-m7e-kits — сидер китов `clothing` и `outlet` пишет `site_defaults.category_page_style` (замок `test_fresh_demo_kit_seeds_no_legacy_keys`, `KIT_LEGACY`): пересев демо вернёт ключ — повтор `drop_legacy_page_keys --apply` его снимает; убрать запись из сидера (`demo_kits`) отдельным срезом (ревью M7e №14).
    - ⏳ ст.20 · 20-ci-portal-clock — `apps/aggregator/tests/test_portal_home_ph11d2.py` (3 теста: `test_best_dot_marks_ending_today…`, `test_weekend_card_keeps_its_events…`, `test_best_does_not_repeat_items…`) красные в CI g1 на b2d45b4 (прогон ≈ 23:40 Берлин, суббота), локально через полчаса — 13 passed; стопка портал не трогает. Тесты зависят от часов (события «выходных» и «заканчивается сегодня» у границы суток) — заморозить время (`freezegun`/`timezone.now` в фикстуре) на будний полдень по Europe/Berlin.
    - ⏳ ст.20 · 20-a1-dup-messages — сообщения выводятся дважды: общий цикл `storefront/_base.html` (≈330) и свои петли страниц `cart.html`, `booking_slots.html`, `service_slots.html`, `stay_index.html`, `stay_detail.html`, `stay_cancel.html`, `stay_checkin.html`, `offer.html`, `angebot.html`, `anfrage.html`, `event_cancel.html`, `gift_voucher.html`, `message_contact.html`, `message_thread.html`, `_buybox_contact.html`, `_combo_config.html` (16). Правка: цикл `_base.html` — в блок `storefront_messages`, страницы со своим выводом переопределяют его пустым (ревью A1, MEDIUM; эталоны страниц).
    - ✅ (стопка 28, 28e `741ab10` — остаток: поле имени корзины; слайды шапки, motion-reduce и пауза ленты — сделаны 22a/22d, план стопки 28 §1.4) ст.20 · 20-a1-a11y-rest — ревью A1 (LOW): неактивные слайды шапки категории без `aria-hidden` (`_category_header.html:21`); затухание слайдов без `motion-reduce:transition-none`; `aria-invalid`/`aria-describedby` у поля имени корзины при серверной ошибке; автоход ленты без кнопки «Pause» (WCAG 2.2.2, рядом с 9.5).
    - ✅ (24a, 2026-12-13: правилом `static/src/app.css` `section#termine, section[id^="land-"] { scroll-margin-top: 6rem }` — разметка и охраняемые эталоны fb31p5 не тронуты; стенд `scripts/fb33_s24a_stand.py`) ст.20 · 20d-termine-scroll — `templates/storefront/tour_detail.html:81` `<section id="termine">` без `scroll-mt-*` (ссылка `#termine` :47, MEDIUM, WCAG 2.4.11) и `tour_index.html:26` `land-{{anchor}}` (LOW): тот же класс, что 20-a1b-scroll; меняет эталоны туров и, вероятно, сторож M6 — отдельный срез, отпечаток — координатор после ответа владельца (ревью 20-a1b-scroll, вне среза).
    - ✅ (сверено 24h, 2026-12-13: сделано в 22g — ссылки `?tab=` в `<nav>`, APG-скрипт, замки `test_fb33_s22_p0`) ст.20 · 20d-menu-tablist-nojs — `templates/tenant/site_menu.html:32-36` без JS `role="tablist"` с кнопками остаётся мёртвым рядом с `<noscript>`-ссылками (LOW, ревью A1-11.6); фокус и `aria-current` у ссылок — по a11y-ревью.
    - ✅ (24f, 2026-12-13) ст.20 · 20d-studio-toast-timing — тост STALE (`warning`) Студии гаснет за 2,5 с, live-область при загрузке: WCAG 2.2.1 (MEDIUM, давнее, ревью a11y S15; `templates/tenant/site_home.html`, точная строка — нет данных).
    - ✅ (24j, 2026-12-13) ст.20 · 20d-photo-patch-lock — патч фото читает опубликованный конфиг без блокировки (`apps/core/views.py:4330-4334`): гонка `_draft`/`_draft_ts`/`_draft_htx` (MEDIUM, давнее; ревью security и django S15, Л50).
    - ✅ (24i, 2026-12-13; «старые отпечатки при слиянии» и замок `collect()` — не тронуты) ст.20 · 20d-preview-draft-json-array — `site_preview_draft` (`apps/core/views.py:3963`): JSON-массив в теле автосохранения → 500 (LOW, давнее, ревью django S15); там же мусор в теле без записи в лог, старые отпечатки при слиянии, замок `collect()` — подстрока (LOW).
    - ✅ (24k, 2026-12-13) ст.20 · 20d-preset-realign — `apply_page_preset` в мастере не зовёт `realign_block_overlays` (LOW, давний дефект, ревью django M7d-fs).
    - ⏳ ст.20 · 20d-m7dfs-low — LOW ревью M7d-fs (все в одних файлах с M7d-pg): подсказка «edited on canvas» пропала у бизнеса без модулей; превью старой вкладки сливает `layout`; шаблон блока «Liste» теряет `speed`; ранний возврат снятых действий без сообщения (обходит «Unknown action.»); старая вкладка `cb_speed` и `layout.rows/speed` отбрасываются молча; нет замка смешанного POST для `keep_data`; мёртвое: `micro_templates`/`MICRO_TEMPLATES`, `select[data-thumb]`/`presetDiagram`, `quickCtl` layout/style, `CB_DATA_FIELDS` speed, `presets_for`, комментарии `site_home.html:288-289`, `_cb_row.html:151`; одна группа в раскрывашке.
    - ⏳ частично (24n: ключ `ends` снят) ст.20 · 20d-m7dpg-low — LOW ревью M7d-pg: `list_blocks.py:1177` ключ `ends` мёртв; устаревшие комментарии `apps/promotions/urls.py:13`, `public_views.py` (~807); `test_dl17` потерял инвариант «опубликованное не тронуто» — вернуть на другом ключе; подпись ссылки «Aussehen» без «Gliederung», «→» без `aria-hidden`; `test_lite_cabinet.py:114` проверяет исчезнувший хук; docstring `test_lay7_group_axis.py:285`; мёртвые msgid («Aktionsseite gliedern:», «Ansicht der Aktionsseite gespeichert.», «nach Gruppen (…)», «nach Zeit (…)», «Länger gültig», «Dauerhaft», «Nach Zeit», «Gruppierung», «Feinschliff») — по гейту i18n на верхушке.
    - ⏳ (→ стопка 23, макет сначала; решение владельца 2026-12-06) ст.20 · 20d-hidden-on — окно блока: «На каких устройствах показывать» (`hidden_on`); после снятия Feinschliff сохранённое `hidden_on` работает, править его негде; скрытую на устройстве секцию из Студии не вернуть.
    - ⏳ ст.21 · 21-amber — шапка события: белый текст на `bg-amber-600` (`templates/storefront/event_detail.html:30,102`, `_detail_buybar.html:11`) ≈ 3.2:1 < 4.5:1 (ревью a11y 21a; шапку срез 21a не трогал — 19 охраняемых эталонов `golden_fb31p5`, правка — с пересчётом `GUARD_DIGEST`).
    - ⏳ ст.21 · 21-lightbox-focus — общий лайтбокс витрины (`templates/storefront/_base.html:444-470`): окно `role=dialog aria-modal` не переносит фокус в себя и не возвращает его (MEDIUM/LOW ревью a11y 21e, давний).
    - ⏳ ст.21 · 21-slider-focus — `_slider_script.html`: стрелка, ставшая `disabled` в конце ленты, роняет фокус в body (LOW ревью a11y 21e, давний).
    - ⏳ ст.21 · 21-cal-utc — календарь дат события (21a): границы месяца и «сегодня» — проверить на стыке суток Europe/Berlin ↔ UTC (LOW ревью 21a).
    - ⏳ ст.21 · 21f-low — LOW ревью 21f (плитки «Wie anordnen» в три колонки): стенд без tr/uk и без зума 720×450; перенос слова на 390 с JS; скриншоты 390 без JS не показывают панель; имя снимка «Team(Ref)»; число колонок брать из данных, а не из неявной связи с `TILE_SECTIONS`.
    - ⏳ ст.21 · 21c1-low — LOW ревью 21c1 («Rückruf»): соль подписи куки на бизнес / префикс `__Host-`; приглушать повтор WARNING; тавтологичный замок потолка длины; текст ошибки называет только имя; ошибки Django без имени поля; «*» без пояснения; контраст placeholder и рамки поля; ошибка под полем; двойное объявление NVDA+Firefox (лимит — `role=status`); замок «_err внутри -msg»; лимит `/anfrage/` по голому IP; `shown` считается от сырого ввода; ratelimit молчит без кэша.
    - ⏳ ст.21 · 21i-low — LOW ревью 21i (прошедшее событие): `expires_at` Checkout ≤ конца события; контраст gray-400 на странице билета и в `_problem_cta`; сообщения отзывов попадают в `#buchen` (вместе с 20-a1b-rest); «Angebot anfordern» у прошедшего события; стенд 844×390; кнопка оплаты против `payable`; `except EventOver` в кабинете; листинги, портал и письма листа ожидания ведут на прошедшее событие; у `join_waitlist` нет своей проверки.
    - ✅ ст.22 · 10.1 — «in ★ bearbeiten» ≠ доступное имя: закрыто без кода (видимые слова входят в имя, WCAG 2.5.3 выполнено; ревью `planner` и `a11y-architect`, решение владельца 2026-12-08, план стопки 22 §11 №6).
    - ⏳ ст.22 · 2.8 — две группы радио одного имени: закрыть по отчёту стенда 22s (решение владельца 2026-12-08, §11 №7); найденное — строкой сюда.
    - ✅ (стопка 28, 28b `a1fe18a`, эталоны `c4249ce`) ст.22 · 22-countdown — обратный отсчёт с тиком 1 с (`templates/storefront/_base.html:648`, `_countdown_script.html:25`): WCAG 2.2.2 «auto-updating» — пауза или исключение «essential»; проверить, что не в `aria-live` (ревью плана стопки 22).
    - ⏳ ст.22 · 22-cover-clamp — `line-clamp-3` текста обложки (`_archetype_cover.html`) обрезает текст при 400 % (1.4.10; ревью a11y плана стопки 22).
    - ⏳ ст.22 · 22-cal-9px — `text-[9px]` в `_stay_calendar.html:35` — слишком мелкий текст (контраст после 22c1 проходит).
    - ⏳ ст.22 · 22-social-title — `title` дублирует `aria-label` у иконок соцсетей (`_social_icons.html:7`; ревью плана стопки 22).
    - ⏳ ст.22 · 22-anfrage-star — `_anfrage_form.html` ещё на паре «*» + sr-only «(Pflichtfeld)»: перевести на `_required_mark.html` и `_required_legend.html` (исключение `OUT_OF_STACK_STAR` в `test_fb33_s22_p0.py`; ревью 22f1).
    - ⏳ ст.22 · 22-arrow-names — стрелки шапки категории «Zurück»/«Weiter» → «Vorheriges Bild»/«Nächstes Bild» (новые msgid; ревью a11y 22a, 2.4.6).
    - ⏳ ст.22 · 22-lightbox-kbd — лайтбокс открывается только кликом по `<img data-lightbox>` (`_base.html`), с клавиатуры не открыть (2.1.1; ревью a11y 22a).
    - ✅ (стопка 28, 28f `3027a7b`/`16c3b53`) ст.22 · 22-menu-nojs — редактор «Menü» без JS: деревья и «＋ Punkt» строит скрипт, подсказки «нужен JavaScript» нет (ревью 22g; вкладки без JS после 22g — рабочие ссылки).
    - ⏳ ст.22 · 22-cal-dim — дни календаря номеров с `opacity-40` (`dimTooClose`) теряют контраст (ревью 22c1; намеренно приглушены — проверить на стенде 22s).
    - ⏳ ст.22 · 22-quote-nojs — CTA «Request a quote» в шапке категории без JS — мёртвая кнопка (`data-quick-url`, MEN-11); ссылка на `/anfrage/` или как есть — решение владельца.
    - ✅ (стопка 28, 28a `42a4ebe`) ст.22 · 22-banner-nonce — `_banner_slider_script.html` — голый `<script>` без `nonce` (у `_slider_script.html` есть); при строгой CSP витрины баннер не запустится (ревью a11y 22b, было и в `main`).
    - ⏳ ст.22 · 22-cabinet-smooth — плавная прокрутка из JS без `matchMedia` в кабинете: `templates/core/_deal_message_button.html:24` (через `stays/_stay_guest.html`), `templates/tenant/site_home.html:3764` (Студия); CSS-блок reduce на явный `behavior:"smooth"` не влияет (ревью 22d).
    - ⏳ ст.22 · 22-portal-stars — звёзды рейтинга `text-amber-500` на белом (≈2,1:1, WCAG 1.4.11) вне витрины: портал `templates/aggregator/portal_business.html:47,107`, `offer.html:43`; кабинет `tenant/google_reviews_settings.html:28`, `reviews/review_list.html` — тот же перевод на amber-700 отдельным срезом (ревью 22c4).
    - ⏳ ст.22 · 22e-arrows — инвентарь 22e узок: мелкие ссылки «→/←/&rarr;» text-xs/sm без цели 24 px — `products.html:23,44,90`, `offer.html:113` (в плане ошибочно «offer.html:105 не цель»), `termin_manage.html:30` (пара к `:32`), `withdrawal_form.html:6,11`, `gift_voucher_ok.html:10`, «назад» в детальных (`_blog_article:2`, `auftrag_status:7`, `booking_slots:11`, `event_detail:6`, `lehrer_detail:7`, `product_detail:6`, `service_detail:11`, `service_slots:14`, `stay_detail:7`, `tour_detail:12`), `legal:6`, `shipping_info:11`, `promotion_detail:20`; заменить замок по номерам строк сканом «`<a>` text-xs/sm со стрелкой → `min-h-`/`py-` или белый список» (ревью 22e).
    - ⏳ ст.22 · 22-dark-card-bg — тёмная тема и фон карточки Look'а: `templates/storefront/_base.html:63` `[style*="--sf-bg"] .sf-card { background: var(--sf-bg) !important; }` не ограничено `html:not(.dark)` (в отличие от `page_bg`, `_base.html:50`); светлые Look'и задают `card_bg: "#ffffff"` — при тумблере тёмной темы карточка белая, текст светлый (звезда ≈ 1,5:1, `gray-700` → `#d1d5db`); то же `.cb-box`. Правка — `html:not(.dark) [style*="--sf-bg"] …` + стенд dark (ревью 22c3, давнее).
    - ⏳ ст.22 · 22-review-low — LOW ревью задним числом (2026-12-09): счётчик отзывов `text-gray-400` рядом со звездой ≈ 2,5:1 (`reviews.html:15,20`, `_reviews.html:13`); звёзды `_testimonials.html:12,22,32,42,52` под `aria-hidden` без текстовой замены (`role="img" aria-label="N/5"`); в тёмной теме у подвала нет отклика на наведение (`.dark .text-gray-*` той же специфичности, что `hover:`); msgid P0 читается регэкспом построчно (многострочные записи не видны — polib по `linenum`); снимок `golden_s22_banner` включает общий скрипт слайдера (снимать разметку отдельно); замок 22e по номерам строк (→ `22e-arrows`); замок 22a — `bg-black/40` вместо порога ≥ `black/55`; лишние файлы в `golden_s22_banner` без записи в реестре не ловятся; апостроф uk ASCII/типографский вперемешку.
    - ⏳ ст.22 · 22-stand-presence-settle — `scripts/fb33_m3_9_owner_stand.py::settle` (и `standlib.settle`) ждут конечные анимации ≤ 5 с, а пульс бейджа присутствия после 22d — конечный 5×1 с: на витрине с `presence: on` каждая страница даёт «settle timeout» (98 в обходе 2026-12-09). Исключить `.sf-presence-ping` из ожидания (декоративный) или поднять окно до 6 с.
    - ⏳ ст.21 · 21p-low — LOW ревью 21p (телефон владельца): `public_phone` без `strip` (`"  "` → `tel:` с пробелами; докстринг теста обещает случай); замок онбординга не покрывает `onboarding.py:949`; витринная половина `test_owner_phone_is_not_a_filled_contact` идёт по пустому HTML (добавить адрес); grep-замок `owner_phone` без `scripts/`, `config/`, `static/`, `*.json`/`*.md`; пояснение «nicht öffentlich» в fieldset admin (без миграции); юристу — Impressum/Widerruf без телефона (второй канал по § 5 DDG, «soweit verfügbar»).
    - ⏳ ст.21 · 21c2-low — LOW ревью 21c2 («Rückruf» блоком): блок при выключенном модуле заявок пуст без сигнала владельцу (класс есть и у «Anfrage»; нужна строка интерфейса — ревью оценило HIGH, понижено координатором); «удалить» последнюю строку на «Anfrage» = скрыть без пояснения (вопрос владельцу); отметка `pending` живёт 30 с (короткий TTL + продление на `done`); строка, скрытая на одном устройстве, считается невидимой везде (плитка снимается); ложный конфликт старого черновика «Anfrage» при добавлении «Rückruf» (снимать умолчание по id `rr-anfrage`); сообщения на «Anfrage» выводятся дважды (`anfrage.html` + `_base.html` `flash_messages`; так же `cart.html`, `offer.html`, `angebot.html`, `stay_detail.html`, `booking_slots.html`); в пути без видимой строки ввод не возвращается; гонка «строку скрыли между показом и POST»; блок над h1 в `page_flow`; сводка ошибок без имени поля; двойное объявление `alert`+`describedby`; одинаковые имена двух форм; пустое место второго экземпляра в предпросмотре; стенд без визитки; honeypot только `class=hidden`; потолок 30 блоков против умолчания; старый путь вставки Студии `apps/core/views.py:2459` без гейта модуля; замки `limited`/`failed`, константа ожидания, `apply` с `tpl:` в плюс; лог «поглощён» до исхода.
    - ⏳ ст.21 · 21a2-low — LOW ревью 21a2 (вид «Weitere Termine» в «Wie anordnen»): a11y — `th`/`abbr` в `_event_dates`, `aria-current` у дня, `tabindex` цели дня, `motion-reduce`, дата плитки для чтеца; подсказка «nur für diese Veranstaltung» (нужен msgid); объявление «Übernommen»; фокус на заголовок панели, когда select не был в фокусе (Safari); лог в `_lift_view`; связь `view_field` по строке; `_without_unseen_view` шире докстринга; ложный конфликт «Zeilen» при отсутствии поля; `losses` не называет равный ключ; сохранённый выбор, совпавший с новым общим видом, отвязывает событие — строку о виде в списке отличий копии проверить. После правки «Abbrechen» (`8416bf2`): комментарий `_settle_view` неточен (старый черновик сюда попадает после «Abbrechen» окна вида); ветку `if base_view: sec[key] = base_view` не покрывает ни один тест — замок «объект с ключом, строка черновика без поля → окно → Kalender → Abbrechen → ключ базы».
    - ⏳ ст.21 · 21-cache-settings — смена вида дат события в настройках сайта: кэш страницы сбрасывается только публикацией (`bump_storefront_cache`) — проверить путь записи `event_dates_view` в срезе 21a2 (LOW ревью 21a).
    - ⏳ ст.21 · 21-grid-gap-private — `siteui.gap_class` читает приватный `siteconfig._GRID_GAP` (LOW ревью django 21e): вывести публичное имя рядом с `LAYOUT_GAPS`.
    - ⏳ ст.21 · 21-contact-email-hint — ответ владельца 27 (2026-12-07): почта входа показывается на сайте и в Impressum при пустой контактной почте (закон требует e-mail) — код не трогать; подсказка в кабинете «заполните контактную почту».
    - ⏳ ст.21 · 21-hidden-device — ответ 29: строка «Rückruf», скрытая на одном устройстве, считается невидимой везде (плитка главной снимается) — смягчить позже.
    - ⏳ ст.21 · 21-rueckruf-input-back — ответ 31: в пути без видимой строки блока «Rückruf» введённое не возвращается в форму.
    - ⏳ ст.22 · 21-safari-focus — ответ 33: окно блока, Safari — после выбора в списке фокус уходит на заголовок панели (`static/js/aufbau.js`); к стопке 22 (доступность и дизайн).
    - ⏳ ст.21 · 21-module-off-note — ответ 34 (HIGH silent-failure 21c2, перенесён владельцем): «Rückruf» и «Anfrage» при выключенном модуле заявок пусты без сигнала в редакторе — пометка «модуль выключен» в редакторе, один пункт на оба блока (новый msgid).
    - ⏳ ст.21 · 21d1-low — LOW ревью 21d1 (поле «empfohlen»): у флажков формы кабинета цель < 44 px на 390 — общий `templates/catalog/_pf_field.html:13` (a11y MEDIUM, старый долг всех флажков; правка заденет эталоны — отдельным пунктом); без JS вкладки формы акции скрыты (старый долг); «один писатель» `empfohlen` (форма, авто-повтор, ручной повтор) — замок при третьем пути; сброс кэша витрины на активации/паузе/завершении/удалении/`publish_built`/beat — свести в FSM (окно до 120 с, было и раньше); кэш не сбрасывается при форме с ошибками, но сохранённых фото (ветка FB-18b); lost-update полного `save()` формы акции из двух вкладок (общий, не новый); замок «`id_empfohlen_helptext` один»; проверочный круг: быстрая акция и публикация из Telegram (`publish_built`) кэш витрины не сбрасывают (было и раньше); тест повтора — проверка `value="True"` отрисованного скрытого поля; переход ✏️ Telegram → веб (`?entwurf=`) с флагом без теста.
    - ⏳ ст.21 · 21a3-low — LOW ревью 21a3 (пункт «wie die Website»): `_own_overlay` не лечит строку без поля в черновике БЕЗ копии при ключе сохранённой копии — окно показывает «wie die Website», «Übernehmen» без изменений даёт копию без ключа (только в состоянии конфликта); лечение в `_own_working` без замка; окно, открытое до деплоя, при «Übernehmen» закрепит общий вид (переходный случай); без JS после «Übernehmen» фокус на `schema-panel` (наблюдение стенда, как в 21a2).
    - ⏳ ст.21 · 21g-low — LOW ревью 21g («Nur Text»): `select#id_listing_sort` без имени на 390 (`templates/storefront/listing.html:80`, «Sort» — `hidden sm:inline`; старый дефект, нашёл стенд); `_promo_card.html:109` у nur_text — `pr-14` на всей колонке; ✎ билдера (`top-2 right-2`) перекрывает сердечко 44 px в режиме правки; `aria-label` сердечка не обновляется скриптом при переключении (старое); склейка `trans` + `: {{ p }}` вместо `blocktrans` в подписях кнопок; `title=""` у плитки формы без подсказки; длинное имя ссылки карточки (описание внутри `<a>`); неиспользуемые msgid «Compact with photo», «Kompakte Zeilen» и исключение в `test_fb33_m3_4b_card_labels.py:147`; подсказка формы «Nur Text» пустая (нужен msgid); снимок 844×390 стендом не снят.
    - ⏳ ст.21 · 21h-low — LOW ревью 21h (подтверждение смены типа «Felder»): `form_state` с deepcopy считается трижды за POST (`aufbau_draft.py` ~908–918); возврат к сохранённому типу после подтверждения в черновике спрашивает снова (сверка с черновиком, а не с сохранённым, `form_spec.py` ~203); после «Abbrechen» с клавиатуры основной обработчик держит select в `waiting` — следующий Tab/Enter шлёт пустой POST и «Übernommen.»; подмена панели под открытым диалогом — блок `role="alert"` поверх диалога, устаревший `form_ask` до следующей правки; после ответа на диалог, открытый по Tab, фокус на select, а не по ходу Tab; h3 диалога без кольца `focus-visible`, `aria-describedby` select'а включает кнопки; «Abbrechen» блока совпадает с «Abbrechen» окна (нужен msgid «Art behalten»); поведение H1/H2 держит только стенд `fb33_s21h_stand.py` (в CI нет); POST «Texte» того же окна при висящем `form_ask` без замка якоря.
    - ⏳ ст.21 · 21d2-low — LOW ревью 21d2 (полосы акций): каждый C-блок полосы — свои запросы, без памяти на запрос и замка числа запросов (до 30 одинаковых блоков на странице); полоса + Merkzettel делает страницу некэшируемой (`pagecache.py` ~216; вопрос закрыт решением владельца 2026-12-08: полосы остаются, кэш — SE-5a.1); смена статуса / флага `empfohlen` не сбрасывает кэш витрины (до 120 с; давнее); отбор «Demnächst» в двух местах (`promo_parts.py`, `list_blocks.py:243`) — общий `upcoming_qs()`; `normalize_page_blocks` падает TypeError на нехешируемом `key` (давнее, 500 вместо отказа); блок полосы сохраняется при выключенном модуле акций (рисуется пусто) и предлагается в «+ Block»; «Empfohlen» без `ends_at > now` (как основной список); полосы под списком — после пагинации и на каждой `?seite=N`; неточный докстринг `strip_sides`; ⏳/🗓 без `aria-hidden`, счётчик «· N» читается «Punkt N»; чип Sprungleiste не переносит фокус; название акции без перевода без `lang="de"` (теперь и в C-блоках); нет сводки у строк полос; подпись «Empfohlen» в «+ Block» двусмысленна; tr «Später» = «Sonraki» (лучше «Daha sonra»), разные формы uk у «Endet bald»; `bool("false")` при нормализации; мёртвый контекст `ending_soon`/`upcoming_groups` во вьюхе; пустой блок в превью ничего не рисует; граница недели по Berlin без замка.
    - ⏳ ст.21 · 21-save-focus — без JS после «Speichern» в «Seitenaufbau» фокус уходит на `body` (наблюдение стенда 21d2 на promos и главной; общее поведение сохранения, вне среза).
    - ⏳ ст.21 · 21a2 — выбор вида «Weitere Termine» (Zeilen/Kacheln/Kalender) в окне блока и у объекта своей структуры: ответ владельца 2026-12-07 — свой вид у объекта (ключ вида в структуре v1); путь — `studio_pages.SETTINGS`, `site_schema.SETTING_ROWS["event"]`, `page_settings`, вкладка «Wie».
  - Учёт сводки (M7-0, сверка счётом): было 126 строк-пунктов (115 в блоках стопок 1–6 и 8–12 + 11 строк стопки 7; в строке
    бывало несколько дел) = 192 дела: 104 (`roadmap-stacks-2-7.md`) + 66 (`roadmap-stacks-8-12.md` A–E) + 16 (ст.7, `7.1`…`7.16`)
    + 6 уже отмеченных ✅ стопки 8 (`8.16`…`8.21`); плюс 52 дела передач (F1–F33, G1–G12, H1–H6, I1). Все 244 номера выше; чистые 🔁
    передач без своей строки — F33, G8, G9, G12, H6 (указатели на блоки A–E). Стало: 210 строк, из них 46 ✅ (36 отмечены этой
    сводкой) и 6 новых `S13-*`.
- **FB-33 M2i-5 (a11y-architect, отложено):** после ↑/↓/Entfernen/«+ Frage» во вкладке «Felder» фокус
  не возвращается на этот вопрос — `aufbau.js` при открытом окне намеренно пропускает фокус по якорю;
  нужна правка JS (фокус по id вопроса после подмены панели) со стендом 1440/390 — вместе с M3-5a (в M3-3 не делалось).
- **FB-33 M2i-5 (SHOULD security-reviewer, не сделано):** предупреждение во вкладке «Felder» при смене
  типа вопроса, на который уже есть ответы, — готового способа узнать нет (ответы зашифрованы, поиска нет);
  старые заявки и так показывают снимок (замок `test_fb33_m2i5_window_ui`).
- **FB-33 M2i-5 (S0, найдено grep'ом):** в `apps/core/views.py` (строки ~4804, 5123, 5246, 5268, 5495, 5526,
  5552, 5632, 5775, 6043), `stays/views.py:1450`, `aggregator/account_views.py:131`, `tenants/menu.py:1060`
  остались самодельные проверки `next` (`startswith("/") and not startswith("//")`) — `/\host` они пропускают.
  Перевести на `owner_login.safe_next`/`local_next` отдельным security-срезом с тестами (в M2i-5 исправлены
  `jobs._safe_next` и `inbox._safe_next`).
- **FB-33 M2i-2 (ревью 2026-11-20):** `Job/Order.custom_answers` (зашифрованный JSON) грузится со строкой; при нагрузке — `defer("custom_answers")` в больших списках и выгрузках, где ответы не нужны.
- **FB-33 M2i (2026-11-19, architect):** анкета билета (`Event.questions` — подписи, ответ под ключом-текстом вопроса; `apps/events/registration.py`) — перевести на общее ядро `apps/core/form_answers.py` (id `q<n>` и снимок подписи), не меняя событий в M2i.
- **FB-33 M2h (2026-11-19):** блоки «Hinweise» в корзине стоят в узкой левой колонке (2/3 ширины на
  1440) — широкие блоки (баннер, «Liste» в 4 колонки) там тесные; если владельцу нужно — место
  «Hinweise во всю ширину» над сеткой или ограничение видов блока в этом месте.
- **FB-32 S4/S6a (ревью 2026-11-18):** `cart_show_upsell` — и настройка типа страницы корзины,
  и видимость строки «Passt gut dazu»: если в одном черновике «Seitenaufbau» поменять обе, побеждает
  последний писатель (настройки). Свести к одному писателю (убрать ключ из настроек корзины) или
  сверять в `commit`.
- **FB-31.7 (решение владельца 2026-11-16):** перенос старых кодов шаблонов (`*_page_style`,
  `page_styles`, `promo_*_style`, `Category/Promotion.page_style`) в строки-оси схемы —
  команда `materialize_page_axes` (`--dry-run`, отчёт по схемам, шаг `deploy.sh`), прогон на
  копии БД, затем снос чтения `legacy_code` и перевод демо-китов/`sitetemplates` на оси
  (`docs/fb31-p6-cleanup-plan-2026-11-16.md`, срез B).
- FB-31 P6 отложено (LOW): кэш объекта на запрос в схеме объекта (5–7 чтений одной строки на
  показ); `apps/catalog/catalog_parts.py` → ядро `page_parts`; вкладка карточки объекта пишет
  `page_override` без `select_for_update` (окно гонки — миллисекунды после свежего чтения).

- **FB-29, остаток на 2026-11-14 (после R1–R4; сделанное — в `docs/build-log.md`).**
  *Ждёт владельца.* (1) Снять прежние копии слайдов (`site_config["heroes"]`, свои поля
  слайда в блоках «Banner»), менеджер слайдов Студии и `undo` — после сверки переноса на
  сервере. (2) Перенос собственных слайдов блоков на живых данных не прогонялся — первый
  деплой смотреть глазами.
  *Решения по смыслу (как есть, пока не скажут иначе).* (3) Все выбранные баннеры главной
  выключены или вне срока — одиночный заголовок. (4) Блок-место в «catalog» не действует для
  категории со своей схемой — баннер на месте по умолчанию. (5) Место по умолчанию без
  настроек (высота «schmal», стрелки) — настраивается блоком-местом. (6) Адрес фото баннера
  может вести на чужой сервер; запрет сломал бы перенесённые слайды с внешними фото —
  решать вместе с чисткой. (7) Обрезка «по размеру» — по центру. (8) «Zurück zum Standard»
  на вкладке объекта сбрасывает и положение своих блоков.
  *Функции на потом.* (9) свои блоки у тура — сделано (T1, 2026-11-14). (10) Потолок 120 объектов со своими блоками — общий на пять
  видов; копия события в серии переносит отличия, но не свои блоки; скрывать/показывать
  разделы может сотрудник с правом на раздел (без `website.edit`), свои блоки — только с
  `website.edit`. (11) Студия «Aufbau ändern» у объекта со своими блоками ведёт на его строку — сделано (T2).
  (12) Копирование товара — копировать и свои блоки. (13) Примеры в предпросмотре дизайна:
  нет у категорий, акций и на страницах-списках услуг/номеров/событий (только секции
  главной и каталог товаров). (14) Превью готовых дизайнов без скриптов пустые. (15) Поиск
  страниц у баннера фильтрует в базе — сделано (T3). (16) Колонки в узкой ширине — у
  встроенных списков главной и у своего блока «Liste»; прочие блоки-сетки (галерея) — нет.
  *Проверки.* (20) Локально `apps/booking` и часть `apps/catalog` в общем прогоне дают
  «DatabaseWrapper has no attribute schema_name» — загрязнение между тестами, на CI зелёные;
  `test_list_block_sources::test_event_block_queries_do_not_grow_with_cards` падает только
  локально.

- **FB-27 «Design» (2026-11-13).** (1) В «Empfohlen» выходят все сборки типа бизнеса (у
  магазина 14), на макете — 4: решить с владельцем, сколько показывать и по какому признаку.
  (2) Без скриптов превью в карточках пустые — при желании отдавать статичный снимок.
  (3) Готовый дизайн перезаписывает рамки, тени и отступы карточек (панель об этом говорит);
  сохранять значения владельца — отдельное решение.
- **FB-27 (2026-11-13), вывод «Liste» у блока списка.** В макете «Seitenaufbau» у «Wie» три
  кнопки «Raster · Slider · Liste»; витрина умеет сетку и ленту. Вывод строками (фото слева,
  название, цена) — новая функция `list_blocks` + шаблон; решить с владельцем, нужен ли.
- **FB-27 (2026-11-13), остаток границы со Студией.** (1) Наборы блоков страницы акций
  (`use_page_preset`, `add_type_block`) и шаблоны страниц главной ещё применяются из Студии —
  перенести в «Seitenaufbau» или снять. (2) Положение узкого блока (слева/справа) и скрытие
  на устройстве правятся в Студии — в «Seitenaufbau» контролов нет. (3) Оси блока «Liste»
  правятся в обоих местах. (4) Серверные действия вставки блока Студии (`add_block` и др.)
  из интерфейса недостижимы — снять вместе с переносом тестов на `site_schema.apply`.
  (5) Порядок секций страницы события — в Студии. (6) На телефоне подсказка пустой панели
  «Seitenaufbau» говорит «links», хотя схема стоит выше панели.

- **FB-27 R0 (2026-11-11, ревью django-reviewer) — остаточные окна «потерянной записи» в Студии.**
  Основной Save и автосейв закрыты (отпечаток структуры + блокировка строки). Не закрыто:
  (1) нестуктурные ключи (`page_settings`, `design`, меню, `notify`) — отпечаток их не видит, вкладка
  Студии, открытая до такой записи, при Save её откатит; (2) прочие писатели `views.py`
  (инлайн-правка, фото блока, версии, `_insert_list_block`, видео галереи) собирают конфиг из
  `request.tenant` начала запроса без блокировки. Решение — общий хелпер «lock → normalize →
  mutate → save»; часть уйдёт сама в R8 (Студия = только содержимое).

- **SHP-5 (2026-11-09):** приписка «zzgl. Versandkosten» есть у цены на детали товара, в корзине и в подвале; у цен в КАРТОЧКАХ листингов/акций/главной её нет — сверить с юристом, достаточно ли (обычно хватает рядом с каждой ценой), и при необходимости добавить в общую плашку цены.

- **AIS-4 v2 (2026-11-07):** сканированный PDF без текстового слоя сейчас даёт «bitte als Foto
  hochladen». v2 — рендер страниц (pypdfium2) → тот же путь фото W4-4; только при включённом ИИ.

- **W4-6c «Preis auf Anfrage» в каталоге города (2026-11-06).** Товар «nur auf Anfrage» без цены в
  городской каталог пока не попадает (`_product_snapshot` отбрасывает цену 0 — замок). Следующий шаг:
  листинг с `new_price=None` + «Auf Bestellung» (поле уже nullable) — сверить карточки портала,
  сортировку/фильтр цены, `portal_facets`, MCP, открытый фид. Там же: сортировка «Preis aufsteigend»
  на витрине ставит такие товары первыми (0), колонка `primary_action` в CSV-выгрузке, подсказка
  «übersprungen» в массовой правке цены помощника, фикс-наборы (ComboGroup) владельца с таким
  товаром и подарок PR-4 — сейчас не фильтруются (решение владельца, риск низкий).

- **Notifications: досылка «застрявших» PENDING (найдено ревью AIS A-3b, 2026-11-06).**
  `notify()` создаёт строку, затем ставит `send_notification.delay`; если брокер в этот миг
  недоступен, строка остаётся PENDING навсегда — `retry_failed` берёт только FAILED, а
  dedupe-ключ не даёт создать письмо заново. Касается ВСЕХ писем платформы. Нужен beat-проход
  «PENDING старше N минут → в очередь» с защитой от двойной отправки (status-check +
  select_for_update в deliver). Не делать походя — отдельный инкремент с замками.

- **a11y: контраст рамки полей `.ui-input` (2026-11-05, ревью a11y W4-2).** `--ui-line #e5e7eb` ≈ 1,2:1
  на белом — не проходит WCAG 1.4.11 (3:1) для границ полей; фокус — только смена цвета рамки
  (кольцо `--ui-accent-soft` почти белое). Правка глобальная (все экраны кабинета и мастера):
  рамка ≥ #6b7280 или `--ui-line-strong` + `:focus-visible { outline: 3px solid var(--ui-focus) }`.
  Отдельным инкрементом со стендом по экранам.

- **(2026-11-04, FLT) Хвосты фильтров.** (1) GIN-индекс на `AggregatorListing.city_tags` —
  нужен только около 50 тыс. листингов (замер database-reviewer: сейчас последовательный
  проход дешевле). (2) FLT-1f: «живое» число найденного в шторке до «Treffer anzeigen»
  (fetch счётчика) — по спросу. (3) Пилюля «Nur Aktionen» из макета портала не сделана —
  акции уже во вкладках. (4) Вертикальные порталы (FLT-2) получают ту же строку без правок —
  проверить глазами при первом запуске такого портала.
  (5) Кабинет: строка фильтров ещё не стоит на CRM (там один поиск и фильтр компании),
  «Ausgaben»/«Journal» (период) и Lager (свой поиск по коду, без пагинации) — по спросу;
  у «Nur Lieferungen» больше нет отдельной пилюли-переключателя (вход — подпункт сайдбара
  «Lieferungen» и шторка).

- **(2026-11-04, решение владельца «позже») Копия бэкапа вне сервера.** Ночной
  `scripts/backup.sh single` (cron 03:17, восстановление проверено) кладёт дамп и медиа
  только на тот же сервер. Внешняя копия включается без кода: в `.env.prod`
  `BACKUP_S3_BUCKET` + `AWS_S3_ENDPOINT_URL`/`AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY`
  (Hetzner Object Storage). Отдельный бакет/ключ только на запись — желательно.

- **KA-12 Z-5 — хвосты стойки (2026-10-25, ревью).** (1) Старая кнопка «Abgereist»
  (`action=fulfilled`) и доска переводят бронь в выезд без права `rezeption.edit` — свести гейт
  в `apply_action` для kind stay. (2) Индекс `(status, departure)` у `StayBooking` — когда броней
  станет много (Heute/виджет фильтруют по `departure`). (3) Колонки Heute режутся на 50 без
  подсказки «ещё N», виджет считает всё. (4) Виджет «Abreisen heute» теперь = «выезд сегодня»
  (включая выехавших), а не «ещё выедут». (5) Из плана: no-show-подсказка по `checked_in_at IS
  NULL` после выезда; JSON-LD `checkinTime/checkoutTime`; счёт фирме со стойки; деактивация
  категории с будущими бронями; «offen €» в Heute; `checkin_hour` как гейт раннего заезда.
- **E6.7g хвост (2026-10-25; сверено планом стопки 27 §1.4: телефон не перезаписывается — только пустой дозаполняется, `promotions/services.py:71-76`; остаток «оракул адреса» — решение владельца):** формы создания сделки (orders/booking/stays/events/jobs) ищут клиента по e-mail и могут перезаписать телефон существующего клиента — у сотрудника без `kunden.kontakte` это и запись контакта, и «оракул» существования адреса. Решать вместе: создание без права — новый клиент или только имя.
- ✅ **ЗАКРЫТО 2026-10-25 (E6.7g).** ~~KA-12 E6.7g — право `kunden.kontakte` по всем экранам (ревью безопасности E6.7e, 2026-10-25).~~
  Палитра Ctrl+K маскирует e-mail/телефон без `kunden.kontakte`, а список клиентов CRM (и вкладка
  «Kunden» продаж), карточка клиента, карточки сделок показывают контакты любому с `kunden.view`;
  поиск `?q=` по e-mail/телефону позволяет их угадывать. Сделать одним проходом: общий хелпер
  маскировки (уже есть `palette_search.mask_email/mask_phone`), все поверхности с контактами +
  поиск без право-зависимых полей; замок «staff без kunden.kontakte не видит ни одного полного
  адреса». Сегодня право только у владельца (пресет), дыра появится, как только владелец выдаст
  `kunden.view` без контактов.

- **KA-12 E4.2a хвост (2026-10-24, security-ревью B4a):** прямая запись к мастеру
  `/termin/<resource>/` (без услуги) не знает навыков/лид-тайма услуги — горизонт закрыт,
  остальное пред-существующее поведение. Решение владельца: скрывать прямую запись у
  ресурсов, привязанных к услугам навыками, или переводить её на услугу.
- **KA-12 E4.4a:** правила записи (буфер/лид-тайм/горизонт) правит и сотрудник — как цену
  и длительность; закрыть только владельцу — по решению владельца.

- **KA-12 E2.9b — входящие сообщения в две панели (DE-8).** Список тредов слева + тред справа на lg+.
  Тред-страница с поллингом/формами — отдельный инкремент со стендом (2026-10-24).
- **Массовая отмена с возвратом — синхронно в запросе** (≤10, как одиночная кнопка). При росте лимита —
  выносить возвраты в Celery с ключом идемпотентности.


- **B2-8a (2026-10-24): возвраты отдельными событиями.** `DealPayment.refunded_at` — одна дата на строку (дата ПОСЛЕДНЕГО частичного возврата); для точного Ist-среза при нескольких частичных возвратах в разных месяцах — таблица событий возврата. Плюс индекс `DealPayment.created_at` при ~100k строк (ревью БД).
- ✅ (SEC-D1/SEC-D3, сверено планом стопки 27 §1.4: `CONNECT_KINDS` `webhooks.py:70-90`, `PAID_STATUSES` `:220-224`) **KA-12 B2-5 (ревью безопасности 2026-10-24): сверка `event.account` во ВСЕХ денежных ветках
  вебхука Stripe.** Новая ветка `deal_balance` принимает событие только от connected account
  самого бизнеса и только с `payment_status == paid`. Старые ветки (`stay_deposit`,
  `booking_deposit`, `order_payment`, билет, сертификат) доверяют `metadata.tenant_schema` без
  сверки аккаунта и не проверяют `payment_status` (SEPA). Эксплуатация требует знать UUID чужой
  сделки. Нужен отдельный инкремент: `handle_event` уже получает `account`; перед включением
  проверки — убедиться по логам прода, что события Connect приходят с `account`.

- **CI-скорость (2026-10-23, KA-12):** ~15 тестов (billing webhooks/tasks, notifications-settings,
  t829, demo_hygiene) идут по ~60 с каждый — похоже на сетевой таймаут без мока; группа g1 CI выросла
  до 13–40 мин. Найти общий вызов (Telegram/Stripe/resolve) и замокать в conftest.

- **KA-W1 хвосты (2026-10-23, после батча C):** время самовывоза пока только в корзине —
  покупка по акции, принятие предложения и Anprobe его не спрашивают; неоплаченные заказы
  «на месте»/Vorkasse держат окно до ручной отмены (защита — максимум 3 будущих окна на
  контакт); при включённой опции без часов работы кнопка заказа видна, но заказ не
  принимается; две смены в день и срок изготовления по товару («Torte 48 h») — вне v1.

- **MC (2026-10-23, после KA-6 батча E):** ~30 мест с ручным разбором суммы
  `replace(",", ".")` (варианты, допы, смета, расходы, кассовые формы) — свести к
  `apps/core/money.py::parse_money` (одно правило тысяч/запятой на всю платформу).

- **Касса / TSE (KassenSichV), чаевые** (KA-11 В-6, 2026-10-23): НЕ в пилоте. Mini App
  не позиционируем как кассу до решения; при запуске — юрист + сертифицированная TSE
  (облачная), чаевые отдельной строкой. Источники: KA-1 ⚠️, KA-5b G-7.
- **GoBD 10 лет vs DSGVO Art. 17** для клиентов только с заказами/счетами (KA-H11):
  решение «нет» (не трогаем) — клиенты без резерва/брони номера вне обезличивания.

- **KA-H5 хвосты (2026-10-23, ревью счёта из сметы):** (1) «Wertgutschein vs Rabatt» в заявке
  определяется только совпадением `Job.voucher_code` с кодом `Voucher` с балансом; DC-5 кладёт туда
  же заметку владельца — нужна запись о погашении/привязка ваучера к сделке (миграция); (2) PDF счёта
  заявки доступен по двум путям (`/dashboard/finance/…` и `/dashboard/auftraege/<uuid>/rechnung.pdf`) —
  если finance станет owner-only, закрыть и второй; (3) номера Zusatzstoffe на витрине (прайс-лист,
  попап блюда) — как в PDF, общий источник `food.additive_numbers`.
- **KA-H4 хвосты (2026-10-23, ревью возврата денег):** (1) свой статус роли «cancelled» всегда
  возвращает оплату — нужен флаг «ohne Erstattung» (Storno kostenpflichtig) в редакторе статусов;
  (2) рассрочка билета R10 — автовозврата нет (только предупреждение), возврат всех долей по
  `InstallmentCharge` — отдельным инкрементом; (3) отмена оплаченной сделки сотрудником = возврат —
  решить, нужен ли гейт «только владелец»; (4) ЛК `account.cancel_booking` возвращает депозит без
  окна бесплатной отмены (было до KA-H4) — выровнять с правилом stays/events; (5) окно «захвачено,
  Stripe не ответил» — сверка beat-задачей по логу/состоянию «refunding», если появятся случаи.

- **T-8.30 хвосты (2026-10-20):** (1) ✅ T-8.30e (2026-10-21); долг оттуда закрыт T-8.30g (2026-10-21) — было: вне Telegram
  `redeem_detail`/`voucher_redeem` при `auto_redeem_on_scan` по-прежнему гасят по GET (так задумано
  для камеры телефона) — перевести на POST-подтверждение, если появится жалоба; (2) ✅ T-8.30f (2026-10-21): повторное открытие той же initData — до 3 входов с того же IP;
  (3) ✅ T-8.30f: пользователь в самой `OwnerTelegramLink.user_pk` (миграции 0003/0004).
  **Долг T-8.30f:** через релиз убрать чтение зеркала `site_config["notify"].owner_user_pk`
  в `links.still_owner` и `miniapp._owner_pk` (сейчас фолбэк для легаси-связей без
  `user_pk`; до удаления проверить в проде `SELECT count(*) FROM
  platform_bot_ownertelegramlink WHERE is_active AND user_pk IS NULL` = 0); запись зеркала
  пока оставлена;
  (4) проверить, что Caddy ПЕРЕЗАПИСЫВАЕТ `X-Forwarded-For` (лимиты `tgapp-ip`/`tg-start`).

- **(2026-10-20, T-10) Dockerfile: дайджест образа uv и хэши зависимостей** — `uv:0.11.32` закреплён
  тегом (лучше `@sha256:…`), `uv export --no-hashes` (лучше с хэшами + `--require-hashes`).
  Проверять только на реальной сборке образа (здесь сборки нет).
- **(2026-10-20, T-10 D-2) Отпечаток демо не видит файлы фото и код сидера** — после смены фото
  или логики `apply_kit` поднять `SEEDER_VERSION` или пересеять нужный кит `--kit X --recreate`.

- ✅ (сверено планом стопки 27 §1.4: `PortalBot.token = EncryptedTextField`, `aggregator/models.py:720`) **(2026-10-20, T-8.28) Токен бота портала шифротекстом** (`PortalBot.token` хранится
  открытым текстом; B5b — `EncryptedTextField` с data-миграцией, как `doc_number` MT-2).

- **(2026-10-20, T-8.14) GIN-индекс `jsonb_path_ops` на `AggregatorListing.city_tags`** — тема и
  `?merkmal=` дают seq scan; не срочно до ~50k листингов. Отдельной миграцией с
  `AddIndexConcurrently`; перед этим EXPLAIN ANALYZE фида тематического портала.
- **(2026-10-20, T-8.14) Избранное/сравнение на тематическом портале** не сужаются темой
  (`account_views`, `shortlist`) — свои сохранённые предложения жителя, не утечка; по спросу.

- **(2026-10-20, T-8.10h H-6) Сроки хранения строк уведомлений** — `notifications` хранит chat id
  получателя без срока; нужна очистка (например 180 дней) вместе с журналом доставки.
- **(2026-10-20) Datenschutzerklärung ПЛАТФОРМЫ** — нет абзацев про журнал поиска (T-8.21),
  подписки «Folgen» (T-8.7, T-8.10d) и ИИ-функции; плюс раздел 8 (бот) у бизнеса — юридическая вычитка.

- ✅ **ЗАКРЫТО SF-9/SF-10 (2026-10-19).** (находка M23b.4) Утечка mystery-цены на странице товара.** Rose-баннер акции в `templates/storefront/product_detail.html` печатает `target_promo.new_price` и процент и для `discount_style="mystery"` — секрет акции виден на карточке товара (каталог города и фид Merchant его прячут). Нужен гард как в `_discount_display`. Отдельно: при исчерпанном лимите акция остаётся `active`, корзина показывает промо-цену, а чекаут отказывает «Aktionslimit erreicht» — решение владельца (снимать акцию с витрины или продавать по обычной цене).
- ✅ **(2026-10-19, хвост SF-9) Mystery-акции на услугах/номерах — закрыто тем же коммитом ревью:** слой цены услуги/номера их не видит, форма запрещает такое сочетание.

- **В5 V5-5 (2026-10-17): сделки не считаются в предложениях `/o/<token>/`, публичной смете `/angebot/`, покупке Gutschein/Abo и Warteliste** — v1 покрывает заказ/акции/билеты/заявки/сообщения/брони. Цифры подделываемы (любой может прислать `ch=portal`) — для биллинга не использовать. Строка в Datenschutzerklärung про Referer (атрибуция одного перехода по Referer своего сайта) — за владельцем/юристом. Канал теряется при переходе на «похожий номер» и в месячной навигации календаря номера (Referer частично спасает).
- **В5 V5-4 (2026-10-17): показы не считаются в попапах карты и в таблице сравнения (shortlist)** — v1 считает только карточки `_cards.html`. Сигналы DNT/Sec-GPC не учитываем (агрегат без cookie); если решим учитывать — гейт в `portal_stats.should_count` для всех действий. Строка о показах в Datenschutzerklärung — за владельцем/юристом. Метка пред-гейта view (`first_sight`) при сбое записи не снимается — недосчёт одного просмотра на день, осознанно.

- **В5 V5-2 (2026-10-17): переходы к продавцу из отельной выдачи с датами не считаются.** Попап карты с `range_nights` ведёт напрямую (редирект `/weiter/<pk>/` взял бы листинг из БД и потерял даты). Если понадобится — передавать даты параметром в `weiter` (whitelist `von/bis`) или считать маячком. Фид и сводка жителю тоже идут мимо счётчика (v2, план §13).

- **В2 хвосты (django-ревью 2026-10-16, LOW):** (1) выручка резерва условной акции
  (`promotions/state_machine.py` ~116) = обычная цена × кол-во — для «2 für 1» завышена;
  (2) инлайн-правка цены на канве у условной акции пишет `price_override`, который
  не действует при условии и оживёт при снятии условия — спрятать `data-price-edit`
  у условных; (3) витрина при пустом состоянии товара пишет NewCondition в JSON-LD,
  а портал (В4) — нет; выравнивание по решению владельца.

- **DCC хвосты (2026-10-16):** фото-добор для плейсхолдеров `sg-*` (≈290 ключей; контактные листы Openverse `cc0,pdm` + просмотр глазами + `SOURCES.md`); сводный стенд Playwright портала после пересева (главная, 15 разделов, поиск, «рядом», 390/1440, de/ru); `seed_demo_tenants --refresh-events` (события демо протухают через 1–90 дней); гашение сигналов агрегатора на время сидинга; замер цены деплоя (`migrate_schemas` по +79 схемам — решение владельца Р-4: `--executor=multiprocessing` или сидить по спросу).

- **T-8.7 «Folgen» — хвосты (2026-10-15):** bounce-обработка писем (Resend webhook → снять подписки адреса); Telegram-канал подписки (`channel` — шов, Р-7); «Folgen» на разделе/районе на `/entdecken/` (нужна привязка города из реестра); ротация `follow_token` по расписанию; Р-П9b колокольчик на плитках разделов (решено «нет»).

- **T-8.8 хвосты (2026-10-15):** sitemap-index портала — когда упрёмся в кап 45 000 URL;
  `/llms-full.txt` — не делаем (полный список отдаёт фид); StrikethroughPrice в JSON-LD — только
  после данных «низшая цена за 30 дней» (§11 PAngV); `?ch=` на CTA страницы предложения
  портала (канал страницы, а не только фида) — по спросу; перевод на self-canonical страниц
  предложений (Р-1 B) — после пилота по факту. Ops: `sync_aggregator` после деплоя (старые
  листинги mystery-акций держат цену до пересинка).

- **⚠️ ВАЖНО — внешний Postgres и права на расширения (T-8.20, 2026-10-15; пометка
  владельца «важное»).** Миграция `aggregator/0023` выполняет `CREATE EXTENSION IF NOT
  EXISTS pg_trgm` (поиск опечаток и частей слов). В текущем single-режиме роль
  `POSTGRES_USER` образа — суперпользователь, поэтому проходит молча. При переезде на
  отдельный сервер или managed-Postgres (Stage 0, CLAUDE.md §9) роль приложения ОБЯЗАНА
  иметь право создавать расширения (владелец БД достаточно: `pg_trgm` trusted с PG13),
  иначе `migrate_schemas` остановится и деплой не пройдёт. Чек-лист переезда: (1) убедиться,
  что `pg_trgm` есть в `pg_available_extensions` целевого сервера; (2) либо дать роли
  владение БД, либо заранее выполнить `CREATE EXTENSION pg_trgm` суперпользователем
  провайдера (миграция идемпотентна — `IF NOT EXISTS`); (3) после переезда —
  `manage.py migration_state` + `manage.py rebuild_search_index`. Найдено
  database-reviewer при ревью T-8.20.
- **Студия: блок «Landing pages» панели иногда шире колонки (замечено стендами LB-3 и
  LB-4d-2, 2026-10-03/09).** На скриншоте сразу после перезагрузки билдера подсказка
  «Switch the preview to a page…» и плашка «Showing only blocks…» обрезаны по правому
  краю панели; замер через 4 с переполнения уже не показывает — дело во времени раскладки
  (вероятно, `<fieldset>` с `min-inline-size: min-content` до инициализации панели).
  Косметика, не регрессия: кандидат — `min-w-0` на `fieldset[data-scope="landing"]` +
  стенд-замер в момент первого кадра.
- **N+1 на карточках товара и акции (найдено LB-1a, 2026-10-02).** `Product.has_variants`
  — некешируемое свойство (`active_variants.exists()`), его зовут карточка товара,
  `Promotion.grundpreis` и `price_layer.attach_promos` — по запросу на товар (и больше:
  `in_stock`/`price_from` повторяют) на ВСЕХ поверхностях: главная, каталог,
  `/aktionen/`, блоки «Liste». `prefetch_related` не помогает (`.filter()` на related
  manager мимо кеша). Кандидат: предвычисленный признак/список активных вариантов на
  инстансе (одним запросом на страницу), который свойства читают первым; замок —
  число запросов страницы не растёт с числом карточек. Отдельный перф-инкремент.
- **Приватные медиа за proxy-вьюхой (после P0-2, 2026-09-09).** Гейт
  `apps/core/media_views.py` закрыл `imports/` и `documents/`, но две папки
  остаются публичными ПО ССЫЛКЕ осознанно, потому что приватить их без вьюхи
  значит сломать показ законным пользователям (в шаблонах стоит прямой
  `{{ img.url }}`): `community/` — фото в ленте заезда, доступ к которой
  fail-closed (`apps/community/access.py::role_of`), и `job_photos/` — фото
  клиента к заявке. Нужны: вьюха с проверкой доступа (образец —
  `apps/documents/views.py`), переписывание URL при рендере (в БД лежат
  `/media/...`) и перенос обеих папок в `PRIVATE_PREFIXES`. Туда же — гейт
  «файл принадлежит хосту» и префикс схемы в путях (P1 из плана P0).
- ✅ **P0-1 follow-up: токен вне тела.** Закрыто SE-5a.1 (2026-12-09, метки в теле и подстановка на выдаче) → SE-5a.1 (план `docs/se5a1-csrf-cache-plan-2026-12-08.md`), вариант «JS из куки» отвергнут: витрина работает без JS. Было: `_cacheable` перестал класть в общий кэш
  всё, что несёт `{% csrf_token %}`, сессию или flash. Замер на живой главной
  (`test_real_storefront_home_is_still_cached_by_default`): при дефолтном
  конфиге главная кэшируется, форма подписки/заявки — уже нет. Чтобы вернуть
  кэш и таким страницам: убрать токен из разметки, отдавать его JS из куки
  `csrftoken` (+ `ensure_csrf_cookie`-эндпоинт).
- ⏳ se5a1-rueckruf-home — снять запрет «Rückruf» на главной (`HOME_BANNED_BLOCKS`, ответ 20 стопки 21) после SE-5a.1 и его стенда B; отдельной задачей (ответ владельца 2026-12-08). Кука результата «Rückruf» (имя, телефон) обязана уводить ответ мимо кэша — белый список кук SE-5a.1.
- ⏳ se5a1-nested-mode — `apps/core/pagecache.py::_render_marked` при вложенном режиме подставляет во внутренний ответ метку nonce внешнего (ложный ERROR и повторный рендер); вложенных вызовов нет (ревью 2-го круга SE-5a.1, LOW-1, 2026-12-09).
- ⏳ se5a1-comment-siteconfig — комментарий у `HOME_BANNED_BLOCKS` (`apps/tenants/siteconfig.py:206-209`, `:2211`) называет причиной куку «Rückruf»; точнее — решение владельца, кука лишь условие снятия запрета; строка 2211 длиннее 100 (LOW-2, 2026-12-09).
- ⏳ se5a1-stand-guard-ttl — `scripts/se5a1_cache_stand.py`: при обрыве стенда сторож хита остаётся в Redis на `HIT_TTL` = 600 с (следующий прогон в этом окне видит чужой сторож); снимать `cache_drop` в `finally` (ревью 2-го круга стенда B SE-5a.1, MEDIUM M1, 2026-12-09).

- **SSE для чата (M22b, отложено 25.06, зафиксировано 2026-08-01):** тред клиента и
  кабинет живут на поллинге (5 с) + индикатор «печатает» на кэш-флаге — этого
  достаточно и не несёт инфра-рисков. Server-Sent Events — отдельная инфра-задача
  (ASGI, пул воркеров, буферизация в Caddy, backpressure на длинных соединениях);
  делать спланированно, не в автоцикле.
- ~~**i18n характеристик и FAQ услуги (`Service.attributes`/`faq`)**~~ и
  ~~**группа акции (`Promotion.group`)**~~ — **ЗАКРЫТО 2026-08-01**
  (`docs/i18n-owner-content-plan-2026-08-01.md`): оверлеи `attributes_i18n`/
  `faq_i18n` (миграция `booking/0020`, поэлементно через `apps/core/i18n_seq.py`)
  и `group_i18n` (миграция `promotions/0024`, ключ фасета `?gruppe=` остался
  плоским) + рендер `*_localized` + per-locale ввод метки группы в форме акции +
  проход в `demo_i18n.translate_tenant_content` и 66 строк × 4 словаря.
- **Свободные метки вариантов/опций/доп. услуг** (`ProductVariant.label`,
  `ProductOption.label`, `Extra.label`) — тот же класс «free-text владельца на
  витрине», переводов нет. Отложено решением владельца 2026-07-09
  («variant/modifier labels — отдельным решением»); механика для фикса готова
  (`i18n_seq`/`resolve_overlay`).
- **`Service.attributes`/`faq` не редактируются в кабинете** — поля завёл UA4-3,
  форма услуги их не показывает, наполняются только демо-китами. Отдельная задача
  (фича, не i18n); появится форма — per-locale ввод добавится паттерном Ф1.
- **Multi-axis варианты товара (цвет×размер) + фото на вариант** — гэп движка для
  Boutique/Mode (market-gap-a1a2 D3, CONFIRMED_MISSING, размер L): сейчас варианты
  одноосевые. Владелец 2026-07-10: «ок» = в roadmap после демо-волн; демо clothing
  идёт с размерами S–XL одноосево.
- **Таймслоты туров (product → слоты одного дня)** — гэп T6 (market-gap-a6,
  pretix/Regiondo-модель) для tour_operator: сейчас слот = booking-услуга либо
  отдельное Event на дату. Владелец 2026-07-10: «ок» = в roadmap; демо туров
  строится на текущем движке.

- **C1-Telegram (дайджест владельцу в Telegram):** chat_id ВЛАДЕЛЬЦА нигде не
  хранится (TelegramLink — только клиенты). Нужен /start-биндинг владельца
  (поле owner_chat_id на TelegramBot или отдельная привязка) → потом
  notify(channel=telegram) в send_digest_for_tenant. MVP C1 — email (2026-07-03).

- **CM-3, остаток:** авто-черновики из ТОВАРОВ сознательно не делаем (шум при массовом
  импорте/CSV); при желании владельца — префилл-кнопка «Teilen» на форме товара (5 строк,
  паттерн blog_edit). Авто-ПРАВИЛА («каждую новую акцию — сразу в каналы») — уже есть
  фактически (Promotion→active публикуется автоматом); правила для блога/событий — при
  спросе.

- **Per-page хост C-блоков (решение владельца 2026-07-03: ПОКА НЕ ДЕЛАЕМ).** Пакет
  UC2-3(b) (hide-управление секциями info) + UC3-2 (hidden_on+width на детали/листинге) +
  слайс 3 UC2-2 (инсертер C-блоков вне home) требует per-page хранения секций
  (расширение normalize — горячее). Анализ/дизайн готовы: `uc2-3-page-scope-plan-2026-07-02.md`,
  `uc2-2-oncanvas-plan-2026-07-02.md §2`. Вернуться по запросу владельца.

Ремарки, всплывшие по ходу работы. Фиксируем сразу, чтобы не терять между сессиями.

### Волна «Склад-2 / ERP-расширение» — отложено флажком (владелец 2026-07-08)
Крупная СЛЕДУЮЩАЯ волна поверх склад-леджера (U-D3 + T1–T5). Три эпика, каждый —
отдельный трек с миграциями; делать отдельной волной по решению владельца. Границы
уже отмечены в `docs/ud-stock-t5-plan-2026-07-08.md §7`.
- **Chargen / MHD (партии + срок годности) — для еды.** Модель `Lot`/`Charge`
  (product/variant, qty, mhd-Datum, received_at); приёмка по партиям; FEFO-выбор при
  продаже/списании; алерты «скоро истекает»; связать с Verderb-списанием (reason уже
  есть в T3) и с истёкшими партиями. Затрагивает движение остатка (привязка к партии).
- **Мультисклад (несколько локаций).** Склад/локация (Filiale/Lager) как измерение
  остатка: `StockMovement += location`, остаток и реконсиляция per-location, переброски
  (Umlagerung). Затрагивает модель счётчика (сейчас один `stock_quantity` на сущность).
- **Закупки / поставщики (модуль M12).** `Lieferant` (поставщик) + `Bestellung`
  (закупочный заказ): Bestellvorschlag (T5) → черновик заказа поставщику → приёмка
  закрывает заказ и книжит Wareneingang. Связывает `cost_price` (T5) с реальными
  закупочными ценами/условиями.
Точка встраивания: после текущих приоритетов; каждый эпик — план-доком до кода.

### SEO-модуль v2 — прогрессивные/адаптивные настройки + AI-SEO (идея владельца 2026-07-02)
Поверх уже сделанного (per-entity JSON-LD UA4-4b, sitemap/robots, `Hotel`+SEO A5):
- **Заготовки-шаблоны мета** (title/description/OG) с подстановками-плейсхолдерами
  (`{name}`, `{price}`, `{city}`, `{category}`, `{tenant}`) — per-тип страницы
  (главная/листинг/деталь/категория) и per-сущность override; настройка в кабинете
  (вкладка «SEO» в билдере или настройках), live-превью сниппета.
- **Прогрессивность:** разумные дефолты из архетипа (ничего не настраивал → уже хорошо),
  прогрессивное раскрытие («Обычный/Эксперт» как в билдере).
- **Адаптация под ИИ (GEO/LLM):** `llms.txt` на витрине тенанта, чистые семантические
  заголовки, расширение JSON-LD (FAQPage из FAQ-секций UA4-3, Offer/PriceSpecification),
  контроль индексации AI-краулеров (GPTBot/ClaudeBot/PerplexityBot) в robots per-tenant.
- Точка встраивания: после U-B (листинги дадут новые страницы под мета-шаблоны) или
  малым треком параллельно U-C; мета-title листинга услуг/номеров — первый кандидат.
  Согласовать объём/приоритет с владельцем перед стартом.

### Aggregator Stage 3 — единая корзина агрегатора (отложено 2026-06-21)
Заказ из НЕСКОЛЬКИХ бизнесов одним чекаутом → разбивка на per-tenant заказы.
Крупный архитектурный эпик; разложен, ждёт решения владельца по двум развилкам.

**Сложности:**
- Кросс-схемность: заказы (`apps.orders`) живут в схеме тенанта, агрегатор — на
  `public`; единый чекаут пишет заказы в несколько схем (`schema_context`).
- Нет витрины заказуемого каталога на `public` (агрегатор листит акции/stays/
  события — это брони/билеты, не «товар в корзину»). Нужен синк каталога C&C.
- Оплата: split по бизнесам (Stripe Connect, application fee на каждого) — тяжёлый
  отдельный слой поверх P2.5.

**Разбивка:**
- **AG1 — каталог в агрегаторе:** синк заказуемых товаров C&C в `public` (как
  листинги). Предусловие.
- **AG2 — единая корзина (public):** структура `(tenant, product, qty)` в сессии +
  add/remove на карточках агрегатора/портала.
- **AG3 — мультибизнес-чекаут:** один флоу → `create_order` в каждой схеме через
  `schema_context`, подтверждение со всеми кодами. v1 — оплата при получении.
- **AG4 — split-оплата (позже):** Stripe Connect per бизнес, application fee.

**Развилки (решение владельца):**
1. Что класть в корзину: **(A)** только Click&Collect товары еды/ретейла
   (рекомендация — осмысленный мульти-ресторан food-cart, нужен AG1) vs **(B)**
   расширить на акции/предзаказ.
2. Оплата v1: **оплата при получении** (рекомендация — без Stripe-split) vs сразу
   онлайн-split (AG4).

Рекомендация: A + pay-on-pickup, фазами AG1→AG2→AG3, AG4 позже. Старт — AG1.

### Витрина/корзина — что осталось (после UX-итерации R1–R5 + точки самовывоза)
- **Скидка от акции на плитке товара (запрос владельца 2026-06-19).** Товары сами
  скидки не несут — скидка живёт в `promotions.Promotion` (механизм брони/акции,
  отдельный от Click&Collect-заказа). Чтобы показывать «старая→новая цена» на
  карточке БЕЗ расхождения, нужно, чтобы и заказ C&C считал цену со скидкой
  активной акции на товар. План: helper `attach_promo_prices(products)` (один
  запрос активных акций по product_ids → атрибуты old/new/percent на product) для
  карточек; `create_order` применяет скидку активной акции к строке товара. Отдельный
  инкремент (трогает ценообразование заказа).
- **Полные филиалы (Standorte).** Сейчас — лёгкие «точки самовывоза»
  (`Tenant.pickup_locations`, выбор в корзине). Полноценные филиалы со своим меню/
  остатком/часами/QR — крупный отдельный проект (решение владельца: позже).
- **Автозаполнение форм брони/события/Übernachtung** вошедшим клиентом (CA4 сделал
  только чекаут заказа; контекст `account_customer` уже доступен на всех витринных
  страницах — осталось проставить `value=` в формах `/termin/`, `/veranstaltung/`,
  `/unterkunft/`).

### ТЗ: настройка нижнего меню витрины в кабинете (визуальный конструктор)

> **✅ РЕАЛИЗОВАНО 2026-07-03 через доводку S7-билдера (решение владельца:
> «довести существующий», не отдельный bottom_nav-ключ).** Состав/порядок/
> подписи давно настраиваются в /dashboard/site/menu/ (fieldset «Bottom
> menu»); доведено: узел-корзина в кастомном меню получает акцент
> (kind=primary) + бейдж позиций (context.py, S7-ветка), кап 5 был, подсказка
> о лимите и семантике корзины — в билдере. Недоступные модули и так не
> предлагаются (archetype_targets по active_modules). Легаси без кастом-меню —
> авто-таб-бар T2b без изменений (замки test_action_bar). Пункты konto/suchen
> — по-прежнему ждут Tier 3 ЛК / поиска витрины.

**Контекст (решение владельца 2026-06-19).** Витрина получает мобильное нижнее
меню (sticky tab-bar в стиле приложения; референс владельца — иконка+подпись,
корзина акцентом). Владелец должен **настраивать его сам** в кабинете
`/dashboard/site/` — в том же разделе, где живёт визуальный конструктор сайта
(сейчас секции/навигация/шаблоны M20; drag-drop — Stage 3). ТЗ ниже — для
итерации «бизнес настраивает нижнее меню визуально».

**Цель.** Владелец выбирает состав, порядок, подписи и стиль нижнего таб-бара
витрины без кода; превью; легаси без настройки работает как сейчас (P1
`_action_bar`: Звонок + главное действие + Маршрут).

**Модель данных.** `site_config["bottom_nav"]` (через `siteconfig.normalize`,
паттерн как у `nav` M20 ④):
```
bottom_nav = {
  "enabled": bool,            # выключено → текущее поведение P1 (без регрессии)
  "style": "icons_labels",    # на будущее: icons_only / labels_only
  "items": [ {"key": str, "enabled": bool, "label": str(опц. кастом)} , … ]  # порядок = порядок списка
}
```
Реестр известных пунктов `BOTTOM_NAV_ITEMS` (key, дефолт-иконка, дефолт-подпись,
требование-доступности):
- `speisekarte` → `/sortiment/` (нужен catalog; для не-каталожных — «Start» `/`)
- `aktionen` → якорь на секцию акций главной (или страница акций, если появится)
- `warenkorb` → `/warenkorb/` (нужен модуль **orders**; бейдж кол-ва позиций), **акцент**
- `termin` → `/termin/` (нужен модуль **booking**)
- `kontakt` → якорь `#kontakt`/секция контактов (или `tel:` если только телефон)
- `anruf` → `tel:` (нужен `public_phone`)
- `route` → `map_url` (нужен `map_url`/координаты)
- `konto` → личный кабинет клиента — **появляется только когда построим
  кросс-архетипный ЛК (Tier 3, см. пункт ниже)**; до тех пор пункт скрыт
- `suchen` → поиск по витрине — **появляется, когда сделаем поиск витрины**
  (сейчас его нет; для агрегатора поиск есть, для витрины — нет)

**Правила/гейтинг.**
- Пункт показывается, только если выполнено его требование-доступности (модуль
  активен / есть телефон / есть ЛК). Недоступные — не предлагаются в кабинете.
- Лимит видимых на мобайле — **5** (валидация формы + подсказка; лишние
  включённые отсекаются по порядку либо предупреждение).
- Резолвер `apps/core/context.py::_storefront_bottom_nav(tenant)` (зеркало
  `_storefront_nav`) отдаёт готовый список `{url, label, icon, kind, badge}` →
  контекст `storefront_bottom_nav`; шаблон `storefront/_action_bar.html`
  рендерит его вместо текущего хардкода (с фолбэком на P1, если `bottom_nav`
  не задан/выключен).
- Корзина: `kind="primary"` (акцент `var(--accent)`), бейдж = число позиций в
  сессионной корзине.

**UI в кабинете (`/dashboard/site/`).** Отдельный fieldset «Mobile bottom menu»
(как fieldset «Navigation menu» M20 ④): тумблер enabled; список пунктов с
порядком (число) + чекбокс + опц. кастом-подпись; бейдж «недоступно — включите
модуль X»; подсказка про лимит 5. Сохранение — в общий POST формы Site
(`config["bottom_nav"]`), `normalize` санитайзит (неизвестные ключи отброшены,
требования перепроверяются при рендере).

**Stage 3 (drag-drop конструктор).** Нижнее меню — отдельная панель визуального
билдера с live-превью мобильного фрейма; перетаскивание порядка пунктов; выбор
иконки из набора. Пока (до Stage 3) — форма с числовым порядком, как у nav.

**Вне scope текущей итерации.** Пункт `konto` (ждёт Tier 3 ЛК клиента); пункт
`suchen` (ждёт поиск витрины); кастом-иконки (Stage 3); per-страничный таб-бар.

**Критерии приёмки.** (1) Легаси-тенант без `bottom_nav` — витрина как сейчас.
(2) Владелец включает меню, выбирает Speisekarte/Aktionen/Warenkorb — на мобайле
рендерится таб-бар в этом порядке, корзина акцентом с бейджем. (3) Выключенный/
недоступный модуль убирает свой пункт. (4) Тесты: normalize bottom_nav, резолвер
гейтит по модулям, рендер на мобайле, регрессия легаси.

- **Личный кабинет конечного клиента — КРОСС-АРХЕТИПНАЯ задача (решение владельца
  2026-06-19):** нужен НЕ только ресторану, а ВСЕМ архетипам (заказы/брони/термины/
  ночёвки/события/билеты/сметы/лояльность/ваучеры). Проектировать сразу для всех и
  разрабатывать ОТДЕЛЬНО (крупный Tier 3, меняет модель «без аккаунта»). Что
  свести: сейчас аккаунт клиента живёт на портале агрегатора (`PortalUser` в
  aggregator, magic-link, `/konto/`: избранное P2.3b + история броней по email
  P2.3c + opt-out P2.3d) — но НЕ на витрине бизнеса (там всё «без аккаунта»). Надо
  решить: единый кросс-бизнес `PortalUser` ↔ per-tenant аккаунт; история по всем
  движкам (orders/booking/stays/events/jobs/passes), повтор заказа, сохранённые
  адреса, бонусы/уровни лояльности, купоны/сертификаты. Связка — по email (как
  P2.3c кросс-схемно). Вынести в отдельный план перед реализацией. Приоритет —
  после доводки архетипов (Stage 1) и QR-стол/комбо (выбор владельца).
- **Ресторан — доводка до wishlist (2026-06-19, в работе):** Tier 0 (демо-кит до
  100%: модификаторы-пицца, orders+доставка-зоны, events, jobs-кейтеринг,
  лояльность) + Tier 1 мелочи (комментарий повару, блюдо дня/новинка, калории/вес,
  обратный звонок+карта на витрине, upsell, видео). Tier 2 приоритет владельца:
  **QR-заказ со стола** + **комбо/промокоды/upsell**. Tier 3 (схема зала,
  подписки клиента, POS/персонал/франшиза/курьеры, оплата счёта за столом, вызов
  официанта, AI-рекомендации, нативное приложение) — стратегически, позже.

- **G4 Доставка/Versand (2026-06-13, ✅ G4a+G4b в `main`):** расширение
  `apps.orders` доставкой по адресу (детали CLAUDE.md §3). **Отложено по G4:**
  зоны по PLZ-таблице (разные тарифы по регионам — v1 плоский тариф + бесплатно-от
  + Mindestbestellwert + текст-зона); генерация лейбла через API перевозчика
  (DHL/Hermes) + Lieferschein-PDF (v1 — текстовый tracking_code вручную); разные
  мин-суммы pickup/доставка; возвраты/Widerruf-флоу (A2). НДС доставки = как осн.
  товар (включён в total/выручку). **Деплой:** миграции tenants/0014 + orders/0004.

- **G6 Aufträge/Angebote / смета Handwerker (2026-06-13, ✅ F1–F3 в `main`):**
  `apps.jobs` — Anfrage→Angebot→Auftrag→Rechnung (детали CLAUDE.md §3). **Отложено
  по G6:** Anzahlung онлайн за смету (Handwerker платят по Rechnung — норма DACH;
  при спросе — Stripe Connect как P2.5); дробные часы/единицы в позициях (qty
  целочисленный — для совпадения суммы сметы и Rechnung через finance.compute_totals,
  который int(qty)); фото/вложения к заявке; несколько версий Angebot на заявку;
  привязка Termin под работу (связать с `apps.booking`). Модуль opt-in
  (universal). **Деплой:** миграции jobs/0001 + tenants/0013.

- **Track E date-range booking / Übernachtung (2026-06-13, ✅ E1–E4 в `main`):**
  `apps.stays` — движок «по ночам» (отели/ретриты/Ferienwohnung), детали в
  CLAUDE.md §3. **Отложено по Track E:** сезонные/выходные тарифы и rate-plans
  (v1 — одна ставка/ночь + min_nights); листинг размещений в агрегаторе `/entdecken`
  (A8 — отдельно, нужна модель листинга под date-range); авто-Rechnung на каждую
  бронь (пока выручка в `finance`, счёт вручную из D4b); iCal/каналы (Booking.com)
  — вне периметра микробизнес-вертикалей. `UnitBlock` для `quantity>1` уменьшает
  доступность на 1 (не закрывает все юниты) — при спросе пересмотреть.
  **НДС размещения = 7 %** (Beherbergung) зашит в finance-хук; завтрак/доп (19 %)
  — вне v1. **Деплой:** миграции stays/0001, tenants/0012, finance/0003.

- **P2.5a Connect redirect-URI на субдоменах (2026-06-13):** OAuth-callback сейчас
  per-tenant (`<sub>.siteadaptor.de/dashboard/billing/payments/callback/`), а Stripe
  Connect требует регистрации redirect URI в настройках платформы — на множестве
  субдоменов это неудобно. Варианты на будущее: единый callback на основном домене
  со state→tenant + сквозная авторизация, либо wildcard-регистрация. Пока feature
  гейтится `STRIPE_CONNECT_CLIENT_ID`, в бою включаем после выбора стратегии.

- **Карта микробизнес-вертикалей (2026-06-12):** `docs/micro-business-verticals.md` —
  ~40 типов микробизнесов DE по 3 «движкам» (retail/каталог · booking по времени ·
  booking по датам), потребности каждого до «логической полноты» и сквозной бэклог
  G1–G9 (оплата, варианты+весовая цена, остаток, доставка, date-range, смета,
  LMIV, отзывы+гео, курсы/абонемент). Source of truth для планирования вертикалей.

- **Чат + поддержка/тикеты (M22) — ЭЛЕВИРОВАНО в план (владелец 2026-06-14).**
  Бывший отложенный «чат покупатель↔бизнес» расширен до полноценного модуля
  коммуникаций: M22a чат клиент↔бизнес (TENANT, виджет+inbox, из коробки для
  архетипов), M22b helpdesk-тикеты бизнеса для его клиентов (status-FSM/приоритет/
  назначение/SLA), M22c платформенная техподдержка (SHARED, владелец↔SiteAdaptor).
  v1 async (email-тред/WhatsApp через `notifications`), realtime/AI — позже.
  **Полное ТЗ и швы — `docs/master-plan.md` §3/§6/§7 (M22).**
- **hreflang DE/EN (из P2.2):** корректен только при языковых URL (`/en/...` или
  отдельные хосты); у нас язык в cookie → не делаем. Вернуться, если решим
  выносить язык в URL (это отдельное решение с редиректами и canonical).
- **Контентные SEO-тексты городов/категорий (из P2.2):** интро-текст у порталов
  уже есть (`AggregatorPortal.intro`); для страниц `/entdecken/<city>/` нужна
  модель/поле под уникальный текст города — делать при появлении SEO-спроса.

- **Custom-домен бизнеса — самообслуживание (✅ реализовано 2026-06-11):**
  `/dashboard/domains/` — владелец добавляет домен, ставит A-запись на наш IP,
  жмёт «Проверить»; при совпадении создаётся `Domain(домен → тенант)` и Caddy
  выпускает сертификат. Модель `CustomDomain` (заявка/статус, миграция
  tenants/0005), логика `apps/tenants/domains.py`, нужен `CUSTOM_DOMAIN_TARGET_IP`
  в `.env.prod`. **Осталось на будущее:** canonical-политика (какой хост главный —
  субдомен или custom-домен для SEO; сейчас оба отдают одинаковый контент,
  rel=canonical на витрине пока на текущий хост); опц. авто-перепроверка pending
  по beat.

**Стратегия DE-рынка (обсуждение 2026-06-09, кандидаты после Sprint 6):**
- Google Business Profile — ПЕРВЫЙ внешний адаптер каналов (Google Posts через
  API): локальный discovery в DE идёт через Google Maps/Search; у сетей это
  делают агентства, у малых — никто. Каркас каналов готов (S4.3), нужен адаптер.
- «Überraschungstüte» / Lebensmittel retten: тип акции «сюрприз-пакет» +
  позиционирование анти-waste (наш ответ Too Good To Go, но за фикс €39 без
  комиссии за пакет). Даёт потребителям причину ходить в агрегатор.
- Recurring promotions («Angebot der Woche»): еженедельный авто-повтор акции —
  ритм пекарни, удержание (инструмент в еженедельном использовании → ниже churn).
- QR-постер PDF (A4) для витрины магазина: генерация печатного постера со
  сканируемым QR («Scan & Angebote sichern») — мост офлайн→онлайн, копеечно
  (QR уже есть, добавить PDF-шаблон).
- Local SEO раньше Phase 2: schema.org LocalBusiness/Offer + sitemap на витрине
  и в агрегаторе — малые выигрывают у концернов именно локальную выдачу.
- Wallet-Stempelkarte (Apple/Google Wallet) для лояльности — «как у сетей»,
  поднять из P2.8 при первом спросе.
- UI-языки tr/ru/uk для владельцев (демография малого бизнеса DE).
- AV-Vertrag (DPA) авто-генерация для тенантов + бейдж «Hosted in Germany» —
  дешёвый аргумент доверия для DACH.
- НЕ делать сейчас: POS/TSE (KassenSichV), собственный checkout-эквайринг,
  маркетплейс-корзина — другой класс сложности, после PMF.

**Биллинг (Sprint 5):**
- Гейтинг S5.2 блокирует запись в кабинете владельца; публичная витрина (брони
  клиентов) при `suspended` НЕ блокируется — решить, паузить ли витрину при неоплате
  (Hardening / продуктовое решение).
- Напоминания о триале — дедуп через `idempotent_task` (Redis); БД-гарантия от
  дублей — в Sprint 6 (`Notification` с unique `dedupe_key`).
- Webhook `customer.subscription.deleted/canceled` → `past_due` (grace → suspended),
  не мгновенный suspend; при необходимости уточнить политику отмены.
- Live-режим Stripe: `STRIPE_LIVE_MODE=True` + `STRIPE_LIVE_SECRET_KEY` + live Price
  + live webhook-secret (см. `docs/billing-stripe-setup.md`).

**Агрегатор (Sprint 4):**
- `kind=region` (Phase 2 P2.1) потребует поле региона у Tenant/листинга (сейчас есть
  `city`/`district`/`country`).
- Картинка листинга — относительный `/media/...` работает на single-server (общий
  `MEDIA_ROOT`); при мульти-сервере/S3 нужен абсолютный URL.
- Листинги сортируются по `created_at` без отдельного индекса; для масштаба — составной
  индекс `(city, is_active, created_at)`.
- На основном домене нет переключателя языка (нет публичного `set_language`) — язык по
  `Accept-Language`; переключатель/`hreflang` — Phase 2 (SEO/i18n).
- Каналы (S4.3) — встроенный адаптер `log`; реальные адаптеры Instagram/GBP — Phase 2 P2.9.

- **E7-4 (отложено 2026-07-02): Vorkasse за пределами orders** — stays G7 (тарифы с предоплатой),
  booking-депозит, events: сейчас только Stripe; Vorkasse-вариант там = брони с дедлайном оплаты и
  авто-отменой (отдельное согласование UX). База готова: реквизиты на Tenant (`tenants/0020`),
  реестр `Order.PAYMENT_METHODS`. См. `docs/e7-payments-plan-2026-07-02.md §E7-4`.

- **B2.4 (cart-abandonment до ввода email):** требует захвата email на первом
  шаге чекаута (модель CartLead) + DOI-совместимость; UWG-серая зона. Делать
  только по явному решению владельца (каталог §3).

- **Отложено (2026-07-06): UC6-6d — варианты отображения FAQ и похожих фикс-секций (5 шт.)** —
  запрошено владельцем в пакете UC6-6; C-блочные пресеты сделаны (UC6-6c), фикс-секции требуют
  другого механизма (style-ключ секции + ветвление шаблона) — отдельным инкрементом.

- **Контраст акцента витрины (`--accent-fg`)** — ревью 2026-07-28 (low, пред-
  существующее, вне батча): у семейства Look «Nacht» акценты намеренно светлые,
  а CTA-кнопки печатают по ним белый текст (`style="background: var(--accent)"`
  + `text-white`) → на светлом акценте контраст ниже WCAG AA. Системный фикс —
  парная переменная `--accent-fg` рядом с резолвом `storefront_accent`
  (порог относительной яркости 0.179) и её использование во всех местах, где
  сейчас жёстко `text-white` поверх акцента. Требует прохода по витринным
  шаблонам — отдельным инкрементом.
- **(2026-10-16, T-8.26 п.3, database-reviewer) стоимость ночной сверки агрегатора:** прокинуть
  `tenant` в `sync_*_listing` (−2 запроса на объект: Tenant + CustomDomain), батч-снимок
  товара (варианты/категории одним запросом вместо свойств модели), partial-индекс под
  `public()` (`city, -updated_at` при `is_active, hidden_at IS NULL`) — после EXPLAIN на >50k
  строк, кэш `withheld_schemas` на запрос/30 с. Сейчас ~20 запросов на товар за ночь — терпимо.


- (2026-10-16, T-8.26) Кандидат на флак: `aggregator/tests/test_follow.py::test_one_mail_per_day_for_daily_plus_weekly_and_instant_excluded` — один раз упал локально (в т.ч. в изоляции на коде до 5c), на повторе и в CI #2718/#2720 зелёный; `confirmed_at` считается от реального `timezone.now()` при замороженном `now=_at(9)` (2026-10-21) — при повторе на CI заморозить и его.
- **(2026-10-25, KA-12 E6.4c/Z-1, ревью)** (а) подсчёт неявок по `customer__email__iregex` без индекса — при
  росте клиентов хранить нормализованный ящик в `Customer` (lowercase без `+tag`) и сравнивать равенством;
  (б) `invoice_for_deal` без блокировки сделки — двойной клик теоретически даёт два черновика (прецедент
  DC-6): `select_for_update` или частичный unique на `(deal_kind, deal_id)` живых счетов; (в) сброс кэша
  витрины при `site_config` до коммита (класс W9) — `transaction.on_commit`.
- **(2026-10-25, KA-12 Z-2, ревью)** (а) загрузка окон NightRate — запрос на юнит (кэш на экземпляре);
  при росте числа категорий — bulk `load_night_rates(units, …)`/Prefetch `to_attr` (тот же приём снимет N+1
  `season_rates`); (б) «ab»-цена номера в каталоге города — база юнита, не минимум ночей (как и с сезонами);
  (в) фид G8 отдаёт min_nights дня, но не правила G12; (г) разбивка легаси-броней без снимка — по текущим
  ценам (purge NightRate меняет её через 30 дней); (д) Z-3: единственный сервис записи NightRate
  (нейтральная строка → delete, замок против прямых `.update()`), `forget_night_rates` после записи.
- **(2026-10-25, KA-12 Z-3, ревью)** ✅ (д) сделан (`night_rates.py`, grep-замок). Остаток: (а) редирект после
  массовой правки/дня теряет фильтр `?kat=`; (б) неизвестный `?kat=` молча показывает все категории (без
  предупреждения); (в) отказ ±% — без указания, какая категория/день; (г) если «ab»-цена каталога города
  станет минимумом по ночам — реконсиляция листинга при записи NightRate (сейчас не нужна: листинг на
  базовой цене); (д) неизвестный `price_mode`/`min_mode` в ручном POST — молча «nicht ändern».
- **(2026-10-25, KA-12 Z-4)** Остаток: (а) предупреждение «тариф не для этой категории» после drag-переноса
  (fetch 204) не показывается — только при переносе формой; (б) `hotel_search` зовёт `auto_discount` без
  `unit=`/`departure=`/`extra=` — портал может показать цену без Lücken-Deal/акции на номер (расхождение с
  витриной, найдено планом Z-4); (в) спека демо-китов `rate_plans` не умеет ключ `units` — тарифы демо «для
  всех» (наполнить в Z-7); (г) сдвиг доступа staff к ценам (тарифы/сезоны/Kurtaxe/скидки/цена номера) —
  сообщить владельцу в чекпоинте.
- **«Preis auf Anfrage» на витрине (M21.2, 2026-10-31).** CS-Cart умеет «Kontaktieren Sie
  uns für den Preis» (цена 0); у нас `primary_action="request"` по-прежнему рисует цену →
  «0,00 €». Импорт CS-Cart прячет такие товары до цены. Если тип товаров «цена по запросу»
  понадобится — показывать вместо цены «Preis auf Anfrage», без PAngV-нот и корзины.
- **Журнал 404 после переезда (M21.1).** Сейчас недостающие старые адреса видны только в
  Search Console; при спросе — счётчик ненайденных путей тенанта (агрегат без PII) с
  кнопкой «Weiterleitung anlegen».
- **Цены отеля на даты прямо в каталоге города (решение владельца 2026-11-09: «понадобится
  для портала типа Booking»).** Сейчас портал показывает честную «ab … / Nacht» (минимум
  ближайших 60 дней, `stays.from_price`), а цену на конкретные даты — только на сайте отеля.
  Нужно: при «Wann» с датами (заезд/выезд, гости) — цена за эти ночи и скрытие занятых
  номеров в выдаче портала. Это запрос в схему КАЖДОГО отеля на выдачу → не живым расчётом,
  а материализацией: SHARED-таблица «номер × ночь → свободно/цена» (горизонт ~180 дней,
  пересчёт теми же триггерами `aggregator/stay_reprice.py` + ночью), выдача — один запрос
  по диапазону ночей (все ночи свободны, сумма цен), затем точная перепроверка тем же
  `pricing.from_price_cents` на странице отеля. Отдельный план-док; плюс карточка «N ночей ·
  X €» и deep-link с датами (`?von=&bis=&erw=`), как у фида метапоиска G8.
- **FB-34-tausender:** на остальных страницах витрины (корзина, заказ, товар; 31 шаблон с `floatformat:2`) суммы от 1000 € идут без
  разделителя тысяч; в смете исправлено (`floatformat:"2g"`), в PDF разделитель есть (`documents.money`).
- **FB-34-slide-deal:** у слайда «Deal des Tages» портала имя ссылки — только заголовок, цену и скидку чтец с Tab не слышит (ревью FB-34.3, было раньше).
- **FB-34-lookbook-grundpreis:** форма карточки `lookbook` не показывает базовую цену (€/кг, €/л; PAngV § 4) — у прочих форм она есть; найдено в FB-34.D2, было раньше.
- **FB-34-promo-back:** ссылка «← Zurück» на странице акции — 20 px вместо 24 (обход владельца 2026-12-23, телефон); правка меняет
  24 охраняемых эталона страницы акции (`golden_fb31p3`, `fb32_s6`, `fb33_m2g`) — вместе с ближайшей их пересъёмкой.
- **FB-34-filter-gruppe:** имя группы активных фильтров (`role="group"`, `aria-label`) стоит только в дизайне «Katalog»; для остальных —
  вместе с ближайшей пересъёмкой `golden_fb3016` (6 эталонов поиска в каталоге); там же счётчики фильтра 11 px (`opacity-60`, 3,3:1).
- **FB-34-look-kopf:** Look меняет `nav.style`, а шапку рисует `menus.top.style`: после дизайна «Katalog» другой Look оставляет его шапку,
  и наоборот превью Look'а показывает шапку, которой применение не даст (было и у `fokus`; ревью FB-34.D1). Решение о поведении — владельца.
- **FB-34-navigator-buendel:** сборка «Katalog» не включает боковой фильтр сама (`category_page_style`) — ось страниц каталога у сборок
  не заведена; демо включает его своей настройкой.

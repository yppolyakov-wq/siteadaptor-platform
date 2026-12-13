# CLAUDE.md — siteadaptor-platform

Claude Code загружает этот файл целиком в начале КАЖДОЙ сессии и каждому субагенту — поэтому
он короткий. Здесь только то, что нужно всегда: что это за проект, где что лежит, текущий
статус, правила работы. История, решения и грабли живут в `docs/` (карта — §6).

**Бюджет файла — 23 КБ (замок `apps/core/tests/test_claude_md_budget.py`).** Завершая
инкремент: хронология → `docs/build-log.md`; статус ID → `docs/task-catalog.md`; новое
решение владельца / единый модуль / ops-шаг → `docs/project-memory.md`; грабля →
`docs/pitfalls.md`. Здесь правится только §3 (две-три строки «сейчас») и §7.

## 1. Что это
Мультитенантный Django 5.2 LTS SaaS для малого оффлайн-бизнеса DACH (16 типов: пекарни,
кафе, рестораны, кейтеринг, салоны, мастерские, ремесло, отели, туры, события, магазины):
сайт на субдомене, каталог, заказы, запись, номера, билеты, заявки и сметы, акции, финансы,
склад, CRM, городской портал-агрегатор (пилот — Solingen), Telegram-боты и Mini App,
ИИ-помощник. Бизнес выбирает направления («как продаёт»), модули включаются по ним.

Стек: Django 5.2, django-tenants (схема на бизнес, Postgres 16), Redis 7, Celery 5
(worker+beat), HTMX/Alpine/Tailwind, django-allauth, dj-stripe, django-unfold (admin),
django-storages (S3/Hetzner), Caddy 2 (on-demand TLS). Python 3.12, менеджер uv (`uv.lock`
в репозитории).

## 2. Архитектура / где что
- `config/` — settings/{base,development,production,test,stand}.py, `urls_tenant.py`
  (субдомены бизнеса), `urls_public.py` (платформа, регистрация, admin), `urls_portal.py`,
  celery.py.
- **SHARED** (public-схема): `tenants` (Tenant, Domain, регистрация, мастер, siteconfig,
  демо-киты), `billing`, `aggregator` (портал, поиск, подписки), `ai`, `partners`,
  `platform_bot`, `audit`, `support`, `secrets`, `integrations/webhooks`.
- **TENANT** (схема бизнеса): `core` (общие слои), `catalog`, `orders`, `booking`, `stays`,
  `events`, `jobs`, `promotions`, `loyalty`, `finance`, `inventory`, `crm`, `inbox`,
  `reviews`, `collections`, `documents`, `community`, `publishing`, `notifications`,
  `telegram`, `imports`, `account`.
- Шесть видов сделок (order · booking · stay · ticket · job · reservation) сведены общими
  слоями в `apps/core/`. **Перед правкой — найти свой модуль в `docs/project-memory.md` §3
  (≈190 «единых точек истины») и звать его, а не заводить второй список или писатель.**
  Самые частые:
  - сделки и деньги: `fsm.py` (`apply` — единственная смена статуса), `transactions.py`
    (`transaction_for`, `apply_action`), `status_registry.py` + `status_effects.py`,
    `money_contract.py`, `folio.py`, `refunds.py`, `money.py` (`parse_amount`),
    `payment_methods.py`, `deal_card.py`, `vat.py`;
  - продаваемое и витрина: `sellable.py` (контракт `SellableEntity`), `facets.py`,
    `card_forms.py`, `compositions.py`, `list_blocks.py`, `page_settings.py`,
    `detail_sections.py`, `seo.py`, `richtext.py`, `legal.py`,
    `apps/tenants/siteconfig.py` (normalize + реестры), `apps/tenants/sitetemplates.py`,
    `apps/tenants/menu.py`, `apps/promotions/price_layer.py`;
  - кабинет: `nav_registry.py` (вся навигация), `permissions.py` + `view_perms.py` +
    `perm_grants.py` (права), `modules.py` + `directions.py`, `readiness.py`,
    `sales_page.py`, `list_filters.py`, `assistant_actions.py`;
  - склад: `apps/inventory/services.py` (единственный складской путь);
  - портал: `apps/aggregator/visibility.py`, `portal_scope.py`, `search.py`;
  - i18n: `i18n_input.py`, `i18n_cabinet.py`, `i18n_seq.py`, `i18n_json.py`;
  - документы/PDF: `documents.py`; исходящие запросы по адресу пользователя — `ssrf.py`.
- `scripts/deploy.sh`, `scripts/dev-services.sh`, `scripts/golden_paths.py` (стенды
  золотых путей), `scripts/i18n_quickcheck.py`, docker-compose.prod.yml, caddy/.

Архитектура ядра: `docs/platform-core-architecture.md`.

## 3. Статус
- **Сделано** (подробно — `docs/build-log.md`, по ID — `docs/task-catalog.md`): все 16 типов
  бизнеса с демо-китами; единый слой продаваемой сущности, листинги, блоки страниц, Студия и
  шаблоны страниц; кабинет (одна навигация, одна поверхность продаж «Verkäufe», единая
  карточка сделки, права сотрудников, шторка); деньги (НДС по позициям, счета, корректуры,
  Anzahlung, банк, Offene Posten, UStVA-срез, DATEV); склад и закупки; акции как ценовой слой;
  i18n на 5 языков (de/en/tr/ru/uk); городской портал T-8 (поиск, подписки, фид, MCP,
  тематические порталы, 79 демо-бизнесов Solingen); Telegram (общий бот, Mini App, бот
  портала); ИИ-слой и помощник A-0…A-6; мастер v4; аудит безопасности SEC (волны 1–4).
- **Сейчас** (2026-12-09): SE-5a.1 — кэш главной витрины и портала с формами: CSRF-токен и nonce CSP в общем теле только меткой `sfslot-`, свежие значения на каждой выдаче (`pagecache._fill`), куки кроме CSRF и языка — мимо кэша; без миграций; ветка `claude/se5a1-csrf-cache`, в `main` 2026-12-09 (`4bc2b8e`) по слову владельца; к деплою без миграций (`git pull origin main && ./scripts/deploy.sh single`; сброс кэша, `sync_aggregator`, `rebuild_search_index`, пересев демо не нужны — старые записи кэша читаются); стенд `scripts/se5a1_cache_stand.py`; передача — `docs/fb33-handoff-2026-11-24.md`. Порядок задач — `docs/fb33-map.md`.
- **Ранее** (2026-12-08): FB-33 стопка 22 «a11y и дизайн» (сессия 22-1) — в `main` 2026-12-09 (ветка `claude/brave-wright-673hvx`), без миграций; передача §17.
- **Ранее** (2026-12-08): FB-33 стопка 21 (сессии 21-1…21-3) — в `main` (`3663fd8`), миграция `apps/promotions/migrations/0040_promotion_empfohlen.py`; к деплою; передача §16.
- **Ранее** (2026-12-06): FB-33 стопка 20d — хвост стопки 20: `scroll-mt-24` у `#buchen` события (29 эталонов, `GUARD_DIGEST`), `<noscript>` у «Menü», отпечаток текстов черновика Студии (`_draft_htx`), снят «Feinschliff» Студии с действиями шаблонов страницы и `promo_grouping` «Nach Zeit» (`GUARDS` 49→44); без миграций; план `docs/fb33-stack20d-plan-2026-12-06.md`, передача §12, в `main` 2026-12-07 (`51110f4`), к деплою; отложенное — roadmap `20d-*`.
- Стопки 4–16 и FB-27…FB-31 (2026-11-13…27) — дословно в `docs/claude-md-archive-2026-11-30.md`; хронология — `docs/build-log.md`.
- **Открытое, ops и решения владельца** — `docs/project-memory.md` §1, §2, §5.
- **Миграции к деплою (гипотеза до сверки; истина — `python manage.py migration_state`,
  шаг встроен в `deploy.sh`).** Последняя подтверждённая сверка «всё применено» —
  2026-12-02 (133 схемы, после выката стопки 18 на `e1bba30`). После неё: `promotions/0040` (стопка 21, в `main` 2026-12-08). После деплоя с
  миграциями: `sync_aggregator` → `rebuild_search_index` → `seed_demo_tenants --group all --changed --jobs 3`.
- Срез истории §3 до 2026-11-11 дословно — `docs/claude-md-archive-2026-11-11.md`.

## 4. Маршруты
- Корень субдомена `/` = витрина; акция `/p/<uuid>/`, бронь `/p/<uuid>/reserve/`,
  waitlist `/p/<uuid>/waitlist/`, подтверждение `/r/<code>/`, QR `…/qr.svg`,
  отписка `/u/<token>/`, право `/impressum /datenschutz /widerruf`.
- Витрина-бронь по времени `/termin/` → `/t/<code>/`; по датам (Übernachtung)
  `/unterkunft/` (юнит → даты → buchen) → `/s/<code>/`; Click&Collect `/warenkorb/`
  → `/bestellung/<code>/`; Handwerker `/anfrage/` (заявка) + `/angebot/<token>/`
  (публичная смета: принять/отклонить).
- Кабинет (под логином): `/dashboard/`, `/catalog/`, `/promotions/` (+ redeem/,
  vouchers/, loyalty/, analytics/), `/imports/`, `/dashboard/settings/`,
  `/dashboard/domains/` (custom-домены), `/dashboard/booking/` (по времени),
  `/dashboard/stays/` (по датам), `/dashboard/auftraege/` (Aufträge/Angebote),
  `/dashboard/orders/`, `/dashboard/finance/`.
- Django admin — только на public (urls_public).

## 5. Конвенции
Цикл инкремента целиком (подзадачи и чекпоинты, подготовка до кода, батч-режим, `preflight`,
`--reuse-db`, раздел «ECC-прогоны» плана, справка по коду, слово владельца) — скилл `sa-increment`
(грузить в начале любого нетривиального инкремента); полный режим стопки (исполнители, волны,
координатор, расход) — скилл `sa-stack`. Здесь — то, что нужно всегда.
- **Проверки — на git (GitHub Actions).** CI (`.github/workflows/ci.yml`) — на push в `main`, `claude/**`
  и на PR: `ruff check .`, `ruff format --check .`, `pytest -ra` (Postgres16 + Redis7). Локальный
  прогон — фолбэк (`--reuse-db`; изменил миграции — `--create-db`); финальный гейт перед пушем —
  `uv run python scripts/preflight.py`.
- **Сначала подготовка, потом код (обязательно):** ID из `docs/task-catalog.md`, план-док/разведка в
  `docs/` до кода; паузы на CI не простаивать — готовить следующий шаг.
- PR через API недоступны (403) → в `main` git-only push (FF/cherry-pick), только по слову владельца.
  После мержа с миграциями — деплой владельцем: `git pull origin main && ./scripts/deploy.sh single`.
- Миграции последовательные; новые TENANT-приложения — в base.py TENANT_APPS
  (test.py подхватит как SHARED). Billing — SHARED.
- Тесты django-tenants: вьюхи через RequestFactory; Tenant — через TenantFactory
  (`auto_create_schema=False`).
- Смена статусов — только через FSM `.apply()`; внешние действия (письма/
  публикации) — через Celery + idempotent_task / dedupe_key.
- Секреты не коммитить; идентификатор модели не светить в артефактах репозитория.
- **Грабли — `docs/pitfalls.md`.** Перед инкрементом — раздел своей темы + скиллы/агенты ECC из §0
  (грузить В НАЧАЛЕ). Новая грабля — строка туда в том же коммите; повторилась — замок.
- **ECC** — копией: агенты `.claude/agents/`, скиллы `.claude/skills/` (состав — `docs/ecc/README.md`);
  в каждом плане — раздел «ECC-прогоны» (правило владельца 2026-10-24, подробно — `sa-increment`).
  Проектные скиллы `sa-*` — грузить В НАЧАЛЕ; ревьюеру — `docs/review-checklist.md`; находка — строкой
  в `docs/skill-feedback.md`. Справка по коду — `scripts/codemap.py`, `scripts/impact.py`; что читать —
  `docs/reading-map.md`.
- **Новый экран кабинета — по чеклисту `docs/cabinet-screen-dod.md`**; состав якорей сайдбара
  ЗАМОРОЖЕН замком (мораторий владельца).
- Замечания «на будущее» — сразу в `docs/roadmap-next-sprints.md` §«Отложено / заметки на будущее».
- **Память проекта** — `docs/project-memory.md` (решения владельца, единые модули, открытое, ops):
  раздел своей области ДО кода; снесённое (classic_ui, режим Простой/Эксперт, таб-бары хабов, рейка
  Студии, `studio_scope`, AI-генерация демо-фото) не восстанавливать.
- **Свод в `main` и пересчёт `GUARD_DIGEST`** — только после слов владельца в ленте «своди» /
  «эталоны меняй» (T-46, перехватчики); закрытие стопки — `scripts/stack_report.py` (подробно — `sa-increment`).
- **Хотфиксы прямо в `main` запрещены (владелец, 2026-10-16).** Каждый пункт: план (`planner`)
  → замки ДО кода → ревьюеры ECC → зелёный CI → FF в `main`. Исключение — деньги, данные,
  закон: чинить сразу, но тем же циклом.
- **Переработка UI — сначала варианты дизайна на утверждение (канвас), потом код.** Редизайн
  = только рендер: FSM, вьюхи, URL, `nav_registry` не трогать.
- **Параллельные сессии.** Перед сводом веток сверять с `main`; свой дубль снимать целиком,
  оставляя реализацию `main`. Агентов планировать с запасом по лимиту сессии; в отчёте
  писать, какие проверки не доиграли.
- Локальные службы: `bash scripts/dev-services.sh` (Postgres + Redis); автоматически — SessionStart-хук.

## 6. Документация (docs/)
Что, где и кому читать — `docs/reading-map.md` (роли, области, вопросы, список документов проекта §7).
Опорные: `docs/task-catalog.md` (ID задач — до план-дока), `docs/build-log.md` (хронология),
`docs/project-memory.md` (решения, единые модули, ops), `docs/pitfalls.md` (грабли).

## 7. Дальше
Очередь — `docs/task-catalog.md`; открытое и чьё решение нужно — `docs/project-memory.md` §1.
- В работе: M21.11 P6 → P7. FB-29 (`docs/fb29-content-structure-plan-2026-11-13.md`) сделан:
  баннеры, редактор фото, своя структура и свои блоки
  товара/услуги (`object_structure.py`), примеры в предпросмотре дизайна, «Wo zeigen» у баннера (29.2c); место баннеров задаёт
  блок «Banner» в структуре, все баннеры — в библиотеке (перенос — шаг `deploy.sh`).
  FB-27 закрыт, остаток — `docs/roadmap-next-sprints.md`
  (вывод «Liste», число карточек «Empfohlen», наборы блоков страницы акций в Студии).
- За владельцем: решения (Pro-тариф и пакеты, включение ИИ-поиска, оценка пилота MCP),
  юрист/Steuerberater (Anzahlungsrechnung, Widerruf, Datenschutz-абзацы), ops (§2 памяти).
- **Stage 0 — блокер боевого запуска (владелец):** Stripe live (`billing-stripe-setup.md`),
  отдельный Postgres и бэкапы (cron `scripts/backup.sh`), `SENTRY_DSN`, право DACH (AVV —
  `dsgvo-review.md`), нагрузочный прогон k6 (`scripts/load/README.md`).
  **⚠️ При переезде на внешний Postgres роль БД обязана иметь право `CREATE EXTENSION`
  (миграция `aggregator/0023` ставит `pg_trgm`); проверять ДО миграции на пустой копии.**
- Внешние интеграции — `docs/external-integrations-backlog.md`.

UX-принцип (владелец, 2026-06-09): для конечного потребителя — максимально просто, понятно
и без навязчивости (бронь без аккаунта, one-click отписка, Double-Opt-In по UWG §7 до
маркетинговых рассылок, без трекинг-куки на витрине).

## 8. Деплой / инфраструктура
- Сервер Hetzner `siteadaptor-dev` (178.105.206.209), режим single (bundled
  Postgres + Redis + Caddy). Деплой: `git pull origin main && ./scripts/deploy.sh single`.
- Домен Hostinger (A-записи), Caddy on-demand TLS. Почта Resend (anymail) — РАБОТАЕТ
  в проде (сверено владельцем 2026-10-20: `EMAIL_BACKEND = anymail.backends.resend`).
- `.env.prod`, БД и медиа — только на сервере (в git их нет).

## 9. Заметки
- Репозиторий: `yppolyakov-wq/siteadaptor-platform` (старый аккаунт adaptor2024
  приостановлен по ToS; история/ветки перенесены).
- Перед боевым запуском: вынести Postgres на отдельный сервер,
  перегенерировать секреты. **⚠️ При выносе Postgres — роль с правом `CREATE EXTENSION`
  (нужен `pg_trgm` для поиска T-8.20, см. §7).**

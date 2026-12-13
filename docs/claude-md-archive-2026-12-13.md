# Срез CLAUDE.md, снятый в T-58 (2026-12-13)

Дословно: §6 «Документация» и строки «Ранее» §3 (стопки 20d и 21) — сокращены ради входа каждой сессии и субагента.

## §3 — строки «Ранее»

- **Ранее** (2026-12-08): FB-33 стопка 21 (сессии 21-1…21-3) — в `main` (`3663fd8`), миграция `apps/promotions/migrations/0040_promotion_empfohlen.py`; к деплою; передача §16.
- **Ранее** (2026-12-06): FB-33 стопка 20d — хвост стопки 20: `scroll-mt-24` у `#buchen` события (29 эталонов, `GUARD_DIGEST`), `<noscript>` у «Menü», отпечаток текстов черновика Студии (`_draft_htx`), снят «Feinschliff» Студии с действиями шаблонов страницы и `promo_grouping` «Nach Zeit» (`GUARDS` 49→44); без миграций; план `docs/fb33-stack20d-plan-2026-12-06.md`, передача §12, в `main` 2026-12-07 (`51110f4`), к деплою; отложенное — roadmap `20d-*`.

## 6. Документация (docs/)
- **`task-catalog.md`** — 🗂 ЕДИНАЯ КАРТА ID задач (создана 2026-07-03 по фидбэку
  владельца). Правила: новая работа берёт ID из каталога ДО план-дока;
  расширяется → углубляется (B1 → B1.1, не новая буква); семейства не плодить;
  коллидирующие коды называть с семейством («идея B1», «архетип A4»).
  Обновлять в том же коммите, что и build-log-строку.
- **`build-log.md`** — 📜 хронология ВСЕХ завершённых задач (извлечена из §3
  2026-06-22). Source of truth по сделанному; новые инкременты дописываем сюда.
- **`audit-2026-06-22.md`** — срез состояния + оценка готовности (Stage 0/1/2/3,
  архетипы A1–A9, модули M1–M23, риски). Периодически обновляем.
- **`master-plan.md`** — 🧭 КАНОНИЧЕСКИЙ мастер-план (сводит vision+roadmap+verticals;
  стадии: архетипы→100% + Phase 2 → глобальные функции; модули M1–M23; архитектурные
  швы под миграции). Создан 2026-06-14. Верхний уровень планирования.
- **`roadmap-next-sprints.md`** — операционный план (Sprint 5/4/6, Hardening, Phase 2 P2.x).
- **`platform-core-architecture.md`** — архитектура ядра; `full-platform-vision.md`
  (северная звезда, модули M1–M21, Phase 1–4+).
- `references/patterns/` — state-machine, anti-oversell, notification-dedupe,
  audit-log, soft-delete, cursor-pagination, webhook-hmac-signing,
  csv-import-wizard, magic-link-auth.
- `DEVELOPMENT-GUIDE.md`, `phase1-*.md`, `monetization-unit-economics.md`,
  `hetzner-claude-code-setup.md`.
- `billing-stripe-setup.md` — настройка Stripe (ключи, Price 39 €, webhook, §4
  featured, §5 Connect/оплата клиента) в `.env.prod`.
- **`external-integrations-backlog.md`** — 🔌 пункты бэклога, требующие ВНЕШНИХ
  провайдеров (Stripe live, Resend, SMS, OTA-API, метапоиск, Shopify/Woo импорт, Ads,
  Push/Wallet). «Внутреннее» делаем сначала; эти — на этапе внедрения (что подключить +
  блокер владельца). Создан 2026-06-30.
- **`micro-business-verticals.md`** — карта вертикалей DACH (потребности → полнота,
  бэклог G1–G9, порядок retail-пакета и P2.5).
- **`archetype-ux-execution-plan.md`** — 🧭 ПОШАГОВЫЙ план текущего этапа (витрина/UX +
  «анти-Битрикс», Спринты A–F, по файлам/критериям/статусам). Идём строго по нему.
- **`archetype-market-analysis.md`** — сводный рыночный анализ по архетипам A1–A9 +
  «анти-Битрикс»-блюпринт; детальные отчёты — `market-analysis/*`.
- **`project-memory.md`** — 🧠 решения владельца, единые точки истины в коде, открытое,
  ops владельцу (собрано 2026-11-13 из истории этого файла).
- **`pitfalls.md`** — грабли по темам + таблица «какой скилл/агент ECC брать» (§0).
- **`claude-md-archive-2026-11-11.md`** — дословный срез §3 и §7 этого файла до сокращения.
- `cabinet-glossary.md`, `cabinet-screen-dod.md`, `references/patterns/drawer.md` — термины
  кабинета, чеклист нового экрана, контракт шторки.
- `security-audit-report-2026-11-01.md` — отчёт SEC (§6–7 — актуальный ops-список).


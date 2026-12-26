# Карта области «сделки и деньги»

Снято с кода 2026-12-02. Для исполнителя следующей задачи про статусы сделок, оплату, возвраты, счета
и Stripe: где лежит, кто пишет, кто читает, что сломается. Правила «что звать и чего не делать» —
скилл `.claude/skills/sa-deals-money/SKILL.md`; единые точки истины — `docs/project-memory.md` §3;
грабли — `docs/pitfalls.md` §1 и «SEC волны 1–4»; оглавление ядра — `docs/codemap-core.md`; план
денежного контракта — `docs/ka-mc-money-contract-plan-2026-10-23.md`.

Ссылки: `файл::имя` — символ верхнего уровня файла; номеров строк нет намеренно. Справка по файлу —
`uv run python scripts/codemap.py <файл>`, по полю — `--field payment_state`, по ключу — `--key status_defs`.

## 1. За минуту

Шесть видов сделки (order · booking · stay · ticket · job · reservation) — шесть моделей в схеме
бизнеса, сведённые реестром `apps/core/transactions.py::_KIND_MODEL` (вид → модель) и
`apps/core/transactions.py::_KIND_SM` (вид → машина статусов). У сделки два независимых состояния:
`status` (жизненный цикл) и `payment_state` (деньги). Деньги сделки — книга платежей
`apps/core/models.py::DealPayment` (строка на платёж); выручка — журнал
`apps/finance/models.py::RevenueEntry` (пишется при исполнении, а не при оплате); документы —
`apps/finance/models.py::Invoice`.

**Статус (ввод → проверка → запись):** кнопка кабинета → вьюха → `apps/core/transactions.py::apply_action`
(право на возврат, выбор «вернуть / удержать», трек-номер, глушение писем) → метод `apply` класса
`apps/core/fsm.py::StateMachine` (`atomic` + блокировка строки, переход от статуса В БД, `guard`,
запись `status`, `on_transition` наследника, эффекты своих статусов, аудит) →
`apps/core/refunds.py::refund_on_cancel`. Гость и система (вебхук, beat) зовут машину напрямую.

**Оплата онлайн:** страница оплаты вида → `apps/billing/connect.py::connected_checkout_session`
(Checkout на connected-аккаунте бизнеса, `metadata.kind` + `tenant_schema` + id сделки) → Stripe →
`apps/billing/webhooks.py::stripe_webhook` (подпись, дедуп по `event.id`) →
`apps/billing/webhooks.py::handle_event` (сверка аккаунта, диспетчер по `metadata.kind`) →
`mark_*_paid` вида (в `schema_context`, под блокировкой: строка книги через
`apps/core/folio.py::record_online`, потом `payment_state`, потом авто-confirm машиной).

**Оплата вне Stripe:** кнопка «bezahlt», банк, счёт → `apps/core/money_contract.py::settle_payment`.

**Чтение денег (хранение → логика → вывод):** `DealPayment` → `apps/core/folio.py::rows` /
`apps/core/folio.py::totals` → `apps/core/money_contract.py::money_state` (итог, оплачено,
возвращено, к оплате, проведено, признано) → `apps/core/deal_card.py::card_context` и шаблоны
`templates/core/deal_card_base.html`, `templates/core/_deal_totals.html`; Offene Posten —
`apps/finance/bank.py::open_items`; UStVA — `apps/finance/ustva.py::ustva_slice`.

## 2. Хранение

### 2.1. Сделки

| Вид | Модель | Итог сделки (что читает `money_contract`) | Значения `payment_state` |
|---|---|---|---|
| order | `apps/orders/models.py::Order` | `total` (Decimal, евро) | unpaid · paid · refunded |
| booking | `apps/booking/models.py::Booking` | `total_cents` | none · pending · deposit · paid · refunded |
| stay | `apps/stays/models.py::StayBooking` | `total_cents` | как у booking |
| ticket | `apps/events/models.py::Ticket` | `payable_cents`; «сейчас» — `amount_due_now_cents` | как у booking + installment |
| job | `apps/jobs/models.py::Job` | `payable_gross`; рядом `net`, `vat_amount`, `gross` | unpaid · paid · refunded |
| reservation | `apps/promotions/models.py::Reservation` | цена акции × количество; `payment_state` нет | — |

Общие поля пяти платных видов: `status`, `payment_state`, `payment_method` (код
`apps/core/payment_methods.py::METHODS`), `customer_type`, `payment_due_at` (срок удержания),
`stripe_payment_intent` (главный платёж — его возвращает отмена), `deposit_cents` (снимок),
`discount_cents` + `discount_scope`, `vat_rate` (снимок ставки), `reference_code` (буква вида +
шесть знаков; у job клиентская ссылка — `public_token`). Позиции со своей ставкой:
`apps/orders/models.py::OrderItem`, `apps/jobs/models.py::JobLine`. Рассрочка билета — своя книга
долей: `apps/events/models.py::InstallmentPlan`, `apps/events/models.py::InstallmentCharge`.

### 2.2. Деньги и документы

| Что | Где | Формат, потолки, уникальность |
|---|---|---|
| строка платежа | `apps/core/models.py::DealPayment` | ссылка `(deal_kind, deal_id)` без FK; `purpose` opening · deposit · full · balance; `amount_cents`, `refunded_cents` (CHECK: возврат ≤ суммы), `refunded_at`, `method`, `source` (webhook · manual · bank · invoice · delivery · legacy · extra), `stripe_payment_intent`; уникальность `(deal_kind, deal_id, intent)` при непустом intent |
| запись выручки | `apps/finance/models.py::RevenueEntry` | `source` + `source_ref` уникальны при непустом `source_ref` — идемпотентность хуков; `amount` брутто (сторно — отрицательная запись), `vat_rate`, `date` |
| счёт | `apps/finance/models.py::Invoice` | `number` уникален (выдаётся при выставлении, дыр нет), `status` draft · issued · paid · cancelled, `kind` invoice · storno · credit · advance, `lines` JSON-снимок, `language` фиксируется при выставлении, `deal_kind` + `deal_id`, `prepaid_cents`, `correction_key` (ключ повтора корректуры), `cancels`, `corrects` |
| вычет предоплаты | `apps/finance/models.py::InvoiceDeduction` | итоговый счёт ↔ Anzahlungsrechnung, суммы по ставке |
| банковская строка | `apps/finance/models.py::BankTransaction` | импорт CSV, знак банка |
| письмо | `apps/notifications/models.py::Notification` | `dedupe_key` уникален (до 200 знаков) — повтор события не шлёт второе письмо |
| свои статусы | `site_config["status_defs"]`, `site_config["status_edges"]` в `apps/tenants/models.py::Tenant` | по виду: список `{code, label, role, stage, флаги}` и рёбер `{src, dst}`; чистит `apps/tenants/siteconfig.py::_normalize_impl` |
| «Vor Ort» | `site_config["payment_on_site"]` | `{kind, delivery}` |
| настройки оплаты | поля `Tenant`: `stripe_connect_id`, `payments_enabled`, `invoice_b2b_enabled`, `invoice_terms_days`, `vorkasse_hold_days`, `small_business`, `tax_regime` | Connect-аккаунт и готовность, счёт фирмам, сроки удержания, § 19, режим Soll/Ist |
| суммы форм | — | потолок `apps/core/money.py::MAX_FORM_AMOUNT` (1 000 000) |

### 2.3. Redis (не БД)

| Ключ | Кто ставит | Срок, смысл |
|---|---|---|
| `stripe_evt:{id}` | `apps/billing/webhooks.py::stripe_webhook` | «в работе» — `apps/billing/webhooks.py::_BUSY_TTL` (200 с), «готово» после успеха — `apps/billing/webhooks.py::_EVENT_TTL` (3 суток); снимается при падении обработки |
| `job_lock:{dedupe_key}` | `apps/core/jobs.py::idempotent_task` | `apps/core/jobs.py::DEFAULT_LOCK_TIMEOUT` (1 час); успех держит, сбой снимает |
| `pay-inflight:{schema}:{kind}:{id}` | `apps/core/payment_holds.py::hold_while_processing` | «оплата в пути» у брони, номера, билета |
| `order-sessions:{schema}:{pk}` | `apps/orders/payments.py::_remember_session` | открытые сессии Checkout заказа (до `apps/orders/payments.py::ORDER_SESSIONS_MAX`) |
| `extra-refund-retry:{…}` | `apps/core/payment_holds.py::retry_extra_refunds` | счётчик повторов возврата второго платежа и поздней оплаты (`apps/core/payment_holds.py::retry_late_payments`), предел `apps/core/payment_holds.py::EXTRA_RETRY_MAX` |

## 3. Единственные писатели

### 3.1. Один писатель

| Поле / сущность | Писатель | Кто зовёт |
|---|---|---|
| `status` сделки | метод `apply` у `apps/core/fsm.py::StateMachine` (наследники: `apps/orders/state_machine.py::OrderSM`, `apps/booking/state_machine.py::BookingSM`, `apps/stays/state_machine.py::StayBookingSM`, `apps/events/state_machine.py::TicketSM`, `apps/jobs/state_machine.py::JobSM`, `apps/promotions/state_machine.py::ReservationSM`) | кабинет — только через `apps/core/transactions.py::apply_action`; гость, вебхук, beat — машину напрямую |
| `status` счёта | `apps/finance/state_machine.py::InvoiceSM` (сначала блокирует сделку, потом счёт) | `apps/finance/views.py::invoice_detail`, `apps/finance/bank.py::apply_match`, `apps/finance/advance.py::sync_advance_paid` |
| строка `DealPayment` | `apps/core/folio.py::record` (обёртки `apps/core/folio.py::record_online`, `apps/core/folio.py::record_job_payment`, `apps/core/folio.py::ensure_opening`) | `mark_*_paid` видов, `apps/core/money_contract.py::settle_payment`, `apps/core/balance_pay.py::mark_balance_paid`, `apps/core/payment_holds.py::record_extra_payment` |
| `refunded_cents` строки | `apps/core/folio.py::mark_refunded` и `apps/core/refunds.py::refund_partial` | `apps/core/refunds.py::refund_payment`, `apps/core/refunds.py::refund_intent` |
| `RevenueEntry` | `apps/finance/services.py::record_revenue`, `apps/finance/services.py::record_reversal`, `apps/finance/services.py::record_minderung` | `on_transition` машин; для своих статусов — `apps/core/status_effects.py::record_revenue_for`, `apps/core/status_effects.py::record_reversal_for`; для job — `apps/finance/services.py::journal_invoice_revenue` при выставлении счёта |
| счёт из сделки | `apps/finance/services.py::issue_invoice_for_deal` → `invoice_from_order` / `_stay` / `_booking` / `_ticket`; из сметы — `apps/jobs/services.py::quote_to_invoice` | кнопка карточки сделки, `apps/finance/auto_invoice.py::on_confirmed` |
| сторно, Gutschrift | `apps/finance/services.py::create_storno`, `apps/finance/services.py::create_credit`, `apps/finance/services.py::manual_credit` | `InvoiceSM` при отмене; `apps/core/refunds.py::reduce_price` |
| Anzahlungsrechnung | `apps/finance/advance.py::create_advance_invoice`; оплата — `apps/finance/advance.py::on_advance_paid` | карточка сделки, `apps/finance/auto_invoice.py::advance_on_confirmed` |
| группы НДС | `apps/finance/totals.py::rate_groups` (единственный пересчёт), строка от брутто — `apps/finance/totals.py::gross_line` | `apps/finance/services.py::compute_totals`, PDF, журнал, вычет предоплаты |
| итоги заказа / сметы | `apps/orders/totals.py::order_totals`, `apps/jobs/totals.py::quote_totals` | создание и правка сделки, карточка, счёт |
| `Notification` | `apps/notifications/services.py::notify` (`get_or_create` по `dedupe_key`, доставка после коммита) | `apps/orders/notifications.py::enqueue_order_email` и аналоги видов |
| возврат в Stripe | `apps/billing/connect.py::refund` с ключом `apps/core/refunds.py::_idempotency_key` (полный) или `apps/core/refunds.py::_partial_key` (частичный, на накопленную сумму) | только функции `apps/core/refunds.py` |
| `site_config["payment_on_site"]` | `apps/core/views.py::save_on_site` | `apps/core/views.py::payment_settings` |
| адрес плательщика из Stripe | `apps/orders/payments.py::_adopt_payer_email` (чистка — `apps/orders/payments.py::_clean_payer_email`) | `apps/orders/payments.py::mark_order_paid` |

### 3.2. Где писателей больше одного (смотреть все)

- **`payment_state`** — 35 мест записи (`--field payment_state`). Три семьи: (а) вебхук —
  `apps/orders/payments.py::mark_order_paid`, `apps/booking/payments.py::mark_deposit_paid`,
  `apps/stays/payments.py::mark_stay_paid`, `apps/events/payments.py::mark_ticket_paid`,
  `apps/jobs/payments.py::mark_deposit_paid`, `apps/events/installments.py::mark_charge_paid`;
  (б) вне Stripe — `apps/core/money_contract.py::_settle_payment`,
  `apps/core/money_contract.py::settle_on_delivery`, `apps/finance/advance.py::on_advance_paid`;
  (в) возврат — `apps/core/refunds.py::refund_payment`, `apps/core/refunds.py::_mark_refunded_if_complete`,
  `apps/core/refunds.py::_rollback`, `apps/core/refunds.py::_refund_installments`. Плюс начальная
  установка в публичных вьюхах брони, номера, билета и сметы (`pending` перед оплатой).
- **Эффекты статуса — два зеркала.** Встроенные статусы: тело `on_transition` каждой машины
  (выручка, склад, сертификат, лимит акции, письма). Свои статусы бизнеса:
  `apps/core/status_effects.py::apply_custom_effects`, который зовёт только машина ядра и только
  для невстроенного `dst`. Правка эффекта в одном зеркале без второго разводит поведение.
- **`status` мимо машины** — сознательные исключения: `apps/events/services.py::release_linked_stay`
  (companion-бронь ретрита отменяется прямым `save`, чтобы гость не получил второе письмо) и
  `update()` долей рассрочки в `apps/core/refunds.py::_refund_installments`. Других в шести
  приложениях поиском не найдено.
- **`site_config["status_defs"]` / `["status_edges"]`** — `apps/jobs/status_presets.py::merge`,
  демо-киты `apps/tenants/demo_kits.py`; кабинетный писатель не установлен (§10). Всё, что читается,
  проходит `_normalize_impl`.
- **Блокировка сделки** берётся в трёх местах: машина, `apps/core/folio.py::record`,
  `apps/core/payment_holds.py::locked_deal`; для пары «сделка + счёт» —
  `apps/finance/advance.py::lock_deal` (порядок: сначала сделка).

## 4. Читатели и точки входа

- **Деньги сделки:** `apps/core/money_contract.py::money_state` возвращает
  `apps/core/money_contract.py::MoneyState`. Порядок разрешения «оплачено»: вид в
  `apps/core/folio.py::FOLIO_KINDS` и в книге есть строки → сумма книги; строк нет (легаси) или
  `payment_state == "installment"` → вывод из `payment_state` и снимков
  (`apps/core/money_contract.py::legacy_paid_cents`). «К оплате» = 0 у отменённой и у возвращённой.
  job в `apps/core/folio.py::DATED_KINDS` (строки только ради дат UStVA), но НЕ в `FOLIO_KINDS`;
  reservation считается оплаченной целиком.
- **Кэш книги:** атрибут экземпляра сделки с именем из `apps/core/folio.py::_CACHE`; заполняют
  `apps/core/folio.py::rows` и `apps/core/folio.py::prefetch` (списки — одним запросом), сбрасывает
  `apps/core/folio.py::forget` — его зовёт `record` и обязан звать любой, кто меняет строки. Другого
  кэша денег нет.
- **Статусы и роли:** `apps/core/status_registry.py::BUILTIN` (встроенные) +
  `apps/core/status_registry.py::custom_descriptors` (из `site_config`) →
  `apps/core/status_registry.py::resolve`. Отчёты и ёмкость читают
  `apps/core/status_registry.py::active_statuses_for`,
  `apps/core/status_registry.py::counted_statuses_for`,
  `apps/core/status_registry.py::cancelled_statuses_for`. Без аргумента тенант берётся из соединения.
  Рёбра — `apps/core/status_registry.py::custom_edges`: ребро ИЗ роли cancelled отбрасывается на чтении.
- **Доступные действия кнопок:** `apps/core/transactions.py::allowed_actions_for`; единая строка
  сделки для доски и «Verkäufe» — `apps/core/transactions.py::transaction_for` →
  `apps/core/transactions.py::Transaction`; виды с продажами — `apps/core/transactions.py::kinds_with_sales`.
- **Карточка сделки:** `apps/core/deal_card.py::card_context` — её зовут детальные вьюхи пяти видов.
- **Способы оплаты на чекауте:** `apps/core/payment_methods.py::available` →
  `apps/core/payment_methods.py::picker_context`; серверная проверка пары «способ + доставка» —
  `apps/core/payment_methods.py::pair_refused`; чистка ввода — `apps/core/payment_methods.py::normalize`.
  Виды — `apps/core/payment_methods.py::KINDS` (пять, без reservation).
- **НДС сделки:** `apps/core/vat.py::deal_vat` поверх `apps/core/vat.py::deal_components`.
- **Offene Posten:** `apps/finance/bank.py::open_items`, по виду — `apps/finance/bank.py::deal_open_items`
  (его же читает главная отеля); «ждём денег» — `apps/core/money_contract.py::OPEN_STATES` и
  `apps/core/money_contract.py::open_q`.
- **PDF и письма с суммами:** `apps/core/documents.py::money`, `apps/core/documents.py::doc_date`,
  язык — `apps/core/documents.py::document_language`; счёт — `apps/finance/pdf.py`.
- **Экран «Zahlungen» и выгрузка продаж:** `apps/core/payments_page.py`, `apps/core/sales_export.py`.

## 5. Вход пользователя

| Действие | Вьюха / URL | Право и проверка |
|---|---|---|
| смена статуса с доски | `apps/core/views.py::kanban_action` — `/dashboard/board/<kind>/<pk>/action/` | имя маршрута `board-action` в реестре `apps/core/view_perms.py`; возврат отменой — `apps/core/refunds.py::may_refund` (право `geld.erstatten`) внутри `apply_action` |
| массовое действие «Verkäufe» | `apps/core/views.py::sales_bulk_action` → `apps/core/bulk_actions.py::apply_bulk` | маршрут `verkaeufe-bulk` |
| статус с экрана вида | `apps/orders/views.py::order_action`, `apps/booking/views.py::booking_action`, `apps/stays/views.py::stay_action`, `apps/events/views.py::ticket_action`, `apps/jobs/views.py::_transition` | все через `apply_action`; там же кнопка «bezahlt» → `settle_payment` |
| частичный возврат, Minderung | `apps/core/views.py::deal_refund` — `/dashboard/erstattung/<kind>/<pk>/` | право `geld.korrektur`; сумма — `apps/core/money.py::parse_amount` |
| возврат товара | `apps/orders/returns.py::return_items` | склад + `refund_partial` |
| счета, сторно, Gutschrift | `apps/finance/views.py::invoice_detail`, список `apps/finance/views.py::invoices` — под `/dashboard/finance/` | права `finanzen.*` в `apps/core/view_perms.py` |
| банк | `apps/finance/views.py::bank_import` → `apps/finance/bank.py::parse_csv` → `apps/finance/bank.py::apply_match` | `finanzen.bank` |
| способы оплаты | `apps/core/views.py::payment_settings`; Connect — `apps/billing/views.py` | — |
| чекаут | `apps/orders/public_views.py::checkout` (отказ — `apps/orders/public_views.py::_refused`) | без входа; обязательные поля ДО расчёта и брони склада |
| оплата гостем | `apps/orders/public_views.py::order_pay`, `apps/booking/public_views.py::termin_pay`, `apps/stays/public_views.py::stay_pay`, `apps/events/public_views.py::ticket_pay`; остаток — `apps/core/balance_pay.py::redirect_to_checkout` | код сделки в URL; «можно ли платить» — `apps/orders/payments.py::pay_state`, `apps/core/payment_holds.py::payable` |
| отмена гостем | `apps/booking/cancel_policy.py::guest_cancel`, `apps/stays/public_views.py::unterkunft_cancel`, `apps/events/public_views.py::veranstaltung_cancel` | подписанный токен; решение «вернуть / удержать» — снимок на сделке |
| вебхук Stripe | `apps/billing/webhooks.py::stripe_webhook` — `/stripe/webhook/` в `config/urls_public.py` | подпись (два секрета), 503 без секрета, `apps/billing/webhooks.py::_connect_account_ok`, `apps/billing/webhooks.py::PAID_STATUSES` |

Права экранов применяет `process_view` в `apps/core/middleware.py` по реестру
`apps/core/view_perms.py::rule_for`. Суммы из форм — только `apps/core/money.py::parse_amount` или
`apps/core/form_fields.py::MoneyField`; ставка НДС — `apps/core/vat.py::parse_rate` (выбор из
`apps/core/vat.py::RATE_CHOICES`).

## 6. Фоновые задачи, команды, деплой

Расписание — `CELERY_BEAT_SCHEDULE` в `config/settings/base.py`.

| Задача | Что делает |
|---|---|
| `apps/core/tasks.py::expire_payment_holds` | снимает неоплаченные удержания (`apps/core/payment_holds.py::expire_overdue`, виды `apps/core/payment_holds.py::HOLD_KINDS`) через машину |
| `apps/orders/tasks.py::expire_abandoned_online_orders` | автоотмена брошенного онлайн-заказа (`apps/orders/tasks.py::expire_abandoned_online`), затем `apps/orders/tasks.py::retry_late_refunds` — он же зовёт `retry_extra_refunds` для всех видов с книгой и `apps/core/payment_holds.py::retry_late_payments` (поздняя оплата отменённой сделки) |
| `apps/promotions/tasks.py::expire_reservations`, `apps/orders/tasks.py::expire_anprobe_reservations` | истечение резерваций |
| `apps/events/tasks.py::charge_installments` | списание долей рассрочки (`apps/events/payments.py::charge_due_installments`) |
| `apps/stays/tasks.py::auto_fulfil_stays` | выехавшие → исполнено (выручка) |
| `send_*_payment_reminders` в `tasks.py` заказов, брони, номеров, билетов | напоминание об оплате |
| `apps/notifications/tasks.py::retry_failed_notifications` | повтор упавших писем |
| `apps/billing/tasks.py::roll_subscriptions`, `apps/billing/tasks.py::bill_usage_fees` | подписка платформы и комиссия — не деньги сделки |

Задачи с внешним действием оборачиваются `apps/core/jobs.py::idempotent_task` и получают `dedupe_key`.
Команд управления у `apps/finance` и `apps/billing` нет. В `scripts/deploy.sh` своих шагов области
нет: действуют общий `check --deploy` (замок `apps/billing/checks.py::stripe_webhook_secret_set`
останавливает деплой без секрета вебхука) и миграции схем; `finance/0018` (счёт от брутто) —
в списке «к деплою» `CLAUDE.md` §3.

### Стопка 33 (FB-33): новые имена

- `apps/billing/state_machine.py::lock_tenant` (33d3) — строка бизнеса под блокировкой до решения об оплате.
- `apps/billing/featured_terms.py::pay, set_until, lock, drop, show, move, forget, pause_lost, days_waiting` (34c1, 34c2) — платежи и сроки продвижения листингов: платёж учитывается один раз; нет листинга в портале — дни стоят, вернулся — идут дальше.
- `apps/billing/subscription_sync.py::sync` (34b) — статус подписки решает ответ Stripe; событие — только повод спросить.
- `apps/billing/closing.py::closes_at, closes_on, overdue, banner, notice_key` (34b4) — день закрытия без подписки (за неоплату — не раньше 3 дней после ушедшего письма, 34-BR): по нему закрывает проход, его показывают письма (`apps/billing/tasks.py::send_unpaid_notice`) и плашка `templates/tenant/_subscription_closing.html`.
- `apps/tenants/admin.py::TenantAdminForm` (33d) — форма бизнеса: пишется только изменённое, встречная правка полей оплаты и модулей — отказ.
- `apps/core/form_fields.py::SharedFieldsMixin`, `resolve_shared`, `as_shown`, `DATETIME_LOCAL_FMT`, `RELOAD` (33h, 33h2) — поля, которые меняют и продажи: отметка страницы и отказ при встречной правке.

### Стопка 34 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/billing/closing.py::CLOSING_STATUSES, LAST_NOTICE_DAYS, WARNED_DAYS, UNSENT_AFTER, grace, notices, warned_at, cannot_be_warned, is_last_notice` — сроки закрытия и писем: второе письмо за 3 дня, 3 дня открыт после принятого письма, через 20 часов без отправки узнаёт владелец платформы.
- `apps/billing/featured_terms.py::BOOKED, DUPLICATE, REFUSED, DAY` — исходы `pay`; `apps/billing/featured_terms.py::waits` — аннотация «дни стоят или не показаны», `apps/billing/featured_terms.py::paid_refs` — ключи, за которые бизнес платил.
- `apps/billing/state_machine.py::CANCELED`, `apps/billing/services.py::mark_canceled, UNPAID_NOTICE_DAYS` — «отменил сам» и «не меньше 7 дней предупреждения»; сроки — `config/settings/base.py::BILLING_UNPAID_GRACE_DAYS, BILLING_CANCELED_GRACE_DAYS`.
- `apps/billing/subscription_sync.py::PAYING, UNPAID, PENDING, HELD, SyncRetry, SyncRefused, payable_customer` — ответ Stripe о бизнесе и «решить сейчас нельзя»; потолки вопроса — `apps/billing/subscription_sync.py::LOCK_KEY, LOCK_WAIT, TOTAL_SECONDS, CONNECT_SECONDS, READ_SECONDS, MIN_SECONDS, PAGE`.
- `apps/billing/tasks.py::check_paid_businesses, queue_unpaid_notice, remind_unpaid` — «оплачен, а срок прошёл» письмом владельцу платформы; письма о неоплате сразу и из суточного прохода.
- `apps/billing/views.py::STATUS_LABELS, stripe_failed` — статус словом; сбой или отказ Stripe — сообщение на экране, а не 500 (отказ — «напишите нам», молчание — «попробуйте позже»).
- `apps/core/folio.py::CLAIM_MARK, claim_refund, claimed_rows, release_refund` — отметка «возврат начат» у строк книги.
- `apps/core/payment_holds.py::LATE_SOURCE, LATE_CHARGE, CLAIM_CHARGE, REFUND_RETRY_PAUSES, refund_retry_pause, late_rows, late_charges, late_refund_pending, refund_interrupted` — что ещё не подтвердил Stripe и когда повторить.
- `apps/core/refunds.py::STRIPE_KEY_LIFE, confirm_claimed` — спросить Stripe об оборванном возврате тем же ключом.
- `apps/core/money.py::MAX_COLUMN_AMOUNT, parse_cell_amount` — сумма из ячейки файла.
- `apps/jobs/services.py::lock_lines`, `apps/stays/services.py::lock_units` — товары сметы и номера под блокировкой в общем порядке.
- `apps/notifications/tasks.py::gave_up, requeue_given_up` — важное письмо, от которого обычный повтор отказался, — ещё одна попытка той же строкой.
- `apps/promotions/models.py::MAX_DISCOUNT_PERCENT` — потолок скидки, форма и импорт.
- `scripts/preflight.py::docs_tests` — тесты короткого прогона CI (34a).

### Стопка 27 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/core/money.py::FORM_ERROR` — текст ошибки формы для мусорной суммы или лишних знаков (ответ владельца 11): запись не меняется, пустое — как было (FB-33 27e–27f; сторож `replace(",", ".")` — `apps/core/tests/test_fb33_s27_money_guard.py`).
- `apps/billing/connect.py::log_checkout_error` — единая точка лога сбоя Stripe при запуске оплаты на витрине (схема, вид, pk, класс, `code`, `request_id`; без текста ошибки и без `exc_info` — ПДн); постоянные сбои — ERROR, временные — WARNING (FB-33 27k; сторож `apps/core/tests/test_fb33_s27k_checkout_log.py`).
- `apps/billing/connect.py::INSTALLMENT_KIND` — вид оплаты «рассрочка события» в метаданных Stripe (FB-33 27a).
- `apps/crm/dsgvo.py::Blocker` — причина блокера стирания (строка для CLI и `ErasureBlocked`) со ссылкой `url`/`view_name`; экран DSGVO снимает ссылку без права (`view_perms.allowed_quiet`) (FB-33 27g).
- `apps/events/payments.py::OFFLINE_OWNER_DAYS`, `OFFLINE_EVENT_DAYS` — сроки письма владельцу о неоплаченном офлайн-билете (FB-33 27b).
- `apps/events/services.py::cancel_event_tickets_pass`, `finish_with_rest`, `REFUND_CALLS_MAX`, `CANCEL_PASSES_MAX`, `CANCEL_PASS_COUNTDOWN` — массовая отмена билетов события проходами с потолком возвратов; остановка цепочки — сводка владельцу с остатком в «manuell prüfen» (FB-33 27c–27d).
- `apps/events/services.py::code_prefix`, `CODE_PREFIX_LEN`, `CODE_ELLIPSIS` — префикс кода билета в сводке владельцу (ответ 7 — A); pk-фолбэк — целиком (FB-33 27j).
- `apps/notifications/tasks.py::PURGE_BATCH` — пачка `purge_payloads` (стирает и адресат после `PAYLOAD_RETENTION`, курсор по pk) (FB-33 27i).

### Стопка 26 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/events/installments.py::has_mandate` — одно правило «у плана рассрочки есть мандат» (проход списаний, `apps/events/installments.py::adopt_mandate`, `_charge_one`, вебхук); `apps/events/installments.py::adopt_mandate` — запись customer/payment_method плана; `apps/events/installments.py::mark_no_mandate` и `apps/events/installments.py::NO_MANDATE` — отметка «мандата нет» на первой доле (по ней плашка «Raten: kein Mandat» и письмо владельцу; FB-33 26b).
- `apps/events/payments.py::MANDATE_CALLS_MAX` — потолок обращений к Stripe за мандатом на проход (20); окончательно «мандата нет» — только `InvalidRequestError` с `code=resource_missing`.
- `apps/billing/connect.py::MandateMismatch` — PaymentIntent мандата не того билета (`metadata.ticket_id`) или не `succeeded`; `final` — отметка, письмо, ERROR, без повтора (FB-33 26b).

### Стопка 20 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/core/deal_card.py::refund_open_flag` — пометка «Rückerstattung offen» в карточке записи, номера, билета (сбой чтения книги карточку не роняет: пометки нет, ошибка в лог); зовут `apps/core/deal_card.py::card_context`, вьюхи `apps/booking/views.py` и `apps/stays/views.py`.
- `apps/core/payment_holds.py::mark_deal_paid` — одно тело вебхука «оплачено» для записи, номера, билета (кросс-схемно, идемпотентно, под блокировкой строки; вызовы Stripe после неё); различия вида — параметрами; `apps/core/payment_holds.py::deposit_target` — состояние оплаты после платежа (Anzahlung меньше итога → «deposit», иначе «paid»); зовут `apps/booking/payments.py`, `apps/stays/payments.py`, `apps/events/payments.py`. `apps/core/payment_holds.py::refund_open` — пометка «Rückerstattung offen» у отменённой сделки без состоявшегося возврата (по образцу заказа).
- `apps/core/refunds.py::refund_failure_open` — факт несостоявшегося возврата: письмо владельцу о сбое (`apps/core/refunds.py::FAILED_OPEN_REASONS` = cancel, partial) новее последнего возврата по книге; `apps/core/refunds.py::CANCEL_ONLY_FAILURE_KINDS` — виды, у которых фактом считается только письмо `cancel` (заказ). Читают `apps/orders/payments.py` и `apps/core/payment_holds.py::refund_open`.
- `apps/billing/connect.py::PAYMENT_CONNECT_TIMEOUT`, `apps/billing/connect.py::PAYMENT_TIMEOUT`, `apps/billing/connect.py::PAYMENT_RETRIES` (FB-33 D1) — таймауты (5 + 15 с) и один сетевой повтор возврата и Checkout; повтор безопасен: ключ идемпотентности один на все попытки; худший случай ≈ 45 с, меньше таймаута gunicorn.
- `apps/notifications/services.py::ENQUEUE_FAILED` — `last_error` строки, которую не удалось поставить в очередь; её подбирает обычный повтор. `apps/notifications/tasks.py::STUCK_AFTER` — pending дольше 15 мин считается недоставленным (старый сбой), подхватывается повтором (FB-33 D1).
- `apps/orders/payments.py::expire_sessions_after_cancel` — отменённый неоплаченный заказ с запомненными сессиями Checkout: после коммита ставит `apps/orders/tasks.py::expire_cancelled_order_sessions`, которая закрывает сессии (внешний вызов не в транзакции перехода); зовут `apps/orders/state_machine.py` и `apps/core/status_effects.py` (FB-33 D2).
- `apps/promotions/tasks.py::live_offer_q` — Q «предложение живое» (открыто и не истекло); одно правило для открытых сделок клиента (`open_deal_q`) и для предложений без FK при стирании по Art. 17 (`apps/crm/dsgvo.py`).
- Стирание по Art. 17 для адреса без карточки клиента (`apps/crm/dsgvo.py`, CLI `apps/promotions/management/commands/dsgvo_customer.py`): `apps/crm/dsgvo.py::has_email_data` — есть ли за адресом данные без карточки; `apps/crm/dsgvo.py::email_linked_rows` — выгрузка копий по адресу; `apps/crm/dsgvo.py::unlinked_offer_rows` — выгрузка предложений без FK; `apps/crm/dsgvo.py::email_erasure_blockers` — блокер: живое предложение без FK (`apps/promotions/tasks.py::live_offer_q`); счётчики `apps/crm/dsgvo.py::OFFER_BY_EMAIL_STAT` и `apps/crm/dsgvo.py::OFFER_LINKED_STAT` (предложения по адресу и по другой карточке).
- `apps/core/middleware.py::CSPNonce` и `apps/core/middleware.py::CSP_NONCE_IN_HEADER` (FB-33 E1) — описано в карте `docs/codemap-cabinet.md` (раздел «Стопка 20»).
- `apps/tenants/siteconfig.py::list_matches` — описано в карте `docs/codemap-i18n.md` (раздел «Стопка 20»).

### Стопка 21 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/events/listing.py::event_dates` (21a): данные раздела «Weitere Termine» детали события — `rows` (будущие, ≤ `DATES_FUTURE_LIMIT`), `more`, `past`/`past_count` (≤ `DATES_PAST_LIMIT`), `calendar`; `dates_view(config)` — выбранный вид сайта; `calendar_months(rows, today)` — месяцы календаря «Kalender» (недели Пн–Вс, по `BERLIN`); `SEATS_LOW` — «noch N Plätze» янтарным при N ≤ 5. Только деталь события: главная и листинг кэшируются.
- `apps/events/public_views.py::EVENT_OVER_TAG` (21a): тег сообщения-отказа «прошло» — страница прячет им свою постоянную строку.
- `apps/tenants/siteconfig.py::RUECKRUF_BLOCK` и `RUECKRUF_HOST`, `RUECKRUF_DEFAULT_ID`, `HOME_BANNED_BLOCKS`, `rueckruf_default_row`, `rueckruf_visible_row`, `PROMO_STRIP_KEYS`, `PROMO_STRIP_DEFAULT_ORDER`, `promo_strip_row`, `GALLERY_PHOTO_COUNTS`, `gallery_view_settings`, `LAYOUT_GAPS`, `LAYOUT_GAP_LABELS`, `CARD_COLUMN_HOSTS`, `EVENT_DATES_VIEW_KEY`, `EVENT_DATES_VIEWS`, `EVENT_DATES_VIEW_LABELS` — описано в карте `docs/codemap-storefront.md` (раздел «Стопка 21»).

## 7. Замки и эталоны

| Что стережёт | Файл |
|---|---|
| машина: блокировка, переход от БД, идемпотентность | `apps/core/tests/test_fsm.py`, `apps/core/tests/test_transactions.py`, `apps/core/tests/test_status_actions.py` |
| роли и эффекты своих статусов | `apps/core/tests/test_status_registry.py`, `apps/core/tests/test_status_effects.py` |
| сквозной денежный инвариант шести видов | `apps/core/tests/test_money_invariant.py` |
| книга платежей | `apps/core/tests/test_folio.py`, `apps/core/tests/test_b2_5_balance_pay.py` |
| возвраты и права на них | `apps/core/tests/test_ka_h4_refunds.py`, `apps/core/tests/test_partial_refund.py`, `apps/core/tests/test_refund_roles.py`, `apps/core/tests/test_pilot_d3_refund_choice.py` |
| разбор сумм | `apps/core/tests/test_d6_0b_money_input.py` |
| способы оплаты, удержания | `apps/core/tests/test_sh23c_payment_all_kinds.py`, `apps/core/tests/test_sh23d_holds_and_parity.py`, `apps/core/tests/test_pilot_p6_online_hold.py`, `apps/core/tests/test_fb30_payment_backend.py` |
| вебхук и Connect | `apps/billing/tests/test_webhooks.py`, `apps/billing/tests/test_sec_d_webhook_account.py`, `apps/billing/tests/test_sec_stripe_connect_secret.py`, `apps/billing/tests/test_fb33_d3_webhook_not_found.py`, `apps/billing/tests/test_connect.py` |
| счета, НДС, Anzahlung, UStVA | `apps/finance/tests/test_mixed_vat_invoice.py`, `apps/finance/tests/test_bruttomethode.py`, `apps/finance/tests/test_b2_7b_credit_note.py`, `apps/finance/tests/test_b2_8b_advance_invoice.py`, `apps/finance/tests/test_b2_8c_deduction.py`, `apps/finance/tests/test_b2_8a_ustva.py`, `apps/finance/tests/test_erp2_bank.py` |
| заказ: чекаут, второй платёж, автоотмена, возврат товара | `apps/orders/tests/test_fb33_m2i34_checkout.py`, `apps/orders/tests/test_fb33_m2i7_payer_email.py`, `apps/orders/tests/test_fb33_d4a_second_payment.py`, `apps/orders/tests/test_fb33_m2i71_abandoned.py`, `apps/orders/tests/test_ka12_payment_guard.py`, `apps/orders/tests/test_wr8_returns.py` |
| рассрочка и удержание при отмене | `apps/events/tests/test_installment_payment.py`, `apps/events/tests/test_t4_cancel_fee.py`, `apps/booking/tests/test_cancel_policy.py` |
| золотые пути «сделка → выручка → счёт» | `apps/booking/tests/test_golden_termine.py`, `apps/booking/tests/test_golden_gastro.py`, `apps/stays/tests/test_golden_zimmer.py`, `apps/events/tests/test_golden_path_tickets.py`, `apps/jobs/tests/test_golden_path_anfragen.py` |

Файловых эталонов (снимков HTML) у области нет — переснимать нечего; золотые пути сверяют суммы до
цента. Стенды: `scripts/golden_paths.py` (GP-1…GP-7, путь покупателя), `scripts/fb33_d4a_pay_stand.py`
(оплата и второй платёж), `scripts/fb33_e9_cancel_stand.py` (отмена). Локально
`apps/billing/tests/test_tasks.py` исключать — виснет. Финальный гейт — `scripts/preflight.py`.

## 8. Ловушки

1. **Статус из кабинета мимо `apply_action`** (прямой `apply` или присваивание): статус сменится, а
   возврат карты, проверка `geld.erstatten` и выбор «вернуть / удержать» не случатся.
2. **Правка эффекта только в `on_transition`** — свой статус бизнеса с той же ролью пойдёт через
   `apply_custom_effects` по-старому. Зеркала править вместе, замок — `test_status_effects.py`.
3. **Ребро из отменённого статуса.** Возвраты склада и лимита акции не идемпотентны; фильтр в
   `custom_edges` — единственная защита от двойного возврата. Не ослаблять.
4. **`.delay()` в `on_transition` без `transaction.on_commit`** — воркер прочитает старый статус:
   `apply` идёт в `atomic` под блокировкой строки.
5. **`payment_state` раньше строки книги.** `record` зовут ДО смены состояния: строка `opening`
   легаси-сделки считается по состоянию до платежа; обратный порядок теряет первый платёж.
6. **Своя формула «оплачено / к оплате»** мимо `money_state` разойдётся с Offene Posten, карточкой
   и UStVA; чтение книги для вида вне `FOLIO_KINDS` (job) покажет строки-даты как деньги.
7. **Ручная строка с `method="stripe"`** — возврат картой без intent пометит её возвращённой.
8. **Изменил строки `DealPayment` и не позвал `forget`** — тот же экземпляр сделки отдаст старые
   суммы из кэша до конца запроса.
9. **Вебхук без поиска строки по intent** — повтор Stripe рождает ложную «переплату» и возврат
   законного платежа. `apps/core/payment_holds.py::is_new_payment` сверяет и книгу, и главный intent.
10. **Проглоченное исключение в `handle_event`** — ключ `stripe_evt` останется, повтор Stripe
    не обработается, оплата не попадёт в книгу. Исключение обязано дойти до `stripe_webhook`.
11. **Новый `metadata.kind` не внесён в `apps/billing/webhooks.py::CONNECT_KINDS`** — событие
    пройдёт без сверки `event.account`: чужой Connect-аккаунт отметит чужую сделку оплаченной.
12. **`refund_payment` для второго платежа** вернёт главный. Второй платёж — строка
    `apps/core/payment_holds.py::EXTRA_SOURCE` и `apps/core/refunds.py::refund_intent`.
13. **Таймаут Stripe ≠ отказ.** `apps/core/refunds.py::_rollback` — только при явном отказе;
    `IdempotencyError` — «не ответил» (`apps/core/refunds.py::ROW_UNCERTAIN`), иначе владелец
    вернёт деньги второй раз.
14. **Ключ частичного возврата не на накопленную сумму** — Stripe вернёт прежний ответ, второй
    возврат молча не исполнится.
15. **`refunded` раньше, чем вернули всё** (включая остаток отдельным платежом) — повтор отмены
    ответит «уже возвращено».
16. **Порядок замков «счёт → сделка»** — взаимная блокировка с вебхуком. Всегда сделка, потом счёт
    (`lock_deal`); `select_for_update` поверх `select_related` запирает родителя — брать `of=("self",)`.
17. **Счёт «от нетто» из брутто-сделки** расходится на цент (45,00 € при 19 %); вторая копия
    пересчёта групп рядом с `rate_groups` разведёт счёт, PDF, журнал и вычет предоплаты.
18. **`notify` из вебхука вне `schema_context`** — в проде письмо молча не создаётся
    (`Notification` — TENANT), а тесты зелёные: в них TENANT-приложения лежат в public.
19. **Ключ письма об ошибке денег на сделку**, а не на причину и сумму, глотает второй сбой;
    письма заказа догонять по состоянию — `apps/orders/notifications.py::missing_customer_mails`.
20. **Автоотмена заказа:** выборка `apps/orders/tasks.py::_abandoned_pks` и повторная проверка
    `apps/orders/tasks.py::_still_abandoned` зеркалят `apps/orders/payments.py::abandon_deadline` —
    менять все три вместе, иначе отменится оплачиваемый заказ.
21. **«Событие началось / прошло» — одно правило в `apps/events/services.py`** (FB-33 21i, 26c):
    `is_over` — конец (`ends_at`, без него `starts_at`) раньше «сейчас»; `has_started` —
    `starts_at <= now`; выборки — `not_over_q(now, prefix="")` и `not_started_q(now, prefix="")`
    (`prefix="event__"` — по связи билета). «До конца» (`is_over`/`not_over_q`): бронь витрины, лист
    ожидания, `ticket_pay`, `notify_event_waitlist`, «Weitere Termine» серии (`listing.event_dates`:
    идущий термин — среди будущих). «До начала» (`has_started`/`not_started_q`): доплата остатка
    (`balance_pay._not_past`), напоминание об оплате (`tasks.send_due_payment_reminders`), данные
    участников (`participants.editable`), перенос билета и его цели (`transfer_ticket`,
    `transfer_targets`), Stornogebühr «ab Beginn» (`cancellation_state`), продвижение на портале
    (`views.event_feature*`). Отказ `EventOver` — только при `channel="storefront"` в `book_ticket`;
    вебхук оплаты время события не смотрит. Законные окна (напоминания, календарь, iCal, заезды
    тура) — белый список с причиной в замке `apps/events/tests/test_fb33_s26c_one_rule.py`; нового
    сравнения с «сейчас» не заводить (замки и `test_fb33_s21i_event_over.py`).

Источники: `docs/pitfalls.md` §1, скилл области, записи «деньги» стопки 13 в `docs/skill-feedback.md`.

## 9. Соседние области

- **Склад** (карта docs/codemap-inventory.md): остатки двигает только `apps/inventory/services.py::record_movement`
  и соседи; машины и `apps/jobs/services.py::commit_stock` лишь зовут их. Граница — вызов
  складской функции из `on_transition`.
- **Кабинет** (карта docs/codemap-cabinet.md): доска, «Verkäufe», фильтры, навигация, реестр прав.
  Граница — `apply_action` и `card_context`: рендер там, правила денег здесь.
- **Витрина** (карта docs/codemap-storefront.md): цена на карточке, ценовой слой акций, корзина до
  отправки формы. Граница — `apps/orders/services.py::create_order`, `apps/booking/services.py::book`,
  `apps/stays/services.py::book_stay`, `apps/events/services.py::book_ticket`,
  `apps/jobs/services.py::create_job`, `apps/promotions/services.py::reserve`.
- **Редактор страниц и структура объекта** (карты docs/codemap-page-editor.md и
  docs/codemap-object-structure.md): поля формы заявки и чекаута (`form_spec`) — там; здесь только
  факт «обязательные поля проверены до расчёта».
- **i18n** (карта docs/codemap-i18n.md): язык писем и документов; здесь — только фиксация языка
  счёта при выставлении.
- **Портал** (карта docs/codemap-portal.md): денег сделок не касается; платный показ featured идёт
  через тот же вебхук, но без `account`.
- **Подписка платформы:** `apps/billing/services.py`, `apps/billing/state_machine.py` — тот же
  вебхук, другой предмет; в карту не входит.

## 10. Чего в карте нет / что не проверено

- Тела `on_transition` прочитаны у заказа, брони и счёта; у номера, билета, заявки и резервации —
  только состав классов и зеркальные комментарии. Полную таблицу «переход → эффект» по видам
  карта не даёт.
- Все 35 мест записи `payment_state` взяты из вывода `codemap.py --field`, по одному не читались;
  113 читателей не разобраны. Писатели полей `status`, `deposit_cents`, `stripe_payment_intent`,
  `payment_due_at` справкой не сняты.
- Какая вьюха пишет `status_defs` и `status_edges` из кабинета — не установлено (найдены только
  нормализатор, пресеты заявок и демо-киты).
- Не читались: `apps/finance/ustva.py` (Soll/Ist), `apps/finance/exports.py` (DATEV),
  `apps/finance/expenses.py`, `apps/finance/pdf.py`, `apps/finance/recipient.py`,
  `apps/orders/editing.py`, `apps/stays/pricing.py`, `apps/events/installments.py` — названы по
  именам функций и по `docs/project-memory.md`.
- Формат снимка решения «вернуть / удержать» на сделке (поле и ключи JSON) не найден — см.
  `apps/core/money_contract.py::retain_on_cancel` и `apps/booking/cancel_policy.py::snapshot`.
- Расписание beat сверено по именам задач, интервалы не выписаны. Содержимое стендов
  `fb33_d4a_pay_stand.py` и `fb33_e9_cancel_stand.py` названо по имени файла.
- Склад (`apps/inventory`), лояльность и подарочные сертификаты (`apps/loyalty/gift.py`), карты
  посещений (`Pass`) — вне карты, хотя их оплаты идут тем же вебхуком.
- Тесты не запускались, кроме замка карты; утверждения о поведении — по чтению кода и докам.

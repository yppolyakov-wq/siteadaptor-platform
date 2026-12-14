# FB-33 стопка 26 — передача волны A (сессия 26-A, 2026-12-14)

Причина: потолок контекста T-68 (180 тыс.) достигнут после кода волны A. План — `docs/fb33-stack26-plan-2026-12-14.md`.

## Сделано (ветка `claude/fb33-stack26`)
- `c9a22fc` — ответы владельца в §3 плана («делай по рекомендации», все 8 вопросов).
- `7115896` — P0: якорь `fb33-stack-anchor-s26` и строки §5.2 (26b, 26g; строка 26d не нужна — ответ 5) в пяти `.po`,
  замок `apps/core/tests/test_fb33_s26_p0.py`, сверка §1.4 в `docs/roadmap-next-sprints.md`.
- `8250f89` — замки волны A (strict xfail).
- `94b4ee2` — 26a: WARNING пустого id сессии (`apps/orders/payments.py::_remember_session`); `apps/billing/webhooks.py::_period_end`
  (API basil: максимум `items.data[].current_period_end`), активная подписка без даты — WARNING, дата не трогается;
  AST-сторож `.get` в `connect.py`.
- `37d057f` — 26b: `apps/events/payments.py::_recover_mandate` (раз на план, `MANDATE_CALLS_MAX = 20`,
  `InvalidRequestError` = «мандата нет», прочие `StripeError` — повтор без письма и записи);
  `apps/events/installments.py::adopt_mandate, mark_no_mandate, NO_MANDATE` (отметка на первой доле);
  письмо `apps/events/notifications.py::enqueue_installment_no_mandate` (`templates/emails/installment_no_mandate*.txt`);
  строка «Raten: kein Mandat — bitte manuell kassieren» в списке билетов `templates/events/event_detail.html`.
- `c8b4353` — 26c: `has_started`, `not_started_q`, `not_over_q` в `apps/events/services.py`; места по вопросу 1;
  `listing.event_dates` — «до конца» (идущий термин среди будущих); п.21 `docs/codemap-deals-money.md`; замок с белым
  списком окон `apps/events/tests/test_fb33_s26c_one_rule.py`.

Локально зелёные: замки s24–s26 p0, s26a/b/c, `test_webhooks`, `test_installment_payment`, `test_ka_h8`,
`test_fb33_25a_stripe_client`, `test_fb33_s21a_dates`; весь `apps/events/tests` (-n 4) — до правок 26c.

## Отклонения от таблицы §2 плана
26a — замки в `+apps/billing/tests/test_fb33_s26a_stripe_rest.py`; 26b — шаблоны в `templates/emails/` (без `.html`, как
`installment_failed_owner`), строка — в `templates/events/event_detail.html`, не `deal_card.py`, тесты
`+apps/events/tests/test_fb33_s26b_mandate.py`; 26c — `+apps/events/tests/test_fb33_s26c_one_rule.py`.
Перед `plan_check.py --verify` — `plan_check.py <план> --add <срез> <файл…>`.

## Не доиграло — свежей сессии (до волны B)
1. Итог `preflight --slice` не прочитан (шёл в фоне на момент потолка) — прогнать заново.
2. Круг ревью (`django-reviewer`, `security-reviewer`, `silent-failure-hunter`) запущен по `b8c4b82..c8b4353`, итоги
   не разобраны — повторить круг, находки пачкой: замок → правка → строка `docs/skill-feedback.md`.
3. Ops-строка в `docs/billing-stripe-setup.md`: владелец сверяет версию API эндпоинта вебхука в Dashboard (вопрос 3).
4. Доки стопки (`build-log.md`, `task-catalog.md`, §3 `CLAUDE.md`) — на закрытии стопки.

## Итог сессии 26-A2 (2026-12-14) — хвосты волны A закрыты; волне B
- **CI `b9adaa4`:** g2 зелёный, g3 красный — `test_owner_mail_keys_registry_covers_code` (новый ключ письма
  `installment-plan:…:no-mandate:owner` не в реестре DSGVO) → `385f050`: `apps/crm/dsgvo.py::OWNER_MAIL_KEYS`
  (`events.Ticket` → `installment-plan`, `installment_plan__id`) и параметр в `test_fb33_d5_payload_retention.py`.
- **preflight `--slice`** (база `b8c4b82`): ruff, i18n ✓; pytest 7240 ✓, 1 ✗ — замки 26c не в `SOURCE_SCANNERS` →
  `ec896fd` (`scripts/preflight.py`). Заметка: без `origin/main` в клоне нужен `--base b8c4b82`.
- **Ревью:** первый круг (django+security+silent по `b8c4b82..c8b4353`) прислала сессия 26-A — CRITICAL/HIGH нет,
  MEDIUM ×4 закрыты (`6cc3a20` замки → `3381cca`): одно правило мандата `installments.has_mandate` (проход,
  `adopt_mandate`, `_charge_one`, вебхук); плашка «kein Mandat» — только по отметке `plan.no_mandate` (риск двойного
  списания); окончательно «мандата нет» — только `InvalidRequestError` с `code=resource_missing`;
  `connect.mandate_from_payment_intent(..., ticket_id=)` сверяет `metadata.ticket_id` и `succeeded` →
  `MandateMismatch`; отметка+письмо в одном `atomic`, сбой — `logger.exception`, повтор. Список билетов —
  `prefetch_related("installment_plan__charges")`.
  Проверочный круг (security+silent по `1813cf9..3381cca`): HIGH нет; MEDIUM ×2 (вечный повтор без сигнала) →
  `1f26e3f`: чужой билет — `MandateMismatch.final` (отметка, письмо, ERROR), Authentication/Permission — ERROR.
  LOW — `docs/roadmap-next-sprints.md` «26b-mandate-tails», «26c-portal-rule». Журнал — `docs/skill-feedback.md`
  (2 строки), грабля — `sa-deals-money`.
- **Ops:** `docs/billing-stripe-setup.md` «Заметки» — версия API эндпоинтов вебхука (владелец вписывает).
- **plan_check `--verify`** по 26a/26b/26c — без ✗ (строки срезов дополнены фактическими файлами; ⚠ ширины 26b/26c —
  справочно). Повторный круг ревью не нужен (HIGH не было).
- Волна B стартует от верхушки ветки после зелёного CI на ней.

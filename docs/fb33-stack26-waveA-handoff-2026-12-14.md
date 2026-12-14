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

# FB-33 стопка 27 — передача волны C (сессия 27-C, 2026-12-14)

План — `docs/fb33-stack27-plan-2026-12-14.md`; передачи волн A и B — `docs/fb33-stack27-wave{A,B}-handoff-2026-12-14.md`.
Ветка `claude/fb33-stack27` (от `be360ee`), без миграций, эталоны не тронуты. Закрытие стопки (`stack_report.py --stack 27`,
память, карта денег) — отдельной сессией.

## Сделано
- **27g** (`20-dsgvo-deadlock`, ответ 5 — A): `apps/crm/dsgvo.py::erasure_blockers` — общий текст `_BLOCKED` только для
  открытой сделки по FK; каждое живое предложение без FK — своя причина `Blocker(str)` «Offenes Angebot vom <дата> über
  <сумма> <валюта> ohne Kundenkarte …», без срока — подсказка «kein Ablaufdatum …» (строки P0). Ссылка — на тред
  `inbox:thread`, если `offer.conversation` жив; экран DSGVO (`crm/views.py::_visible_blockers`) снимает её без права
  на экран треда (`view_perms.allowed_quiet`). `token` предложения в причину не идёт. CLI (`dsgvo_customer`) — `str(b)`.
  Старые замки D4 (`"offenes Angebot"`) — без учёта регистра.
- **27h** (`20-d4-rest` inbox): у `inbox.Conversation`/`Message` поля адреса нет → строка в карте DSGVO
  (`docs/dsgvo-review.md`) и сторож `apps/crm/tests/test_fb33_s27h_inbox.py` (поле адреса — в `dsgvo._email_linked`;
  `note` предложения — правило `clear`).
- **27i** (`T-8.10h H-6`, ответ 6): `notifications.tasks.purge_payloads` стирает и `recipient` (срок `PAYLOAD_RETENTION`),
  в том числе у очищенных раньше строк; пачками `PURGE_BATCH = 1000`. Дедуп по `dedupe_key` цел (замок). Карта DSGVO:
  выгрузка Art. 15 по адресу не находит письма старше срока.
- **27j** (`S13-D5-event-cancel`, ответ 7 — A): сводка владельцу об отмене — `events.services.code_prefix` («E-ABC…»,
  `CODE_PREFIX_LEN = 5`); `summary["manual"]` — полные коды (вызывающим); `OWNER_MAIL_EXEMPT["event-cancel"]` — текст.
  Замки 27d и KA-H8, сверявшие полный код в теле, — на префикс.
- **27k** (`25B2-checkout-log`): `apps/billing/connect.py::log_checkout_error(kind, pk, exc)` — WARNING (схема, вид, pk,
  класс, `code`, `request_id`). **Отступ от плана:** без `exc_info` — текст ошибки Stripe несёт введённый адрес (ПДн).
  Места: booking ×3 (Mehrfachkarte, депозит виджета, оплата брони), loyalty (сертификат), stays ×2, jobs, orders ×2
  (оплата заказа, принятие предложения), `core/balance_pay.py` — 10 мест (план называл 7; ещё 3 того же класса).
  AST-сторож `apps/core/tests/test_fb33_s27k_checkout_log.py`.

## Ревью
Один круг (django-reviewer, security-reviewer, silent-failure-hunter): **0 CRITICAL / 0 HIGH / 6 MEDIUM** — все закрыты
замком и правкой (коммиты «ревью 27-C»): пачки purge от последнего pk (было — пересканирование на каждую пачку);
`logger.exception`/`exc_info=True` в соседних обработчиках `StripeError` (booking ×2, events ×3) → `log_checkout_error`,
сторож запрещает `exc_info`/`.exception`; orders — свой WARNING → общий хелпер; постоянные сбои Stripe (ключ, права
Connect, неверный запрос) — ERROR, временные (сеть, лимит, 5xx) — WARNING; `code_prefix` не режет pk-фолбэк. LOW —
roadmap `27g/27k-low`. Строки — `docs/skill-feedback.md` (4).

## Не доиграло
- Гейт `preflight --slice` (до правок ревью): 6788 passed, 1 failed — `test_fb33_s27h_inbox::test_dsgvo_map_names_anonymous_thread`
  (в карте «Анонимный» с заглавной) — формулировка поправлена, **повторно не прогнан** (потолок контекста сессии).
- После правок ревью — только поимённые прогоны (831 passed по notifications, booking, events 27d/27j/KA-H8, crm 27g;
  `test_fb33_s27k_checkout_log` 20 passed; `test_fb33_s21i_event_over -k stripe_failure` 2 passed); полный — CI.
- Локально, как в волне B, падают без правок волны C: `events/test_fb33_e1_review_fixes` ×2, `test_fb33_s21i_event_over`
  (переводы en/tr) — среда (.mo).
- `plan_check --verify` после переразбивки коммитов ревью по срезам — **не перепроверен**; файлы, добавленные срезам
  (`--add`), вписаны в строки плана.
- build-log и task-catalog **не обновлены** (потолок контекста) — дописать при закрытии стопки: строка «FB-33 / 27-C»
  (27g–27k, ветка `claude/fb33-stack27`, без миграций) и запись build-log по этой передаче.

## Что знать закрытию стопки
- `connect.log_checkout_error(kind, pk, exc)` — единая точка лога сбоя Stripe-оплаты на витрине (в `project-memory.md` §3).
- `dsgvo.Blocker(str)` — причина блокера с `url`/`view_name`; экран DSGVO фильтрует ссылку по `view_perms`.
- Отступ от плана в 27k (без `exc_info`) и 10 мест вместо 7 (+ events ×3 и booking ×2 по ревью) — в карту денег.

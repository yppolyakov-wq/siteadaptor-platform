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
REVIEW_PLACEHOLDER

## Не доиграло
GATE_PLACEHOLDER

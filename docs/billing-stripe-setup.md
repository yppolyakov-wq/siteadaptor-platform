# Stripe — настройка биллинга (.env.prod)

Что нужно прописать, чтобы заработали оплата (Checkout), Customer Portal и
вебхуки Sprint 5. Сначала в **Test mode** (карта `4242 4242 4242 4242`), потом
аналогично Live.

Код читает переменные: `STRIPE_LIVE_MODE`, `STRIPE_TEST_PUBLIC_KEY`,
`STRIPE_TEST_SECRET_KEY`, `STRIPE_LIVE_SECRET_KEY`, `STRIPE_PRICE_ID`,
`STRIPE_WEBHOOK_SECRET` (см. `config/settings/base.py`).

## 1. В Stripe Dashboard (Test mode включён)
1. **Product + Price:** Products → Add product → название «siteadaptor Standard»,
   цена **€39.00**, **Recurring / monthly** → Save. Скопировать **Price ID**
   (`price_...`).
2. **API-ключи:** Developers → API keys → скопировать **Publishable key**
   (`pk_test_...`) и **Secret key** (`sk_test_...`).
3. **Webhook:** Developers → Webhooks → Add endpoint:
   - Endpoint URL: `https://siteadaptor.de/stripe/webhook/`
   - Listen to: **Events on your account**
   - События: `checkout.session.completed`, `checkout.session.async_payment_succeeded`,
     `checkout.session.async_payment_failed`, `invoice.payment_failed`,
     `customer.subscription.created`, `customer.subscription.updated`, `customer.subscription.deleted`
   - Add endpoint → скопировать **Signing secret** (`whsec_...`).

## 2. В `.env.prod` на сервере (НЕ коммитить)
```dotenv
STRIPE_LIVE_MODE=False
STRIPE_TEST_PUBLIC_KEY=pk_test_...
STRIPE_TEST_SECRET_KEY=sk_test_...
STRIPE_PRICE_ID=price_...
STRIPE_WEBHOOK_SECRET=whsec_...
```

## 3. Проверка после деплоя
1. На субдомене бизнеса войти → `/dashboard/billing/` → «Activate subscription —
   €39/mo» → Stripe Checkout → тестовая карта `4242 4242 4242 4242`, любая будущая
   дата и CVC → оплатить.
2. Stripe шлёт `checkout.session.completed` на вебхук → тенант становится
   `active` (проверь статус на странице биллинга; доставку вебхука видно в Stripe
   → Webhooks → Recent deliveries).
3. «Manage subscription» → Customer Portal (карта/инвойсы/отмена).

## 4. Featured-продвижение листинга (P2.4b)
Самообслуживание: владелец активной акции из кабинета (`/promotions/<pk>/feature/`)
покупает закрепление листинга наверху агрегатора/порталов («★ Empfohlen»).

- **Отдельной настройки Stripe не требует** — суммы передаём inline `price_data`
  (никаких новых Product/Price в дашборде). Достаточно тех же ключей Stripe и
  вебхука, что и для подписки. Кнопка покупки появляется, когда задан
  `STRIPE_TEST_SECRET_KEY` (или live-ключ при `STRIPE_LIVE_MODE=True`).
- **Тот же вебхук** `checkout.session.completed`: события различаем по
  `metadata.kind` (`featured` → `featured_until` листинга; иначе — подписка).
  Доп. событий в Stripe включать не нужно.
- **Цены/сроки** — в коде (`apps/billing/featured.py`), дефолт 7/14/30 дн. =
  9/15/25 €. Оверрайд в `.env.prod` (формат «дни=центы»):
  ```dotenv
  BILLING_FEATURED_PRICES=7=900,14=1500,30=2500
  ```
- Проверка: активная акция → «Bewerben» → Checkout (тестовая карта
  `4242 4242 4242 4242`) → после оплаты листинг закреплён наверху на городской
  странице (бейдж «★ Empfohlen»). Повторная покупка продлевает срок.

## 5. Оплата конечного клиента — Stripe Connect (P2.5a)
Бизнес подключает свой Stripe-аккаунт (**Standard**), чтобы принимать оплату от
клиентов напрямую (кабинет `/dashboard/billing/payments/`). Деньги идут бизнесу,
комиссия платформы — отдельной строкой в счёте за систему (вариант B, см. ниже).

Настройка платформы (один раз):
1. Stripe Dashboard → **Connect** → включить (Get started).
2. Settings → Connect → **OAuth/redirect** — зарегистрировать redirect URI вида
   `https://<subdomena>.siteadaptor.de/dashboard/billing/payments/callback/`
   (для множества субдоменов — согласовать стратегию redirect; известное
   ограничение, см. roadmap §Отложено).
3. Скопировать **Connect client_id** (`ca_...`) → в `.env.prod`:
   ```dotenv
   STRIPE_CONNECT_CLIENT_ID=ca_...
   ```
   Без него кнопка «Mit Stripe verbinden» скрыта (`is_connect_configured()=False`).
- **Вебхук — второй эндпоинт** на тот же URL `https://siteadaptor.de/stripe/webhook/`
  (SEC-D7, 2026-11-04): Developers → Webhooks → Add endpoint → **Listen to: Events on
  Connected accounts**; события `checkout.session.completed`,
  `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed`,
  `account.updated`. Его **Signing secret** — свой, отдельный от платформенного:
  ```dotenv
  STRIPE_CONNECT_WEBHOOK_SECRET=whsec_...
  ```
  Без него оплаты клиентов (заказы, депозиты, билеты, ваучеры) не подтверждаются —
  подпись не сходится; `check --deploy` предупреждает `billing.W002`. Событие
  `account.updated` → `Tenant.payments_enabled`.
- **Комиссия (вариант B):** `BILLING_APPLICATION_FEE_PERCENT` — % по типу бизнеса
  (`hotel=3,tour_operator=5`), сейчас 0. Выставляется продавцу в счёте за систему
  (отдельная подзадача P2.5-fee), в платеже клиента НЕ удерживается.

## Заметки
- **Версия API эндпоинтов вебхука (FB-33 26a, ops владельца):** Developers → Webhooks → эндпоинт →
  «API version» — вписать сюда для обоих эндпоинтов (платформа и Connected accounts): `…` (не сверено).
  В коде `api_version` не закреплён; с `2025-03-31.basil` `current_period_end` подписки живёт в
  `items.data[]` — код читает оба формата (`apps/billing/subscription_sync.py::_period`), активная подписка
  без даты — WARNING в логе, `subscription_ends_at` не трогается. Увидели WARNING — сверить версию здесь.
- Вебхук-эндпоинт живёт на основном домене (public-схема), не на субдомене:
  `https://siteadaptor.de/stripe/webhook/`. Должен быть доступен по HTTPS (Caddy).
- **Live:** создать Product/Price в Live mode, затем `STRIPE_LIVE_MODE=True`,
  `STRIPE_LIVE_SECRET_KEY=sk_live_...`, live `STRIPE_PRICE_ID`, live
  `STRIPE_WEBHOOK_SECRET`.
- **Статус подписки решает ответ Stripe (FB-33 34b):** событие — только повод спросить, статус и дату берём из подписок
  клиента на сейчас (`apps/billing/subscription_sync.py::sync`). Ключу `sk_…` нужно право читать подписки; без него
  события получают 503, статусы не меняются, в журнале ERROR.
- **«Неудачные доставки» 409 и 503 — это нормально:** при оплате приходит 3–5 событий сразу, первое пишет статус, остальные
  Stripe повторит сам. 503 — ещё и «Stripe не ответил нам». В live повторы идут до 3 суток; в тестовом режиме — три раза за
  несколько часов, дальше — Resend вручную.
- **Живое событие при `STRIPE_LIVE_MODE=False` — 503 и ERROR** (платёж не теряется: поправить настройку, Stripe повторит);
  тестовое при `True` — 200 без записи.
- **ERROR о ключе или режиме чинить в тот же день:** если адрес отвечает ошибками несколько дней подряд, Stripe его отключает
  (Developers → Webhooks, статус «disabled»), и пропущенные события сам уже не повторит. После починки — включить адрес и
  дослать события кнопкой Resend (доступна 15 дней).
- **Бизнес «просрочен» перед закрытием:** суточный проход спрашивает Stripe; платит — снова `active`, не ответил — сегодня не закрываем.
- **Продление не оплачено (FB-33 34b3):** бизнес закрывается через `BILLING_UNPAID_GRACE_DAYS` (14) дней от начала неоплаченного
  периода; `BILLING_GRACE_DAYS` (7) — только пробный период. 14 — столько Stripe повторяет списание по умолчанию (умные повторы:
  до 8 раз за 2 недели). Меняете расписание в Stripe (Billing → Revenue recovery → Retries) — поменяйте и настройку. О неоплате
  бизнесу пишем мы (34b4, ниже); «Send emails when card payments fail» в Stripe (там же, Emails) оставить выключенным — иначе
  бизнес получит два разных письма об одном.
- **Письма о неоплате (FB-33 34b4):** одно сразу и одно за 3 дня до закрытия, на `owner_email`, языком бизнеса; в кабинете — плашка с
  тем же днём (`apps/billing/closing.py`). Не ушло — журнал, ERROR «not delivered»; суточный проход пробует снова,
  на нынешний адрес и с новым днём.
- **Без письма не закрываем (FB-33 34-BR):** бизнес закрывается за неоплату, только когда почта приняла письмо с днём закрытия, и не раньше 3 дней после.
  Не уходит или адреса нет — сайт открыт, а вам — письмо (один раз на случай; журнал — `subscription.unwarned`).
- **Кнопка «Jetzt bezahlen» / «Neues Abo starten» (FB-33 34-BR):** спрашивает Stripe: подписка не закрыта (`past_due`, `unpaid`, `incomplete`, `paused`) → портал; все
  закончились → новая. В портале должны быть включены счета и смена карты. **Включить:** Settings → Checkout and Payment Links → «Limit customers to one
  subscription» (`docs.stripe.com/payments/checkout/limit-subscriptions`) — иначе две заранее открытые вкладки оплаты дадут две подписки.
  **При переходе на live** очистить тестовые `cus_…` у бизнесов (`Tenant.stripe_customer_id`): live-ключ их не знает, и заплатить будет нельзя.
- **Бизнес отменил подписку сам (FB-33 34b4):** статус `canceled`, сайт открыт `BILLING_CANCELED_GRACE_DAYS` (7) дней после оплаченного
  срока, без писем. «Сам» — это `cancellation_details.reason = cancellation_requested`: **и ваша отмена в Dashboard тоже** (Stripe их не
  различает). Отмена самим Stripe после неудачных списаний (`payment_failed`) — неоплата, 14 дней.
- **«Оплачен», а срок прошёл:** если у Stripe нет живой подписки, на адрес платформы (`SUPPORT_NOTIFY_EMAIL`, иначе
  `PLATFORM_CONTACT_EMAIL`) приходит письмо со списком — один раз на бизнес и срок. Статус не меняется, решает владелец
  платформы. Весь список — админка, журнал, действие `subscription.unconfirmed`.
- Идемпотентность: событие отмечается обработанным после успеха, повтор того же `event.id` игнорируется; смена
  статуса идёт через SubscriptionSM (повтор статуса — no-op).

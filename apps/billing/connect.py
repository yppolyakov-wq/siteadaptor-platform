"""Stripe Connect: оплата конечного клиента бизнесу напрямую (P2.5).

Деньги идут «клиент → бизнес» через connected account бизнеса (в отличие от
подписки «бизнес → платформа», см. services.py). Платформа может удержать
application fee — процент задаётся ПО ТИПУ БИЗНЕСА (решение владельца 2026-06-12:
по умолчанию 0 для всех, но настройка существует и включается позже).

Модель монетизации — ВАРИАНТ B (решение владельца 2026-06-13): комиссию НЕ
удерживаем в платеже (клиент платит бизнесу 100 % через его connected account),
а начисляем как «Nutzungsgebühr» (тот же % по типу бизнеса) строкой в счёте
подписки за систему. Поэтому при платежах application_fee = 0; функции
application_fee_* переиспользуются для расчёта этой usage-комиссии. Сам расчёт
оборота + строка в инвойсе — отдельная будущая подзадача (P2.5-fee), включаем
при ненулевом проценте. Вариант «платформа собирает + payout» (option 3) —
резерв под маркетплейс. Онбординг (OAuth) и платежи — P2.5a/b/c.
"""

import logging
from decimal import ROUND_DOWN, Decimal
from urllib.parse import urlencode

import stripe
from django.conf import settings
from django.db import transaction

logger = logging.getLogger("billing")

# Дефолтная комиссия по типу бизнеса — пусто = 0 % для всех. Оверрайд через
# settings.BILLING_APPLICATION_FEE_PERCENT (env), ключ "" — дефолт для всех типов.
_DEFAULT_FEE_PERCENT: dict[str, str] = {}


def _fee_table() -> dict[str, str]:
    return {**_DEFAULT_FEE_PERCENT, **getattr(settings, "BILLING_APPLICATION_FEE_PERCENT", {})}


def application_fee_percent(business_type: str) -> Decimal:
    """Процент application fee для типа бизнеса (Decimal ≥ 0, по умолчанию 0).

    Приоритет: точный тип → ключ "" (общий дефолт) → 0.
    """
    table = _fee_table()
    raw = table.get(business_type)
    if raw is None:
        raw = table.get("", 0)
    pct = Decimal(str(raw or 0))
    return pct if pct > 0 else Decimal(0)


def application_fee_cents(amount_cents: int, business_type: str) -> int:
    """application fee в центах от суммы платежа (округление вниз).

    0 при нулевом проценте — тогда Checkout создаётся вообще без application_fee
    (платформа ничего не удерживает, бизнес получает всё).
    """
    pct = application_fee_percent(business_type)
    if pct <= 0 or amount_cents <= 0:
        return 0
    fee = (Decimal(amount_cents) * pct / Decimal(100)).to_integral_value(rounding=ROUND_DOWN)
    return int(fee)


# --- Connect onboarding (Standard-аккаунты, OAuth) ------------------------


def _secret() -> str:
    return (
        settings.STRIPE_LIVE_SECRET_KEY
        if settings.STRIPE_LIVE_MODE
        else settings.STRIPE_TEST_SECRET_KEY
    )


def _val(obj, key: str):
    """FB-33 25a (ревью): поле ответа Stripe. У `StripeObject` (stripe ≥ 15) нет `.get` —
    `obj.get(...)` падает `AttributeError`; тесты на `dict` этого не видели."""
    if obj is None:
        return None
    try:
        return obj[key]
    except (KeyError, TypeError):
        return None


def is_connect_configured() -> bool:
    """Готов ли Connect: есть client_id платформы и секретный ключ Stripe."""
    return bool(getattr(settings, "STRIPE_CONNECT_CLIENT_ID", "")) and bool(_secret())


def oauth_authorize_url(*, state: str, redirect_uri: str) -> str:
    """URL Stripe Connect OAuth для подключения Standard-аккаунта бизнеса.

    Standard онбордится через OAuth (не Account Links): редиректим владельца на
    Stripe, он логинится/создаёт аккаунт и возвращается с ?code= на redirect_uri.
    state — анти-CSRF (проверяем в callback).
    """
    params = {
        "response_type": "code",
        "client_id": getattr(settings, "STRIPE_CONNECT_CLIENT_ID", ""),
        "scope": "read_write",
        "redirect_uri": redirect_uri,
        "state": state,
    }
    return "https://connect.stripe.com/oauth/authorize?" + urlencode(params)


def complete_oauth(code: str) -> str:
    """Обменять OAuth-код на id connected-аккаунта (stripe_user_id).

    FB-33 25a: клиентом платформы с таймаутом (`_platform_client`), не общим `stripe.*`."""
    resp = _platform_client().oauth.token(params={"grant_type": "authorization_code", "code": code})
    return resp["stripe_user_id"]


def set_connect_status(account_id: str, charges_enabled: bool) -> bool:
    """Вебхук account.updated → Tenant.payments_enabled. Public-схема (Tenant SHARED).

    Возвращает True, если арендатор найден по stripe_connect_id и обновлён/совпал.
    """
    from apps.tenants.models import Tenant

    if not account_id:
        return False
    with transaction.atomic():  # 33d3: сверка — со строкой под блокировкой
        rows = Tenant.objects.select_for_update(no_key=True)
        tenant = rows.filter(stripe_connect_id=account_id).first()
        if tenant is None:
            return False
        if tenant.payments_enabled != charges_enabled:
            tenant.payments_enabled = charges_enabled
            tenant.save(update_fields=["payments_enabled", "updated_at"])
    return True


# --- Платежи на connected account (P2.5b/c) -------------------------------


def connected_checkout_session(**kwargs) -> str:
    """Checkout на connected account бизнеса → URL оплаты (`_create_connected_session`)."""
    return _create_connected_session(**kwargs)["url"]


def connected_checkout(**kwargs) -> tuple[str, str]:
    """FB-33 D4a: то же, что `connected_checkout_session`, плюс id сессии — чтобы закрыть
    её (`expire_session`), когда заказ отменили раньше её срока."""
    session = _create_connected_session(**kwargs)
    return session["url"], str(_val(session, "id") or "")


#: FB-33 D4a: исходы `expire_session`.
EXPIRED = "expired"  # сессию закрыли сейчас
CLOSED = "closed"  # её уже нет или она уже завершена/истекла
UNKNOWN = "unknown"  # Stripe отказал иначе (права, ключ) — ничего не помечаем
OFFLINE = "offline"  # нет связи / таймаут — ничего не помечаем, считается в стоп прохода


#: FB-33 D4a (ревью): таймаут вызова `expire`/`retrieve`, секунд. Автоотмена идёт по всем
#: схемам одним проходом — зависший Stripe не должен держать его минутами.
EXPIRE_TIMEOUT = 10


def _session_client(connect_id: str):
    """Свой клиент Stripe для закрытия сессий: короткий таймаут, без сетевых повторов,
    сразу на connected account бизнеса."""
    return stripe.StripeClient(
        _secret(),
        stripe_account=connect_id,
        max_network_retries=0,
        http_client=stripe.RequestsClient(timeout=EXPIRE_TIMEOUT),
    )


#: FB-33 D1: таймауты вызова возврата и создания Checkout, секунд: на соединение и на чтение
#: ответа — `requests` считает их отдельно (умолчание библиотеки — 80 с на каждое, до трёх
#: попыток). Худший случай: (5 + 15) с × 2 попытки + пауза повтора (до 5 с) ≈ 45 с — меньше
#: таймаута gunicorn (180 с в проде, `docker-compose.prod.yml`; 60 с — умолчание `Dockerfile`).
PAYMENT_CONNECT_TIMEOUT = 5
PAYMENT_TIMEOUT = 15
#: FB-33 D1: сетевых повторов возврата и Checkout. Повтор POST безопасен: ключ
#: идемпотентности (свой у возврата, иначе — библиотечный) один на все попытки.
PAYMENT_RETRIES = 1


def _payment_client(connect_id: str):
    """FB-33 D1: свой клиент Stripe для денег клиента (возврат, Checkout) — таймаут и число
    повторов на вызов, сразу на connected account бизнеса. Общие `stripe.*` (вебхук,
    dj-stripe) не трогает; исключения те же, что у общего клиента (без ключа —
    `AuthenticationError` сразу, без обращения в сеть)."""
    return stripe.StripeClient(
        _secret() or None,
        stripe_account=connect_id,
        max_network_retries=PAYMENT_RETRIES,
        http_client=stripe.RequestsClient(timeout=(PAYMENT_CONNECT_TIMEOUT, PAYMENT_TIMEOUT)),
    )


def _platform_client():
    """FB-33 25a: клиент платформы (обмен OAuth-кода) — те же таймаут и число повторов, что у
    `_payment_client`, без connected account."""
    return stripe.StripeClient(
        _secret() or None,
        max_network_retries=PAYMENT_RETRIES,
        http_client=stripe.RequestsClient(timeout=(PAYMENT_CONNECT_TIMEOUT, PAYMENT_TIMEOUT)),
    )


def _sync_client(timeout):
    """FB-33 34b: клиент платформы для чтения подписок (`subscription_sync`): таймаут
    (соединение, ответ) задаёт вызывающий по остатку общего времени, повторов библиотеки нет —
    событие повторит сам Stripe."""
    return stripe.StripeClient(
        _secret() or None,
        max_network_retries=0,
        http_client=stripe.RequestsClient(timeout=timeout),
    )


def _require_account(connect_id: str) -> None:
    """FB-33 25a: вызов денег без connected account — явный отказ Stripe-исключением без
    запроса в сеть (раньше — `ValueError` библиотеки мимо `except StripeError`), а не платёж
    на аккаунт платформы."""
    if not (connect_id or "").strip():
        raise stripe.error.InvalidRequestError(
            "no connected Stripe account for this business", param="stripe_account"
        )


def expire_session(*, connect_id: str, session_id: str) -> str:
    """FB-33 D4a: закрыть открытую сессию Checkout на connected account бизнеса.

    «Не ответил ≠ отказал»: `closed` — «нет такой» (`resource_missing`) или, при ином
    `InvalidRequestError`, статус сессии из `retrieve` — complete/expired (текст ошибки не
    разбираем); прочее — `unknown` (в лог с кодом, наружу не бросаем)."""
    import logging

    log = logging.getLogger("billing")
    if not connect_id or not session_id:
        return UNKNOWN  # без аккаунта бизнеса не закрываем (и клиента не строим)
    try:
        client = _session_client(connect_id)
        client.v1.checkout.sessions.expire(session_id)
    except stripe.error.InvalidRequestError as exc:
        if getattr(exc, "code", "") == "resource_missing":
            log.info("checkout session %s already gone", session_id)
            return CLOSED
        try:
            status = _val(client.v1.checkout.sessions.retrieve(session_id), "status")
        except Exception as again:  # noqa: BLE001 — нет ответа: исход неизвестен
            log.warning(
                "checkout session %s not expired (%s; retrieve %s)",
                session_id,
                exc.code or "-",
                type(again).__name__,
            )
            return UNKNOWN
        if status in ("complete", "expired"):
            log.info("checkout session %s already %s", session_id, status)
            return CLOSED
        log.warning("checkout session %s not expired (%s, %s)", session_id, exc.code or "-", status)
        return UNKNOWN
    except stripe.error.APIConnectionError as exc:  # таймаут, обрыв: сессия, возможно, открыта
        log.warning("checkout session %s not expired (%s, offline)", session_id, type(exc).__name__)
        return OFFLINE
    except Exception as exc:  # noqa: BLE001 — отказ иного рода: исход неизвестен
        log.warning(
            "checkout session %s not expired (%s, %s)",
            session_id,
            type(exc).__name__,
            getattr(exc, "code", "") or "-",
        )
        return UNKNOWN
    log.info("checkout session %s expired", session_id)
    return EXPIRED


def _create_connected_session(
    *,
    connect_id: str,
    amount_cents: int,
    product_name: str,
    metadata: dict,
    success_url: str,
    cancel_url: str,
    business_type: str = "",
    currency: str = "eur",
    payment_method_types: list | None = None,
    expires_at: int | None = None,
    customer_email: str | None = None,
):
    """Checkout (mode=payment) НА connected account бизнеса — деньги идут ему.

    application_fee удерживаем только при ненулевом проценте типа (вариант A);
    при варианте B (процент 0, текущая модель) комиссия не удерживается — бизнес
    получает 100 %. Возвращает сессию Stripe (url, id).

    E7-3: `payment_method_types` (["card","paypal","klarna","sepa_debit"]) —
    из `Tenant.stripe_payment_methods`; пусто/None → параметр НЕ передаём
    (дефолт Stripe Dashboard подключённого аккаунта — прежнее поведение).
    Неактивированный в Stripe способ даст StripeError — у вызывающих флоу
    есть фолбэки.

    FB-33 25g: `customer_email` — адрес из формы покупки (предзаполнение и квитанция Stripe на тот
    же адрес, что и письмо с кодом); передаём, только если он проходит `clean_payer_email` —
    иначе Stripe отклонил бы сессию и покупка встала бы."""
    from apps.core.payment_holds import clean_payer_email

    intent_data: dict = {"metadata": dict(metadata)}
    fee = application_fee_cents(amount_cents, business_type)
    if fee > 0:
        intent_data["application_fee_amount"] = fee
    extra: dict = {}
    if payment_method_types:
        extra["payment_method_types"] = list(payment_method_types)
    if expires_at:  # KA-P6: сессия живёт не дольше удержания сделки
        extra["expires_at"] = int(expires_at)
    email = clean_payer_email(customer_email)
    if email:
        extra["customer_email"] = email
    params = dict(
        mode="payment",
        **extra,
        line_items=[
            {
                "price_data": {
                    "currency": currency,
                    "unit_amount": amount_cents,
                    "product_data": {"name": product_name[:250]},
                },
                "quantity": 1,
            }
        ],
        success_url=success_url,
        cancel_url=cancel_url,
        metadata=metadata,
        payment_intent_data=intent_data,
    )
    # FB-33 D1: таймаут и повторы — одна точка для Checkout всех видов сделок.
    return _payment_client(connect_id).v1.checkout.sessions.create(params=params)


def refund(
    *,
    connect_id: str,
    payment_intent: str,
    idempotency_key: str = "",
    amount_cents: int | None = None,
) -> None:
    """Возврат платежа на connected account (анти-фрод при отмене).

    KA-H4: `idempotency_key` — повтор того же возврата Stripe не исполнит дважды.
    KA-12 B2-4: `amount_cents` — частичный возврат (без него — весь платёж)."""
    params = {"payment_intent": payment_intent}
    if amount_cents is not None:
        params["amount"] = int(amount_cents)
    # FB-33 D1: таймаут и повторы на вызов; «не ответил» уходит вызывающему исключением.
    options = {"idempotency_key": idempotency_key} if idempotency_key else {}
    _payment_client(connect_id).v1.refunds.create(params=params, options=options)


# --- Рассрочка (R10): мандат + off-session списания -----------------------


def installment_checkout_session(
    *,
    connect_id: str,
    amount_cents: int,
    product_name: str,
    metadata: dict,
    success_url: str,
    cancel_url: str,
    business_type: str = "",
    currency: str = "eur",
) -> str:
    """Checkout первой доли рассрочки НА connected account (R10b).

    Как connected_checkout_session, но создаёт Customer (`customer_creation=always`)
    и помечает PaymentIntent `setup_future_usage=off_session` — сохраняет карту как
    мандат для последующих off-session списаний долей (beat, R10c). Возвращает URL.
    """
    intent_data: dict = {"metadata": dict(metadata), "setup_future_usage": "off_session"}
    fee = application_fee_cents(amount_cents, business_type)
    if fee > 0:
        intent_data["application_fee_amount"] = fee
    params = dict(
        mode="payment",
        customer_creation="always",
        line_items=[
            {
                "price_data": {
                    "currency": currency,
                    "unit_amount": amount_cents,
                    "product_data": {"name": product_name[:250]},
                },
                "quantity": 1,
            }
        ],
        success_url=success_url,
        cancel_url=cancel_url,
        metadata=metadata,
        payment_intent_data=intent_data,
    )
    session = _payment_client(connect_id).v1.checkout.sessions.create(params=params)
    return session["url"]


class MandateMismatch(ValueError):
    """FB-33 26b (ревью 26-A): PaymentIntent не того билета или не оплачен — мандат не брать.
    `final` — чужой билет (не исправится сам); иначе — ещё не `succeeded` (повтор)."""

    def __init__(self, msg: str, *, final: bool = False):
        super().__init__(msg)
        self.final = final


#: FB-33 27a: `metadata.kind` PaymentIntent первой доли рассрочки (`events.payments`).
INSTALLMENT_KIND = "event_installment"


def mandate_from_payment_intent(
    *, connect_id: str, payment_intent: str, ticket_id: str = "", tenant_schema: str = ""
) -> tuple[str, str]:
    """(customer_id, payment_method_id) сохранённого мандата из PaymentIntent (R10b).

    Нужны для off-session списаний последующих долей. Пустые строки, если Stripe
    не вернул (карта без сохранения). FB-33 25a: своим клиентом с таймаутом.
    FB-33 26b: с `ticket_id` — сверка `metadata.ticket_id` и `status == "succeeded"`,
    иначе `MandateMismatch` (мандат чужого билета или неоплаченного intent не берём)."""
    _require_account(connect_id)
    pi = _payment_client(connect_id).v1.payment_intents.retrieve(payment_intent)
    if ticket_id:
        meta = _val(pi, "metadata") or {}
        try:
            got = str(meta["ticket_id"])
        except (KeyError, TypeError):
            got = ""
        status = _val(pi, "status")
        if got != str(ticket_id):
            raise MandateMismatch(f"ticket={got!r} status={status!r}", final=True)
        if tenant_schema:
            _check_installment_meta(meta, tenant_schema, payment_intent)
        if status != "succeeded":
            raise MandateMismatch(f"ticket={got!r} status={status!r}")
    return (str(_val(pi, "customer") or ""), str(_val(pi, "payment_method") or ""))


def _meta_str(meta, key: str) -> str:
    try:
        return str(meta[key] or "")
    except (KeyError, TypeError):
        return ""


def _check_installment_meta(meta, tenant_schema: str, payment_intent: str) -> None:
    """FB-33 27a (ответ владельца 10): `tenant_schema`/`kind` PaymentIntent — свои, иначе
    `MandateMismatch(final)`. Ключей нет (планы до 25a) — допуск с WARNING."""
    schema = _meta_str(meta, "tenant_schema")
    kind = _meta_str(meta, "kind")
    if not schema or not kind:
        logger.warning(
            "installment mandate: payment intent %s without tenant_schema/kind in metadata "
            "(schema=%s) — legacy plan, accepted",
            payment_intent,
            tenant_schema,
        )
    if (schema and schema != tenant_schema) or (kind and kind != INSTALLMENT_KIND):
        raise MandateMismatch(f"tenant_schema={schema!r} kind={kind!r}", final=True)


def find_charge_intent(*, connect_id: str, charge_id: str) -> tuple[str, str] | None:
    """FB-33 25a (ревью, HIGH): PaymentIntent доли рассрочки по `metadata.charge` на
    connected account → (status, id) или None. Сверка перед повтором доли, на которой Stripe
    «не ответил»: ключ идемпотентности живёт ~24 ч, а проход — раз в сутки, без сверки повтор
    мог списать второй раз. Ошибки Stripe — наружу (вызывающий оставляет долю в графике)."""
    _require_account(connect_id)
    found = _payment_client(connect_id).v1.payment_intents.search(
        params={"query": f"metadata['charge']:'{charge_id}'", "limit": 10}
    )
    rows = list(_val(found, "data") or [])
    if not rows:
        return None
    best = next((r for r in rows if _val(r, "status") == "succeeded"), rows[0])
    return str(_val(best, "status") or ""), str(_val(best, "id") or "")


def charge_off_session(
    *,
    connect_id: str,
    customer_id: str,
    payment_method_id: str,
    amount_cents: int,
    metadata: dict,
    currency: str = "eur",
    business_type: str = "",
    idempotency_key: str = "",
) -> str:
    """Off-session списание доли рассрочки по сохранённому мандату (R10c).

    Создаёт и подтверждает PaymentIntent сразу (`off_session=True, confirm=True`).
    Возвращает id PaymentIntent при успехе. Бросает stripe.error.CardError при
    отказе / необходимости аутентификации (SCA) — обрабатывает вызывающий (ретрай+
    письмо). Деньги идут бизнесу (на connected account).

    FB-33 25a: своим клиентом с таймаутом и одним повтором — повтор POST безопасен, ключ
    идемпотентности один на все попытки. «Не ответил» (`APIConnectionError`,
    `IdempotencyError`) доходит до вызывающего исключением — это не отказ карты."""
    _require_account(connect_id)
    intent_data: dict = {
        "amount": amount_cents,
        "currency": currency,
        "customer": customer_id,
        "payment_method": payment_method_id,
        "off_session": True,
        "confirm": True,
        "metadata": dict(metadata),
    }
    fee = application_fee_cents(amount_cents, business_type)
    if fee > 0:
        intent_data["application_fee_amount"] = fee
    options = {"idempotency_key": idempotency_key} if idempotency_key else None
    pi = _payment_client(connect_id).v1.payment_intents.create(params=intent_data, options=options)
    return pi["id"]


_TRANSIENT_STRIPE = (
    stripe.error.APIConnectionError,
    stripe.error.RateLimitError,
    stripe.error.APIError,
)


def log_checkout_error(kind: str, pk, exc) -> None:
    """FB-33 27k (`25B2-checkout-log`): сбой Stripe при запуске оплаты на витрине — в лог.

    Схема, вид, pk, класс ошибки, `code` и `request_id` (по нему — подробности в
    Stripe-дашборде). Текст ошибки и `exc_info` не пишем: Stripe кладёт в сообщение
    введённые клиентом данные (адрес e-mail) — это ПДн в логе."""
    from django.db import connection

    # ревью 27-C: временный сбой (сеть, лимит, 5xx Stripe) — WARNING; постоянный (ключ, права
    # Connect, пустой connect_id, неверный запрос) — ERROR: WARNING не даёт алерта Sentry.
    level = logging.WARNING if isinstance(exc, _TRANSIENT_STRIPE) else logging.ERROR
    logger.log(
        level,
        "checkout failed schema=%s kind=%s pk=%s error=%s code=%s request_id=%s",
        getattr(connection, "schema_name", ""),
        kind,
        pk,
        type(exc).__name__,
        getattr(exc, "code", "") or "",
        getattr(exc, "request_id", "") or "",
    )

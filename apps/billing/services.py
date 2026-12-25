"""Stripe-интеграция биллинга: Checkout, Customer Portal, активация подписки.

Все внешние вызовы Stripe изолированы здесь — в тестах патчатся (Stripe-ключей в
CI нет). Состояние подписки живёт на Tenant (см. state_machine.SubscriptionSM);
смена статуса — только через SM.apply().
"""

import hashlib
import json
import logging
from datetime import timedelta

import stripe
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.tenants.models import Tenant

from . import connect
from .connect import _val
from .plans import modules_for_tier
from .state_machine import ACTIVE, PAST_DUE, SubscriptionSM, lock_tenant

logger = logging.getLogger(__name__)


def _url(session) -> str:
    """Адрес страницы Stripe из ответа SDK; без адреса — `StripeError`, а не `None` в
    редирект. Кабинетные вызывающие (`billing/views.py` checkout/portal, «Empfehlung») его пока
    не ловят — 500; roadmap `27c-checkout-500`."""
    url = _val(session, "url")
    if not url:
        raise stripe.error.APIError("Stripe session without url")
    return url


def _client():
    """FB-33 27c: клиент платформы с таймаутом и ограниченными повторами
    (`connect._platform_client`), а не общий `stripe.*` с глобальным `api_key`.
    Ответы — объекты SDK (`StripeObject`, без `.get`): поля читать `connect._val`."""
    return connect._platform_client()


def ensure_stripe_customer(tenant: Tenant) -> str:
    """Вернуть stripe_customer_id, создав Stripe Customer при отсутствии.

    34b: второго клиента не заводим — перечитываем строку до запроса и пишем под блокировкой
    только в пустое поле. Ключ идемпотентности — бизнес, параметры и час: без параметров смена
    имени давала бы отказ, а без часа Stripe сутки повторял бы свой же ответ 500."""
    if not tenant.stripe_customer_id:
        tenant.refresh_from_db(fields=["stripe_customer_id"])
    if tenant.stripe_customer_id:
        return tenant.stripe_customer_id
    params = {
        "name": tenant.name,
        "metadata": {"tenant_id": str(tenant.id), "schema": tenant.schema_name},
    }
    email = tenant.public_email or tenant.owner_email
    if email:
        params["email"] = email
    digest = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:16]
    key = f"customer:{tenant.pk}:{digest}:{timezone.now():%Y%m%d%H}"
    customer = _client().v1.customers.create(params=params, options={"idempotency_key": key})
    customer_id = _val(customer, "id")
    if not customer_id:
        raise stripe.error.APIError("Stripe customer without id")
    with transaction.atomic():
        lock_tenant(tenant, "stripe_customer_id")
        if not tenant.stripe_customer_id:
            tenant.stripe_customer_id = customer_id
            tenant.save(update_fields=["stripe_customer_id", "updated_at"])
        elif tenant.stripe_customer_id != customer_id:
            logger.warning("billing: spare Stripe customer %s, tenant=%s", customer_id, tenant.pk)
    return tenant.stripe_customer_id


def _partner_discounts(tenant: Tenant) -> dict:
    """D3.4: Stripe-купон партнёра для клиентской подписки (client_discount).

    Партнёра нет / вознаграждение иное / купон не заведён → пустой dict —
    Checkout байт-в-байт прежний (паритет-замок)."""
    partner = getattr(tenant, "partner", None)
    if (
        partner is not None
        and partner.is_active
        and partner.reward_kind == "client_discount"
        and partner.stripe_coupon_id
    ):
        return {"discounts": [{"coupon": partner.stripe_coupon_id}]}
    return {}


def create_checkout_session(tenant: Tenant, *, success_url: str, cancel_url: str) -> str:
    """Checkout Session подписки (тариф Standard). Возвращает URL оплаты."""
    customer_id = ensure_stripe_customer(tenant)
    kwargs = dict(
        mode="subscription",
        customer=customer_id,
        line_items=[{"price": settings.STRIPE_PRICE_ID, "quantity": 1}],
        success_url=success_url,
        cancel_url=cancel_url,
        client_reference_id=str(tenant.id),
        metadata={"tenant_id": str(tenant.id)},
        subscription_data={"metadata": {"tenant_id": str(tenant.id)}},
    )
    discounts = _partner_discounts(tenant)
    if discounts:
        # Скидка партнёра — best-effort (ревью D3): протухший/чужого режима
        # coupon-id не должен ронять revenue-путь — ретрай без скидки.
        try:
            session = _client().v1.checkout.sessions.create(params={**kwargs, **discounts})
            return _url(session)
        except stripe.error.InvalidRequestError:
            logger.warning(
                "billing: partner coupon refused, checkout without discount tenant=%s",
                tenant.pk,
                exc_info=True,
            )
    session = _client().v1.checkout.sessions.create(params=kwargs)
    return _url(session)


def create_billing_portal_session(tenant: Tenant, *, return_url: str) -> str:
    """Customer Portal (карта/отмена/инвойсы). Возвращает URL портала."""
    customer_id = ensure_stripe_customer(tenant)
    session = _client().v1.billing_portal.sessions.create(
        params={"customer": customer_id, "return_url": return_url}
    )
    return _url(session)


def create_usage_invoice_item(
    tenant: Tenant, *, amount_cents: int, description: str, currency: str = "eur"
) -> str:
    """Строка Nutzungsgebühr в Stripe-счёт подписки бизнеса (вариант B, P2.5-fee).

    InvoiceItem без явного invoice попадает в следующий счёт подписки (тот же
    Customer/карта). Возвращает id позиции.
    """
    customer_id = ensure_stripe_customer(tenant)
    # SM11 (ревью): позиция создаётся в Stripe ДО записи UsageFeeRecord; сбой между ними
    # раньше давал вторую позицию на следующем проходе. Ключ идемпотентности на
    # (бизнес, описание периода) — Stripe вернёт ту же позицию.
    item = _client().v1.invoice_items.create(
        params={
            "customer": customer_id,
            "amount": amount_cents,
            "currency": currency,
            "description": description,
        },
        options={"idempotency_key": f"usage-fee:{tenant.pk}:{description}"},
    )
    item_id = _val(item, "id")
    if not item_id:
        raise stripe.error.APIError("Stripe invoice item without id")
    return item_id


def create_featured_checkout_session(
    tenant: Tenant,
    *,
    promo_uuid: str = "",
    listing_kind: str = "",
    source_ref: str = "",
    days: int,
    title: str,
    success_url: str,
    cancel_url: str,
) -> str:
    """Разовый Checkout (mode="payment") за продвижение листинга (P2.4b/D2.4).

    Сумму передаём inline price_data (без заведения Price в Stripe). Эффект —
    в metadata: вебхук на public-схеме проставит featured_until нужному листингу.
    Адресация листинга: (listing_kind, source_ref) — generic (D2.4: stays/events);
    promo_uuid — легаси-ключ акций (эквивалент kind=promotion, source_ref=uuid).
    Привязываем к Customer арендатора, чтобы платёж попал в его историю/чеки.
    Возвращает URL оплаты.
    """
    from .featured import get_plan

    plan = get_plan(days)
    if plan is None:
        raise ValueError(f"unknown featured plan: {days}")
    if not (promo_uuid or (listing_kind and source_ref)):
        raise ValueError("featured checkout needs promo_uuid or (listing_kind, source_ref)")
    customer_id = ensure_stripe_customer(tenant)
    meta = {
        "kind": "featured",
        "tenant_id": str(tenant.id),
        "tenant_schema": tenant.schema_name,
        "promo_uuid": str(promo_uuid or ""),
        "listing_kind": listing_kind or "",
        "source_ref": str(source_ref or ""),
        "days": str(plan.days),
    }
    session = _client().v1.checkout.sessions.create(
        params=dict(
            mode="payment",
            customer=customer_id,
            line_items=[
                {
                    "price_data": {
                        "currency": "eur",
                        "unit_amount": plan.amount_cents,
                        "product_data": {"name": f"Empfehlung {plan.days} Tage – {title}"[:250]},
                    },
                    "quantity": 1,
                }
            ],
            success_url=success_url,
            cancel_url=cancel_url,
            client_reference_id=str(tenant.id),
            metadata=meta,
            payment_intent_data={"metadata": meta},
        )
    )
    return _url(session)


@transaction.atomic
def apply_featured_purchase(
    *,
    tenant_schema: str,
    promo_uuid: str = "",
    listing_kind: str = "",
    source_ref: str = "",
    days,
    payment_ref: str = "",
) -> bool:
    """Оплата прошла → продлить featured_until листинга (public-схема, P2.4b).

    Срок продлеваем от max(now, текущий) — повторная покупка добавляет дни, а не
    сбрасывает. Идемпотентность одного платежа — двухуровневая: дедуп вебхука по
    event.id (Redis) + персистентный `featured_payment_ref` на листинге (переживает
    потерю кэша: тот же payment_intent не продлевает срок повторно). Листинг
    существует, только пока акция active (sync_listing); если его нет — no-op (False).
    """
    from apps.aggregator.models import AggregatorListing

    days = int(days or 0)
    if days <= 0:
        return False
    if listing_kind and source_ref:  # D2.4: generic-адресация (stay/event/…)
        lookup = {"listing_kind": listing_kind, "source_ref": str(source_ref)}
    elif promo_uuid:  # легаси-metadata незакрытых сессий
        lookup = {"promo_uuid": promo_uuid}
    else:
        return False
    # 33d3: под блокировкой — две оплаты разом складывают дни, один платёж дважды считается раз
    rows = AggregatorListing.objects.select_for_update(no_key=True)
    listing = rows.filter(tenant_schema=tenant_schema, **lookup).first()
    if listing is None:
        return False
    # тот же платёж уже применён (реплей вебхука при утрате Redis-дедупа) → no-op
    if payment_ref and listing.featured_payment_ref == payment_ref:
        return False
    now = timezone.now()
    base = listing.featured_until if listing.is_featured_now else now
    listing.featured_until = base + timedelta(days=days)
    if payment_ref:
        listing.featured_payment_ref = payment_ref
    listing.save(update_fields=["featured_until", "featured_payment_ref", "updated_at"])
    return True


@transaction.atomic
def activate_subscription(tenant: Tenant, *, ends_at=None) -> None:
    """Оплата прошла → active: SM-переход + полный набор модулей (+ дата конца).

    33d3: одной транзакцией и по строке под блокировкой — модули, урезанные админкой, пока вебхук
    ждал, иначе сошли бы за «уже полные». Пишутся только изменённые столбцы."""
    lock_tenant(tenant, "enabled_modules", "subscription_ends_at")
    SubscriptionSM().apply(tenant, ACTIVE)
    fields = []
    full = modules_for_tier()
    if list(tenant.enabled_modules or []) != full:
        tenant.enabled_modules = full
        fields.append("enabled_modules")
    if ends_at is not None and tenant.subscription_ends_at != ends_at:
        tenant.subscription_ends_at = ends_at
        fields.append("subscription_ends_at")
    if fields:
        fields.append("updated_at")
        tenant.save(update_fields=fields)


#: 34b3: о неоплате узнали поздно (SEPA отказывает через две недели, событие потерялось, дата прежнего
#: формата) — до закрытия всё равно остаётся не меньше стольких дней.
UNPAID_NOTICE_DAYS = 7


@transaction.atomic
def mark_past_due(tenant: Tenant, *, unpaid_since=None, unpaid_period=False) -> None:
    """Неудачный платёж/отмена: active → past_due (далее suspend по отсрочке в beat).

    `subscription_ends_at` у просроченного — день, от которого идёт отсрочка
    (`BILLING_UNPAID_GRACE_DAYS`). 34b3: `unpaid_period` — `unpaid_since` это начало неоплаченного
    периода: дата в базе — конец этого же, ещё не оплаченного периода, и пишем вместо неё его
    начало. Один раз: повторный отказ отсрочку не продлевает и не сокращает; дата просроченного,
    лежащая впереди, — запись до 34b3, пересчитываем. Отменил сам (`unpaid_period=False`) —
    оплаченный срок в силе, дату ставим, только если её нет."""
    lock_tenant(tenant, "subscription_status", "subscription_ends_at")
    failed_now = tenant.subscription_status == ACTIVE
    if failed_now:
        SubscriptionSM().apply(tenant, PAST_DUE)
    if unpaid_since is None or tenant.subscription_status != PAST_DUE:
        return
    now, ends_at = timezone.now(), tenant.subscription_ends_at
    if ends_at is None or (unpaid_period and (failed_now or ends_at > now)):
        spent = max(settings.BILLING_UNPAID_GRACE_DAYS - UNPAID_NOTICE_DAYS, 0)
        tenant.subscription_ends_at = max(unpaid_since, now - timedelta(days=spent))
        tenant.save(update_fields=["subscription_ends_at", "updated_at"])

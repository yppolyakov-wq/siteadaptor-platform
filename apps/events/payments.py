"""Онлайн-оплата билета через Stripe Connect (A6c).

Checkout на connected account бизнеса (деньги ему; вариант B → application_fee=0).
Подтверждение ставит вебхук на public-схеме (billing.webhooks → mark_ticket_paid),
кросс-схемно. Зеркало apps.stays.payments / booking.payments.
"""

import logging

import stripe

from apps.billing import connect
from apps.core.payment_holds import start_online_hold

logger = logging.getLogger(__name__)


def _product_name(ticket, tail="") -> str:
    """Строка кассы Stripe; у заказа из нескольких видов — с видами. Stripe берёт до 250 знаков."""
    kinds = f" ({ticket.tier_label})" if ticket.lines else ""
    return f"{ticket.event.title} ×{ticket.quantity}{kinds}"[: 250 - len(tail)] + tail


def ticket_checkout_url(ticket, tenant, *, success_url: str, cancel_url: str) -> str:
    """URL Stripe-оплаты билета (на connected account бизнеса)."""
    return connect.connected_checkout_session(
        connect_id=tenant.stripe_connect_id,
        amount_cents=ticket.amount_due_now_cents,  # R4: депозит или вся payable
        product_name=_product_name(ticket),
        metadata={
            "kind": "event_ticket",
            "tenant_schema": tenant.schema_name,
            "ticket_id": str(ticket.id),
        },
        success_url=success_url,
        cancel_url=cancel_url,
        business_type=getattr(tenant, "business_type", ""),
        payment_method_types=getattr(tenant, "stripe_payment_methods", None),
        # KA-P6: брошенная оплата не держит ресурс бессрочно (expire_payment_holds).
        expires_at=start_online_hold(ticket),
    )


def installment_checkout_url(ticket, tenant, *, success_url: str, cancel_url: str) -> str:
    """URL Stripe-оплаты первой доли рассрочки (R10b; сохраняет мандат)."""
    from . import installments

    first_cents = installments.first_installment_cents(ticket.event, ticket.payable_cents)
    return connect.installment_checkout_session(
        connect_id=tenant.stripe_connect_id,
        amount_cents=first_cents,
        product_name=_product_name(ticket, " (Rate 1)"),
        metadata={
            "kind": connect.INSTALLMENT_KIND,
            "tenant_schema": tenant.schema_name,
            "ticket_id": str(ticket.id),
        },
        success_url=success_url,
        cancel_url=cancel_url,
        # E7-3: payment_method_types тут НЕ прокидываем — рассрочка требует карту
        # с мандатом (setup_future_usage=off_session), klarna/paypal неприменимы.
        business_type=getattr(tenant, "business_type", ""),
    )


def create_installment_plan(
    *, tenant_schema: str, ticket_id: str, payment_intent: str = ""
) -> bool:
    """Вебхук: первая доля рассрочки оплачена → создать план + график (R10b).

    Достаёт мандат (customer/payment_method) из PaymentIntent на connected account,
    создаёт план/доли (1-я = paid). Кросс-схемно, идемпотентно."""
    from django_tenants.utils import schema_context

    from apps.tenants.models import Tenant

    from . import installments
    from .models import Ticket

    if not tenant_schema or not ticket_id:
        return False
    tenant = Tenant.objects.filter(schema_name=tenant_schema).first()
    connect_id = getattr(tenant, "stripe_connect_id", "") if tenant else ""
    customer_id = payment_method_id = ""
    # FB-33 27a п.3: Stripe ответил, а мандата нет — решаем сразу (отметка и письмо владельцу);
    # не ответил или отказал иначе — как раньше, дочитает суточный проход.
    answered_without_mandate = False
    if connect_id and payment_intent:
        try:
            customer_id, payment_method_id = connect.mandate_from_payment_intent(
                connect_id=connect_id,
                payment_intent=payment_intent,
                ticket_id=str(ticket_id),
                tenant_schema=tenant_schema,
            )
            answered_without_mandate = not (customer_id and payment_method_id)
        except connect.MandateMismatch as exc:
            # ревью 27-A2: чужой билет/схема/вид — ответ окончательный, отметка сразу (как
            # в проходе); ещё не `succeeded` — дочитает проход.
            answered_without_mandate = exc.final
            logger.log(
                logging.ERROR if exc.final else logging.WARNING,
                "event installment: mandate mismatch (schema=%s ticket=%s): %s",
                tenant_schema,
                ticket_id,
                exc,
            )
        except stripe.error.InvalidRequestError as exc:
            answered_without_mandate = (getattr(exc, "code", "") or "") == "resource_missing"
            logger.warning(
                "event installment: mandate not read (schema=%s ticket=%s): %s code=%s",
                tenant_schema,
                ticket_id,
                type(exc).__name__,
                getattr(exc, "code", "") or "",
            )
        except Exception as exc:  # noqa: BLE001 — план создаём, но без мандата — громко
            # 25a-stripe-get (ревью silent-failure): без мандата `charge_installment`
            # пропускает каждую долю — молчать нельзя.
            logger.warning(
                "event installment: mandate not read (schema=%s ticket=%s): %s",
                tenant_schema,  # ревью 25-B2: id билета без схемы неоднозначен
                ticket_id,
                type(exc).__name__,
            )
    with schema_context(tenant_schema):
        ticket = Ticket.objects.filter(id=ticket_id).select_related("event").first()
        if ticket is None:
            return False
        from .models import InstallmentPlan

        existed = InstallmentPlan.objects.filter(ticket=ticket).exists()
        plan = installments.create_plan(
            ticket,
            payment_intent=payment_intent,
            customer_id=customer_id,
            payment_method_id=payment_method_id,
            tenant=tenant,
        )
        from apps.core import payment_holds, status_registry

        pending = payment_holds.late_refund_pending("ticket", ticket)
        # билет отменён — «собирайте доли вручную» владельцу не пишем: доля вернётся или уже
        # вернулась (34-AR: на повторе события отметки «вернуть» больше нет)
        cancelled = ticket.status in status_registry.cancelled_statuses_for("ticket", tenant)
        if answered_without_mandate and not cancelled and not installments.has_mandate(plan):
            _mark_no_mandate_safely(plan, tenant_schema)
        # SEC (ревью волны 1): первая доля пришла на уже отменённый билет (отменили, пока
        # была открыта вкладка оплаты) — возвращаем, как у депозитов броней.
        # 34b2: повтор доделывает возврат по отметке `LATE_CHARGE`.
        payment_holds.settle_late_safely("ticket", ticket, newly_paid=not existed or pending)
    return True


def charge_due_installments(connect_id: str, today=None) -> dict:
    """R10c: списать наступившие доли рассрочки off-session (в текущей схеме).

    По каждой scheduled-доле с due_date ≤ today (план active): off-session
    PaymentIntent на connected account. Успех → mark_charge_paid (план/билет
    завершаются при полной оплате). Отказ (SCA/карта) → attempts++ и письмо;
    после INSTALLMENT_MAX_ATTEMPTS попыток → доля/план failed + эскалация владельцу
    (без авто-отмены билета). Возвращает счётчики {charged, failed}."""
    from django.conf import settings
    from django.utils import timezone

    from . import installments
    from .models import InstallmentCharge, InstallmentPlan

    today = today or timezone.localdate()
    max_attempts = getattr(settings, "INSTALLMENT_MAX_ATTEMPTS", 3)
    from apps.core import status_registry

    from .models import Event

    due = (
        InstallmentCharge.objects.filter(
            status=InstallmentCharge.STATUS_SCHEDULED,
            due_date__lte=today,
            plan__status=InstallmentPlan.STATUS_ACTIVE,
        )
        # KA-H8: вторая защита — отменённый билет/событие не списываются никогда.
        .exclude(plan__ticket__status__in=status_registry.cancelled_statuses_for("ticket"))
        .exclude(plan__ticket__event__status=Event.STATUS_CANCELLED)
        .select_related("plan", "plan__ticket", "plan__ticket__event", "plan__ticket__customer")
        # FB-33 27a п.5 (ответ владельца 2): планы по давности последней попытки — план, у
        # которого чтение мандата падает каждый день, уходит в конец и не съедает потолок.
        .order_by("plan__updated_at", "plan_id", "sequence")
    )
    charged = failed = 0
    calls = [0]  # FB-33 26b: чтения мандата за проход (потолок `MANDATE_CALLS_MAX`)
    mandate: dict = {}  # план → есть мандат (решается один раз на план за проход)
    for pending in due:
        if not connect_id:
            continue
        plan = pending.plan
        if plan.pk not in mandate:
            mandate[plan.pk] = installments.has_mandate(plan) or _recover_mandate(
                plan, connect_id, calls
            )
        if not mandate[plan.pk]:
            continue  # нет мандата — владельцу написали, доли — вручную в кабинете
        result = _charge_one(pending.pk, connect_id, max_attempts)
        charged += result == "charged"
        failed += result == "failed"
    return {"charged": charged, "failed": failed}


#: FB-33 26b: потолок чтений мандата из Stripe за проход по схеме (как `EXPIRE_CALLS_MAX`
#: заказов) — остальные планы без мандата дочитает следующий проход.
MANDATE_CALLS_MAX = 20


def _touch(plan) -> None:
    """FB-33 27a п.5: неудачная попытка чтения мандата — план в конец очереди прохода."""
    from django.utils import timezone

    from .models import InstallmentPlan

    InstallmentPlan.objects.filter(pk=plan.pk).update(updated_at=timezone.now())


def _recover_mandate(plan, connect_id: str, calls: list) -> bool:
    """FB-33 26b: план без мандата (вебхук его не прочитал) — один раз дочитать мандат из
    PaymentIntent первой доли. True — мандат есть (записан `installments.adopt_mandate`).
    Мандата нет (PaymentIntent без него, нет id или его нет в Stripe) — отметка на плане и одно
    письмо владельцу; Stripe не ответил или отказал иначе — ни отметки, ни письма: повтор в
    следующем проходе."""
    from django.db import connection

    from . import installments
    from .models import InstallmentCharge

    first = (
        InstallmentCharge.objects.filter(plan=plan, sequence=1)
        .only("stripe_payment_intent", "last_error")
        .first()
    )
    if first is not None and first.last_error == installments.NO_MANDATE:
        return False  # уже решено: владелец знает, доли — вручную
    intent = first.stripe_payment_intent if first is not None else ""
    schema = connection.schema_name
    customer_id = payment_method_id = ""
    if intent:
        if calls[0] >= MANDATE_CALLS_MAX:
            logger.info(
                "event installment plan %s (schema=%s): mandate read cap %s reached, next pass",
                plan.pk,
                schema,
                MANDATE_CALLS_MAX,
            )
            return False
        calls[0] += 1
        try:
            customer_id, payment_method_id = connect.mandate_from_payment_intent(
                connect_id=connect_id,
                payment_intent=intent,
                ticket_id=str(plan.ticket_id),
                tenant_schema=schema,
            )
        except connect.MandateMismatch as exc:
            if not exc.final:
                logger.warning(
                    "event installment plan %s (schema=%s): payment intent not settled, "
                    "retry next pass: %s",
                    plan.pk,
                    schema,
                    exc,
                )
                _touch(plan)
                return False
            # ревью 26-A (MEDIUM): чужой билет сам не исправится — отметка и письмо владельцу
            logger.error(
                "event installment plan %s (schema=%s): payment intent mismatch, not adopted: %s",
                plan.pk,
                schema,
                exc,
            )
        except stripe.error.StripeError as exc:
            code = getattr(exc, "code", "") or ""
            if not (
                isinstance(exc, stripe.error.InvalidRequestError) and code == "resource_missing"
            ):
                # ключ или доступ Connect отозван — сам не пройдёт: ERROR (Sentry), не WARNING
                persistent = isinstance(
                    exc, stripe.error.AuthenticationError | stripe.error.PermissionError
                )
                (logger.error if persistent else logger.warning)(
                    "event installment plan %s (schema=%s): mandate not read, retry next pass: "
                    "%s code=%s",
                    plan.pk,
                    schema,
                    type(exc).__name__,
                    code,
                )
                _touch(plan)
                return False
            # PaymentIntent на аккаунте нет — мандата не будет
    if customer_id and payment_method_id:
        installments.adopt_mandate(plan, customer_id, payment_method_id)
        return True
    _mark_no_mandate_safely(plan, schema)
    return False


def _mark_no_mandate_safely(plan, schema: str) -> None:
    """FB-33 26b/27a: отметка «мандата нет» и письмо владельцу — одной транзакцией; сбой письма
    снимает отметку (повтор — в суточном проходе) и не роняет ни проход схемы, ни вебхук.
    Владелец без адреса — отметка остаётся. Общая обёртка прохода и вебхука первой доли."""
    from django.db import transaction

    from . import installments, notifications

    try:
        with transaction.atomic():
            marked = installments.mark_no_mandate(plan)
            notified = notifications.enqueue_installment_no_mandate(plan) if marked else None
    except Exception:  # noqa: BLE001 — проход/вебхук идут дальше, повтор — следующим днём
        logger.exception(
            "event installment plan %s (schema=%s): no-mandate mail failed, retry next pass",
            plan.pk,
            schema,
        )
        return
    logger.warning(
        "event installment plan %s (schema=%s): no mandate — marked=%s, owner notified=%s, "
        "manual collection",
        plan.pk,
        schema,
        marked,
        notified,
    )


#: FB-33 25a: «Stripe не ответил» — списание могло пройти (обрыв, таймаут, 409 повтора,
#: 5xx, 429). Попытку не считаем, клиенту не пишем, долю помечаем `NO_ANSWER` и перед
#: следующим списанием сверяемся со Stripe (`connect.find_charge_intent`).
NO_ANSWER_ERRORS = (
    stripe.error.APIConnectionError,
    stripe.error.IdempotencyError,
    stripe.error.APIError,
    stripe.error.RateLimitError,
)
NO_ANSWER = "stripe-no-answer"
#: Статусы PaymentIntent, при которых исход ещё не известен — повторно не списываем.
IN_FLIGHT = ("processing", "requires_capture", "requires_confirmation")


#: FB-33 27b (ответ владельца 1 — A): письмо владельцу «Stripe не отвечает» — через столько
#: дней после даты доли или когда до начала события остался ≤ `OFFLINE_EVENT_DAYS` день.
OFFLINE_OWNER_DAYS = 3
OFFLINE_EVENT_DAYS = 1


def _offline_too_long(charge) -> bool:
    from django.utils import timezone

    today = timezone.localdate()
    if (today - charge.due_date).days >= OFFLINE_OWNER_DAYS:
        return True
    starts_at = charge.plan.ticket.event.starts_at
    return bool(starts_at) and (timezone.localdate(starts_at) - today).days <= OFFLINE_EVENT_DAYS


def _mail_offline_safely(charge_pk) -> None:
    """FB-33 27b: письмо после коммита — сбой не роняет проход схемы (ERROR в Sentry)."""
    from django.db import connection

    from . import notifications

    try:
        notifications.enqueue_installment_offline(charge_pk)
    except Exception:  # noqa: BLE001 — проход идёт дальше; завтра доля попробует снова
        logger.exception(
            "installment charge %s (schema=%s): Stripe-offline owner mail failed",
            charge_pk,
            connection.schema_name,
        )


def _charge_one(charge_pk, connect_id: str, max_attempts: int) -> str:
    """KA-H8: одна доля — под блокировкой плана и доли (ручное «bezahlt» владельца
    ждёт её, а не проскакивает между проверкой и списанием); ключ идемпотентности
    Stripe по (доля, попытка) — повтор после сбоя не списывает дважды."""
    from django.db import transaction

    from . import installments
    from .models import InstallmentCharge, InstallmentPlan

    with transaction.atomic():
        charge = (
            InstallmentCharge.objects.select_for_update()
            .select_related("plan__ticket__event")
            .filter(pk=charge_pk)
            .first()
        )
        if charge is None or charge.status != InstallmentCharge.STATUS_SCHEDULED:
            return "skipped"
        plan = InstallmentPlan.objects.select_for_update().get(pk=charge.plan_id)
        if plan.status != InstallmentPlan.STATUS_ACTIVE or not installments.has_mandate(plan):
            return "skipped"
        charge.plan = plan
        try:
            if charge.last_error == NO_ANSWER:
                # прошлый проход: Stripe не ответил — списание могло пройти; ключ
                # идемпотентности за сутки мог истечь — сначала сверка по `metadata.charge`
                found = connect.find_charge_intent(connect_id=connect_id, charge_id=str(charge.id))
                if found and found[0] == "succeeded":
                    installments.mark_charge_paid(charge, payment_intent=found[1])
                    return "charged"
                if found and found[0] in IN_FLIGHT:
                    return "offline"  # исход ещё не известен — ждём следующего прохода
            pi = connect.charge_off_session(
                connect_id=connect_id,
                customer_id=plan.stripe_customer_id,
                payment_method_id=plan.stripe_payment_method_id,
                amount_cents=charge.amount_cents,
                metadata={
                    "kind": "event_installment_charge",
                    "ticket_id": str(plan.ticket_id),
                    "charge": str(charge.id),
                },
                business_type=getattr(plan.ticket.event, "business_type", ""),
                idempotency_key=f"installment:{charge.id}:{charge.attempts}",
            )
            installments.mark_charge_paid(charge, payment_intent=pi)
            return "charged"
        except NO_ANSWER_ERRORS:
            # FB-33 25a: «не ответил» ≠ «отказал» — списание могло пройти. Попытку не
            # считаем и клиенту не пишем: следующий проход повторит долю тем же ключом
            # идемпотентности, и Stripe вернёт исход первой попытки.
            logger.warning(
                "installment charge %s: Stripe did not answer — kept scheduled for the next run",
                charge.pk,
                exc_info=True,
            )
            charge.last_error = NO_ANSWER
            charge.save(update_fields=["last_error", "updated_at"])
            if _offline_too_long(charge):
                transaction.on_commit(lambda pk=charge.pk: _mail_offline_safely(pk), robust=True)
            return "offline"
        except stripe.error.StripeError as exc:
            charge.attempts += 1
            charge.last_error = str(getattr(exc, "user_message", "") or exc)[:300]
            reached_max = charge.attempts >= max_attempts
            if reached_max:
                charge.status = InstallmentCharge.STATUS_FAILED
                plan.status = InstallmentPlan.STATUS_FAILED
                plan.save(update_fields=["status", "updated_at"])
            charge.save(update_fields=["attempts", "last_error", "status", "updated_at"])
            from .notifications import enqueue_installment_failed

            enqueue_installment_failed(charge, escalate=reached_max)
            return "failed"


def mark_ticket_paid(
    *,
    tenant_schema: str,
    ticket_id: str,
    payment_intent: str = "",
    amount_cents: int | None = None,
    payer_email=None,
) -> bool:
    """Вебхук: билет оплачен → payment_state=paid + авто-confirm (если событие не
    требует ручного подтверждения). Кросс-схемно, идемпотентно.

    FB-33 D3: тело — одно на запись, номер, билет (`payment_holds.mark_deal_paid`);
    здесь — различия вида. Синка предоплаты у билета нет (как раньше)."""
    from apps.core import payment_holds

    return payment_holds.mark_deal_paid(
        "ticket",
        tenant_schema=tenant_schema,
        deal_id=ticket_id,
        payment_intent=payment_intent,
        amount_cents=amount_cents,
        payer_email=payer_email,  # FB-33 25e: адрес плательщика (M2i-7)
        target=_ticket_target,
        manual_confirm=_manual_confirm,
    )


def _ticket_target(ticket) -> str:
    """R4: при депозите — deposit (остаток на месте), иначе paid."""
    return ticket.PAYMENT_DEPOSIT if ticket.deposit_cents else ticket.PAYMENT_PAID


def _manual_confirm(ticket) -> bool:
    return ticket.event.require_manual_confirm

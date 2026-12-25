"""FB-33 34b3: обычная отмена с возвратом — процесс убит между «возвращено» и ответом Stripe.

Стенд — `killed_process`: отмена из кабинета (`transactions.apply_action`) умирает перед КАЖДОЙ
записью в базу и перед каждым возвратом; затем — проход раз в 15 минут. «Возвращено» обязано
означать, что деньги ушли, и ровно один раз.
"""

from datetime import timedelta

import pytest
import stripe
from django.db import connection
from django.utils import timezone

from apps.billing.tests import test_fb33_s34b2_killed as killed
from apps.billing.tests.killed_process import Killed, Steps, deliver
from apps.billing.tests.test_fb33_s34b2_killed import _env, refunds  # noqa: F401 — фикстуры
from apps.core import folio, payment_holds, transactions
from apps.core import refunds as core_refunds
from apps.core.models import DealPayment
from apps.events.models import InstallmentCharge
from apps.notifications.models import Notification
from apps.orders import tasks
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db(transaction=True)

HOUR = timedelta(hours=1)
UNCERTAIN = "Möglicherweise wurde die Zahlung bereits erstattet"


def _tenant():
    return Tenant.objects.get(schema_name=connection.schema_name)


def _kind(name):
    return {"installment": "ticket", "balance": "stay", "legacy": "booking"}.get(name, name)


def _paid(name):
    """Оплаченная сделка; `balance` — депозит и остаток двумя платежами, `installment` — две
    оплаченные доли, `legacy` — оплачена до книги платежей."""
    source = "booking" if name == "legacy" else name
    obj, evt = killed._make(source, late=False)
    assert deliver(evt)
    if name == "installment":
        InstallmentCharge.objects.filter(plan__ticket_id=obj.pk, sequence=2).update(
            status="paid", stripe_payment_intent=f"pi_second_{obj.pk}"
        )
    if name == "legacy":
        DealPayment.objects.filter(deal_id=obj.pk).delete()
    return type(obj).objects.get(pk=obj.pk)


def _apply(name, obj):
    """Отмена из кабинета с возвратом (у номера владелец выбирает «erstatten»)."""
    return transactions.apply_action(
        _kind(name), obj, "cancelled", extra={"refund": "1"}, tenant=_tenant()
    )


def _cancel(name, obj, refunds, *, kill_at=None):  # noqa: F811
    refunds.steps = steps = Steps(kill_at)
    try:
        with connection.execute_wrapper(steps.sql):
            _apply(name, obj)
    except Killed:
        return False
    finally:
        refunds.steps = None
    return True


def _age(obj, **ago):
    """Захват был не только что: проход не трогает возврат, который ещё может идти."""
    then = timezone.now() - timedelta(**(ago or {"minutes": 30}))
    DealPayment.objects.filter(deal_id=obj.pk).update(updated_at=then)
    InstallmentCharge.objects.filter(plan__ticket_id=obj.pk).update(updated_at=then)


def _interrupted(name, refunds, obj=None):  # noqa: F811
    """«Возвращено» записано, процесс убит перед самым вызовом Stripe."""
    obj = obj or _paid(name)
    refunds.steps = Steps(1)  # шаг здесь — только вызов возврата: запись в базу не считаем
    with pytest.raises(Killed):
        _apply(name, obj)
    refunds.steps = None
    assert refunds.returned == []
    return type(obj).objects.get(pk=obj.pk)


def _pass(at=None):
    return tasks.retry_late_refunds(at or timezone.now())


def _state(obj):
    return type(obj).objects.get(pk=obj.pk).payment_state


def _money(obj):
    rows = DealPayment.objects.filter(deal_id=obj.pk).order_by("stripe_payment_intent")
    charges = InstallmentCharge.objects.filter(plan__ticket_id=obj.pk).order_by("sequence")
    return (
        sorted(rows.values_list("source", "amount_cents", "refunded_cents")),
        list(charges.values_list("sequence", "status", "last_error")),
    )


def _letters(obj):
    return Notification.objects.filter(type="refund_failed_owner", dedupe_key__contains=str(obj.pk))


KINDS = ("order", "booking", "stay", "ticket", "job", "installment", "balance", "legacy")


@pytest.mark.parametrize("name", KINDS)
def test_cancel_killed_at_any_step_returns_the_money_exactly_once(name, refunds):  # noqa: F811
    payments = 2 if name in ("installment", "balance") else 1
    obj = _paid(name)
    assert _cancel(name, obj, refunds)
    assert _state(obj) == "refunded" and len(refunds.returned) == payments
    clean, broken, interrupted = _money(obj), {}, 0
    for step in range(1, killed.MAX_STEPS):
        obj = _paid(name)
        before = len(refunds.returned)
        if _cancel(name, obj, refunds, kill_at=step):
            break
        claimed = _state(obj) == "refunded" or any(c[1] == "refunded" for c in _money(obj)[1])
        _age(obj)
        _pass()
        left = len(refunds.returned) - before
        if claimed or left:
            interrupted += 1
            if (left, _state(obj), _money(obj)) != (payments, "refunded", clean):
                broken[step] = (left, _state(obj), _money(obj))
    else:
        pytest.fail("слишком много шагов")
    assert interrupted, "стенд ни разу не попал между захватом и ответом"
    assert not broken, broken


# --- не трогать ------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ("booking", "installment"))
def test_refund_still_running_in_another_process_is_left_alone(name, refunds):  # noqa: F811
    obj = _interrupted(name, refunds)
    assert _pass() == 0 and _pass(timezone.now() + HOUR) == 0
    assert refunds.calls == []
    _age(obj)
    assert _pass() == 1 and len(refunds.returned) == (2 if name == "installment" else 1)


@pytest.mark.parametrize("name", ("booking", "stay", "ticket"))
def test_kept_money_is_never_returned(name, refunds):  # noqa: F811
    """KA-D3 «nicht erstatten» и отмена гостем: сделка отменена, оплата осталась у бизнеса."""
    obj = _paid(name)
    killed._cancel(obj)
    _age(obj)
    assert _pass() == 0 and refunds.calls == []
    assert _state(obj) in ("paid", "deposit")


def test_partial_refund_of_the_owner_is_left_alone(refunds):  # noqa: F811
    obj = _paid("ticket")
    DealPayment.objects.filter(deal_id=obj.pk).update(
        refunded_cents=1000, refunded_at=timezone.now()
    )
    killed._cancel(obj)
    _age(obj)
    assert _pass() == 0 and refunds.calls == []


def test_rest_after_a_partial_refund_is_not_asked_again_when_the_key_is_dead(
    refunds,  # noqa: F811
):
    """Остаток уходит явной суммой: ключ Stripe живёт сутки, после них тот же вопрос — новый
    возврат. Опоздали — только письмо владельцу."""
    obj = _paid("ticket")
    DealPayment.objects.filter(deal_id=obj.pk).update(
        refunded_cents=1000, refunded_at=timezone.now()
    )
    obj = _interrupted("ticket", refunds, obj)
    _age(obj, hours=25)
    now = timezone.now()
    for hour in (0, 1, 3, 28, 30):
        _pass(now + HOUR * hour)
    assert refunds.calls == [] and _letters(obj).count() == 1
    assert UNCERTAIN in str(_letters(obj).get().payload)


def test_rest_after_a_partial_refund_is_finished_while_the_key_lives(refunds):  # noqa: F811
    obj = _paid("ticket")
    DealPayment.objects.filter(deal_id=obj.pk).update(
        refunded_cents=1000, refunded_at=timezone.now()
    )
    row = DealPayment.objects.get(deal_id=obj.pk)
    obj = _interrupted("ticket", refunds, obj)
    _age(obj)
    assert _pass() == 1
    [(_intent, key)] = refunds.calls
    assert key == core_refunds._partial_key("ticket", obj.pk, row.stripe_payment_intent, 5000)


# --- исход повторов --------------------------------------------------------------------------


@pytest.mark.parametrize("name", ("booking", "installment"))
def test_last_attempt_outlives_the_stored_answer_of_stripe(name, refunds):  # noqa: F811
    """Stripe сутки повторяет сохранённый ответ (и 500) на тот же ключ — последняя попытка позже."""
    obj = _interrupted(name, refunds)
    _age(obj)
    refunds.error = stripe.error.APIError("stored 500")
    now, asked = timezone.now(), []
    for quarter in range(0, 30 * 4):
        before = len(refunds.calls)
        _pass(now + timedelta(minutes=15 * quarter))
        if len(refunds.calls) > before:
            asked.append(timedelta(minutes=15 * quarter))
    assert len(asked) == payment_holds.EXTRA_RETRY_MAX
    assert asked[1] <= HOUR and asked[-1] >= timedelta(hours=24)
    assert _letters(obj).count() == 1 and UNCERTAIN in str(_letters(obj).get().payload)
    kind = _kind(name)
    assert payment_holds.refund_open(kind, type(obj).objects.get(pk=obj.pk), _tenant())


@pytest.mark.parametrize("name", ("booking", "installment", "job"))
def test_refusal_takes_the_false_refunded_back_and_stops(name, refunds):  # noqa: F811
    """Отказ — окончательно: владельцу одно письмо, он возвращает сам; повтор мог бы вернуть
    второй раз поверх его перевода."""
    obj = _interrupted(name, refunds)
    _age(obj)
    refunds.error = stripe.error.InvalidRequestError("no", None, code="charge_disputed")
    now = timezone.now()
    confirmed = [_pass(now + HOUR * hour) for hour in range(0, 50, 5)]
    assert sum(confirmed) == 0, "отказ — не «подтверждено»"
    assert _state(obj) in ("paid", "deposit", "installment")
    assert len(refunds.calls) == 1 and _letters(obj).count() == 1
    rows, charges = _money(obj)
    assert not any(r[0].startswith(folio.CLAIM_MARK) for r in rows)
    assert not any(c[2] == payment_holds.CLAIM_CHARGE for c in charges)


@pytest.mark.parametrize("error", [stripe.error.CardError("no", None, "x"), TimeoutError()])
@pytest.mark.parametrize("name", ("booking", "installment"))
def test_failed_cancel_leaves_no_mark(name, error, refunds):  # noqa: F811
    """Отказ при живом процессе — как раньше: «оплачено», письмо, автоповтора нет."""
    obj = _paid(name)
    before = _money(obj)
    refunds.error = error
    assert _apply(name, obj) == core_refunds.RefundResult.FAILED
    assert _money(obj) == before and _state(obj) != "refunded"
    _age(obj)
    refunds.error = None
    assert _pass() == 0 and refunds.returned == []


def test_order_shows_the_refund_as_open_until_stripe_confirms(refunds):  # noqa: F811
    from apps.orders import payments

    obj = _interrupted("order", refunds)
    _age(obj)
    assert payments.refund_open(type(obj).objects.get(pk=obj.pk))
    assert _pass() == 1
    assert not payments.refund_open(type(obj).objects.get(pk=obj.pk))


# --- пограничное -----------------------------------------------------------------------------


def test_interrupted_refund_is_finished_whatever_happened_to_the_deal_later(refunds):  # noqa: F811
    """Решение «вернуть» принято и начато: ни старая запись «оставлено», ни другой статус его не
    отменяют — в кабинете уже стоит «возвращено»."""
    from apps.finance.models import RevenueEntry

    obj = _interrupted("stay", refunds)
    RevenueEntry.objects.create(
        source="stay", source_ref=f"{obj.pk}:retained", amount=1, date=timezone.localdate()
    )
    type(obj).objects.filter(pk=obj.pk).update(status="confirmed")
    _age(obj)
    assert _pass() == 1 and len(refunds.returned) == 1


def test_old_deal_paid_partly_in_cash_keeps_the_cash_open(refunds):  # noqa: F811
    """Сделка до книги платежей: депозит картой, остаток наличными. Карта вернулась — наличные в
    книге не «возвращены»: их владелец отдаёт сам."""
    obj = _paid("stay")
    DealPayment.objects.filter(deal_id=obj.pk).delete()
    type(obj).objects.filter(pk=obj.pk).update(payment_state="paid")
    _apply("stay", type(obj).objects.get(pk=obj.pk))
    rows, _charges = _money(obj)
    assert rows == [("legacy", 3000, 3000), ("legacy", 13000, 0)]


@pytest.mark.parametrize("name", ("booking", "installment"))
def test_owner_hears_about_a_lost_connection(name, refunds):  # noqa: F811
    """Бизнес отключил Stripe Connect до повтора: спросить некого — одно письмо, пометка открыта."""
    obj = _interrupted(name, refunds)
    _age(obj)
    Tenant.objects.filter(schema_name=connection.schema_name).update(stripe_connect_id="")
    now = timezone.now()
    for hour in range(0, 32):
        _pass(now + HOUR * hour)
    assert refunds.calls == [] and _letters(obj).count() == 1

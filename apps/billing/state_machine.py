"""Машина состояний подписки арендатора.

Спецификация: docs/references/patterns/state-machine.md §«Subscription lifecycle».
База — apps.core.fsm. Поле статуса — Tenant.subscription_status (SHARED-схема).
Двигается beat-таском (apps.billing.tasks) по индексу (subscription_status,
trial_ends_at) и Stripe-вебхуками (apps.billing.webhooks). Любая смена статуса —
только через apply(); повтор того же статуса — идемпотентный no-op (защита от
повторных webhook/cron).

    trial ──(д14, нет оплаты)──► trial_expired ──(д21)──► suspended
      │                               │
      └──(оплата)──► active ◄──────────┘ (оплата)
    active ──(отменил сам)──► canceled ──(7д после оплаченного срока)──► suspended
    canceled ──(оплата)──► active
    active ──(stripe payment_failed)──► past_due ──(14д от неоплаты)──► suspended
    past_due ──(оплата)──► active
    suspended ──(оплата)──► active
"""

from apps.core.fsm import StateMachine, Transition

# Значения Tenant.subscription_status.
TRIAL = "trial"
ACTIVE = "active"
TRIAL_EXPIRED = "trial_expired"
PAST_DUE = "past_due"
#: 34b4: бизнес сам отменил подписку (не неоплата) — своя отсрочка и свой текст плашки.
CANCELED = "canceled"
SUSPENDED = "suspended"

# Статусы, при которых дашборд read-only (middleware блокирует запись).
GATED_STATUSES = frozenset({TRIAL_EXPIRED, SUSPENDED})


def lock_tenant(tenant, *fields):
    """Взять строку бизнеса под блокировку до конца транзакции и перечитать `fields` в объект.

    33d3: решения об оплате — только после этого вызова: прочитанное раньше устаревает, пока вебхук
    ждёт админку. `no_key` — вставки со ссылкой на бизнес не ждут и не дают взаимной блокировки."""
    rows = type(tenant)._base_manager.select_for_update(no_key=True)
    tenant.refresh_from_db(fields=list(fields), from_queryset=rows)


class SubscriptionSM(StateMachine):
    field = "subscription_status"
    transitions = [
        Transition(TRIAL, ACTIVE, "subscription.activated"),
        Transition(TRIAL, TRIAL_EXPIRED, "subscription.trial_expired"),
        Transition(TRIAL_EXPIRED, ACTIVE, "subscription.activated"),
        Transition(TRIAL_EXPIRED, SUSPENDED, "subscription.suspended"),
        Transition(ACTIVE, PAST_DUE, "subscription.past_due"),
        Transition(PAST_DUE, ACTIVE, "subscription.activated"),
        Transition(PAST_DUE, SUSPENDED, "subscription.suspended"),
        Transition(ACTIVE, CANCELED, "subscription.canceled"),
        # записи до 34b4: «сам отменил» лежит как «просрочен»
        Transition(PAST_DUE, CANCELED, "subscription.canceled"),
        Transition(CANCELED, ACTIVE, "subscription.activated"),
        Transition(CANCELED, PAST_DUE, "subscription.past_due"),
        Transition(CANCELED, SUSPENDED, "subscription.suspended"),
        Transition(SUSPENDED, ACTIVE, "subscription.activated"),
    ]

    def _lock_and_refresh(self, instance):
        # 33d2: `on_transition` решает по `is_active` — он читается под той же блокировкой, что и
        # статус. Прочитанный раньше устаревает, пока вебхук ждёт админку: оплата оставляла бизнес
        # `active` с закрытой витриной.
        lock_tenant(instance, self.field, "is_active")

    def on_transition(self, instance, t, **kw):
        # suspended = мягкое отключение: дашборд read-only, publish/рассылки off,
        # данные НЕ удаляем. Реактивация (→active) возвращает доступ. is_active —
        # тот же флаг, по которому агрегатор/витрина фильтруют арендатора.
        if t.dst == SUSPENDED and instance.is_active:
            instance.is_active = False
            instance.save(update_fields=["is_active", "updated_at"])
        elif t.dst == ACTIVE and not instance.is_active:
            instance.is_active = True
            instance.save(update_fields=["is_active", "updated_at"])
        # T-8.6: каталог города следует статусу — приостановка снимает листинги,
        # реактивация возвращает (раньше карточки висели на портале и после стопа).
        if t.dst in (SUSPENDED, ACTIVE):
            from apps.aggregator.visibility import apply_visibility

            apply_visibility(instance)

"""T-8.6: кто попадает в каталог города — одна точка истины.

План — docs/t8-6-catalog-hygiene-plan-2026-10-10.md §1. Используется ДВАЖДЫ:
- синками при записи листинга (`tasks._withheld`) — не-listable тенант листингов не получает;
- чтением портала (`AggregatorListing.objects.public()` → `withheld_schemas`) — правка
  статуса бизнеса (в том числе прямо в админке, мимо FSM) действует сразу, без ресинка.

`trial_expired` (льготная неделя после триала) из каталога НЕ убирает — только
приостановка (`suspended`) или выключенный бизнес.
"""

from __future__ import annotations

SUSPENDED = "suspended"


#: Коды причин, по которым бизнес сейчас не в каталоге города (порядок = приоритет показа).
WITHHELD_REASONS = (
    "inactive",
    "suspended",
    "email_pending",
    "unpublished",
    "operator_off",
    "internal",
)


def withheld_reasons(tenant) -> list[str]:
    """Почему бизнес сейчас не в каталоге города ([] — может быть).

    Единственный источник условия: `listable` и помощник (AIS-A A-0) читают его, а не
    повторяют проверки. Порядок совпадает с `withheld_schemas` (замок паритета)."""
    if tenant is None:
        return ["inactive"]
    reasons = []
    if not getattr(tenant, "is_active", True):
        reasons.append("inactive")
    if getattr(tenant, "subscription_status", "") == SUSPENDED:
        reasons.append("suspended")
    if getattr(tenant, "email_pending", False):
        reasons.append("email_pending")
    if getattr(tenant, "published_at", True) is None:  # AIS-W W4-1
        reasons.append("unpublished")
    if not getattr(tenant, "in_city_catalog", True):
        reasons.append("operator_off")
    if getattr(tenant, "is_internal", False):  # T-8.26: тестовая регистрация
        reasons.append("internal")
    return reasons


def listable(tenant) -> bool:
    """Может ли бизнес быть в каталоге города прямо сейчас."""
    return not withheld_reasons(tenant)


def withheld_schemas():
    """Подзапрос схем, чьи листинги сейчас не показываются (для `.exclude(...__in=)`)."""
    from django.db.models import Q

    from apps.tenants.models import Tenant

    return Tenant.objects.filter(
        Q(is_active=False)
        | Q(subscription_status=SUSPENDED)
        | Q(email_pending=True)
        | Q(in_city_catalog=False)
        | Q(is_internal=True)
        | Q(published_at__isnull=True)  # AIS-W W4-1: сайт ещё не опубликован
    ).values("schema_name")


def apply_visibility(tenant) -> str:
    """Привести листинги бизнеса к его текущему статусу.

    Не listable — все листинги схемы удаляются (все виды разом); listable — фоновая
    реконсиляция всех видов (акции, номера, события, меню). → "removed" | "queued".

    33d3: решает строка базы под блокировкой, а не переданный объект: он мог устареть.
    34c2: оплаченные дни продвижения удалённых листингов стоят на паузе.
    """
    from django.db import transaction

    from apps.billing import featured_terms
    from apps.tenants.models import Tenant

    from .models import AggregatorListing
    from .tasks import reconcile_aggregator_schema

    schema = tenant.schema_name
    with transaction.atomic():
        fresh = Tenant.objects.select_for_update(no_key=True).filter(pk=tenant.pk).first()
        if not listable(fresh):
            featured_terms.drop(AggregatorListing.objects.filter(tenant_schema=schema))
            return "removed"
    # 34b: брокер лежит — статус уже записан, событие Stripe не падает; листинги вернёт ночная сверка
    transaction.on_commit(lambda: reconcile_aggregator_schema.delay(schema), robust=True)
    return "queued"


def forget_deleted_business(sender, instance, **kwargs) -> None:
    """pre_delete Tenant (34c2): листинги удаляемого бизнеса уходят вместе с ним."""
    from apps.billing import featured_terms

    featured_terms.forget(instance)

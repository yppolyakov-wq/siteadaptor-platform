"""FB-33 34b4: день, когда закроется бизнес без оплаченной подписки, — единственный источник.

`closes_at` = `Tenant.subscription_ends_at` (от чего считаем) + отсрочка статуса. По нему закрывает
суточный проход (`tasks.roll_subscription_lifecycle`), его же показывают письма (`tasks.send_unpaid_notice`)
и плашка кабинета (`context.subscription`). Проход идёт раз в сутки: сайт закрывается в этот день или
на следующий, раньше — никогда, поэтому тексты просят заплатить «vor dem …»."""

from datetime import date, datetime, timedelta

from django.conf import settings
from django.utils import timezone

from .state_machine import CANCELED, PAST_DUE

#: Статус → настройка с числом дней отсрочки (решения владельца 2026-12-25).
_GRACE = {PAST_DUE: "BILLING_UNPAID_GRACE_DAYS", CANCELED: "BILLING_CANCELED_GRACE_DAYS"}
CLOSING_STATUSES = tuple(_GRACE)

#: Второе письмо о неоплате — за столько дней до закрытия.
LAST_NOTICE_DAYS = 3


def grace(status: str) -> timedelta:
    return timedelta(days=getattr(settings, _GRACE[status]))


def closes_at(tenant) -> datetime | None:
    """С какого момента проход закроет бизнес; `None` — не закрывается или отсчёт не начат."""
    status = getattr(tenant, "subscription_status", "")
    since = getattr(tenant, "subscription_ends_at", None)
    return since + grace(status) if status in _GRACE and since is not None else None


def closes_on(tenant) -> date | None:
    """Тот же момент как день для человека (Берлин — часовой пояс платформы)."""
    at = closes_at(tenant)
    return timezone.localtime(at, timezone.get_default_timezone()).date() if at else None


def due(status: str, now) -> dict:
    """Условие выборки «пора закрывать»: `closes_at <= now`."""
    return {
        "subscription_status": status,
        "subscription_ends_at__isnull": False,
        "subscription_ends_at__lte": now - grace(status),
    }


def _is_open(tenant) -> bool:
    return bool(getattr(tenant, "is_active", True)) and not getattr(tenant, "is_demo", False)


def _days_left(tenant, now) -> int | None:
    day = closes_on(tenant)
    if day is None or closes_at(tenant) <= now:
        return None
    return (day - timezone.localtime(now, timezone.get_default_timezone()).date()).days


def banner(tenant, now=None) -> dict | None:
    """Плашка кабинета: `{canceled, day}`; `day=None` — дня нет или он уже наступил."""
    if getattr(tenant, "subscription_status", "") not in _GRACE or not _is_open(tenant):
        return None
    left = _days_left(tenant, now or timezone.now())
    return {
        "canceled": tenant.subscription_status == CANCELED,
        "day": closes_on(tenant) if left else None,
    }


def is_last_notice(tenant, now) -> bool:
    left = _days_left(tenant, now)
    return left is not None and left <= LAST_NOTICE_DAYS


def notice_key(tenant, now) -> str | None:
    """Ключ письма о неоплате, которое бизнесу положено сейчас; `None` — не положено.

    День неоплаты в ключе — это «случай»: повторные отказы его не двигают (`mark_past_due`),
    следующая неоплата начинает новый, и письма идут заново."""
    if tenant.subscription_status != PAST_DUE or not _is_open(tenant) or not tenant.owner_email:
        return None
    if _days_left(tenant, now) is None:
        return None
    stage = "last" if is_last_notice(tenant, now) else "first"
    return f"abo-unpaid:{tenant.pk}:{tenant.subscription_ends_at:%Y%m%d%H%M%S}:{stage}"

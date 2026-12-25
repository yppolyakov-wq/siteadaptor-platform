"""FB-33 34b4: день, когда закроется бизнес без оплаченной подписки, — единственный источник.

`closes_at` = `Tenant.subscription_ends_at` (от чего считаем) + отсрочка статуса; за неоплату — ещё и
не раньше `WARNED_DAYS` дней после отправки письма (34-BR, решение владельца 2026-12-25): письмо не
ушло — день сдвигается вместе с сегодняшним, и бизнес остаётся открытым. По нему закрывает суточный проход (`tasks.roll_subscription_lifecycle`), его же показывают письма (`tasks.send_unpaid_notice`)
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
#: 34-BR: столько дней бизнес открыт после того, как почта приняла письмо с днём закрытия.
WARNED_DAYS = 3
#: Письмо не уходит дольше этого — о бизнесе узнаёт владелец платформы (проход идёт раз в сутки,
#: минуты туда-сюда: поэтому меньше 24 часов).
UNSENT_AFTER = timedelta(hours=20)


def grace(status: str) -> timedelta:
    return timedelta(days=getattr(settings, _GRACE[status]))


def _case(tenant) -> str:
    """Начало ключей писем об этой неоплате. День неоплаты в нём — это «случай»: повторные отказы его
    не двигают (`mark_past_due`), следующая неоплата начинает новый, и письма идут заново."""
    return f"abo-unpaid:{tenant.pk}:{tenant.subscription_ends_at:%Y%m%d%H%M%S}:"


def notices(tenant):
    """Письма об этой неоплате — выборка; читать внутри `schema_context` бизнеса."""
    from apps.notifications.models import Notification

    return Notification.objects.filter(dedupe_key__startswith=_case(tenant))


def warned_at(tenant) -> datetime | None:
    """Когда почта приняла первое письмо об этой неоплате. `sent_at` ставит только доставка: строка
    письма и место в очереди — ещё не «отправлено»."""
    from django_tenants.utils import schema_context

    with schema_context(tenant.schema_name):
        sent = notices(tenant).filter(sent_at__isnull=False).order_by("sent_at")
        return sent.values_list("sent_at", flat=True).first()


def _by_grace(tenant) -> datetime | None:
    """Срок одной отсрочки, без письма."""
    status = getattr(tenant, "subscription_status", "")
    since = getattr(tenant, "subscription_ends_at", None)
    return since + grace(status) if status in _GRACE and since is not None else None


def closes_at(tenant, now=None) -> datetime | None:
    """С какого момента проход закроет бизнес; `None` — не закрывается или отсчёт не начат."""
    at = _by_grace(tenant)
    if at is None or tenant.subscription_status != PAST_DUE or not _is_open(tenant):
        return at
    return max(at, (warned_at(tenant) or now or timezone.now()) + timedelta(days=WARNED_DAYS))


def closes_on(tenant, now=None) -> date | None:
    """Тот же момент как день для человека (Берлин — часовой пояс платформы)."""
    at = closes_at(tenant, now)
    return _day(at) if at else None


def _day(at) -> date:
    return timezone.localtime(at, timezone.get_default_timezone()).date()


def overdue(status: str, now):
    """Бизнесы, чья отсрочка вышла. Закрывать ли — решает `closes_at <= now`: письмо могло не уйти."""
    from apps.tenants.models import Tenant

    return Tenant.objects.filter(
        subscription_status=status,
        subscription_ends_at__isnull=False,
        subscription_ends_at__lte=now - grace(status),
    )


def cannot_be_warned(tenant, now, *, queued=False) -> bool:
    """Отсрочка вышла, а предупредить не удаётся: адреса нет, письмо не уходит дольше суток или его и
    не поставить (Stripe не знает клиента, очередь лежит). `queued` — поставлено в этот проход."""
    from django_tenants.utils import schema_context

    if not _is_open(tenant) or warned_at(tenant) is not None:
        return False
    if not tenant.owner_email:
        return True
    with schema_context(tenant.schema_name):
        since = notices(tenant).order_by("created_at").values_list("created_at", flat=True).first()
    return since <= now - UNSENT_AFTER if since else not queued


def _is_open(tenant) -> bool:
    return bool(getattr(tenant, "is_active", True)) and not getattr(tenant, "is_demo", False)


def _days_left(tenant, now) -> int | None:
    at = closes_at(tenant, now)
    return (_day(at) - _day(now)).days if at is not None and at > now else None


def banner(tenant, now=None) -> dict | None:
    """Плашка кабинета: `{canceled, day}`; `day=None` — дня нет или он уже наступил."""
    if getattr(tenant, "subscription_status", "") not in _GRACE or not _is_open(tenant):
        return None
    now = now or timezone.now()
    at = closes_at(tenant, now)
    return {
        "canceled": tenant.subscription_status == CANCELED,
        "day": _day(at) if at and _day(at) > _day(now) else None,
    }


def is_last_notice(tenant, now) -> bool:
    left = _days_left(tenant, now)
    return left is not None and left <= LAST_NOTICE_DAYS


def notice_key(tenant, now) -> str | None:
    """Ключ письма о неоплате, которое бизнесу положено сейчас; `None` — не положено."""
    if tenant.subscription_status != PAST_DUE or not _is_open(tenant) or not tenant.owner_email:
        return None
    if _days_left(tenant, now) is None:
        return None
    return _case(tenant) + ("last" if is_last_notice(tenant, now) else "first")

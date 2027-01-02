"""Celery-beat задачи акций и броней.

Запускаются по расписанию ВНЕ tenant-контекста → проходим по всем схемам
арендаторов и работаем внутри schema_context. Чистая логика вынесена в
helper'ы (expire_due_reservations / roll_due_promotions), работающие в текущей
схеме — их и тестируем напрямую.

Задачи идемпотентны по своей природе (фильтр по времени), idempotent_task
здесь даёт единое имя и совместимость с dedupe-механизмом.
"""

import copy
import logging
from datetime import UTC, timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django_tenants.utils import get_tenant_model, tenant_context

from apps.core import tenant_iter
from apps.core.jobs import idempotent_task

from .models import Customer, Promotion, Reservation
from .services import expire
from .state_machine import PromotionSM

logger = logging.getLogger(__name__)

# значение, которым затираем обезличенные контакты
_ANONYMIZED_NAME = "—"


def _iter_tenant_schemas():
    return tenant_iter.schemas()


def expire_due_reservations(now=None) -> int:
    """Просрочить pending/confirmed брони с истёкшим expires_at (в текущей схеме).

    Возврат остатка делает expire() через ReservationSM. Возвращает число
    просроченных броней.
    """
    now = now or timezone.now()
    stale = Reservation.objects.filter(
        status__in=["pending", "confirmed"],
        expires_at__isnull=False,
        expires_at__lt=now,
    )
    count = 0
    for res in stale:
        expire(res)
        count += 1
    return count


def roll_due_promotions(now=None) -> dict:
    """scheduled→active по starts_at, active→ended по ends_at (в текущей схеме)."""
    now = now or timezone.now()
    from . import limits

    sm = PromotionSM()
    activated = ended = 0
    tenant = limits.tenant_for_current_schema()
    if getattr(tenant, "is_demo", False):
        extend_demo_promotions(now)

    # Сначала завершаем истёкшие: они освобождают места лимита бесплатной ступени.
    for promo in Promotion.objects.filter(status="active", ends_at__isnull=False, ends_at__lte=now):
        sm.apply(promo, "ended")
        ended += 1

    for promo in Promotion.objects.filter(
        status="scheduled", starts_at__isnull=False, starts_at__lte=now
    ).order_by("starts_at"):
        # если окно уже целиком в прошлом — не активируем (нет перехода
        # scheduled→ended; такую акцию владелец завершит/архивирует вручную)
        if promo.ends_at and promo.ends_at <= now:
            continue
        # T-8.4 (Р-5): при полном лимите акция остаётся запланированной и включится
        # на следующем проходе, когда место освободится.
        # KA-12 E6.6: проверка и переход под той же блокировкой, что кабинет.
        if not limits.try_activate(promo, tenant):
            continue
        activated += 1

    return {"activated": activated, "ended": ended}


# Блок Е2: за сколько до конца демо-акция продлевается (раньше beat'а «ended»).
DEMO_EXTEND_LEAD = timedelta(hours=1)


def extend_demo_promotions(now=None) -> int:
    """Демо-витрина не «умирает»: засеянные акции (`metadata.demo`) перед концом
    сдвигаются на целое число дней (время суток сохраняется). Только в демо-схеме —
    вызывающий проверяет `tenant.is_demo`; акции, которые посетитель демо-кабинета
    завёл сам, не трогаем. Идемпотентно: сдвинутая акция выпадает из выборки.
    Листинг каталога пересинхронизирует post_save акции."""
    now = now or timezone.now()
    edge = now + DEMO_EXTEND_LEAD
    count = 0
    for promo in Promotion.objects.filter(
        status="active", ends_at__isnull=False, ends_at__lte=edge, metadata__demo=True
    ):
        days = (edge - promo.ends_at).days + 1
        promo.ends_at += timedelta(days=days)
        promo.save(update_fields=["ends_at", "updated_at"])
        count += 1
    return count


@idempotent_task()
def expire_reservations():
    """Beat: просрочка броней по всем схемам арендаторов."""
    now = timezone.now()
    total = 0
    for schema in _iter_tenant_schemas():
        with tenant_iter.isolated(schema, "expire_reservations"):
            total += expire_due_reservations(now)
    return {"expired": total}


@idempotent_task()
def roll_promotion_statuses():
    """Beat: активация/завершение акций по расписанию во всех схемах."""
    now = timezone.now()
    activated = ended = 0
    for schema in _iter_tenant_schemas():
        with tenant_iter.isolated(schema, "roll_promotion_statuses"):
            res = roll_due_promotions(now)
            activated += res["activated"]
            ended += res["ended"]
    return {"activated": activated, "ended": ended}


# Поля, переносимые в наследника при авто-повторе (всё, кроме идентичности,
# окна, статуса и аналитики — те задаются заново).
_RECUR_CLONE_FIELDS = (
    "title",
    "description",
    "product_id",
    "promo_type",
    "discount_percent",
    "price_override",
    "compare_at_price",
    "images",
    "available_quantity",
    "max_per_customer",
    "reservation_ttl_hours",
    "auto_confirm",
    "show_countdown",
    "strikethrough_old_price",
    "is_surprise",
    "empfohlen",  # FB-33 21d1: наследник остаётся в блоке «Empfohlen»
    "metadata",
    # KA-12 GA-8: цели ценового слоя и окно действия — без них наследник Happy Hour на
    # услугу становился акцией «ни на что», а Mittagstisch Mo–Fr терял дни и часы.
    "service_id",
    "stay_unit_id",
    "combo_id",
    "target_rules",
    "discount_style",
    "card_style",
    # FB-31.7: шаблон страницы копируется до B3b (строки схемы — копией структуры; без неё
    # у родителя вид наследника держит его код — ревью B3a). `structure` сюда не входит:
    # её пишет `object_structure.clone` (FB-33 M6b2)
    "page_style",
    "group",
    "group_i18n",
    "city_category",
    "city_tags",
)


#: KA-12 GA-8: сколько дней ищем подходящий день повтора (неделя + каникулы).
_MAX_SKIP_DAYS = 14


def _next_window(starts, ends, recurrence, now, rules=None):
    """Окно следующего повтора: сдвиг на интервал, пропуская прошедшие циклы.

    KA-12 GA-8: ежедневный повтор пропускает дни вне `target_rules.weekdays`
    (Mittagstisch Mo–Fr не появляется в субботу) и закрытые дни бизнеса
    (Betriebsferien). Не нашли за 14 дней или правило — мусор → прежний шаг.
    Недельный повтор дни не пропускает: его день недели задаёт сама дата акции."""
    step = 1 if recurrence == Promotion.DAILY else 7
    days = step
    # если beat молчал несколько циклов — перескакиваем к ближайшему будущему
    # окну (ровно один наследник, без «навёрстывания» пачкой)
    while _window_after(starts, ends, days)[1] <= now:
        days += step
    if recurrence != Promotion.DAILY:
        return _window_after(starts, ends, days)
    weekdays = rules.get("weekdays") if isinstance(rules, dict) else None
    if not (isinstance(weekdays, list) and all(isinstance(d, int) for d in weekdays)):
        weekdays = None
    from apps.core import closures

    for skip in range(_MAX_SKIP_DAYS):
        window = _window_after(starts, ends, days + skip)
        day = timezone.localtime(window[0]).date()
        if (weekdays is None or day.weekday() in weekdays) and not _closed(closures, day):
            return window
    return _window_after(starts, ends, days)


def _window_after(starts, ends, days):
    """Окно через `days` дней в то же МЕСТНОЕ время и той же длины по местным часам: «Happy Hour»
    17:00 остаётся в 17:00 и после перевода часов (FB-34.70.0; из базы время приходит в UTC)."""
    zone = timezone.get_default_timezone()

    def wall(dt):
        return timezone.localtime(dt, zone).replace(tzinfo=None, fold=0)

    def moment(local):
        return local.replace(tzinfo=zone).astimezone(UTC)

    new_starts = moment(wall(starts) + timedelta(days=days))
    return new_starts, moment(wall(new_starts) + (wall(ends) - wall(starts)))


def _closed(closures, day) -> bool:
    try:
        return closures.is_closed(day)
    except Exception:  # noqa: BLE001 — каникулы не должны ронять повтор акции
        logger.exception("closure check failed for %s", day)
        return False


def _spawn_recurrence(promo, now):
    """Создать запланированного наследника завершившейся повторяющейся акции.

    recurrence уходит к наследнику, у родителя гасится → цепочка одиночная. Кандидат
    `promo` прочитан без блокировки: под транзакцией строка родителя перечитывается
    `FOR UPDATE SKIP LOCKED` с тем же `recurrence` (ревью БД M6b2 MEDIUM-1) — занята другим
    проходом beat или повтор уже погашен → None, второго наследника нет.
    """
    # FB-33 M6b2 (ревью DR-M4): наследник, его структура и погашение повтора — одной
    # транзакцией: сбой посередине не оставляет наследника при живом `recurrence` родителя
    # (иначе следующий тик дал бы второго)
    with transaction.atomic():
        # порядок блокировок писателя структуры (`object_structure`: Tenant → объект) —
        # строку арендатора первой, иначе `write_system` клона брал бы её после строки
        # акции (инверсия с правкой страницы в кабинете)
        config = _lock_site_config()
        locked = (
            Promotion.objects.select_for_update(skip_locked=True)
            .filter(pk=promo.pk, status="ended", recurrence=promo.recurrence)
            .first()
        )
        if locked is None:
            return None
        new_starts, new_ends = _next_window(
            locked.starts_at, locked.ends_at, locked.recurrence, now, rules=locked.target_rules
        )
        heir = Promotion(
            status="draft",
            starts_at=new_starts,
            ends_at=new_ends,
            recurrence=locked.recurrence,
            # ревью GA-8: JSON-поля — копией, наследник не делит словари с родителем
            **{f: copy.deepcopy(getattr(locked, f)) for f in _RECUR_CLONE_FIELDS},
        )
        heir.save()
        PromotionSM().apply(heir, "scheduled")
        _clone_structure(locked, heir, config)

        locked.recurrence = Promotion.NO_RECUR
        locked.save(update_fields=["recurrence", "updated_at"])
    return heir


def _lock_site_config() -> dict:
    """Строка арендатора соединения под `FOR UPDATE` — `site_config` свежим чтением (не
    объект Tenant начала прохода). Арендатора без строки (public) — `{}` без блокировки."""
    from django.db import connection

    from apps.tenants.models import Tenant

    pk = getattr(getattr(connection, "tenant", None), "pk", None)
    if pk is None:
        return {}
    row = Tenant.objects.select_for_update().filter(pk=pk).values_list("site_config", flat=True)
    return row.first() or {}


def _clone_structure(promo, heir, config) -> None:
    """FB-33 M6b2 (§7.6): своя структура страницы акции — копией в поле наследника
    (`object_structure.clone` → `write_system(caller="clone")`), хостов в настройках не
    создаёт (Л8). Тот же путь, что у повтора серии (`prepare_clone`): своя копия — копией
    без маркеров переноса; родитель `{}` со старыми отличиями — кандидатом (по `config`,
    прочитанному под блокировкой арендатора); иначе наследник «наследует» (`{"v": 1}`).
    Отказ проверки копии (сайт исчез, копия не проходит проверку) — наследник остаётся
    с тем, с чем родился (`structure_born` → `{"v": 1}`, «наследует», не `{}`: старое
    хранилище он не читает), `logger.error` с id акции."""
    from django.db import connection

    from apps.core import object_structure
    from apps.core.aufbau_draft import DraftConflict
    from apps.core.site_schema import SchemaError

    try:
        object_structure.clone(config, "promo", promo, heir)
    except (SchemaError, DraftConflict) as exc:
        logger.error(
            "roll_recurring: structure not cloned from promo %s to heir %s in %s (%s)",
            promo.pk,
            heir.pk,
            getattr(getattr(connection, "tenant", None), "schema_name", ""),
            exc,
        )


def roll_due_recurring(now=None) -> int:
    """Размножить завершившиеся повторяющиеся акции (в текущей схеме).

    Кандидат — status=ended с заданным recurrence и полным окном. Наследник
    встаёт scheduled на следующее окно; у родителя recurrence гасится, поэтому
    одна акция даёт ровно одного наследника. Возвращает число наследников.
    """
    now = now or timezone.now()
    due = Promotion.objects.filter(
        status="ended",
        recurrence__in=[Promotion.DAILY, Promotion.WEEKLY],
        starts_at__isnull=False,
        ends_at__isnull=False,
    )
    spawned = 0
    for promo in due:
        try:
            heir = _spawn_recurrence(promo, now)
        except Exception:  # noqa: BLE001 — одна акция не останавливает остальные (DR-M4)
            logger.exception("roll_recurring: promo %s not spawned", promo.pk)
            continue
        if heir is not None:
            spawned += 1
    return spawned


@idempotent_task()
def roll_recurring_promotions():
    """Beat: авто-повтор завершившихся акций по всем схемам арендаторов."""
    now = timezone.now()
    total = 0
    for schema in _iter_tenant_schemas():
        with tenant_iter.isolated(schema, "roll_recurring_promotions"):
            total += roll_due_recurring(now)
    return {"spawned": total}


# KA-H11: виды сделок, держащих клиента. Ключ = kind реестра статусов; значение —
# (модель «app.Model», related_name на Customer). «Открыта» = роль intake/active.
_PURGE_DEAL_KINDS = {
    "reservation": ("promotions.Reservation", "reservations"),
    "stay": ("stays.StayBooking", "stays"),
    "order": ("orders.Order", "orders"),
    "booking": ("booking.Booking", "bookings"),
    "job": ("jobs.Job", "jobs"),
    "ticket": ("events.Ticket", "event_tickets"),
}


# Брошенная «новая» сделка (неоплаченная корзина, неподтверждённая заявка) без
# движения дольше этого срока клиента больше не держит — иначе обезличивание
# могло не наступить никогда (ревью KA-H11).
INTAKE_STALE_DAYS = 180


def _open_statuses(
    kind: str, tenant=None, role: str = "", holds_capacity: bool | None = None
) -> tuple[str, ...]:
    """Коды «сделка ещё идёт» роли `role` (intake / active; пусто — обе), встроенные ∪
    свои статусы владельца.

    Не `active_statuses_for`: та про ёмкость — у заказа «ready» и сметы «quoted»
    места не держат, но сделка живая."""
    from apps.core import status_registry

    roles = (role,) if role else ("intake", "active")
    return tuple(
        code
        for code, d in status_registry.all_descriptors(kind, tenant).items()
        if d.role in roles and (holds_capacity is None or d.blocks_capacity == holds_capacity)
    )


def live_offer_q(now=None):
    """Q «предложение живое» (для Offer): открыто и не истекло — с истёкшим сроком
    (`is_expired`) клиента не держит. Одно правило для `open_deal_q` и предложений без FK
    при стирании по Art. 17 (FB-33 D4)."""
    from django.db.models import Q

    now = now or timezone.now()
    return Q(status="open") & (
        Q(valid_until__isnull=True) | Q(valid_until__gte=timezone.localdate(now))
    )


def open_deal_q(tenant=None, now=None):
    """Q «у клиента есть живая сделка» (для Customer). Общая точка автоочистки и
    запроса владельца по Art. 17 (KA-12 E6.1): открытый заказ/запись/заявка/билет/
    бронь/резерв, открытое предложение, абонемент с остатком, неоплаченный счёт."""
    from django.apps import apps as django_apps
    from django.db.models import Exists, F, OuterRef, Q

    from apps.booking.models import Pass
    from apps.finance.models import Invoice
    from apps.orders.models import Offer

    now = now or timezone.now()
    open_deal = Q()
    for kind, (label, _related) in _PURGE_DEAL_KINDS.items():
        model = django_apps.get_model(label)
        deals = model.objects.filter(customer=OuterRef("pk"))
        # active — всегда; intake, держащий место (pending-бронь/-резерв), — тоже;
        # intake без места (корзина «new», заявка) — только пока не заброшен.
        held = _open_statuses(kind, tenant, "active") + _open_statuses(
            kind, tenant, "intake", holds_capacity=True
        )
        open_deal |= Q(Exists(deals.filter(status__in=held)))
        open_deal |= Q(
            Exists(
                deals.filter(
                    status__in=_open_statuses(kind, tenant, "intake", holds_capacity=False),
                    updated_at__gte=now - timedelta(days=INTAKE_STALE_DAYS),
                )
            )
        )
    open_deal |= Q(Exists(Offer.objects.filter(live_offer_q(now), customer=OuterRef("pk"))))
    open_deal |= Q(
        Exists(
            Invoice.objects.filter(
                customer=OuterRef("pk"),
                status=Invoice.STATUS_ISSUED,
                kind=Invoice.KIND_INVOICE,
            )
        )
    )
    open_deal |= Q(
        Exists(
            Pass.objects.filter(
                customer=OuterRef("pk"),
                is_active=True,
                credits_used__lt=F("credits_total"),
            ).filter(Q(valid_until__isnull=True) | Q(valid_until__gte=timezone.localdate(now)))
        )
    )
    return open_deal


def purge_due_customers(now=None, tenant=None) -> int:
    """DSGVO: обезличить контакты клиентов без живых сделок (в текущей схеме).

    Кандидат — клиент с резервом или бронью номера (набор НЕ расширяем: клиенты
    только с заказами/счетами — отдельное решение GoBD vs Art. 17). Его не трогаем,
    пока открыта ЛЮБАЯ сделка (заказ, запись, заявка, билет, бронь, резерв,
    открытое предложение, абонемент с остатком, выставленный неоплаченный счёт), и
    пока последняя активность по любой из них моложе RESERVATION_PII_RETENTION_DAYS
    (KA-H11: раньше учитывались только резервы и брони номеров — клиента с живым
    заказом обезличивало посреди сделки). Строка Customer остаётся (статистика,
    счета держат свой снимок получателя), PII затирается.
    """
    from django.apps import apps as django_apps
    from django.db.models import DateTimeField, Exists, OuterRef, Q, Subquery
    from django.db.models.functions import Greatest

    from apps.orders.models import Offer
    from apps.stays.models import StayBooking

    now = now or timezone.now()
    cutoff = now - timedelta(days=settings.RESERVATION_PII_RETENTION_DAYS)

    def latest(model):
        return Subquery(
            model.objects.filter(customer=OuterRef("pk"))
            .order_by("-updated_at")
            .values("updated_at")[:1],
            output_field=DateTimeField(),
        )

    open_deal = open_deal_q(tenant, now)
    activity = [
        latest(django_apps.get_model(label)) for label, _related in _PURGE_DEAL_KINDS.values()
    ]
    activity.append(latest(Offer))

    candidate = Q(Exists(Reservation.objects.filter(customer=OuterRef("pk")))) | Q(
        Exists(StayBooking.objects.filter(customer=OuterRef("pk")))
    )

    stale = (
        Customer.objects.filter(candidate)
        .exclude(open_deal)
        # PostgreSQL GREATEST игнорирует NULL → «нет таких сделок» не мешает.
        .annotate(last_activity=Greatest(*activity))
        .filter(last_activity__isnull=False, last_activity__lt=cutoff)
        # уже обезличенные не трогаем повторно
        .exclude(name=_ANONYMIZED_NAME, email="", phone="", note="")
    )

    count = 0
    for customer in stale:
        customer.name = _ANONYMIZED_NAME
        customer.email = ""
        customer.phone = ""
        customer.note = ""
        customer.birthday = None  # PMS-B2: дата рождения — PII, чистим вместе
        customer.save(update_fields=["name", "email", "phone", "note", "birthday", "updated_at"])
        count += 1
    return count


@idempotent_task()
def purge_reservation_pii():
    """Beat: DSGVO-обезличивание старых контактов во всех схемах арендаторов."""
    total = 0
    now = timezone.now()
    # KA-H11: настоящий тенант — свои статусы владельца учитываются (schema_context
    # даёт FakeTenant без site_config).
    for tenant in get_tenant_model().objects.exclude(schema_name="public"):
        try:
            with tenant_context(tenant):
                total += purge_due_customers(now, tenant=tenant)
                purge_daily_views(now)
        except Exception:  # noqa: BLE001 — сломанная схема не останавливает остальных
            logger.exception("purge_reservation_pii: tenant %s failed", tenant.schema_name)
    return {"purged": total}


# Г4-1: дневные просмотры нужны недельному дайджесту; держим с запасом (год+).
DAILY_VIEWS_RETENTION_DAYS = 400


def purge_daily_views(now=None) -> int:
    """Удалить дневные просмотры акций старше срока (текущая схема)."""
    from .models import PromotionDailyView

    now = now or timezone.now()
    cutoff = timezone.localdate(now) - timedelta(days=DAILY_VIEWS_RETENTION_DAYS)
    deleted, _ = PromotionDailyView.objects.filter(day__lt=cutoff).delete()
    return deleted


def send_due_winback_coupons(now=None, base_url=None) -> int:
    """B4.4: авто-win-back в текущей схеме. По активным auto_winback-кампаниям
    выдать новый персональный код клиентам сегмента «не покупал N дней», НЕ
    получавшим код этой кампании в окне N дней (иначе слало бы каждый день).
    Только opt-in: сегмент строится поверх consented_customers()."""
    from .models import CouponCampaign
    from .newsletter import segment_customers, send_coupon_campaign

    now = now or timezone.now()
    total = 0
    for campaign in CouponCampaign.objects.filter(
        kind=CouponCampaign.KIND_AUTO_WINBACK, status=CouponCampaign.STATUS_ACTIVE
    ):
        days = campaign.inactive_days or 60
        recent_ids = campaign.vouchers.filter(
            created_at__gte=now - timedelta(days=days), customer__isnull=False
        ).values_list("customer_id", flat=True)
        # PMS-аудит 2026-07-27: exclude ДО top_ltv-слайса (иначе TypeError).
        customers = list(
            segment_customers(
                tag=campaign.tag,
                inactive_days=days,
                top_ltv=campaign.top_ltv,
                exclude_ids=list(recent_ids),
                topic=campaign.topic,
            )
        )
        if not customers:
            continue
        if base_url is None:
            from django.db import connection

            from .notifications import _base_url

            base_url = _base_url(connection.schema_name)
        total += send_coupon_campaign(campaign, base_url=base_url, customers=customers)
    return total


@idempotent_task()
def send_winback_coupons():
    """Beat (раз в сутки): авто-win-back купоны по всем схемам арендаторов."""
    total = 0
    now = timezone.now()
    for schema in _iter_tenant_schemas():
        with tenant_iter.isolated(schema, "send_winback_coupons"):
            total += send_due_winback_coupons(now)
    return {"sent": total}


def send_due_birthday_coupons(today=None, base_url=None) -> int:
    """PMS-B2: «Geburtstagsgruß» в текущей схеме — персональный код именинникам.

    По активным birthday-кампаниям: получатели = consented_customers()
    [+tag кампании] с днём рождения СЕГОДНЯ (29.02 в невисокосный год
    празднуем 28.02). Годовой дедуп окном 300 дней (< 365 повторов не даёт,
    устойчив к сдвигам прогона). UWG §7 — по построению сегмента."""
    import calendar

    from .models import CouponCampaign
    from .newsletter import segment_customers, send_coupon_campaign

    today = today or timezone.localdate()
    day_pairs = [(today.month, today.day)]
    if today.month == 2 and today.day == 28 and not calendar.isleap(today.year):
        day_pairs.append((2, 29))
    total = 0
    for campaign in CouponCampaign.objects.filter(
        kind=CouponCampaign.KIND_BIRTHDAY, status=CouponCampaign.STATUS_ACTIVE
    ):
        recent_ids = campaign.vouchers.filter(
            created_at__gte=timezone.now() - timedelta(days=300), customer__isnull=False
        ).values_list("customer_id", flat=True)
        base = segment_customers(
            tag=campaign.tag, exclude_ids=list(recent_ids), topic=campaign.topic
        )
        from django.db.models import Q

        cond = Q()
        for month, day in day_pairs:
            cond |= Q(birthday__month=month, birthday__day=day)
        customers = list(base.filter(cond))
        if not customers:
            continue
        if base_url is None:
            from django.db import connection

            from .notifications import _base_url

            base_url = _base_url(connection.schema_name)
        total += send_coupon_campaign(campaign, base_url=base_url, customers=customers)
    return total


@idempotent_task()
def send_birthday_coupons():
    """Beat (раз в сутки): поздравления именинников по всем схемам арендаторов."""
    total = 0
    for schema in _iter_tenant_schemas():
        with tenant_iter.isolated(schema, "send_birthday_coupons"):
            total += send_due_birthday_coupons()
    return {"sent": total}


# PMS-B (остаток CRM-волны): авто-тег постоянного клиента. Порог — честные
# 3+ покупки; источник — RevenueEntry (generic-деньги всех движков, как LTV).
STAMMKUNDE_TAG = "stammkunde"
STAMMKUNDE_MIN_PURCHASES = 3


def tag_regular_customers() -> int:
    """Добавить «stammkunde» клиентам с ≥3 покупками (текущая схема).

    Только ДОБАВЛЯЕМ этот один тег: остальные теги владельца не трогаем и
    ничего не удаляем. Тег поддерживается автоматикой: снятый вручную
    вернётся следующим прогоном, пока клиент проходит порог (тег отражает
    факт «постоянный», а не мнение). Питает сегменты кампаний B4."""
    from django.db.models import Count

    from apps.finance.models import RevenueEntry

    ids = list(
        RevenueEntry.objects.filter(customer__isnull=False)
        .values("customer")
        .annotate(n=Count("id"))
        .filter(n__gte=STAMMKUNDE_MIN_PURCHASES)
        .values_list("customer", flat=True)
    )
    tagged = 0
    for customer in Customer.objects.filter(pk__in=ids):
        tags = list(customer.tags or [])
        if STAMMKUNDE_TAG in tags:
            continue
        tags.append(STAMMKUNDE_TAG)
        customer.tags = tags
        customer.save(update_fields=["tags", "updated_at"])
        tagged += 1
    return tagged


@idempotent_task()
def auto_tag_customers():
    """Beat (раз в сутки): авто-теги клиентов по всем схемам арендаторов."""
    total = 0
    for schema in _iter_tenant_schemas():
        with tenant_iter.isolated(schema, "auto_tag_customers"):
            total += tag_regular_customers()
    return {"tagged": total}


@idempotent_task()
def ai_photo_draft(*, schema: str, user_pk, job: str) -> None:
    """Д1 (T-8.10a): черновик акции из фото — вне веб-воркера (план §3.3)."""
    from . import ai_draft

    ai_draft.run_job(schema=schema, user_pk=user_pk, job=job)


@idempotent_task()
def ai_text_check(*, schema: str, user_pk, job: str) -> None:
    """D2a-3 (T-8.10e): ИИ-проверка текста акции — вне веб-воркера."""
    from . import ai_text_check as atc

    atc.run_job(schema=schema, user_pk=user_pk, job=job)


# T-8.10b: сообщение владельца в Telegram → черновик акции. Дедуп по update_id
# (Telegram повторяет доставку при медленном ответе); замок — сутки.
@idempotent_task(lock_timeout=86400)
def telegram_owner_message(*, schema, update, bot_kind="tenant"):
    from . import telegram_promo

    return {"result": telegram_promo.handle_owner_message(schema, update, bot_kind)}


@idempotent_task(lock_timeout=86400)
def telegram_owner_confirm(*, schema, chat, token, message_id, language_code="", bot_kind="tenant"):
    """T-8.10b: ✅ под превью в Telegram (скачивание фото + публикация) вне вебхука."""
    from . import telegram_promo

    return {
        "result": telegram_promo.handle_confirm(
            schema, chat, token, message_id, language_code, bot_kind
        )
    }

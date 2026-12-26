"""Celery: доставка уведомлений (per-tenant, идемпотентно).

Гарантия от повторной отправки — проверка status == pending перед доставкой
(unique dedupe_key уже отсёк дубль строки; Redis-lock задачи — оптимизация).
Чистая логика — deliver() в текущей схеме, её и тестируем.
"""

import logging

from django.utils import timezone
from django_tenants.utils import schema_context

from apps.core.jobs import idempotent_task

from . import adapters
from .state_machine import FAILED, PENDING, SENT, NotificationSM

logger = logging.getLogger(__name__)


#: FB-33 D5: содержимое стёрто (ретеншн или Art. 17) до доставки — пустым не отправляем.
ERASED = "content-erased"


def deliver(notification_id) -> str:
    """Доставить pending-уведомление (в текущей схеме). Повтор — skip."""
    from .models import Notification

    notification = Notification.objects.filter(id=notification_id).first()
    if notification is None:
        return "missing"
    if notification.status != PENDING:
        return "skip"

    sm = NotificationSM()
    if not notification.payload:
        # FB-33 D5: `notify` всегда пишет тело — пустое значит «стёрто»; письмо без
        # содержимого клиенту или владельцу хуже, чем не отправленное.
        logger.info("notification %s: content erased before delivery", notification.id)
        notification.last_error = ERASED
        notification.save(update_fields=["last_error", "updated_at"])
        sm.apply(notification, FAILED)
        return ERASED
    notification.attempts += 1
    try:
        adapters.send(notification)
    except Exception as exc:  # noqa: BLE001 — ошибку доставки фиксируем в last_error
        # SEC-A1: текст ошибки Telegram/почты может нести токен бота в URL — маскируем.
        from apps.telegram.services import scrub

        notification.last_error = scrub(str(exc))[:500]
        notification.save(update_fields=["attempts", "last_error", "updated_at"])
        sm.apply(notification, FAILED)
        return "failed"

    notification.sent_at = timezone.now()
    notification.last_error = ""
    notification.save(update_fields=["attempts", "sent_at", "last_error", "updated_at"])
    sm.apply(notification, SENT)
    return "sent"


@idempotent_task()
def send_notification(*, tenant_schema, notification_id):
    with schema_context(tenant_schema):
        return {"result": deliver(notification_id)}


#: SEC (ревью аудита, SM8): сколько раз пробуем доставить уведомление всего.
MAX_ATTEMPTS = 3
#: Повторяем только сбои последних суток.
RETRY_WINDOW = __import__("datetime").timedelta(hours=24)
#: Ошибки, которые повтором не лечатся (чат заблокировал бота, адрес не существует).
_PERMANENT_MARKERS = ("(403)", "(400)", "blocked", "Invalid email", ERASED)


def retry_failed(*, now=None, limit=200) -> int:
    """Вернуть в очередь упавшие уведомления текущей схемы (экспоненциальная пауза:
    10 мин, 20 мин). Раньше FAILED было окончательным — сбой Resend или Telegram на
    минуту терял письмо клиенту навсегда. Постоянные ошибки не повторяем."""
    from datetime import timedelta

    from django.db.models import Q

    from .models import Notification
    from .services import ENQUEUE_FAILED

    now = now or timezone.now()
    requeued = 0
    _fail_orphans(now)
    # Ревью волны 2: только свежие сбои (сутки) — после деплоя не рассылаем старые
    # напоминания/подтверждения; постоянные ошибки и пауза — в запросе, чтобы они не
    # занимали лимит выборки.
    permanent = Q()
    for marker in _PERMANENT_MARKERS:
        permanent |= Q(last_error__contains=marker)
    rows = (
        Notification.objects.filter(
            status=FAILED,
            attempts__lt=MAX_ATTEMPTS,
            updated_at__gte=now - RETRY_WINDOW,
            updated_at__lte=now - timedelta(minutes=10),
        )
        .exclude(permanent)
        # FB-33 25b: строку, чью доставку не удалось поставить, повторяем только в окне от
        # СОЗДАНИЯ — пометка свежая (сирота, повторный notify), а письмо давнее.
        .exclude(last_error=ENQUEUE_FAILED, created_at__lt=now - RETRY_WINDOW)
        .order_by("updated_at")[:limit]
    )
    for n in rows:
        if n.updated_at > now - timedelta(minutes=10 * (2 ** max(n.attempts - 1, 0))):
            continue
        if _requeue_row(n):
            requeued += 1
    _report_stuck(now)
    return requeued


def gave_up(n, now=None) -> bool:
    """FB-33 34b4: сама эта строка уже не уйдёт — `retry_failed` её больше не возьмёт: попытки или
    сутки вышли, отказ постоянный. 34-BR: и `pending`, чья доставка пропала (процесс убит)."""
    now = now or timezone.now()
    if n.status == PENDING:
        return n.sent_at is None and n.updated_at < now - STUCK_AFTER
    return n.status == FAILED and (
        n.attempts >= MAX_ATTEMPTS
        or n.updated_at < now - RETRY_WINDOW
        or any(marker in n.last_error for marker in _PERMANENT_MARKERS)
    )


def requeue_given_up(dedupe_key: str, *, recipient: str, subject: str, body: str) -> bool:
    """FB-33 34b4: важное письмо (закрытие сайта), от которого обычный повтор уже отказался, — ещё
    одна попытка той же строкой. Зовёт задача события, пока оно в силе (раз в сутки).

    34-BR: с нынешними адресом и текстом — опечатку в адресе могли исправить, день в письме сдвинулся."""
    from django.db import connection, transaction

    from .models import Notification

    with transaction.atomic():
        row = Notification.objects.select_for_update().filter(dedupe_key=dedupe_key).first()
        if row is None or not gave_up(row):
            return False
        logger.error(
            "notification %s (%s) not delivered after %s attempts in schema %s — trying again",
            row.pk,
            row.type,
            row.attempts,
            connection.schema_name,
        )
        if row.status == PENDING:
            NotificationSM().apply(row, FAILED)
        row.recipient, row.subject = recipient, subject
        row.payload = {**row.payload, "body": body}
        row.save(update_fields=["recipient", "subject", "payload", "updated_at"])
        return _requeue_row(row)


def _requeue_row(n) -> bool:
    """Вернуть упавшую строку в очередь → поставлена ли доставка.

    FB-33 D1 (ревью): решение — по строке В БД под блокировкой. Объект прохода мог устареть
    (параллельный проход или повторный `notify` уже вернули строку в очередь), а `apply` в тот
    же статус — тихий no-op: без перечитывания ставилась вторая задача с другим ключом."""
    from django.db import connection, transaction

    from . import services
    from .models import Notification
    from .services import ENQUEUE_FAILED

    with transaction.atomic():
        row = Notification.objects.select_for_update().filter(pk=n.pk).first()
        if row is None or row.status != FAILED:
            return False
        if row.last_error == ENQUEUE_FAILED:
            # FB-33 25b (ревью): поставленная строка — без пометки (иначе «сирота» для
            # `_fail_orphans`); новый сбой постановки пометит её снова
            row.last_error = ""
            row.save(update_fields=["last_error", "updated_at"])
        NotificationSM().apply(row, PENDING)
        nid, attempt, schema = str(row.id), row.attempts, connection.schema_name
        # Брокер снова недоступен — строка возвращается в FAILED (а не остаётся pending
        # навсегда), проход идёт дальше (`services._enqueue`). FB-33 25b: исход постановки —
        # в счётчик прохода (в beat колбэк выполняется сразу на выходе из `atomic`; внутри
        # чужой транзакции исхода ещё нет — считаем поставленной).
        outcome = {}
        transaction.on_commit(
            lambda: outcome.setdefault(
                "ok", services._enqueue(nid, schema, f"send:{nid}:retry{attempt}")
            )
        )
    return outcome.get("ok", True)


def _fail_orphans(now) -> None:
    """FB-33 25b: сироты «pending + enqueue-failed» (пометка записана, статус — нет: строки
    до D1, где это шло двумя шагами) → FAILED штатным переходом. Дальше их ведёт обычный
    повтор с окном от создания строки; давние не досылаются."""
    from django.db import transaction

    from .models import Notification
    from .services import ENQUEUE_FAILED

    # Ревью: только давно не тронутые — свежая строка может ждать воркер в очереди
    orphans = Notification.objects.filter(
        status=PENDING, last_error=ENQUEUE_FAILED, updated_at__lt=now - STUCK_AFTER
    ).values_list("pk", flat=True)[:ORPHAN_BATCH]
    for pk in list(orphans):
        try:
            with transaction.atomic():
                row = (
                    Notification.objects.select_for_update()
                    .filter(
                        pk=pk,
                        status=PENDING,
                        last_error=ENQUEUE_FAILED,
                        updated_at__lt=now - STUCK_AFTER,
                    )
                    .first()
                )
                if row is not None:
                    NotificationSM().apply(row, FAILED)
        except Exception as exc:  # noqa: BLE001 — одна строка не роняет проход
            # без трейсбэка: в модуле не пишем текст исключений (токен бота, SEC-A)
            logger.warning(
                "orphan notification %s not moved to failed (%s)", pk, type(exc).__name__
            )


#: FB-33 25b: сирот «pending + enqueue-failed» за один проход.
ORPHAN_BATCH = 200

#: FB-33 D1: pending дольше этого срока — доставка не была поставлена (старый сбой).
STUCK_AFTER = __import__("datetime").timedelta(minutes=15)


def _report_stuck(now) -> None:
    """Зависшие pending текущей схемы — одной строкой лога на проход. Не досылаем: после
    сбоя или деплоя старые подтверждения и напоминания клиенту не нужны; видно только
    за окно повтора, чтобы давняя строка не шумела вечно."""
    from django.db import connection

    from .models import Notification

    stuck = Notification.objects.filter(
        status=PENDING, updated_at__lt=now - STUCK_AFTER, updated_at__gte=now - RETRY_WINDOW
    ).count()
    if stuck:
        logger.warning(
            "%s notification(s) stuck in pending for over %s min in schema %s (not re-sent)",
            stuck,
            int(STUCK_AFTER.total_seconds() // 60),
            connection.schema_name,
        )
    # FB-33 25b: старые pending за окном повтора (доставка так и не поставлена — строки до
    # D1) — тоже счётчиком, без досылки; до срока хранения содержимого (`purge_payloads`).
    old = Notification.objects.filter(
        status=PENDING,
        updated_at__lt=now - RETRY_WINDOW,
        created_at__gte=now - PAYLOAD_RETENTION,
    ).count()
    if old:
        logger.warning(
            "%s old pending notification(s) older than %s h in schema %s (never sent, not re-sent)",
            old,
            int(RETRY_WINDOW.total_seconds() // 3600),
            connection.schema_name,
        )


@idempotent_task()
def retry_failed_notifications():
    """Beat: повтор упавших уведомлений во всех схемах (каждая — своя попытка: сбой
    одной схемы не останавливает остальные)."""
    import logging

    from django_tenants.utils import get_tenant_model

    log = logging.getLogger(__name__)
    total = 0
    for schema in (
        get_tenant_model()
        .objects.exclude(schema_name="public")
        .values_list("schema_name", flat=True)
    ):
        try:
            with schema_context(schema):
                total += retry_failed()
        except Exception:  # noqa: BLE001
            log.exception("notification retry failed for schema %s", schema)
    return {"requeued": total}


#: SEC-G7: тела писем/сообщений и вложения (PDF счетов) храним 30 дней после отправки.
#: FB-33 27i (ответ владельца 6): адресат (`recipient`) — тот же срок.
PAYLOAD_RETENTION = __import__("datetime").timedelta(days=30)
#: FB-33 27i: строк за один UPDATE — первый прогон после 27i стирает адрес всей истории.
PURGE_BATCH = 1000


def purge_payloads(*, now=None) -> int:
    """SEC-G7 (аудит 2026-11-01): стереть содержимое (тело, вложения) отправленных и
    окончательно упавших уведомлений старше срока — строка остаётся для статистики и
    дедупа (dedupe_key), персональные данные письма — нет.

    FB-33 D5: и тема (имя клиента), и текст ошибки (адрес) — как обещает карта DSGVO; и
    `pending` старше срока — доставка ставится сразу при записи (`on_commit`),
    повтор берёт только FAILED за сутки (`RETRY_WINDOW`): такую строку уже никто не отправит.

    FB-33 27i (T-8.10h H-6): и адресат — в том числе у строк, очищенных раньше (тело уже
    пусто, адрес остался). Пачками по `PURGE_BATCH`: очищенная строка из выборки уходит,
    поэтому цикл конечен."""
    from .models import Notification

    cutoff = (now or timezone.now()) - PAYLOAD_RETENTION
    todo = Notification.objects.filter(
        status__in=[SENT, FAILED, PENDING], updated_at__lt=cutoff
    ).exclude(payload={}, subject="", last_error="", recipient="")
    total = 0
    last = None
    while True:
        # ревью 27-C: от последнего pk — пачка не сканирует заново уже пройденное
        page = todo if last is None else todo.filter(pk__gt=last)
        batch = list(page.order_by("pk").values_list("pk", flat=True)[:PURGE_BATCH])
        if not batch:
            return total
        last = batch[-1]
        total += Notification.objects.filter(pk__in=batch).update(
            payload={}, subject="", last_error="", recipient=""
        )


@idempotent_task()
def purge_notification_payloads():
    import logging

    from django_tenants.utils import get_tenant_model

    log = logging.getLogger(__name__)
    total = 0
    for schema in (
        get_tenant_model()
        .objects.exclude(schema_name="public")
        .values_list("schema_name", flat=True)
    ):
        try:
            with schema_context(schema):
                total += purge_payloads()
        except Exception:  # noqa: BLE001
            log.exception("notification payload purge failed for schema %s", schema)
    return {"purged": total}

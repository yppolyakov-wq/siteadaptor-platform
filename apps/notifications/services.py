"""Постановка уведомлений: get_or_create по dedupe_key + отправка после коммита.

notify() — единственная точка создания Notification. Повтор того же dedupe_key —
no-op (вернёт None): unique в БД даёт гарантию «одно событие = одно уведомление»
независимо от Redis. Создание строки идёт в текущей транзакции (атомарно с
доменным событием), enqueue отправки — после коммита.

FB-33 D1: постановка в очередь не удалась (брокер недоступен) — строка уходит в FAILED
с пометкой `ENQUEUE_FAILED`: её подбирает обычный повтор (`tasks.retry_failed`), а
повторный `notify` того же события ставит её снова. Вызывающего сбой не роняет.
"""

import logging

from django.db import connection, transaction
from django.utils import timezone
from django_tenants.utils import schema_context

from .models import Notification
from .state_machine import FAILED, PENDING, NotificationSM
from .tasks import RETRY_WINDOW, send_notification

logger = logging.getLogger(__name__)

#: FB-33 D1: `last_error` строки, которую не удалось поставить в очередь (доставки не было).
ENQUEUE_FAILED = "enqueue-failed"


def _enqueue(nid: str, schema: str, dedupe_key: str = "") -> bool:
    """Поставить доставку (зовётся после коммита). Сбой брокера — в лог и пометкой на
    строке, наружу не уходит: событие уже записано, вызывающий (сделка, вебхук, проход
    повтора) не падает. `dedupe_key` — ключ задачи повтора (`tasks.retry_failed`).
    → поставлена ли доставка (FB-33 25b: честный счётчик прохода повтора)."""
    try:
        send_notification.delay(
            dedupe_key=dedupe_key or f"send:{nid}", tenant_schema=schema, notification_id=nid
        )
    except Exception:  # noqa: BLE001 — любой отказ брокера; письмо не теряем молча
        logger.exception("notification %s not enqueued (schema %s)", nid, schema)
        _mark_enqueue_failed(nid, schema)
        return False
    return True


def _mark_enqueue_failed(nid: str, schema: str) -> None:
    try:
        # Коммит мог пройти уже вне схемы события — строку ищем в её схеме. Пометка и
        # статус — одной транзакцией: «pending + enqueue-failed» наполовину не остаётся.
        with schema_context(schema), transaction.atomic():
            notification = (
                Notification.objects.select_for_update().filter(id=nid, status=PENDING).first()
            )
            if notification is None:
                return
            notification.last_error = ENQUEUE_FAILED
            notification.save(update_fields=["last_error", "updated_at"])
            NotificationSM().apply(notification, FAILED)
    except Exception:  # noqa: BLE001 — строка останется pending; видно в логах
        logger.exception(
            "notification %s not marked as %s (schema %s)", nid, ENQUEUE_FAILED, schema
        )


def _requeue_unsent(notification) -> None:
    """Повторный `notify` события, чью доставку не удалось поставить: ставим ту же строку
    снова (вторая не создаётся). Сбой ДОСТАВКИ сюда не относится — его ведёт `retry_failed`.

    Решение — по строке В БД под блокировкой: объект в памяти мог устареть (проход повтора
    уже вернул строку в очередь или доставка упала с постоянной ошибкой), а `apply` в тот же
    статус — тихий no-op. Окно — как у `retry_failed`: старое тело через дни не отправляем."""
    if notification.status != FAILED:
        return
    with transaction.atomic():
        row = Notification.objects.select_for_update().filter(pk=notification.pk).first()
        if row is None or row.status != FAILED or row.last_error != ENQUEUE_FAILED:
            return
        horizon = timezone.now() - RETRY_WINDOW
        # FB-33 25b (ревью): окно — и от создания строки, как у `tasks.retry_failed`: свежая
        # пометка не делает давнее письмо свежим
        if row.updated_at < horizon or row.created_at < horizon:
            return
        # FB-33 25b (ревью): поставленная строка — без пометки, иначе проход повтора принял
        # бы её за сироту (`tasks._fail_orphans`); новый сбой постановки пометит снова
        row.last_error = ""
        row.save(update_fields=["last_error", "updated_at"])
        NotificationSM().apply(row, PENDING)
        schema, nid = connection.schema_name, str(row.id)
        transaction.on_commit(lambda: _enqueue(nid, schema))


def tenant_locale() -> str:
    """Язык БИЗНЕСА = `Tenant.default_locale` текущей схемы (фолбэк «de»).

    I18N-13: письма, чьё тело собирается в Python (а не шаблоном через
    `_render`), обязаны рендериться в локали ПОЛУЧАТЕЛЯ, а не в языке кабинета
    владельца — иначе владелец с русским интерфейсом отправит клиенту русское
    письмо. Использовать как `with translation.override(email_locale()):`.
    """
    try:
        from apps.tenants.models import Tenant

        tenant = Tenant.objects.filter(schema_name=connection.schema_name).first()
        loc = getattr(tenant, "default_locale", "") if tenant else ""
        return loc if isinstance(loc, str) and loc else "de"
    except Exception:  # noqa: BLE001
        return "de"


# Письмо собирается в языке бизнеса — исторический псевдоним для читаемости
# на почтовых колл-сайтах.
email_locale = tenant_locale


def notify(
    *,
    dedupe_key: str,
    type: str,
    recipient: str,
    subject: str = "",
    body: str = "",
    html: str = "",
    headers: dict | None = None,
    channel: str = Notification.EMAIL,
    attachments: list | None = None,
    telegram_bot: str = "",
) -> Notification | None:
    """Создать уведомление (если ещё нет) и поставить доставку. None = дубль.

    SH-23b: `attachments` — список (имя, содержимое-bytes, mime) для писем с
    документом (счёт юрлицу приходит PDF-файлом). Хранится в payload base64,
    потому что доставка идёт отдельной задачей и должна пережить перезапуск.
    """
    payload = {"body": body}
    if telegram_bot:
        # T-8.10h: каким ботом доставлять ("platform"); без ключа — свой бот бизнеса.
        payload["bot"] = telegram_bot
    if html:
        payload["html"] = html
    if headers:
        payload["headers"] = headers
    if attachments:
        import base64

        payload["attachments"] = [
            {
                "name": name,
                "mime": mime,
                "b64": base64.b64encode(content).decode("ascii"),
            }
            for name, content, mime in attachments
        ]

    notification, created = Notification.objects.get_or_create(
        dedupe_key=dedupe_key,
        defaults={
            "type": type,
            "channel": channel,
            "recipient": recipient,
            "subject": subject,
            "payload": payload,
        },
    )
    if not created:
        _requeue_unsent(notification)
        return None

    schema = connection.schema_name
    nid = str(notification.id)
    transaction.on_commit(lambda: _enqueue(nid, schema))
    return notification

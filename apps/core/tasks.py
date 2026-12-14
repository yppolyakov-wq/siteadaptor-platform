"""C1: beat-задача утреннего дайджеста владельцу.

Задача бежит раз в час по всем схемам; шлёт только когда локальный час
тенанта (tenant.timezone) == digest.DIGEST_HOUR. Дедуп — unique dedupe_key
`digest:{schema}:{date}` в Notification: повторные прогоны безвредны.
MVP — email на owner_email; Telegram владельцу — отдельный трек (нет
chat_id владельца, см. roadmap §Отложено).
"""

from zoneinfo import ZoneInfo

from celery import shared_task
from django.utils import timezone

from apps.core import digest, tenant_iter
from apps.core.jobs import idempotent_task


def _iter_tenants():
    return tenant_iter.tenants()


def _is_digest_monday(local_now) -> bool:
    """Г4-2: недельный блок акций — в понедельничном письме."""
    return local_now.weekday() == 0


def send_digest_for_tenant(tenant, force_hour=False) -> bool:
    """Собрать и отправить дайджест ТЕКУЩЕЙ схемы. True = письмо создано."""
    if not tenant.owner_digest_enabled or not tenant.owner_email:
        return False
    try:
        local_now = timezone.now().astimezone(ZoneInfo(tenant.timezone or "Europe/Berlin"))
    except Exception:  # noqa: BLE001 — битая таймзона не валит рассылку
        local_now = timezone.localtime()
    if not force_hour and local_now.hour != digest.DIGEST_HOUR:
        return False
    data = digest.collect_digest(tenant, weekly=_is_digest_monday(local_now))
    if data is None:
        return False  # пустой день — не шумим

    from django.template.loader import render_to_string
    from django.utils import translation

    from apps.notifications.services import notify

    ctx = {"tenant": tenant, "d": data}
    # Г4-2: письмо — на языке бизнеса, а не воркера (правило I18N-13). Тенант уже в
    # руках — берём его язык напрямую, без повторного поиска по схеме.
    locale = getattr(tenant, "default_locale", "") or "de"
    with translation.override(locale):
        subject = render_to_string("emails/owner_digest_subject.txt", ctx).strip()
        body = render_to_string("emails/owner_digest.txt", ctx)
    return (
        notify(
            dedupe_key=f"digest:{tenant.schema_name}:{data['date'].isoformat()}",
            type="owner_digest",
            recipient=tenant.owner_email,
            subject=subject,
            body=body,
        )
        is not None
    )


@shared_task
def expire_payment_holds() -> int:
    """Beat (SH-23d/Р-4): снять удержание с неоплаченных сделок, у которых прошёл
    срок оплаты — иначе «счёт на 14 дней» держал бы место две недели.

    Отмена идёт штатным FSM-путём (ёмкость, склад, лимит акции и письма как при
    обычной отмене); один тенант не валит обход.
    """
    from apps.core import payment_holds

    total = 0
    for tenant in _iter_tenants():
        with tenant_iter.isolated(tenant.schema_name, "expire_payment_holds"):
            total += payment_holds.expire_overdue(tenant)
    return total


@shared_task
def send_owner_digests() -> int:
    """Beat (раз в час): дайджест всем тенантам, у кого сейчас утро."""
    sent = 0
    for tenant in _iter_tenants():
        with tenant_iter.isolated(tenant.schema_name, "send_owner_digests"):
            if send_digest_for_tenant(tenant):
                sent += 1
    return sent


def warn_freshness_for_tenant(tenant) -> bool:
    """Г3: письмо владельцу, если позиции скоро уйдут из каталога города. True = письмо."""
    from django.template.loader import render_to_string
    from django.utils import translation

    from apps.core import freshness
    from apps.notifications.services import notify
    from apps.tenants.services import site_url_for

    if not tenant.owner_email:
        return False
    info = freshness.banner(tenant)
    if not info or not info["soon"]:
        return False  # уже ушедшие видны плашкой; письмо — про то, что ещё можно спасти
    year, week, _day = timezone.localdate().isocalendar()
    ctx = {"tenant": tenant, "f": info, "url": f"{site_url_for(tenant)}/dashboard/"}
    with translation.override(getattr(tenant, "default_locale", "") or "de"):
        subject = render_to_string("emails/city_freshness_subject.txt", ctx).strip()
        body = render_to_string("emails/city_freshness.txt", ctx)
    return (
        notify(
            dedupe_key=f"city-fresh:{tenant.schema_name}:{year}-W{week:02d}",
            type="city_freshness",
            recipient=tenant.owner_email,
            subject=subject,
            body=body,
        )
        is not None
    )


@shared_task
def warn_city_freshness() -> int:
    """Beat (раз в сутки): предупреждения «срок свежести» по всем схемам."""
    sent = 0
    for tenant in _iter_tenants():
        with tenant_iter.isolated(tenant.schema_name, "warn_city_freshness"):
            if warn_freshness_for_tenant(tenant):
                sent += 1
    return sent


# Потолок по времени: разбор PDF/ответ ИИ не держит слот воркера; SoftTimeLimitExceeded —
# Exception, `run_job` запишет «error» и снимет блокировку (AIS-4, ревью безопасности).
@idempotent_task(soft_time_limit=90, time_limit=120)
def offer_photo_lines(*, schema: str, user_pk, job: str) -> None:
    """AIS W4-4: строки шага «Angebot prüfen» из фото меню/прайса — вне веб-воркера."""
    from apps.core import offer_photo

    offer_photo.run_job(schema=schema, user_pk=user_pk, job=job)


@idempotent_task()
def i18n_translate_job(*, schema: str, user_pk, job: str) -> None:
    """AIS-5: перевод пустых полей языка ввода — вне веб-воркера."""
    from apps.core import i18n_translate

    i18n_translate.run_job(schema=schema, user_pk=user_pk, job=job)


@idempotent_task()
def text_draft_job(*, schema: str, user_pk, job: str) -> None:
    """AIS-7: текст из сохранённых фактов — вне веб-воркера."""
    from apps.core import text_draft

    text_draft.run_job(schema=schema, user_pk=user_pk, job=job)


@idempotent_task()
def assistant_answer_job(*, schema: str, user_pk, job: str) -> None:
    """AIS A-2: ИИ-ответ помощника кабинета — вне веб-воркера."""
    from apps.core import assistant_ai

    assistant_ai.run_job(schema=schema, user_pk=user_pk, job=job)


@shared_task
def purge_assistant_history() -> int:
    """AIS A-3d: история помощника — не дольше ASSISTANT_HISTORY_DAYS (90) во всех схемах.
    A-4a: тот же срок у журнала применённых пакетов (AssistantChange)."""
    from apps.core import assistant_actions, assistant_history

    total = 0
    for tenant in _iter_tenants():
        with tenant_iter.isolated(tenant.schema_name, "purge_assistant_history"):
            total += assistant_history.purge()
            total += assistant_actions.purge()
    return total


@idempotent_task()
def retry_customer_mail(*, schema: str, kind: str, deal_id: str, event: str) -> None:
    """§50: отложенный повтор письма-догонялки после оплаты (сбой в вебхуке)."""
    from django_tenants.utils import schema_context

    from apps.core import payment_holds

    with schema_context(schema):
        payment_holds.retry_catch_up(kind, deal_id, event)

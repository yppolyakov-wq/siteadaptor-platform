"""Письма по заявкам/сметам Handwerker (G6 / F3) — через apps.notifications.

Владельцу: новая Anfrage, принятие/отклонение сметы. Клиенту: готовое Angebot со
ссылкой на публичную страницу принятия. Рендер в схеме арендатора, БД-дедуп
`job:{id}:{event}:{role}`. Хелперы — из apps.promotions.notifications.
"""

import logging

from django.db import connection
from django.utils import translation

from apps.notifications.prefs import channel_enabled
from apps.notifications.services import notify
from apps.promotions.notifications import _owner_email, _render, _tenant

logger = logging.getLogger(__name__)


def _review_url(schema) -> str:
    """A7: ссылка на страницу бизнеса в портале агрегатора для отзыва (best-effort).

    Портал/тенант — SHARED (public). Берём активный портал, где бизнес присутствует:
    по business_type (вертикаль) или по городу (city-портал). Нет портала/слага → ''
    (письмо уйдёт без ссылки, как у stays/events)."""
    try:
        from django.db.models import Q
        from django_tenants.utils import schema_context

        from apps.aggregator.models import AggregatorPortal
        from apps.tenants.models import Tenant

        with schema_context("public"):
            t = (
                Tenant.objects.filter(schema_name=schema)
                .only("slug", "business_type", "city")
                .first()
            )
            if t is None or not t.slug:
                return ""
            portal = (
                AggregatorPortal.objects.filter(is_active=True)
                .filter(Q(business_type=t.business_type) | Q(city__iexact=t.city))
                .order_by("business_type")
                .first()
            )
            if portal is None:
                return ""
            host, slug = portal.host, t.slug
        return f"https://{host}/unternehmen/{slug}/"
    except Exception:  # noqa: BLE001 — письмо не должно падать из-за ссылки
        return ""


def _owner_answers(job) -> list:
    from apps.core import form_answers

    return form_answers.rows(getattr(job, "custom_answers", None))


#: писем «заявка принята» на один адрес за час: форма открыта всем, адрес вписывает кто угодно
RECEIVED_LIMIT = 3
RECEIVED_WINDOW = 3600
#: то же по всем бизнесам платформы (адрес отправки у них общий) и писем одного бизнеса всем
RECEIVED_LIMIT_PLATFORM = 6
RECEIVED_LIMIT_SITE = 100
#: ответы, которые клиент выбирал, а не писал: чужого текста в письме быть не должно
_CLOSED_ANSWERS = ("choice", "bool", "date", "number")


def _closed_answers(job) -> list:
    from apps.core import form_answers

    stored = job.custom_answers if isinstance(job.custom_answers, dict) else {}
    chosen = {
        key: item
        for key, item in stored.items()
        if isinstance(item, dict)
        and item.get("type") in _CLOSED_ANSWERS
        and not item.get("stale")
        and not item.get("inside")
    }
    return form_answers.rows(chosen, inside=False)


def _mailbox(address: str) -> str:
    """Ящик, в который письмо придёт на деле: предел считает ящики, а не написания. Домен — как
    его приведёт почтовый шлюз (полная ширина, мягкий перенос), метка «+…» и точки Gmail долой.
    "" — привести нельзя или имя в кавычках: письма не шлём."""
    import idna

    local, _at, domain = address.rpartition("@")
    try:
        domain = idna.encode(domain, uts46=True).decode("ascii").lower()
    except idna.IDNAError:
        return ""
    local = local.split("+")[0]
    if not local or '"' in local:
        return ""
    if domain in ("gmail.com", "googlemail.com"):
        local, domain = local.replace(".", ""), "gmail.com"
    return f"{local}@{domain}"


def send_received(job) -> bool:
    """FB-34.80.41: клиенту — «заявка принята» со ссылкой на ход работы. True — письмо создано.

    Адрес вписал посетитель, значит письмо может уйти чужому человеку: своего текста посетителя
    (имя, тема, описание, свободные ответы) в нём нет, число писем на адрес ограничено."""
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email
    from django.utils.crypto import salted_hmac

    from apps.core import ratelimit
    from apps.notifications.models import Notification
    from apps.notifications.services import email_locale

    from .state_machine import _status_url

    address = (job.customer.email or "").strip().casefold()
    if not address:
        return False
    try:
        validate_email(address)  # список адресов и «Имя <адрес>» — чужой текст и обход предела
    except ValidationError:
        logger.warning("anfrage: no letter, unusable address (job %s)", job.pk)
        return False
    mailbox = _mailbox(address)
    if not mailbox:
        logger.warning("anfrage: no letter, address has no canonical form (job %s)", job.pk)
        return False
    who = salted_hmac("fb34.s80.received", mailbox).hexdigest()[:40]
    schema = connection.schema_name
    for scope, ident, limit in (
        (f"anfrage_mail:{schema}", who, RECEIVED_LIMIT),
        ("anfrage_mail", who, RECEIVED_LIMIT_PLATFORM),
        ("anfrage_mail_site", schema, RECEIVED_LIMIT_SITE),
    ):
        if ratelimit.hit(scope, ident, limit=limit, window=RECEIVED_WINDOW):
            logger.warning("anfrage: letter limit reached (%s, schema %s)", scope, schema)
            return False
    with translation.override(email_locale()):  # ответы — на языке письма, не посетителя
        answers = _closed_answers(job)
    enqueue_job_email(job, "received", status_url=_status_url(job), extra_ctx={"answers": answers})
    return Notification.objects.filter(
        dedupe_key=f"job:{job.id}:received:customer", status__in=("pending", "sent")
    ).exists()


def enqueue_job_email(
    job,
    event,
    *,
    angebot_url="",
    status_url="",
    protocol=None,
    attachments=None,
    extra_ctx=None,
):
    """event: new/accepted/declined → владельцу; quoted/done → клиенту (со ссылкой).

    A9: `done` уведомляет клиента, что работа выполнена (Repair-Status), со ссылкой
    на публичную страницу статуса (`status_url`). A7: в `done` добавляем запрос отзыва
    (`review_url`, страница бизнеса в портале — best-effort, как post-stay/post-event)."""
    schema = connection.schema_name
    customer = job.customer
    tenant = _tenant(schema)
    ctx = {
        "job": job,
        "customer": customer,
        "tenant": tenant,
        "angebot_url": angebot_url,
        "status_url": status_url,
        "review_url": _review_url(schema) if event in ("done", "ready") else "",
        "protocol": protocol,  # KA-12 A-5: protocol_confirmed → владельцу
        # FB-33 M2i-2: ответы на свои вопросы — только в письме владельцу о новой заявке
        "custom_answers": _owner_answers(job) if event == "new" else [],
    }
    ctx.update(extra_ctx or {})
    if event == "contract" and tenant is not None:
        # KA-12 A-7: тот же текст Belehrung, что был на странице сметы.
        from .withdrawal import text_for

        ctx["withdrawal_text"] = text_for(tenant)

    if event in (
        "received",
        "quoted",
        "done",
        "ready",
        "service_reminder",
        "contract",
        "withdrawn",
    ):  # → клиенту
        # A9: напоминание о TÜV/Service может приходить повторно (на каждую дату),
        # поэтому дедуп включает саму дату — иначе вторая дата не отправится.
        suffix = (
            f":{job.service_due_date.isoformat()}"
            if event == "service_reminder" and job.service_due_date
            else ""
        )
        email_on = channel_enabled(tenant, "customer", "job", event, "email")
        if customer.email and not customer.unsubscribed and email_on:
            subject, body, html = _render(f"job_{event}", ctx)
            notify(
                dedupe_key=f"job:{job.id}:{event}{suffix}:customer",
                type=f"job_{event}",
                recipient=customer.email,
                subject=subject,
                body=body,
                html=html,
                attachments=attachments,  # KA-12 A-7: PDF сметы к подтверждению договора
            )
        # UD4b: Telegram клиенту (раньше Aufträge были email-only) — «Auftrag fertig» и т.п.
        if customer and channel_enabled(tenant, "customer", "job", event, "telegram"):
            from apps.telegram.notify import send_to_customer

            subj_tg, body_tg, _h = _render(f"job_{event}", ctx)
            send_to_customer(
                customer,
                type=f"job_{event}",
                dedupe_key=f"job:{job.id}:{event}{suffix}:tg",
                text=subj_tg or body_tg,
            )
        return

    # new / accepted / declined → владельцу (email + UD4c Telegram-пуш)
    owner = _owner_email(tenant)
    if owner and channel_enabled(tenant, "owner", "job", event, "email"):
        subject, body, html = _render(f"job_{event}", ctx)
        notify(
            dedupe_key=f"job:{job.id}:{event}:owner",
            type=f"job_{event}",
            recipient=owner,
            subject=subject,
            body=body,
            html=html,
        )
    if channel_enabled(tenant, "owner", "job", event, "telegram"):
        from apps.telegram.notify import send_to_owner

        subj_o, body_o, _h = _render(f"job_{event}", ctx)
        send_to_owner(
            tenant,
            type=f"job_{event}",
            dedupe_key=f"job:{job.id}:{event}:owner:tg",
            text=subj_o or body_o,
        )

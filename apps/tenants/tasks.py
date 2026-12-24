"""Фоновый провижининг бизнеса (решение владельца 2026-06-12).

Создание PG-схемы гоняет миграции всех TENANT-приложений (~1 мин и растёт) —
поэтому регистрация отвечает мгновенно, а схему строит Celery. Пользователь
ждёт на странице tenants.views.signup_waiting (автообновление); по готовности
уходит письмо со ссылкой для входа (console-бэкенд до Resend-ключа).
Идемпотентно: повторный запуск для ready-тенанта — no-op, схема создаётся с
check_if_exists.
"""

import logging

from celery import shared_task
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db import transaction
from django_tenants.utils import tenant_context

from apps.core.jobs import idempotent_task

from .models import Tenant

logger = logging.getLogger(__name__)


def _send_ready_email(tenant, email):
    from .services import login_url_for

    login_url = login_url_for(tenant)
    from django.utils import translation
    from django.utils.translation import gettext as _

    from apps.notifications.services import email_locale

    with translation.override(email_locale()):  # I18N-13: локаль получателя
        subject = _("Ihre Website ist bereit — %(name)s") % {"name": tenant.name}
        message = _(
            "Hallo,\n\n"
            "Ihre Website für „%(name)s“ ist fertig eingerichtet!\n\n"
            "Hier anmelden: %(url)s\n"
            "Benutzername: %(email)s\n\n"
            "Viel Erfolg!\nIhr siteadaptor-Team"
        ) % {"name": tenant.name, "url": login_url, "email": email}
    send_mail(
        subject=subject,
        message=message,
        from_email=None,  # DEFAULT_FROM_EMAIL
        recipient_list=[email],
        fail_silently=True,  # письмо — бонус, не условие готовности
    )


def provision(tenant_id, email, password_hash, *, notify=True) -> str:
    """Чистая логика: создать схему + владельца, проставить статус. → статус."""
    tenant = Tenant.objects.get(pk=tenant_id)
    if tenant.provisioning_status == Tenant.PROVISIONING_READY:
        return Tenant.PROVISIONING_READY  # идемпотентный повтор
    try:
        tenant.auto_create_schema = True
        tenant.create_schema(check_if_exists=True, verbosity=0)
        User = get_user_model()
        with tenant_context(tenant):
            if not User.objects.filter(username=email).exists():
                owner = User(username=email, email=email, password=password_hash)
                owner.save()
            # Роль владельца (M6-шов): идемпотентно, переживает повторный провижининг.
            from apps.core.models import Membership

            Membership.objects.get_or_create(
                user=User.objects.get(username=email),
                defaults={"role": Membership.ROLE_OWNER},
            )
        tenant.provisioning_status = Tenant.PROVISIONING_READY
        tenant.save(update_fields=["provisioning_status", "updated_at"])
    except Exception:
        tenant.provisioning_status = Tenant.PROVISIONING_FAILED
        tenant.save(update_fields=["provisioning_status", "updated_at"])
        raise
    if notify:
        _send_ready_email(tenant, email)
    return Tenant.PROVISIONING_READY


@shared_task
def provision_business(tenant_id, email, password_hash):
    return provision(tenant_id, email, password_hash)


def provision_quick_logic(tenant_id, email, promo) -> int | None:
    """T-8.5: схема + владелец без пароля + первая акция → pk акции.

    Идемпотентно: при повторе (ретрай брокера) вторая акция не создаётся — берётся уже
    существующая. Акция строится той же формой, что ассистент T-8.4.
    """
    from django.contrib.auth.hashers import make_password

    tenant = Tenant.objects.get(pk=tenant_id)
    first_run = tenant.provisioning_status != Tenant.PROVISIONING_READY
    provision(tenant_id, email, make_password(None), notify=False)
    tenant.refresh_from_db()
    with tenant_context(tenant):
        from apps.promotions import limits, quick
        from apps.promotions.models import Promotion
        from apps.tenants import onboarding

        promo_obj = Promotion.objects.order_by("created_at").first()
        if promo_obj is None:
            form = quick.QuickPromotionForm(data=promo, tenant=tenant)
            if not form.is_valid():
                # T-8.5e: раньше акция пропадала молча — оставить след (только имена полей:
                # текст ошибок может нести ввод владельца).
                logger.warning(
                    "quick provisioning: promo rejected (%s)", ",".join(sorted(form.errors))
                )
                return None
            promo_obj = form.build()
            images = list(promo.get("images") or [])
            from apps.catalog.images import _register_asset

            try:
                with transaction.atomic():  # 33b2: товар, акция и активация — вместе или никак
                    quick.attach_product(form, promo_obj, images)  # T-8.23d: акция от товара
                    promo_obj.save()
                    # Фото сохранены на публичном хосте, где медиатеки бизнеса нет — вносим
                    # их в неё здесь, в схеме тенанта (CM-4, fail-safe).
                    for ref in images:
                        _register_asset(ref, "products" if promo_obj.product_id else "promotions")
                    try:
                        limits.activate(promo_obj, tenant)
                    except limits.ActivationLimit:
                        pass
            except Exception as exc:
                if not quick.drop_unpublished(promo_obj, images):
                    raise
                # акция записана, ошибка пришла после коммита — владельца вести к ней
                logger.error(
                    "quick provisioning: promo %s, error after commit: %s",
                    promo_obj.pk,
                    type(exc).__name__,
                )
        onboarding.mark_complete(tenant, source="quick")
    if first_run:
        from apps.core import owner_login

        try:
            owner_login.send_confirmation(tenant, email)
        except Exception:  # noqa: BLE001 — письмо не условие готовности; его можно
            pass  # отправить повторно из кабинета («Erneut senden»)
    return promo_obj.pk


@shared_task
def provision_quick(tenant_id, email, promo, telegram=None):
    from django.core.cache import cache

    try:
        pk = provision_quick_logic(tenant_id, email, promo)
    except Exception:
        # Схема готова, а акция не собралась — владелец всё равно входит (в ассистент),
        # страница ожидания не крутится вечно. Схема не готова — она покажет ошибку.
        if Tenant.objects.filter(
            pk=tenant_id, provisioning_status=Tenant.PROVISIONING_READY
        ).exists():
            cache.set(f"quick_promo:{tenant_id}", "none", 24 * 3600)
            # Схема готова, не собралась только акция — привязать чат и попросить прислать
            # акцию ещё раз (как веб ведёт в ассистент), а не «не получилось».
            _telegram_finish(tenant_id, telegram, None, ok=True)
        else:
            _telegram_finish(tenant_id, telegram, None, ok=False)
        raise
    # Страница ожидания ждёт этот ключ; "none" — акцию собрать не удалось, владелец
    # попадает в ассистент и создаёт её там (страница не крутится вечно).
    cache.set(f"quick_promo:{tenant_id}", str(pk) if pk else "none", 24 * 3600)
    _telegram_finish(tenant_id, telegram, pk, ok=True)
    return str(pk) if pk else None


def _telegram_finish(tenant_id, telegram, promo_pk, *, ok: bool) -> None:
    """T-8.10h H-5: регистрация через общий бот — привязать чат и сообщить итог. Сбой бота
    не меняет итог провижининга (только тип ошибки в лог)."""
    if not telegram:
        return
    try:
        from apps.platform_bot import signup

        signup.finish(tenant_id, telegram, promo_pk, ok)
    except Exception as exc:  # noqa: BLE001
        logger.warning("platform bot signup finish failed: %s", type(exc).__name__)


@shared_task
def recheck_pending_custom_domains():
    """Авто-подтверждение кастомных доменов (beat): для каждой PENDING-заявки
    перепроверяем A-запись и активируем при совпадении — владельцу не нужно жать
    «Verify» вручную. CustomDomain — SHARED (public), один проход по всем тенантам.
    Возвращает число активированных доменов."""
    from . import domains
    from .models import CustomDomain

    activated = 0
    for custom in CustomDomain.objects.filter(status=CustomDomain.PENDING):
        if domains.verify(custom):
            activated += 1
    return activated


@shared_task
def refresh_google_ratings():
    """GK-11 (beat): обновить кэш Google-рейтингов. Tenant — SHARED (public),
    один проход без schema_context (прецедент recheck_pending_custom_domains).
    Берём тенантов с place_id и кэшем старше GOOGLE_RATING_REFRESH_DAYS;
    ошибка одного тенанта (сеть/квота/битый id) не роняет проход — кэш просто
    остаётся прежним. Возвращает число обновлённых."""
    from datetime import timedelta

    from django.conf import settings
    from django.db.models import Q
    from django.utils import timezone

    from . import google_places
    from .models import Tenant

    if not google_places.api_key():
        return 0  # ключ не настроен — фича молчит (external-integrations-backlog)

    stale_before = timezone.now() - timedelta(days=settings.GOOGLE_RATING_REFRESH_DAYS)
    tenants = (
        Tenant.objects.exclude(schema_name="public")
        .exclude(google_place_id="")
        .filter(
            Q(google_rating_updated_at__isnull=True) | Q(google_rating_updated_at__lt=stale_before)
        )
    )
    updated = 0
    for tenant in tenants:
        try:
            rating, count = google_places.fetch_rating(tenant.google_place_id)
        except Exception:
            continue  # держим прежний кэш; следующий проход попробует снова
        tenant.google_rating = rating
        tenant.google_rating_count = count
        tenant.google_rating_updated_at = timezone.now()
        tenant.save(
            update_fields=[
                "google_rating",
                "google_rating_count",
                "google_rating_updated_at",
                "updated_at",
            ]
        )
        updated += 1
    return updated


class StorefrontBumpFailed(RuntimeError):
    """FB-33 29c: сброс кэша витрины не прошёл (Redis) — повод для повтора задачи."""


#: FB-33 29c: повторов сброса кэша витрины задачей (экспоненциальная пауза до 10 мин).
STOREFRONT_BUMP_RETRIES = 5


@idempotent_task(
    autoretry_for=(StorefrontBumpFailed,),
    max_retries=STOREFRONT_BUMP_RETRIES,
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
)
def bump_storefront_cache_task(schema: str) -> bool:
    """FB-33 29c (`28-C-review-low` (3)): повтор сброса кэша витрины, не прошедшего после коммита
    записи `site_config` (сигнал `apps.tenants.apps`). Идемпотентно: лишний сброс — только новая
    версия ключа. Без `dedupe_key` (29-BR): замок `job_lock:*` в сбое Redis глушил повтор."""
    from apps.core import pagecache

    if not pagecache.bump_storefront_cache(schema):
        raise StorefrontBumpFailed(schema)
    return True


@idempotent_task()
def cleanup_cblock_orphans_task() -> dict:
    """FB-33 29d (beat, раз в неделю): удалить сирот `media/cblock/` — фото C-блоков без ссылки
    старше суток (решение владельца, вопрос 4 плана стопки 29). Fail-closed — в команде."""
    from apps.tenants.management.commands.cleanup_cblock_orphans import CleanupFailed, cleanup

    result = cleanup(apply=True)
    if result["failed"]:  # 29-CR: FAILURE в Celery, а не тихий SUCCESS с {"failed": True}
        raise CleanupFailed("cblock orphans: references or listing unavailable")
    if result["blocked"]:  # 31-CR2: обход — только флагом команды, задача его не передаёт
        raise CleanupFailed(f"cblock orphans: guard: {result['blocked']}")
    if result["delete_failed"]:  # 31e: весь список пройден; повтор — следующий прогон beat
        raise CleanupFailed(f"cblock orphans: {result['delete_failed']} file(s) not deleted")
    return result

from django.apps import AppConfig


class TenantsConfig(AppConfig):
    name = "apps.tenants"
    label = "tenants"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        # Автоподключение доменов: сбрасываем кэш известных хостов при изменении
        # Domain, чтобы свежедобавленный/подтверждённый домен трастился сразу.
        from django.db.models.signals import post_delete, post_save

        from .hosts import clear_known_hosts
        from .models import Domain, Tenant

        post_save.connect(clear_known_hosts, sender=Domain, dispatch_uid="tenants_known_hosts_save")
        post_delete.connect(
            clear_known_hosts, sender=Domain, dispatch_uid="tenants_known_hosts_delete"
        )
        # SE-5a: при публикации (сохранении site_config) сбрасываем кэш витрины тенанта.
        # Срабатывает только когда save() передал site_config в update_fields — т.е. на
        # явных правках конфига витрины (редактор/настройки), не на любом save() тенанта.
        post_save.connect(
            _bump_storefront_cache_on_config_save,
            sender=Tenant,
            dispatch_uid="tenants_storefront_cache_bust",
        )


def _bump_storefront_cache_on_config_save(sender, instance, update_fields, **kwargs):
    """SE-5a: сброс кэша витрины при сохранении site_config (см. ready())."""
    # FB-33 28h (M2): `update_fields is None` (создание, запись мимо `Tenant.save`) — тоже сброс
    if update_fields is not None and "site_config" not in update_fields:
        return
    from django.db import transaction

    from apps.core import pagecache

    schema = instance.schema_name
    # FB-33 26f (24B-3): сброс СРАЗУ (читатели вне транзакции и тесты в ней видят новое) и ЕЩЁ РАЗ после
    # коммита — внутри `atomic` чужой запрос мог успеть закэшировать СТАРЫЙ конфиг до записи. Сбой Redis
    # 500 не даёт: `bump_storefront_cache` fail-open (лог), `robust` — страховка после коммита.
    pagecache.bump_storefront_cache(schema)
    transaction.on_commit(lambda: _bump_after_commit(schema), robust=True)


def _bump_after_commit(schema: str) -> None:
    """FB-33 29c (`28-C-review-low` (3)): сброс после коммита не прошёл (Redis) — повтор задачей Celery
    (`bump_storefront_cache_task`, без `dedupe_key` — повтор сброса идемпотентен сам); иначе витрина
    до TTL отдаёт старый конфиг. Сбой постановки (брокер — тот же Redis) — ERROR со схемой, запрос не падает."""
    import logging

    from apps.core import pagecache

    if pagecache.bump_storefront_cache(schema):
        return
    from apps.tenants.tasks import bump_storefront_cache_task

    try:
        bump_storefront_cache_task.apply_async(
            # 29-BR (ревью): без `dedupe_key` — замок `job_lock:*` в сбое Redis превращал повтор в
            # молчаливый «duplicate» и обходил autoretry; лишний сброс безвреден (новая версия).
            # `retry=False` — брокер мёртв: сразу ERROR, а не ожидание kombu в запросе Студии
            kwargs={"schema": schema},
            countdown=STOREFRONT_BUMP_RETRY_DELAY,
            retry=False,
        )
    except Exception:  # noqa: BLE001 — брокер недоступен: громко в лог, запись уже в БД
        logging.getLogger(__name__).error(
            "storefront cache bump retry not queued for %s", schema, exc_info=True
        )


#: FB-33 29c: пауза перед повтором сброса кэша витрины задачей (секунды).
STOREFRONT_BUMP_RETRY_DELAY = 30

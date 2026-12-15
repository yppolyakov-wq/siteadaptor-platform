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
    transaction.on_commit(lambda: pagecache.bump_storefront_cache(schema), robust=True)

"""FB-33 M6a2: общие помощники замков ядра своей структуры (`apps/core/object_structure.py`).

Тестов здесь нет — помощники: сайт в соединении, права, объекты видов. Объекты здесь
рождаются новым кодом (`{"v": 1}`); флаг `M6_LEGACY_OBJECTS` у замков M6a2 не ставится —
«не тронуто» задаётся явно `legacy(obj)` (запись мимо `save()`, как перенос).
"""

from __future__ import annotations

import uuid

from django.db import connection
from django.utils import timezone

#: права, которые дают помощник `rights(...)`: маршруты экранов
WEBSITE = "site-schema"


def site_ctx():
    """Тело фикстуры `site`: сайт интернет-магазина в соединении (писатель берёт арендатора
    оттуда); после теста — прежний арендатор."""
    before = getattr(connection, "tenant", None)
    tenant = make_tenant()
    # стопка 20 S1 (M6c2b-2): писатель проверяет тип страницы под блокировкой — у сайта
    # замков включены все модули (запись события, записи блога, учителя — не отказ `page`)
    type(tenant).objects.filter(pk=tenant.pk).update(disabled_modules=[])
    tenant.disabled_modules = []
    yield tenant
    connection.tenant = before


def make_tenant(bt: str = "online_shop", **config):
    from apps.core.modules import default_disabled_for
    from apps.tenants.tests.factories import TenantFactory

    tenant = TenantFactory(
        business_type=bt,
        disabled_modules=list(default_disabled_for(bt)),
        enabled_locales=["de", "en"],
        site_config=config,
    )
    connection.tenant = tenant
    return tenant


def set_config(tenant, **config):
    from apps.tenants.models import Tenant

    Tenant.objects.filter(pk=tenant.pk).update(site_config=config)
    tenant.site_config = config
    connection.tenant = tenant


def rights(monkeypatch, *granted: str):
    """Пользователь с правами ровно на маршруты `granted` (POST и GET одинаково)."""
    from apps.core import view_perms

    allowed = set(granted)
    monkeypatch.setattr(view_perms, "allowed", lambda user, name, method: name in allowed)
    return object()  # пользователь-заглушка: права решает подменённый `allowed`


def full_rights(monkeypatch):
    from apps.core import object_structure as os_

    routes = {WEBSITE}
    for k in os_.KINDS.values():
        routes |= {k.edit_route, k.list_route}
    return rights(monkeypatch, *routes)


def product(**kw):
    from apps.catalog.tests.factories import ProductFactory

    return ProductFactory(sku=f"sku-{uuid.uuid4().hex[:8]}", **kw)


def event(**kw):
    from apps.events.models import Event

    tag = uuid.uuid4().hex[:6]
    return Event.objects.create(title={"de": f"Abend {tag}"}, starts_at=timezone.now(), **kw)


def service(**kw):
    from apps.booking.models import Service

    return Service.objects.create(name={"de": f"Dienst {uuid.uuid4().hex[:6]}"}, **kw)


def promo(**kw):
    from apps.promotions.tests.factories import PromotionFactory

    return PromotionFactory(**kw)


def category(**kw):
    from apps.catalog.tests.factories import CategoryFactory

    return CategoryFactory(**kw)


def legacy(obj):
    """Объект «не тронут» (`{}`) — как строка до переноса."""
    type(obj)._base_manager.filter(pk=obj.pk).update(structure={})
    obj.structure = {}
    return obj


def stored(obj):
    return type(obj)._base_manager.filter(pk=obj.pk).values_list("structure", flat=True).get()


def text_block(bid: str, title: str, body: str = "") -> dict:
    data = {"title": title}
    if body:
        data["body"] = body
    return {"key": "text", "id": bid, "enabled": True, "data": data}


def body(value: dict) -> dict:
    """Пользовательское тело копии (без `v` / `src` / `lh`)."""
    return {k: v for k, v in value.items() if k not in ("v", "src", "lh")}

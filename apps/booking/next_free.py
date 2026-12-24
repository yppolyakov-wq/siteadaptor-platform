"""FB-34.10: «frei ab» для показа — ближайшее свободное время по всем услугам, с кэшем.

Считает `availability.next_free_map`; здесь только кэш. Это подсказка: страница времени и
сама запись (`assign_resource`, `services.book`) всегда считают заново."""

import logging

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.utils import timezone

from . import availability
from .models import Service

logger = logging.getLogger(__name__)


def cache_key() -> str:
    # схема в ключе: Redis один на все бизнесы
    return f"nextfree:v1:{connection.schema_name}"


def current(tenant=None) -> dict:
    """{(service_pk, resource_pk): старт} по активным услугам бизнеса текущей схемы.

    Выборки — `availability.earliest_by_service` и `earliest_by_resource`."""
    ttl = int(getattr(settings, "NEXT_FREE_CACHE_TTL", 0) or 0)
    if ttl > 0:
        found = _read()
        # время успело пройти — такую подсказку не показываем, считаем заново
        if found is not None and all(start > timezone.now() for start in found.values()):
            return found
    found = availability.next_free_map(Service.objects.filter(is_active=True), tenant=tenant)
    if ttl > 0:
        _write(found, ttl)
    return found


def _read():
    try:
        found = cache.get(cache_key())
    except Exception as exc:  # noqa: BLE001 — без Redis страница работает, только медленнее
        logger.warning("next_free: cache read failed: %s", type(exc).__name__)
        return None
    return found if isinstance(found, dict) else None


def _write(found, ttl) -> None:
    try:
        cache.set(cache_key(), found, ttl)
    except Exception as exc:  # noqa: BLE001 — кэш не обязателен
        logger.warning("next_free: cache write failed: %s", type(exc).__name__)

"""FB-34.10: «frei ab» для показа — ближайшее свободное время по всем услугам, с кэшем.

Считает `availability.next_free_map`; здесь только кэш. Это подсказка: страница времени и
сама запись (`assign_resource`, `services.book`) всегда считают заново."""

import logging
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.utils import timezone

from . import availability
from .models import Service

logger = logging.getLogger(__name__)

#: прошлая копия живёт дольше срока годности — её показывают, пока один запрос считает новую
KEEP_FACTOR = 5
LOCK_SECONDS = 30


def cache_key() -> str:
    # схема в ключе: Redis один на все бизнесы
    return f"nextfree:v1:{connection.schema_name}"


def current(tenant=None) -> dict:
    """{(service_pk, resource_pk): старт} по активным услугам бизнеса текущей схемы.

    Выборки — `availability.earliest_by_service` и `earliest_by_resource`. Копия устарела —
    пересчитывает один запрос, остальные берут прошлую копию и не ждут."""
    ttl = int(getattr(settings, "NEXT_FREE_CACHE_TTL", 0) or 0)
    if ttl <= 0:
        return _compute(tenant)
    now = timezone.now()
    at, found = _read()
    if found is not None:
        ahead = {key: start for key, start in found.items() if start > now}
        # время успело пройти — такую подсказку не показываем, считаем заново
        if len(ahead) == len(found) and now - at < timedelta(seconds=ttl):
            return found
        if not _my_turn():
            return ahead
    found = _compute(tenant)
    _write((now, found), ttl * KEEP_FACTOR)
    return found


def _compute(tenant) -> dict:
    return availability.next_free_map(Service.objects.filter(is_active=True), tenant=tenant)


def _my_turn() -> bool:
    try:
        return bool(cache.add(cache_key() + ":lock", 1, LOCK_SECONDS))
    except Exception as exc:  # noqa: BLE001 — без Redis каждый считает сам
        logger.warning("next_free: cache lock failed: %s", type(exc).__name__)
        return True


def _read() -> tuple:
    """(когда посчитано, расклад) или (None, None)."""
    try:
        kept = cache.get(cache_key())
    except Exception as exc:  # noqa: BLE001 — без Redis страница работает, только медленнее
        logger.warning("next_free: cache read failed: %s", type(exc).__name__)
        return None, None
    return kept if isinstance(kept, tuple) and len(kept) == 2 else (None, None)


def _write(kept, ttl) -> None:
    try:
        cache.set(cache_key(), kept, ttl)
        cache.delete(cache_key() + ":lock")
    except Exception as exc:  # noqa: BLE001 — кэш не обязателен
        logger.warning("next_free: cache write failed: %s", type(exc).__name__)

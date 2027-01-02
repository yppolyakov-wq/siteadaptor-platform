"""H8b: живой поиск по датам для агрегатора отелей.

Доступность живёт в TENANT-схемах, а портал/листинги — в public. Для поиска по
датам идём в схему каждого отеля города и считаем дешевейший свободный номер на
диапазон (анти-овербукинг + тарифы H1). Результат кешируем (Redis, короткий TTL),
чтобы обход схем не повторялся на каждый запрос. Малые объёмы города делают это
дешёвым; при росте — материализованный календарь доступности (отдельный шаг).
"""

from datetime import date

from django.core.cache import cache
from django_tenants.utils import schema_context

CACHE_TTL = 300  # сек — терпимая задержка доступности на портале


def parse_date(raw):
    try:
        return date.fromisoformat(raw or "")
    except (TypeError, ValueError):
        return None


def hotel_availability(tenant_schema, von, bis, guests) -> tuple[bool, int]:
    """(available, from_cents) для отеля на диапазон: дешевейший свободный номер,
    вмещающий ``guests`` взрослых. Наличие, правила продаж и сумма — те же, что на сайте
    отеля и в брони (`stays.offers`: тариф, спрос, скидки, акция, Kurtaxe).
    Кеш по (схема, von, bis, guests)."""
    key = f"hotelavail2:{tenant_schema}:{von.isoformat()}:{bis.isoformat()}:{guests}"
    cached = cache.get(key)
    if cached is not None:
        return cached

    result = (False, 0)
    if bis > von:
        from apps.stays import offers
        from apps.stays.models import StayUnit

        with schema_context(tenant_schema):
            units = StayUnit.objects.filter(is_active=True, max_guests__gte=guests)
            found = [
                o.from_cents
                for o in offers.offers_for(units, von, bis, adults=guests)
                if o.available
            ]
        if found:
            result = (True, min(found))

    cache.set(key, result, CACHE_TTL)
    return result

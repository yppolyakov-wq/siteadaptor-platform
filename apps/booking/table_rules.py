"""KA-12 GA-1 (Gastro): правила онлайн-брони столов.

Сегодня любая онлайн-бронь стола ждёт подтверждения владельца, а компания любого
размера бронируется одним кликом. Ресторану нужны три исхода по числу гостей:

- **INSTANT** — до `instant_max` гостей: бронь подтверждена сразу;
- **REQUEST** — до `online_max`: «Gruppenanfrage», держит места как обычная
  ожидающая бронь, подтверждает только владелец (оплата депозита — нет);
- **CALL** — больше `online_max`: брони нет, гостя просят позвонить/написать.

Правило хранится в `site_config["booking"]["tables"]` (presence-minimal): без него
поведение прежнее — всё запрос, без лимита. Действует только для ресурсов типа
«Tisch» и только на витрине: ручная запись со стойки и поток услуг (friseur и т.п.)
не затрагиваются. Снимок «большая компания» — `Booking.is_large_party`: вебхук и
beat работают без живого конфига.
"""

INSTANT = "instant"
REQUEST = "request"
CALL = "call"


def rules(tenant) -> dict:
    """Нормализованное правило столов ({} — правила нет)."""
    from apps.tenants import siteconfig

    cfg = getattr(tenant, "site_config", None)
    booking = cfg.get("booking") if isinstance(cfg, dict) else None
    return siteconfig.normalize_booking(booking).get("tables") or {}


def decide(tenant, resource, party: int) -> str | None:
    """Исход онлайн-брони стола; None — правило не действует (прежнее поведение)."""
    from .models import Resource

    if getattr(resource, "type", "") != Resource.TYPE_TABLE:
        return None
    rule = rules(tenant)
    if not rule:
        return None
    if party > rule["online_max"]:
        return CALL
    if party <= rule["instant_max"]:
        return INSTANT
    return REQUEST


def online_max(tenant, resource) -> int:
    """Верхняя граница поля «Gäste» на витрине (50 — прежний предел)."""
    from .models import Resource

    if getattr(resource, "type", "") != Resource.TYPE_TABLE:
        return 50
    return rules(tenant).get("online_max", 50)


def resource_requires_confirm(resource) -> bool:
    """Ресурс настроен «Manuell bestätigen» (анти-фрод владельца)."""
    return bool(getattr(resource, "require_manual_confirm", False))


def needs_manual_confirm(booking) -> bool:
    """Единственная точка «подтверждает только владелец»: ресурс так настроен или
    бронь — Gruppenanfrage. Оплата депозита/Mehrfachkarte такую бронь не подтверждает."""
    return resource_requires_confirm(getattr(booking, "resource", None)) or bool(
        getattr(booking, "is_large_party", False)
    )


def seats_exceeded(resource, party: int) -> int | None:
    """KA-12 GA-3: число мест стола, если компания в него не помещается (иначе None).

    Пул (`counts_party_size`) считает гостей сам; стол без заданных мест — прежнее
    поведение (места не проверяются)."""
    seats = getattr(resource, "seats", None)
    if not seats or getattr(resource, "counts_party_size", False):
        return None
    return seats if party > seats else None


def online_tables():
    """KA-12 GA-4: столы с местами, которые бронируются онлайн автоподбором (без
    выбора конкретного стола гостем). Пул (`counts_party_size`) и стол без мест —
    прежний путь «выбрать ресурс»."""
    from .models import Resource

    return (
        Resource.objects.filter(
            is_active=True,
            type=Resource.TYPE_TABLE,
            seats__isnull=False,
            counts_party_size=False,
            bookable_online=True,
        )
        .prefetch_related("rules")
        .order_by("seats", "sort_order", "name")
    )


def fitting_tables(party: int, tables=None) -> list:
    """Годные для компании столы — наименьший подходящий первым (6 гостей не займут
    стол на 10, пока свободен стол на 6). `min_seats` — с какого числа гостей стол
    выдаётся онлайн (столик на двоих не отдают одному, если владелец так задал)."""
    party = max(1, int(party or 1))
    pool = online_tables() if tables is None else tables
    return [t for t in pool if (t.min_seats or 1) <= party <= t.seats]


def table_slots(day, party: int, fitting=None) -> list:
    """[(start, end, tables)] — объединение свободных слотов годных столов дня;
    tables — свободные столы этого слота в порядке подбора."""
    from . import availability

    merged: dict = {}
    pool = fitting_tables(party) if fitting is None else fitting
    free = availability.free_slots_many(pool, day)[day]
    for table in pool:
        for start, end in free[table.pk]:
            merged.setdefault((start, end), []).append(table)
    return [(s, e, merged[(s, e)]) for s, e in sorted(merged)]


def day_times(day, fitting) -> list:
    """Времена дня для показа вместе с занятыми: [{start, end, free, tables}] — по одному на начало,
    «voll» — когда заняты все столы. Свободное — то же, что `table_slots`."""
    from . import availability

    rows: dict = {}
    grid = availability.slots_many(fitting, day)[day] if fitting else {}
    for table in fitting:
        for start, end, free in grid[table.pk]:
            row = rows.setdefault(start, {"start": start, "end": end, "free": False, "tables": []})
            if free and not row["free"]:
                row["free"], row["end"] = True, end
            if free and row["end"] == end:
                row["tables"].append(table)
    return [rows[start] for start in sorted(rows)]


def free_days(first, last, fitting) -> set:
    """Дни периода, где есть хоть один свободный стол, — одним чтением (полоса дней)."""
    from . import availability

    by_day = availability.free_slots_many(fitting, first, last)
    return {day for day, tables in by_day.items() if any(tables.values())}


def has_table_slot(day, party: int, fitting=None) -> bool:
    """Есть ли на день хоть один свободный стол (для месяц-сетки; ранний выход)."""
    from . import availability

    pool = fitting_tables(party) if fitting is None else fitting
    return any(availability.free_slots(t, day) for t in pool)

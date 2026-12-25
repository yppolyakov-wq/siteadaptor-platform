"""FB-34.20.3: «Tisch für heute» — ближайшие свободные времена на сегодня.

Считает тем же правилом, что страница брони (`table_rules.table_slots`), и ничего не держит:
ответ идёт отдельным запросом, мимо кэша главной — занятый стол в полосе не показывается."""

from datetime import timedelta

from django.db.models import Max
from django.utils import timezone

from . import table_rules

#: Сколько времён помещается в полосу и через сколько минут идёт следующее.
MAX_TIMES = 5
STEP = timedelta(minutes=30)
DEFAULT_PARTY = 2


def party_choices(tenant) -> list[int]:
    """Числа гостей, как на странице брони: до большего онлайн-стола и не дальше правила;
    [] — столов онлайн нет."""
    biggest = table_rules.online_tables().aggregate(top=Max("seats"))["top"]
    if not biggest:
        return []
    top = min(biggest, table_rules.rules(tenant).get("online_max", biggest), 12)
    return list(range(1, max(1, top) + 1))


def today_times(party: int, tables) -> list:
    """Начала свободных слотов сегодня: по порядку, не чаще `STEP`, не больше `MAX_TIMES`."""
    out = []
    fitting = table_rules.fitting_tables(party, tables)
    for start, _end, _tables in table_rules.table_slots(timezone.localdate(), party, fitting):
        if not out or start - out[-1] >= STEP:
            out.append(start)
        if len(out) == MAX_TIMES:
            break
    return out

"""FB-34.25: короткий номер выдачи («Nr. 42») — его называют у прилавка вместо кода «O-7KQ2MX».

Счётчик по кругу 1…999 на все заказы бизнеса (последовательность в его схеме, миграция `0035`):
два заказа в одну секунду не получат один номер и не ждут друг друга, среди последних 999 заказов
он один. Номер получает самовывоз; доставке, столику и запросу (и потом, когда его приняли) остаётся
код. Отменённая попытка оставляет пропуск. Код заказа (`reference_code`) остаётся в ссылках,
оплате и документах; номер — подпись для людей, доступа он не даёт."""

from __future__ import annotations

import re

from django.db import connection

SEQUENCE = "orders_pickup_number_seq"
_QUERY = re.compile(r"(?:nr\.?|#)?\s*([0-9]{1,3})")


def take() -> int:
    """Следующий номер."""
    with connection.cursor() as cur:
        cur.execute("SELECT nextval(%s)", [SEQUENCE])
        return cur.fetchone()[0]


def from_query(text) -> int | None:
    """«42», «Nr. 42», «#42» в поиске продаж → 42; иначе None."""
    found = _QUERY.fullmatch((text or "").strip().lower())
    return int(found[1]) if found else None

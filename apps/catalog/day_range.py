"""FB-34.20: что есть в выбранный день и когда товар будет снова («wieder am Mittwoch»).

Правила — те же, что у заказа (`orders/services.py`): дни товара, «ausverkauft», срок и предел
заказа. «Ausverkauft» закрывает сегодня (FB-34.27), без окон выдачи — все дни.
Отвечает «пекут и успевают», а не «есть свободное время»: окна выдачи (горизонт, срок магазина,
занятость) знает `orders/pickup_slots`; остаток на складе — `Product.in_stock`."""

from __future__ import annotations

from datetime import date, timedelta

from django.utils import timezone

#: на сколько дней вперёд ищем «wieder am …» сверх срока самого товара
LOOK_AHEAD = 28


class DayRange:
    """Рабочие дни магазина на один запрос страницы: закрытия читаются один раз, товары —
    без запросов."""

    def __init__(self, tenant, today: date | None = None):
        from apps.core import closures
        from apps.orders.preorder import MAX_AHEAD_DAYS, day_is_chosen
        from apps.tenants import openinghours

        self.today = today or timezone.localdate()
        self._by_day = day_is_chosen(tenant)
        self._hours = openinghours.normalize(getattr(tenant, "opening_hours_structured", None))
        end = self.today + timedelta(days=MAX_AHEAD_DAYS + LOOK_AHEAD)
        self._closed = closures.closed_days(self.today, end, tenant)

    def is_open(self, day: date) -> bool:
        """Часы не указаны — выходных не выдумываем."""
        if day in self._closed:
            return False
        return not self._hours or str(day.weekday()) in self._hours

    def _sold_out(self, product) -> bool:
        """Отметка закрывает все дни; где день выбирают, ждёт только до её конца (`preorder.need`)."""
        until = product.sold_out_until
        return bool(until and until >= self.today and not self._by_day)

    def has(self, product, day: date) -> bool:
        """Можно ли забрать товар в этот день."""
        from apps.orders import preorder

        if day < self.today or not self.is_open(day) or self._sold_out(product):
            return False
        wanted = preorder.need([product])
        if wanted is not None:
            if day < wanted.first_day(self.today):
                return False
            # предел раньше срока не оставил бы ни дня — его не слушает и `slot_config`
            if wanted.ahead >= max(wanted.lead, 1) and day > self.today + timedelta(
                days=wanted.ahead
            ):
                return False
        return product.available_on(day)

    def next_day(self, product, after: date) -> date | None:
        """Ближайший день после `after`, когда товар можно забрать; None — не нашли."""
        from apps.orders import preorder

        if self._sold_out(product):
            return None
        wanted = preorder.need([product])
        first = max(after + timedelta(days=1), self.today)
        if wanted is not None:
            first = max(first, wanted.first_day(self.today))
        days = (first + timedelta(days=i) for i in range(LOOK_AHEAD))
        return next((day for day in days if self.has(product, day)), None)

"""FB-34.20: что есть в выбранный день и когда товар будет снова («wieder am Mittwoch»).

Правила — те же, что у заказа (`orders/services.py`): дни товара, «ausverkauft», срок и предел
заказа. «Ausverkauft» сегодня заказ не принимает ни на какой день — и здесь день не обещаем."""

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
        from apps.orders.preorder import MAX_LEAD_DAYS
        from apps.tenants import openinghours

        self.today = today or timezone.localdate()
        self._hours = openinghours.normalize(getattr(tenant, "opening_hours_structured", None))
        end = self.today + timedelta(days=MAX_LEAD_DAYS + LOOK_AHEAD)
        self._closed = closures.closed_days(self.today, end, tenant)

    def is_open(self, day: date) -> bool:
        """Часы не указаны — выходных не выдумываем."""
        if day in self._closed:
            return False
        return not self._hours or str(day.weekday()) in self._hours

    def has(self, product, day: date) -> bool:
        """Можно ли забрать товар в этот день."""
        from apps.orders import preorder

        if day < self.today or not self.is_open(day) or product.is_sold_out_today:
            return False
        wanted = preorder.need([product])
        if wanted is not None:
            if day < wanted.first_day(self.today):
                return False
            if wanted.ahead and day > self.today + timedelta(days=wanted.ahead):
                return False
        return product.available_on(day)

    def next_day(self, product, after: date) -> date | None:
        """Ближайший день после `after`, когда товар можно забрать; None — не нашли."""
        from apps.orders import preorder

        if product.is_sold_out_today:
            return None
        wanted = preorder.need([product])
        first = max(after + timedelta(days=1), self.today)
        if wanted is not None:
            first = max(first, wanted.first_day(self.today))
        days = (first + timedelta(days=i) for i in range(LOOK_AHEAD))
        return next((day for day in days if self.has(product, day)), None)

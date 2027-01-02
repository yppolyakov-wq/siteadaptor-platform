"""FB-34.20: день и час выдачи, выбранные ДО товара («Samstag, 8:30. Tüte fertig.»).

Живёт в сессии и пишется только POST'ом гостя: анонимная страница остаётся в общем кэше.
Выбор — удобство, а не бронь: место в окне занимает `services.create_order`, а он верит только
полю `pickup_slot` формы. Просроченный выбор читается как «не выбрано» — без записи в сессию.

FB-34.33: дизайн «Backplan» спрашивает только день («Für Freitag zurücklegen») — он лежит отдельно:
час, которого гость не называл, в форме заказа отмеченным не стоит."""

from __future__ import annotations

from datetime import date, timedelta

from django.utils import timezone

from . import pickup_slots

SESSION_KEY = "pickup_choice"
DAY_KEY = "pickup_day"


def remember(request, raw, products=()) -> bool:
    """Запомнить окно, если оно есть в сетке магазина (с учётом срока товаров корзины).

    Окна у магазина выключены — выбирать заранее нечего, даже если товар со сроком потом
    попросит день: `current` такой выбор не прочитал бы."""
    from . import preorder

    tenant = getattr(request, "tenant", None)
    cfg = pickup_slots.config(tenant)
    if cfg is None:
        return False
    slot = pickup_slots.validate(
        tenant, raw, cfg=preorder.slot_config(cfg, preorder.need(products))
    )
    if slot is None:
        return False
    request.session[SESSION_KEY] = slot.isoformat()
    request.session.pop(DAY_KEY, None)  # час называет и день
    return True


def remember_day(request, raw, products=()) -> bool:
    """Запомнить день без часа — если в этот день есть свободное окно (с учётом срока товаров).
    Час, выбранный раньше на тот же день, остаётся; на другой — снимается."""
    from . import preorder

    day = parse_day(raw)
    cfg = pickup_slots.config(getattr(request, "tenant", None)) if day else None
    if cfg is None:
        return False
    grid = pickup_slots.slots_for(
        request.tenant, cfg=preorder.slot_config(cfg, preorder.need(products))
    )
    if day not in [d for d, _row in grid]:
        return False
    slot = current(request)
    if slot is not None and slot.date() == day:
        return True
    request.session.pop(SESSION_KEY, None)
    request.session[DAY_KEY] = day.isoformat()
    return True


def parse_day(raw) -> date | None:
    """«2027-01-08» из формы, адреса или сессии; остальное — None."""
    try:
        return date.fromisoformat(raw) if isinstance(raw, str) and len(raw) == 10 else None
    except ValueError:
        return None


def current_day(request) -> date | None:
    """День выдачи: выбранного часа или названный отдельно; прошедший — не выбран."""
    slot = current(request)
    if slot is not None:
        return slot.date()
    session = getattr(request, "session", None)
    day = parse_day(session.get(DAY_KEY)) if session is not None else None
    if day is None or day < timezone.localdate():
        return None
    return day if pickup_slots.config(getattr(request, "tenant", None)) else None


def current(request, now=None):
    """Выбранное окно (aware, местное время) или None. Без запросов: занято ли оно, решают
    страница выбора и оформление."""
    session = getattr(request, "session", None)
    raw = session.get(SESSION_KEY) if session is not None else None
    slot = pickup_slots.parse(raw) if isinstance(raw, str) else None
    cfg = pickup_slots.config(getattr(request, "tenant", None)) if slot else None
    if cfg is None or slot < (now or timezone.now()) + timedelta(minutes=cfg["lead"]):
        return None
    return timezone.localtime(slot)


def forget(request) -> None:
    for key in (SESSION_KEY, DAY_KEY):
        if key in request.session:
            del request.session[key]

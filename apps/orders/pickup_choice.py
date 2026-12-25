"""FB-34.20: день и час выдачи, выбранные ДО товара («Samstag, 8:30. Tüte fertig.»).

Живёт в сессии и пишется только POST'ом гостя: анонимная страница остаётся в общем кэше.
Выбор — удобство, а не бронь: место в окне занимает `services.create_order`, а он верит только
полю `pickup_slot` формы. Просроченный выбор читается как «не выбрано» — без записи в сессию."""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

from . import pickup_slots

SESSION_KEY = "pickup_choice"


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
    return True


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
    if SESSION_KEY in request.session:
        del request.session[SESSION_KEY]

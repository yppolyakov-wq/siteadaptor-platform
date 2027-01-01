"""FB-34.20: день и час выдачи, выбранные ДО товара («Samstag, 8:30. Tüte fertig.»).

Живёт в сессии и пишется только POST'ом гостя: анонимная страница остаётся в общем кэше.
Выбор — удобство, а не бронь: место в окне занимает `services.create_order`, а он верит только
полю `pickup_slot` формы. Просроченный выбор читается как «не выбрано» — без записи в сессию."""

from __future__ import annotations

from datetime import UTC, timedelta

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


def check(request, raw, products) -> tuple:
    """FB-34.60.9.3: время, присланное вместе с блюдом, — подходит ли оно КАЖДОМУ товару корзины.
    → (окно | None, причина отказа | ""). Ничего не пишет: отказ не меняет ни корзину, ни прежний
    выбор. За столиком и без окон выдачи время не выбирают — поле не читаем."""
    from django.utils.formats import date_format
    from django.utils.translation import gettext as _

    from apps.catalog.day_range import DayRange

    from . import preorder

    tenant = request.tenant
    cfg = pickup_slots.config(tenant)
    if not raw or cfg is None or request.session.get("table"):
        return None, ""
    slot = pickup_slots.parse(raw)
    if slot is None:
        return None, _("Bitte wählen Sie eine Abholzeit.")
    # сначала день: «Paneer am Donnerstag nicht» полезнее, чем «время не свободно»
    day = timezone.localtime(slot).date()
    range_ = DayRange(tenant)
    wrong = next((p for p in products if not range_.has(p, day)), None)
    if wrong is not None and day >= timezone.localdate():
        need = preorder.need([wrong])
        if wrong.available_on(day) and need is not None and day < need.first_day():
            return None, preorder.first_day_text(str(wrong), need.first_day())
        if len(products) == 1:
            said = _("„%(item)s“ gibt es am %(day)s nicht.")
            return None, said % {"item": wrong, "day": date_format(day, "D, d.m.")}
        return None, _(
            "„%(item)s“ gibt es am %(day)s nicht. Eine Bestellung gilt für einen Tag – "
            "bitte bestellen Sie es getrennt."
        ) % {"item": wrong, "day": date_format(day, "D, d.m.")}
    wanted = preorder.slot_config(cfg, preorder.need(products))
    slot = pickup_slots.validate(tenant, raw, cfg=wanted)
    if slot is None:
        return None, _("Diese Zeit ist nicht mehr frei. Bitte wählen Sie eine andere.")
    return slot, ""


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


def stored(request):
    """Сохранённое время как есть, и просроченное тоже: касса говорит, что оно больше не подходит."""
    session = getattr(request, "session", None)
    raw = session.get(SESSION_KEY) if session is not None else None
    return pickup_slots.parse(raw) if isinstance(raw, str) else None


def as_input(request) -> dict:
    """Выбор в виде полей формы оформления: списком времени или днём и временем порознь."""
    slot = current(request)
    if slot is None:
        return {}
    return {
        "pickup_slot": slot.astimezone(UTC).isoformat(),  # так пишет значения список формы
        "pickup_day": slot.date().isoformat(),
        "pickup_time": slot.strftime("%H:%M"),
    }


def forget(request) -> None:
    if SESSION_KEY in request.session:
        del request.session[SESSION_KEY]

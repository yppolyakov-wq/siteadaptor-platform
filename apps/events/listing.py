"""Выдача событий витрины — общая для листинга `/veranstaltung/` и блока «Liste» (LB-3d).

До LB-3d свёртка серий, отсчёт до старта и места жили инлайном во вьюхе листинга:
блок с событиями повторял бы их копией, и две выдачи разъехались бы при первой правке.
Здесь — ровно тот же порядок шагов, что у листинга:

1. `upcoming_events()` — опубликованные с будущим стартом, ближайшие первыми;
2. фасеты и сортировка — провайдером (`core.facets.provider_for("event")`), у вызывающего;
3. `group_dates()` — серия и заезды тура одной карточкой «+N Termine» (MX-6c);
4. `annotate_countdown()` — пилюля «Heute / Morgen / In N Tagen» у ближайших (RV3);
5. `attach_seat_counts()` — проданные места одним запросом на всю выдачу.
"""

from __future__ import annotations

from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

SOON_DAYS = 14  # «скоро» — две недели (RV3; фильтр блока «In den nächsten 14 Tagen»)


def next_event(tenant):
    """Ближайшее событие для главной; сколько мест осталось, в кэш страницы не кладём."""
    from apps.core import modules

    from .models import Event
    from .services import not_started_q

    if not modules.is_module_active(tenant, "events"):
        return None
    found = Event.objects.filter(status=Event.STATUS_PUBLISHED).filter(
        not_started_q(timezone.now())
    )
    return found.order_by("starts_at").first()


def upcoming_events() -> list:
    """Опубликованные события с будущим стартом, ближайшие первыми (база листинга)."""
    from .models import Event

    return list(
        Event.objects.filter(status=Event.STATUS_PUBLISHED, starts_at__gte=timezone.now())
        .prefetch_related("teachers")
        .order_by("starts_at")
    )


def group_dates(events) -> list:
    """Серия и заезды тура — ОДНОЙ карточкой (MX-6c, владелец: «одинаковые, разные
    даты — группируем»).

    Представитель группы — первый в ТЕКУЩЕМ порядке (по умолчанию по дате → ближайший;
    сортировка посетителя уважается), остальные даты — счётчик `more_dates` для бейджа
    «+N Termine». Обычные события (без тура и серии) не тронуты.
    """
    grouped, seen = [], {}
    for event in events:
        if event.tour_id:
            key = ("tour", event.tour_id)
        elif event.series_id:
            key = ("series", event.series_id)
        else:
            grouped.append(event)
            continue
        if key in seen:
            seen[key].more_dates += 1
        else:
            event.more_dates = 0
            seen[key] = event
            grouped.append(event)
    return grouped


def annotate_countdown(events) -> None:
    """RV3: компактный отсчёт до старта — конверсионный сигнал у ближайших (≤14 дней)."""
    today = timezone.localtime(timezone.now()).date()
    for event in events:
        days = (timezone.localtime(event.starts_at).date() - today).days
        event.starts_soon = 0 <= days <= SOON_DAYS
        event.countdown_label = (
            _("Today")
            if days <= 0
            else _("Tomorrow")
            if days == 1
            else ngettext("In %(n)d day", "In %(n)d days", days) % {"n": days}
        )


def starts_within(event, days: int = SOON_DAYS) -> bool:
    """Начинается ли событие в ближайшие `days` дней (фильтр блока «скоро»)."""
    today = timezone.localtime(timezone.now()).date()
    return 0 <= (timezone.localtime(event.starts_at).date() - today).days <= days


def attach_seat_counts(events) -> None:
    """Проданные места — одним запросом на всю выдачу.

    Карточка спрашивает «распродано» и «осталось мест» (`is_sold_out` дважды,
    `seats_left` раз), и каждое свойство — отдельный агрегат по билетам: 3–5 запросов
    на карточку. Подсказка `_tier_sold_hint` / `_seats_sold_hint` — те же числа,
    посчитанные заранее; модель читает их, если они есть. Только для показа: покупка
    берёт свой свежий экземпляр под блокировкой.
    """
    from apps.core import status_registry

    from .models import Ticket

    events = [e for e in events if e is not None]
    if not events:
        return
    rows = (
        Ticket.objects.filter(
            event_id__in=[e.pk for e in events],
            status__in=status_registry.active_statuses_for("ticket"),
        )
        .values("event_id", "tier_label")
        .annotate(n=Sum("quantity"))
    )
    by_event: dict = {}
    for row in rows:
        tiers = by_event.setdefault(row["event_id"], {})
        tiers[row["tier_label"]] = row["n"] or 0
    for event in events:
        tiers = by_event.get(event.pk, {})
        event._tier_sold_hint = tiers
        event._seats_sold_hint = sum(tiers.values())


# ───────────── FB-33 стопка 21, срез 21a: раздел «Weitere Termine» детали события ─────────────
# Одна выдача для трёх видов (Zeilen · Kacheln · Kalender): будущие даты серии (потолок),
# прошедшие отдельным запросом и свёрнутые внизу (потолок), остаток мест пачкой
# (`attach_seat_counts`, без запроса на дату), календарь по Europe/Berlin. Только деталь
# события: главная и листинг кэшируются, «noch N Plätze» там не показываем (Л6).

DATES_FUTURE_LIMIT = 12  # было `[:12]` вида и до среза
DATES_PAST_LIMIT = 12  # прошедшие свёрнуты внизу, их потолок не режет будущие (Л2)
SEATS_LOW = 5  # «noch N Plätze» янтарным при N ≤ 5 (ответ 2), иначе серым
BERLIN = "Europe/Berlin"


def dates_view(config) -> str:
    """Вид раздела «Weitere Termine» из `config["event_detail"]` ("" — «Zeilen», как до среза)."""
    from apps.tenants import siteconfig

    section = siteconfig.normalize_detail_sections((config or {}).get("event_detail"), "events")
    return section.get(siteconfig.EVENT_DATES_VIEW_KEY, "")


def _berlin():
    from zoneinfo import ZoneInfo

    return ZoneInfo(BERLIN)


def _date_row(event) -> dict:
    left = event.seats_left  # из пачки `attach_seat_counts`: без запроса на дату
    return {
        "event": event,
        "left": left,
        # как страница события решает «Warteliste» (тиры распроданы/закрыты); подсказка
        # `_tier_sold_hint` той же пачки — без запроса
        "sold_out": event.is_sold_out,
        "low": left is not None and 0 < left <= SEATS_LOW,
        "local": timezone.localtime(event.starts_at, _berlin()),
    }


def event_dates(event, view: str) -> dict:
    """Данные раздела «Weitere Termine»: `rows` (будущие, ≤ потолка), `more` (будущих всего,
    если их больше потолка, иначе 0), `past` и `past_count` (прошедшие), `calendar` («Kalender»)."""
    from .models import Event

    base = Event.objects.filter(series_id=event.series_id, status=Event.STATUS_PUBLISHED).exclude(
        pk=event.pk
    )
    # FB-33 26c: одно правило «прошло» (`services.is_over`): идущий термин — среди будущих
    from .services import not_over_q

    upcoming = not_over_q(timezone.now())
    future = list(base.filter(upcoming).order_by("starts_at")[: DATES_FUTURE_LIMIT + 1])
    more = 0
    if len(future) > DATES_FUTURE_LIMIT:
        more = base.filter(upcoming).count()
        future = future[:DATES_FUTURE_LIMIT]
    past = list(base.exclude(upcoming).order_by("-starts_at")[:DATES_PAST_LIMIT])
    past_count = len(past)
    if past_count == DATES_PAST_LIMIT:
        past_count = base.exclude(upcoming).count()
    attach_seat_counts(future)  # прошедшим остаток не нужен — без него
    rows = [_date_row(e) for e in future]
    past_rows = [{"event": e, "local": timezone.localtime(e.starts_at, _berlin())} for e in past]
    return {
        "view": view or "zeilen",
        "rows": rows,
        "more": more,
        "past": past_rows,
        "past_count": past_count,
        "calendar": calendar_months(rows) if view == "kalender" else [],
    }


def calendar_months(rows: list[dict], today=None) -> list[dict]:
    """Месяцы календаря от первой до последней даты (без пропусков — стрелкам есть куда вести):
    недели Пн–Вс, день с датами — ссылка на свою панель, времена дня. Месяц и день — по Berlin.
    `current` (`aria-current="date"`) — сегодняшний день по Berlin, если он в календаре."""
    import calendar as pycal
    from datetime import date

    if not rows:
        return []
    if today is None:
        today = timezone.localtime(timezone.now(), _berlin()).date()
    by_day: dict = {}
    for row in rows:
        by_day.setdefault(row["local"].date(), []).append(row)
    first, last = min(by_day), max(by_day)
    months, year, month = [], first.year, first.month
    while (year, month) <= (last.year, last.month):
        weeks = []
        for week in pycal.Calendar(firstweekday=0).monthdayscalendar(year, month):
            cells = []
            for day in week:
                key = date(year, month, day) if day else None
                cells.append(
                    {
                        "day": day,
                        "iso": key.isoformat(),
                        "date": key,
                        "has": key in by_day,
                        "n": len(by_day.get(key, ())),
                        "current": key == today,
                    }
                    if key
                    else None
                )
            weeks.append(cells)
        months.append(
            {
                "id": f"{year}-{month:02d}",
                "first": date(year, month, 1),
                "weeks": weeks,
                "days": [
                    {"iso": d.isoformat(), "date": d, "rows": by_day[d], "n": len(by_day[d])}
                    for d in sorted(by_day)
                    if (d.year, d.month) == (year, month)
                ],
            }
        )
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    for i, m in enumerate(months):
        m["prev"] = months[i - 1]["id"] if i else ""
        m["next"] = months[i + 1]["id"] if i + 1 < len(months) else ""
    return months

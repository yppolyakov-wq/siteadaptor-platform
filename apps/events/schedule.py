"""FB-34.70.2: афиша «Spielplan» — неделя на главной, лист месяца, соседние вечера.

Каждая дата — своя строка: серию не сворачиваем (`listing.group_dates` здесь не нужен), гостю важен
день. Время и границы месяца — по Берлину. Места — пачкой (`listing.attach_seat_counts`), число
запросов не зависит от числа вечеров."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone

from . import genres as genre_book
from .listing import _berlin, attach_seat_counts, calendar_months
from .models import Event

WEEK_DAYS = 7
WEEK_ROWS = 8  # больше — ссылкой на месяц
NEXT_ROWS = 5  # на неделе пусто: ближайшие вечера
MONTHS_AHEAD = 24
MONTH_LIMIT = 300  # вечеров на листе месяца
SOON_LIMIT = 3
SIBLINGS = 4
STRIP_LIMIT = 3


def _today() -> date:
    return timezone.localtime(timezone.now(), _berlin()).date()


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=_berlin())


def _next_month(first: date) -> date:
    return date(first.year + first.month // 12, first.month % 12 + 1, 1)


def _on_sale():
    return Event.objects.filter(
        status=Event.STATUS_PUBLISHED, starts_at__gte=timezone.now()
    ).order_by("starts_at", "title")


def _of_genre(*words) -> Q:
    """Вечера жанра: регистр слова у события не важен, как и в `genres.find`."""
    found = Q(pk__in=())
    for word in words:
        if word:
            found |= Q(category__iexact=word)
    return found


def dress(events, genres: list[dict]) -> list:
    """Вечерам — местный час, жанр, цена и места: всё, что печатает строка афиши."""
    events = list(events)
    attach_seat_counts(events)
    for event in events:
        event.local = timezone.localtime(event.starts_at, _berlin())
        event.genre = genre_book.genre_for(genres, event.category)
        event.full = event.is_sold_out
        prices = event.prices_on_sale()
        event.price_from = Decimal(min(prices)) / 100
        event.price_varies = len(prices) > 1
        ends = timezone.localtime(event.ends_at, _berlin()) if event.ends_at else None
        event.until = ends if ends and ends.date() > event.local.date() else None
    return events


def week(config) -> dict:
    """Главная: семь дней от сегодня; пусто — ближайшие вечера (`this_week` = False)."""
    genres = genre_book.genres_of(config)
    until = _midnight(_today() + timedelta(days=WEEK_DAYS))
    found = list(_on_sale().filter(starts_at__lt=until)[: WEEK_ROWS + 1])
    this_week = bool(found)
    if not found:
        found = list(_on_sale()[:NEXT_ROWS])
    rows = dress(found[:WEEK_ROWS], genres)
    strong = next((e for e in rows if e.images and not e.full), None)
    if strong:
        strong.strong = True
    return {
        "rows": rows,
        "this_week": this_week,
        "more": len(found) > WEEK_ROWS,
        "strong": strong,
        "genres": present(genres),
        "month": rows[0].local.date().replace(day=1) if rows else None,
    }


def present(genres: list[dict]) -> list[dict]:
    """Кнопки жанров: у которых есть будущие вечера; слова без записи — в конце, по алфавиту."""
    words = list(
        _on_sale()
        .exclude(category="")
        .order_by("category")
        .values_list("category", flat=True)
        .distinct()
    )
    used = {genre["key"] for word in words if (genre := genre_book.find(genres, word))}
    known = [g for g in genres if g["key"] in used]
    # «Comedy» и «comedy» — одна кнопка
    other = {
        w.casefold(): genre_book.genre_for(genres, w)
        for w in reversed(words)
        if not genre_book.find(genres, w)
    }
    return (known + sorted(other.values(), key=lambda g: g["name"].casefold()))[
        : genre_book.MAX_GENRES
    ]


def _asked_month(raw) -> date | None:
    try:
        return datetime.strptime(raw or "", "%Y-%m").date()
    except (TypeError, ValueError):
        return None


def month(config, tenant, raw_month="", raw_genre="", weekend=False) -> dict:
    """Лист месяца. Чужой адрес (прошлое, дальше двух лет, мусор) — ближайший месяц с вечерами."""
    from apps.core.closures import closed_days

    today = _today()
    current = today.replace(day=1)
    first = _asked_month(raw_month)
    last_allowed = date(current.year + MONTHS_AHEAD // 12, current.month, 1)
    nearest = _on_sale().values_list("starts_at", flat=True).first()
    near = timezone.localtime(nearest, _berlin()).date().replace(day=1) if nearest else current
    usual = min(near, last_allowed)
    if first is None or not current <= first <= last_allowed:
        first = usual
    after = _next_month(first)
    genres = genre_book.genres_of(config)
    rows = dress(
        _on_sale().filter(starts_at__gte=_midnight(first), starts_at__lt=_midnight(after))[
            :MONTH_LIMIT
        ],
        genres,
    )
    buttons = present(genres)
    chosen = genre_book.find(buttons, raw_genre)
    if chosen is None and (raw_genre or "").strip():
        # жанр из меню, у которого сейчас нет вечеров: так и сказать, а не показать «Alles»
        chosen = genre_book.genre_for(genres, raw_genre)
    for event in rows:
        in_genre = chosen is None or event.genre["key"] == chosen["key"]
        event.pale = not (in_genre and (not weekend or event.local.weekday() >= 4))
    closed = closed_days(first, after - timedelta(days=1), tenant)
    by_day: dict = {}
    for event in rows:
        by_day.setdefault(event.local.date(), []).append(event)
    # сетка та же, что у других дат серии; месяц без вечеров — от первого числа
    sheet = calendar_months([{"local": _midnight(first)}], today)[0]
    weeks = [
        [
            cell
            and {
                **cell,
                "events": by_day.get(cell["date"], []),
                "past": cell["date"] < today,
                "closed": cell["date"] in closed,
                "reason": closed.get(cell["date"]) or "",
            }
            for cell in line
        ]
        for line in sheet["weeks"]
    ]
    later = dress(_on_sale().filter(starts_at__gte=_midnight(after))[:SOON_LIMIT], genres)
    return {
        "first": first,
        "usual": first == usual,
        "weeks": weeks,
        "rows": rows,
        "closed": sorted(closed.items()),
        "genres": buttons,
        "chosen": chosen,
        "weekend": weekend,
        "bright": sum(1 for e in rows if not e.pale),
        "prev": (first - timedelta(days=1)).replace(day=1) if first > current else None,
        "next": after if later and after <= last_allowed else None,
        "later": later,
    }


def siblings(event, config) -> list:
    """Ближайшие вечера того же жанра, без самого вечера."""
    genres = genre_book.genres_of(config)
    genre = genre_book.find(genres, event.category)
    words = _of_genre(event.category, *(genre_book.words_of(genre) if genre else ()))
    return dress(_on_sale().filter(words).exclude(pk=event.pk)[:SIBLINGS], genres)


def strip(config) -> dict | None:
    """Полоса одного жанра на главной — жанр с отметкой «eigene Reihe» в кабинете."""
    marked = next((g for g in genre_book.genres_of(config) if g["home"]), None)
    if marked is None:
        return None
    rows = dress(
        _on_sale().filter(_of_genre(*genre_book.words_of(marked)))[:STRIP_LIMIT],
        genre_book.genres_of(config),
    )
    return {"genre": marked, "rows": rows} if rows else None


def nearest(config, limit=6) -> list:
    """Меню: ближайшие вечера."""
    return dress(_on_sale()[:limit], genre_book.genres_of(config))


def evening(agenda: list[dict]) -> list[dict]:
    """Ход вечера: «19:00 — Einlass: Kasse und Bar öffnen» → час, имя, подробность."""
    out = []
    for item in agenda or []:
        name, _sep, text = item["body"].partition(": ")
        out.append({"lead": item["lead"], "name": name, "text": text})
    return out

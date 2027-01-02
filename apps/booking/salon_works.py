"""FB-34.50.13: устройство «Arbeiten» — вход через фото результата: услуга, минуты, цена, ближайшее
время. Только показ: что видно — `works.visible`, цена и минуты — `price_menu`, время — `availability`."""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.http import QueryDict
from django.urls import reverse
from django.utils import timezone

from . import availability, next_free, price_menu, pricing, salon_termin, works
from .models import Service

#: Снимков на странице: больше никто не листает, а каждая строка — фото.
MAX_WORKS = 60
#: Главная: большая работа и две рядом, затем одна во всю ширину.
HOME_TOP = 3
#: Фото в ряду меню и похожих работ на странице работы.
MENU_PHOTOS = 4
SIMILAR = 4
#: Ближайших промежутков на странице записи.
GAPS = 6


def _sections(tenant, tail="") -> list[dict]:
    base = Service.objects.filter(is_active=True)
    services = pricing.with_active_variants(base)
    data = price_menu.context(services, base, tenant, QueryDict(), tail=tail, with_times=False)
    day = timezone.localdate()
    for row in (r for s in data["price_sections"] for r in s["rows"]):
        # переключателя длины здесь нет: услуга с вариантами — честное «ab», без имени длины
        if pricing.active_variants(row["service"]):
            row.update(
                price_menu.price_range(row["service"], day), variant_name="", variant_lang=""
            )
    return data["price_sections"]


def _card(work, row, day, tail="") -> dict:
    """Работа с ценой того варианта, что на фото; вариант не назван — «ab» по услуге."""
    service, variant = row["service"], None
    if work.with_variant:
        choices = pricing.active_variants(service)
        variant = next((v for v in choices if v.pk == work.variant_id), None)
        price = {"from": False, "minutes_to": 0, **price_menu.price_on(service, variant, day)}
    else:
        price = {k: row.get(k) for k in _PRICE}
    return {
        "work": work,
        "pk": work.pk,
        "title": work.title_localized(),
        "title_lang": price_menu.lang_of(work, "title"),
        "text": work.text_localized(),
        "text_lang": price_menu.lang_of(work, "text"),
        "photo": work.photo_url,
        "service": service,
        "name": row["name"],
        "name_lang": row["name_lang"],
        "request": row["request"],
        "per_person": service.pricing_mode == "per_person",
        "variant": variant,
        "master": works.master(work),
        "query": "?" + tail.lstrip("&") if tail else "",
        **price,
    }


_PRICE = ("cents", "price", "minutes", "minutes_to", "from", "season", "season_lang")
_PRICE += ("variant_name", "variant_lang")


def groups(tenant, *, tail="", also=None) -> list[dict]:
    """Разделы прайса, в которых есть работы; внутри — порядок владельца. `rest` — услуги раздела,
    которых на фото нет; `also` — работа, которую открыли по ссылке, даже сверх предела."""
    shown, found = {}, list(works.visible()[:MAX_WORKS])
    if also is not None and all(w.pk != also for w in found):
        found += works.visible().filter(pk=also)
    for work in found:
        shown.setdefault(work.service_id, []).append(work)
    day, out = timezone.localdate(), []
    for section in _sections(tenant, tail):
        cards = [
            _card(w, r, day, tail) for r in section["rows"] for w in shown.get(r["service"].pk, ())
        ]
        cards.sort(key=lambda c: (c["work"].sort_order, -c["work"].created_at.timestamp()))
        rest = [r for r in section["rows"] if r["service"].pk not in shown]
        out.append({**section, "key": section.get("slug", ""), "works": cards, "rest": rest})
    return out


def _own_minutes(card) -> bool:
    """Запись по ссылке длится столько же, сколько сама услуга: ближайшее время посчитано для неё."""
    service = card["service"]
    variant = card["variant"] or salon_termin.default_variant(service)
    return pricing.effective_minutes(service, variant) == service.duration_minutes


def _with_free(cards, tenant, *, by_master=None) -> list[dict]:
    """Ближайшее время у любого мастера; у `by_master` — у того, кто сделал работу, если он эту
    услугу ведёт онлайн (`own_time`): рядом с именем чужое время не ставим."""
    times = next_free.current(tenant)
    found = availability.earliest_by_service(times)
    today = timezone.localdate()
    for c in cards:
        start = None
        if not c["request"] and _own_minutes(c):
            start = found.get(c["service"].pk)
            if c is by_master and c["master"] is not None:
                own = times.get((c["service"].pk, c["master"].pk))
                c["own_time"], start = own is not None, own or start
        day = timezone.localtime(start).date() if start else None
        c.update(free=start, today=day == today, tomorrow=day == today + timedelta(days=1))
    return cards


def home(tenant, *, tail="") -> dict | None:
    """Главная без времени (она лежит в кэше). None — показать нечего: блоки рисуются как обычно."""
    found = [g for g in groups(tenant, tail=tail) if g["works"]]
    cards = sorted(
        (c for g in found for c in g["works"]),
        key=lambda c: (c["work"].sort_order, -c["work"].created_at.timestamp()),
    )
    if not cards:
        return None
    return {
        "lead": cards[0],
        "two": cards[1:HOME_TOP],
        "wide": cards[HOME_TOP] if len(cards) > HOME_TOP else None,
        # фото раздела во фразе — не то, что уже стоит на первом экране, если есть из чего выбрать
        "kinds": [
            {
                **g,
                "photo": next((c for c in g["works"] if c not in cards[:HOME_TOP]), g["works"][0]),
            }
            for g in found
        ],
        "total": len(cards),
        "tail": tail,
    }


def fresh(tenant) -> list[dict]:
    """Время работ для главной после кэша (`public_views.wer_frei`)."""
    cards = _with_free([c for g in groups(tenant) for c in g["works"]], tenant)
    return [c for c in cards if c["free"]]


def page(tenant, asked="", *, tail="", with_times=True) -> dict | None:
    """Все работы по видам и отбор по виду (`?art=`); None — работ нет."""
    everything = groups(tenant, tail=tail)
    found = [g for g in everything if g["works"]]
    if not found:
        return None
    chosen = next((g["key"] for g in found if g["key"] and g["key"] == asked), "")
    shown = [g for g in found if not chosen or g["key"] == chosen]
    if with_times:
        _with_free([c for g in shown for c in g["works"]], tenant)
    return {
        "kinds": shown,
        "filters": [
            {"key": g["key"], "name": g["name"], "name_lang": g.get("name_lang", "")}
            | {"count": len(g["works"]), "selected": g["key"] == chosen}
            for g in found
            if g["key"]
        ],
        "total": sum(len(g["works"]) for g in found),
        "chosen": chosen,
        "rest": [] if chosen else [r for g in everything for r in g["rest"]],
        "tail": tail,
    }


def detail(tenant, pk, *, tail="", with_times=True) -> dict | None:
    """Страница одной работы: цена по длине, кто сделал, похожие. None — работы на сайте нет."""
    found = [g for g in groups(tenant, tail=tail, also=pk) if g["works"]]
    kind = next((g for g in found if any(c["pk"] == pk for c in g["works"])), None)
    if kind is None:
        return None
    card = next(c for c in kind["works"] if c["pk"] == pk)
    others = [c for g in (kind, *(g for g in found if g is not kind)) for c in g["works"]]
    similar = [c for c in others if c is not card][:SIMILAR]
    if with_times:
        _with_free([card, *similar], tenant, by_master=card)
    mine = f"&arbeit={pk}{tail}"
    if card.get("own_time"):  # «von Fenja» с её временем — к ней и записываем
        mine = f"&resource={card['master'].pk}{mine}"
    service, day = card["service"], timezone.localdate()
    lengths = []
    for v in price_menu.choices(pricing.active_variants(service)):
        query = price_menu._query(v, mine)
        on_photo = v == card["variant"] and card["work"].with_variant
        offer = {**price_menu.price_on(service, v, day), "query": query, "on_photo": on_photo}
        lengths.append(offer)
    return {
        "w": card,
        "kind": kind,
        "lengths": lengths if len(lengths) > 1 else [],
        "book": price_menu._query(card["variant"], mine),
        "similar": similar,
        "tail": tail,
    }


def menu(tenant) -> dict | None:
    """Раздел меню «Arbeiten»: сами работы рядами по видам, без времени (меню в кэше)."""
    found = [g for g in groups(tenant) if g["works"]]
    if not found:
        return None
    rows = []
    for g in found:
        cents = [c["cents"] for c in g["works"] if c["cents"] and not c["request"]]
        many = len(set(cents)) > 1 or any(c["from"] for c in g["works"])
        few = {"photos": g["works"][:MENU_PHOTOS], "count": len(g["works"])}
        rows.append({**g, **few, "low": min(cents, default=0) / 100, "many": many})
    return {"arbeiten": rows, "total": sum(r["count"] for r in rows)}


def booking(raw, data, tenant) -> dict | None:
    """Работа из адреса страницы записи (`?arbeit=`) — только видимая и только этой услуги — и
    ближайшие промежутки на всю длину визита: по одному на день."""
    service, visit = data["service"], data["visit"]
    try:
        work = works.visible().filter(service=service, pk=raw).first() if raw else None
    except (ValueError, TypeError, ValidationError):
        work = None
    if work is None:
        return None
    # страницу рисует и отказ в записи — со своего адреса: путь пишем целиком
    here = reverse("storefront-service-slots", args=[service.pk])
    gaps, when = [], visit["when"]
    for d in (when or {}).get("days", ()):
        if not d["starts"] or len(gaps) == GAPS:
            continue
        picked = d["selected"] and when["slot"] in d["starts"]
        start = when["slot"] if picked else d["starts"][0]
        gaps.append(
            {
                "start": start,
                "end": start + timedelta(minutes=visit["minutes"]),
                "picked": picked,
                "href": here
                + price_menu.link(
                    data["choice"],
                    tag=timezone.localtime(start).date().isoformat(),
                    slot=start.isoformat(),
                ),
            }
        )
    return {
        "work": work,
        "title": work.title_localized(),
        "title_lang": price_menu.lang_of(work, "title"),
        "photo": work.photo_url,
        "gaps": gaps,
    }

"""FB-34.50.3: главная и меню устройства «Preisliste» — выписка из прайса и «кто свободен».

Строки и цены — `price_menu` (второго расчёта нет). Свободное время в кэш страниц не попадает:
«Ihr Besuch» считает его только для адреса с выбранной услугой (такой адрес кэш обходит), а
«кто свободен» приходит отдельным запросом (`public_views.wer_frei`)."""

from datetime import timedelta

from django.utils import timezone

from apps.core import ratelimit, readiness

from . import price_menu, pricing, team_link
from .models import Service

#: Первый экран — самый верх прайса, ниже — ещё разделы с фото; остальное за кнопкой.
START_ROWS = 5
MORE_SECTIONS = 2
MORE_ROWS = 4
MENU_ROWS = 5
#: Расклад времени считается для каждого ответа и без входа — свой предел на посетителя.
TIMES_LIMIT, TIMES_WINDOW = 120, 60


def times_allowed(request, *, picked=None) -> bool:
    """Показывать ли дни и времена: касса записи открыта и посетитель не перебирает адреса.
    Сверх предела страница остаётся — без времён, с кнопкой «Termin wählen»."""
    if not readiness.sell_allowed(request.tenant, "termine"):
        return False
    if not (request.GET.get("leistung") if picked is None else picked):
        return True
    return not ratelimit.hit(
        "besuch", ratelimit.client_net(request), limit=TIMES_LIMIT, window=TIMES_WINDOW
    )


def context(request, *, tail="", with_start=True) -> dict | None:
    """Прайс для главной: `start` — строки первого экрана, `more` — разделы ниже, `price_total` —
    сколько услуг всего. None — услуг нет. `with_start=False` — первый экран занят баннером
    владельца: разделы ниже начинаются с первого."""
    base = Service.objects.filter(is_active=True)
    data = price_menu.context(
        pricing.with_active_variants(base),
        base,
        request.tenant,
        request.GET,
        tail=tail,
        with_times=times_allowed(request),
    )
    sections = data.pop("price_sections")
    if not sections:
        return None
    first = sections[0]
    rest = sections[1:] if with_start else sections
    return {
        **data,
        "with_start": with_start,
        "start": {**first, "rows": first["rows"][:START_ROWS]},
        "more": [{**s, "rows": s["rows"][:MORE_ROWS]} for s in rest[:MORE_SECTIONS]],
        "price_total": sum(len(s["rows"]) for s in sections),
    }


def menu(tenant) -> dict | None:
    """Раздел «Preise» в панели меню: разделы, услуги с низшей ценой; None — услуг нет."""
    from django.http import QueryDict

    base = Service.objects.filter(is_active=True)
    data = price_menu.context(
        pricing.with_active_variants(base), base, tenant, QueryDict(), with_times=False
    )
    day = timezone.localdate()
    out = []
    for s in data["price_sections"]:
        rows = []
        for r in s["rows"]:
            low, many = price_menu.lowest(r["service"], day)
            rows.append({**r, "low": 0 if r["request"] else low / 100, "low_from": many})
        prices = [r["low"] for r in rows if r["low"]]
        out.append(
            {
                **s,
                "count": len(rows),
                "low": min(prices, default=0),
                "low_from": len(set(prices)) > 1 or any(r["low_from"] for r in rows if r["low"]),
                "rows": rows[:MENU_ROWS],
            }
        )
    if not out:
        return None
    return {"sections": out, "total": sum(s["count"] for s in out)}


def people(team, tenant, *, with_free=True) -> list[dict]:
    """Люди команды, к которым можно записаться, — кто раньше свободен, тот выше; без
    свободного времени — в конце. Связи с мастером ни у кого нет — пустой список."""
    # место в команде владельца — по нему ищется перевод роли (`item_lang`)
    team = [{**m, "pos": i} for i, m in enumerate(team or []) if isinstance(m, dict)]
    rows = []
    for m in team_link.members(team, tenant, with_free=with_free, bookable_only=True):
        info = m.get("booking")
        if info:
            service = info["free_service"]
            lang = price_menu.lang_of(service, "name") if service is not None else ""
            rows.append({**m, "booking": {**info, "free_lang": lang}})
    if not with_free:
        return rows
    far = timezone.now() + timedelta(days=3650)
    return sorted(rows, key=lambda m: m["booking"]["free"] or far)

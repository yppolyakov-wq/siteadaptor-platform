"""FB-34.50.10: устройство «Auszeit» — вход через время: сколько минут есть у гостя и что в них
помещается. Только показ: цена и минуты — `price_menu`, свободное время — `availability`."""

import re
from datetime import timedelta

from django.http import QueryDict
from django.urls import reverse
from django.utils import timezone

from . import availability, next_free, price_menu, pricing
from .models import Service

#: Ступени: (ключ, минут меньше чем). У другого салона будут 45 и 75 минут — они попадают в среднюю
#: и длинную; на экране стоят настоящие минуты услуг, а не 30 / 60 / 90.
STEPS = (("kurz", 45), ("mittel", 75), ("lang", None))
#: Ширина карточки в четвертях ряда: длительность видна раньше, чем прочитана.
SPAN = {"kurz": 1, "mittel": 2, "lang": 3}
ROW = 4
#: Сколько услуг ступени стоит на главной: выбранной — карточками, остальных — строками.
HOME_CARDS = 3
HOME_ROWS = 3
#: Больше кружков рядом с минутами не рисуем: три часа и пять часов глаз не различает.
MAX_CIRCLES = 3
#: Страница процедуры: первое свободное время скольких дней стоит в «Für mich».
NEXT_DAYS = 3
#: Строк-дней на оси страницы записи.
AXIS_DAYS = 6
#: Услуг в столбце меню.
MENU_ROWS = 4
#: Столько услуг с длинами страница записи показывает сразу все; больше — отбором по ступени.
ALL_OFFERS = 8


def step_of(minutes: int) -> str:
    return next(key for key, below in STEPS if below is None or minutes < below)


def circles(minutes: int) -> list[int]:
    """Час — полный кружок, остаток — его доля в процентах: 90 минут → [100, 50]."""
    hours, rest = divmod(minutes, 60)
    return ([100] * hours + ([round(rest / 60 * 100)] if rest else []))[:MAX_CIRCLES]


#: Имя варианта — только минуты. «90 Min. mit Öl» говорит больше: такое имя прятать нельзя.
MINUTES_NAME = re.compile(r"\s*(\d+)\s*(?:min(?:\.|uten)?|['′])?\s*", re.IGNORECASE)


def durations(service, day) -> list[dict]:
    """Длины услуги (30 / 60 / 90 минут) с ценой на день — если варианты называют именно минуты.
    Варианты «Langhaar» или «mit Öl» минутами не подписать: у таких услуг всё по-прежнему."""
    found = []
    for v in price_menu.choices(pricing.active_variants(service)):
        data = price_menu.amounts(service, v, day)
        if v is not None:
            named = MINUTES_NAME.fullmatch(str(v.name))
            if named is None or int(named[1]) != data["minutes"]:
                return []
        found.append(
            {
                "variant": v,
                "minutes": data["minutes"],
                "circles": circles(data["minutes"]),
                "cents": data["cents"],
                "price": data["cents"] / 100,
                "step": step_of(data["minutes"]),
                "per_person": service.pricing_mode == "per_person",
                **price_menu.season_of(service, day),
            }
        )
    if len({d["minutes"] for d in found}) != len(found) or len(found) < 2:
        return []
    return sorted(found, key=lambda d: d["minutes"])


def _at(row, lengths) -> dict:
    """Строка услуги одной длины (или нескольких близких). `other` — это не длина самой услуги:
    ближайшее время считается для неё, другой длине его не обещаем."""
    own = next((d for d in lengths if d["variant"] == row["variant"]), None)
    lead, high = own or lengths[0], max(d["minutes"] for d in lengths)
    cents = min(d["cents"] for d in lengths)
    return {
        **row,
        **{k: lead[k] for k in ("variant", "step", "query")},
        "minutes": lengths[0]["minutes"],
        "minutes_to": high if high != lengths[0]["minutes"] else 0,
        "circles": lengths[0]["circles"],
        "cents": cents,
        "price": cents / 100,
        "from": len({d["cents"] for d in lengths}) > 1,
        "lengths": [],
        "other": own is None,
    }


def _by_length(rows) -> list[dict]:
    """Услуга с длинами стоит в каждой ступени, где у неё есть время, — со своей ценой."""
    out = []
    for r in rows:
        if not r["lengths"]:
            out.append(r)
            continue
        for key, _below in STEPS:
            own = [d for d in r["lengths"] if d["step"] == key]
            if own:
                out.append(_at(r, own))
    return out


def _base_length(row) -> dict:
    """Услуга с длинами — той длины, для которой посчитано ближайшее время."""
    own = [d for d in row["lengths"] if d["variant"] == row["variant"]]
    if not own:
        return row
    near = sum(d["step"] == own[0]["step"] for d in row["lengths"]) > 1
    return {**_at(row, own), "name_minutes": near}  # карточка «45–60 Min.»: чьё это время


def _shown(row, day, tail="") -> dict:
    """Строка прайса карточкой: у услуги с вариантами — «ab» и минуты от и до."""
    span = price_menu.price_range(row["service"], day)
    season = price_menu.season_of(row["service"], day)
    # сезонная цена верна для своего дня — ссылка длины ведёт на него же
    tail = (f"&tag={day.isoformat()}" if season.get("season") else "") + tail
    if span["minutes_to"] == span["minutes"]:
        span["minutes_to"] = 0
    return {
        **row,
        **season,
        **span,
        "step": step_of(pricing.effective_minutes(row["service"], row["variant"])),
        "circles": circles(span["minutes"]),
        "photo": row["service"].image_url,
        "lengths": [
            {**d, "query": price_menu._query(d["variant"], tail)}
            for d in durations(row["service"], day)
        ],
    }


def _steps(rows) -> list[dict]:
    """Ступени, в которых есть услуги, от короткой к длинной."""
    rows, out = _by_length(rows), []
    for key, _below in STEPS:
        own = [r for r in rows if r["step"] == key]
        if not own:
            continue
        low = min(r["minutes"] for r in own)
        high = max(r["minutes_to"] or r["minutes"] for r in own)
        priced = [r["cents"] for r in own if r["cents"]]
        cheapest = min(own, key=lambda r: r["cents"])["service"]
        out.append(
            {
                "key": key,
                "rows": own,
                "minutes": low,
                "minutes_to": high if high != low else 0,
                "circles": circles(low),
                "price": min(priced) / 100 if len(priced) == len(own) else None,
                "per_person": cheapest.pricing_mode == "per_person",
                "from": len(set(priced)) > 1 or any(r["from"] for r in own),
            }
        )
    return out


def _price_rows(tenant, tail="") -> list[dict]:
    base = Service.objects.filter(is_active=True)
    data = price_menu.context(
        pricing.with_active_variants(base), base, tenant, QueryDict(), tail=tail, with_times=False
    )
    return [r for s in data["price_sections"] for r in s["rows"]]


def home(tenant, asked="", *, tail="") -> dict | None:
    """Главная без времени (она лежит в кэше): ступени и что помещается в выбранную. None — услуг,
    на которые можно записаться, нет."""
    today = timezone.localdate()
    rows = _price_rows(tenant, tail)
    steps = _steps([_shown(r, today, tail) for r in rows if not r["request"]])
    if not steps:
        return None
    chosen = next((s for s in steps if s["key"] == asked), None)
    if chosen is None:  # ничего не выбрано: час, а где его нет — ступень, где услуг больше
        chosen = next((s for s in steps if s["key"] == "mittel"), None)
        chosen = chosen or max(steps, key=lambda s: len(s["rows"]))
    place = steps.index(chosen)
    return {
        "steps": [{**s, "selected": s is chosen} for s in steps],
        "chosen": {**chosen, "rows": chosen["rows"][:HOME_CARDS]},
        "rest": [
            {
                **s,
                "shorter": n < place,
                "rows": s["rows"][:HOME_ROWS],
                "more": len(s["rows"]) - HOME_ROWS,
            }
            for n, s in enumerate(steps)
            if s is not chosen
        ],
        "total": len(rows),
        "photo": next((r["photo"] for s in (chosen, *steps) for r in s["rows"] if r["photo"]), ""),
        "tail": tail,
    }


def _with_free(rows, tenant, tail="") -> list[dict]:
    """Ближайшее время каждой услуги и цена на его день — подпись и ссылка из одного значения."""
    # тот же расклад (и та же минутная копия), что у мастеров и других страниц
    found = availability.earliest_by_service(next_free.current(tenant))
    today, out = timezone.localdate(), []
    for r in rows:
        start = None if r["request"] else found.get(r["service"].pk)
        day = timezone.localtime(start).date() if start else today
        out.append(
            {
                **_shown(r, day, tail),
                "free": start,
                "today": day == today,
                "tomorrow": day == today + timedelta(days=1),
            }
        )
    return out


def fresh(tenant, *, with_times=True, tail="") -> list[dict]:
    """Для главной после кэша: услуги с ценой и временем (`public_views.wer_frei`)."""
    if not with_times:
        return []
    rows = [r for r in _price_rows(tenant, tail) if not r["request"]]
    return _linked([_base_length(r) for r in _with_free(rows, tenant, tail)], tail)


def _linked(rows, tail) -> list[dict]:
    for r in rows:
        r["book"] = price_menu._query(r["variant"], tail, r.get("free"))
    return rows


def _steps_of(row) -> set:
    return {d["step"] for d in row["lengths"]} or {row["step"]}


def page(sections, tenant, params, *, tail="", with_times=True) -> dict:
    """Страница услуг: карточки, ширина которых — длительность, и отбор по ступени."""
    rows = [r for s in sections for r in s["rows"]]
    today = timezone.localdate()
    rows = _with_free(rows, tenant, tail) if with_times else [_shown(r, today, tail) for r in rows]
    timed = [r for r in rows if not r["request"]]
    steps = _steps(timed)
    chosen = next((s["key"] for s in steps if s["key"] == params.get("zeit")), "")
    shown = [r for r in timed if not chosen or chosen in _steps_of(r)]
    # цены 30 / 60 / 90 стоят строкой во всю ширину; одна короткая карточка среди строк — дыра в ряду
    wide = any(r["lengths"] for r in timed)
    shown = [{**r, "wide": wide} for r in shown]
    return {
        "cards": _packed(_linked(shown, tail)),
        "requests": [] if chosen else [r for r in rows if r["request"]],
        "filters": [
            {**s, "selected": s["key"] == chosen, "href": price_menu.link(params, zeit=s["key"])}
            for s in steps
        ]
        if len(steps) > 1 or chosen  # отбор из адреса всегда можно снять
        else [],
        "all": price_menu.link(params, zeit=""),
        "chosen": chosen,
    }


def menu(tenant) -> dict | None:
    """Раздел меню «Wie viel Zeit haben Sie?»: ступени с услугами, без времени (меню в кэше)."""
    today = timezone.localdate()
    rows = _price_rows(tenant)
    steps = _steps([_shown(r, today) for r in rows if not r["request"]])
    if not steps:
        return None
    return {
        "zeit": [
            {**s, "rows": s["rows"][:MENU_ROWS], "more": len(s["rows"]) - MENU_ROWS} for s in steps
        ],
        "total": len(rows),
    }


def earliest(cards) -> dict | None:
    """«Als Nächstes frei» в меню: услуга с самым ранним временем."""
    return min((c for c in cards if c.get("free")), key=lambda c: c["free"], default=None)


def _rows_at(service) -> str:
    return reverse("storefront-service-slots", args=[service.pk])


def for_me(data) -> list[dict]:
    """Страница процедуры: первое время ближайших дней. Итог другого времени назван, если он иной:
    считается как у выбранного (сезон, акция, люди, доплаты), ссылка ведёт ровно на это время."""
    from apps.promotions.price_layer import service_promos

    visit = data["visit"]
    when, variant, chosen, out = visit["when"], data["variant"], data["chosen_resource"], []
    if not when:
        return []
    today = timezone.localdate()
    days = [d for d in when["days"] if d["starts"]]
    at = next((i for i, d in enumerate(days) if d["day"] >= when["day"]), 0)
    at = min(at, max(0, len(days) - NEXT_DAYS))  # выбран последний день — видны и прежние
    service, promos = visit["service"], service_promos(visit["service"])
    for d in days[at : at + NEXT_DAYS]:
        picked = bool(d["selected"] and when["slot"])
        start = when["slot"] if picked else d["starts"][0]
        cents = price_menu.amounts(service, variant, d["day"])["cents"]
        promo = price_menu.promo_of(
            service, variant, start, cents, chosen and chosen.pk, promos=promos
        )
        total = promo.get("price", cents / 100) * visit["persons"]
        total += sum(e["price"] for e in visit["extras"])
        out.append(
            {
                "start": start,
                "picked": picked,
                "today": d["day"] == today,
                "tomorrow": d["day"] == today + timedelta(days=1),
                "price": total if round(total * 100) != round(visit["total"] * 100) else None,
                "href": _rows_at(service)
                + price_menu.link(
                    data["choice"],
                    variante=str(variant.pk) if variant is not None else "",
                    tag=d["day"].isoformat(),
                    slot=start.isoformat(),
                ),
            }
        )
    return out


def booking(data, tenant, *, tail="") -> dict:
    """Страница записи: услуги той же длины и свободные часы дней на одной оси. У услуги с длинами
    рядом стоят её 30 / 60 / 90, а услуги — все, если их немного."""
    visit, params = data["visit"], data["choice"]
    service, here = visit["service"], _rows_at(visit["service"])
    day = visit["day"]
    rows = [_shown(r, day, tail) for r in _price_rows(tenant, tail) if not r["request"]]
    lengths = durations(service, day)
    everything = bool(lengths) and len(rows) <= ALL_OFFERS
    steps = [] if everything else _steps(rows)
    own = next((s["key"] for s in steps if any(r["service"] == service for r in s["rows"])), "")
    if lengths:
        own = step_of(visit["base_minutes"])
    chosen = next((s["key"] for s in steps if s["key"] == params.get("zeit")), own)
    offers = next((s["rows"] for s in steps if s["key"] == chosen), [])
    if everything:  # выбранная длина остаётся, где она у услуги есть
        offers = []
        for r in rows:
            same = [d for d in r["lengths"] if d["minutes"] == visit["base_minutes"]]
            offers.append(_at(r, same) if same else _base_length(r))
    for r in offers:
        r["selected"] = r["service"] == service and (
            not lengths or r["minutes"] == visit["base_minutes"]
        )
        # день гостя остаётся: у другой услуги ищем время с него же; вариант и доплаты — свои
        stay = f"&tag={day.isoformat()}" if params.get("tag") else ""
        r["href"] = _rows_at(r["service"]) + price_menu._query(r["variant"], stay + tail)
    return {
        "offers": offers if len(rows) > 1 else [],
        "filters": [
            {
                **s,
                "selected": s["key"] == chosen,
                "href": here + price_menu.link(params, zeit=s["key"]),
            }
            for s in steps
        ]
        if len(steps) > 1
        else [],
        "lengths": [
            {
                **d,
                "selected": d["variant"] == data["variant"],
                "href": here
                + price_menu.link(
                    params,
                    variante=str(d["variant"].pk) if d["variant"] else "",
                    slot="",
                    zeit="",
                ),
            }
            for d in lengths
        ],
        "axis": _axis(visit["when"], params, here),
    }


def _axis(when, params, here) -> dict | None:
    """Дни строками, часы столбцами: в часе — первое свободное время (у выбранного дня — выбранное).
    Остальные времена выбранного дня страница показывает ниже."""
    if not when:
        return None
    found = {d["day"]: [timezone.localtime(s) for s in d["starts"]] for d in when["days"]}
    hours = [s.hour for starts in found.values() for s in starts]
    first, last = min(hours), max(hours)
    days = []
    for d in when["days"]:
        cells = {}
        for s in found[d["day"]]:
            if s.hour not in cells or s == when["slot"]:
                cells[s.hour] = s
        days.append(
            {
                **d,
                "cells": [
                    {
                        "start": s,
                        "col": hour - first + 1,
                        "selected": s == when["slot"],
                        "href": here
                        + price_menu.link(params, tag=d["day"].isoformat(), slot=s.isoformat()),
                    }
                    for hour, s in sorted(cells.items())
                ],
            }
        )
    day = next((d for d in days if d["selected"]), None)
    return {
        "hours": list(range(first, last + 1)),
        "cols": last - first + 1,
        "days": days,
        # в часе бывает несколько времён — тогда все времена дня стоят списком
        "all_times": bool(day) and day["free"] > len(day["cells"]),
    }


def _span(row) -> int:
    return ROW if row.get("wide") else SPAN[row["step"]]


def _packed(rows) -> list[dict]:
    """Порядок владельца, но ряд полный: в остаток ряда встаёт первая услуга, которая влезает."""
    rest, out, left = list(rows), [], ROW
    while rest:
        fit = next((r for r in rest if _span(r) <= left), None)
        if fit is None:
            left = ROW
            continue
        rest.remove(fit)
        out.append(fit)
        left = (left - _span(fit)) or ROW
    return out

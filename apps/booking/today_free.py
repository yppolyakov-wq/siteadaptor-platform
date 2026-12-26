"""FB-34.50.6: «Heute frei» — вход через время: свободные времена дня по всем услугам сразу.

Своей сетки здесь нет: старты — `availability.day_starts` (то же правило, что у страницы времени),
цена и минуты — `price_menu`/`pricing`, как спишет `service_book`. Подсказка для показа: запись
проверяет время заново. Выбор гостя живёт в адресе (`tag`, `slot`, `leistung`)."""

import math
import re
from datetime import timedelta
from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import pgettext

from apps.core.archetypes import primary_service_action

from . import availability, free_days, price_menu, pricing
from .models import Resource, Service

#: Сколько дней читаем разом; пусто — прыгаем к первому свободному дню.
SCAN_DAYS = 14
#: Дальше этого дня по адресу не считаем.
MAX_AHEAD = 366
OTHER_DAYS = 4
#: Времён в одной части дня; остальные — на странице услуги.
PER_PART = 3
#: Соседние времена не ближе этого шага (минут): иначе строка — почти одинаковые кнопки.
MAX_STEP = 60
NOON, EVENING = 12, 17
FEATURES = 2


def _offers(tenant, day) -> dict:
    """{service_pk: услуга с длиной и вариантом} — всё, на что можно записаться сразу."""
    rows = pricing.with_active_variants(Service.objects.filter(is_active=True))
    rows = price_menu._with_menu_data(rows.order_by("created_at", "name", "id"), day)
    out = {}
    for s in rows:
        if primary_service_action(s, tenant) == "request":
            continue
        variant = next((v for v in pricing.active_variants(s) if price_menu.plain_variant(v)), None)
        out[s.pk] = {
            "service": s,
            "variant": variant,
            "minutes": pricing.effective_minutes(s, variant),
            "name": s.name_localized(),
            "lang": price_menu.lang_of(s, "name"),
        }
    return out


def _scan(offers, tenant, asked):
    """{день: {(услуга, мастер): старты}} — ближайшие дни со временем и день, названный гостем."""
    services = [o["service"] for o in offers.values()]
    minutes = {pk: o["minutes"] for pk, o in offers.items()}

    def days(first, last, limit=None):
        return availability.day_starts(
            services, first, last, minutes=minutes, tenant=tenant, limit=limit
        )

    today = timezone.localdate()
    grid = days(today, today + timedelta(days=SCAN_DAYS - 1), OTHER_DAYS + 1)
    if not grid:
        ahead = availability.next_free_map(services, tenant=tenant)
        if not ahead:
            return {}
        first = max(today, timezone.localtime(min(ahead.values())).date())
        grid = days(first, first + timedelta(days=SCAN_DAYS - 1), OTHER_DAYS + 1)
    if asked and asked not in grid and today <= asked <= today + timedelta(days=MAX_AHEAD):
        grid = {**grid, **days(asked, asked)}
    return grid


def _windows(pairs, offers) -> dict:
    """{старт: окно} дня: все услуги, на которые в это время есть мастер. Мастер — тот, у кого
    помещается больше: визит по возможности остаётся у одного человека."""
    fits = {}
    for (service_pk, resource_pk), starts in pairs.items():
        for start in starts:
            fits.setdefault(start, {}).setdefault(resource_pk, set()).add(service_pk)
    out = {}
    for start in sorted(fits):
        masters = {}
        for resource_pk in sorted(
            fits[start],
            key=lambda r: (
                -max(offers[s]["minutes"] for s in fits[start][r]),
                -len(fits[start][r]),
                str(r),
            ),
        ):
            for service_pk in fits[start][resource_pk]:
                masters.setdefault(service_pk, resource_pk)
        services = [pk for pk in offers if pk in masters]
        out[start] = {
            "start": start,
            "masters": masters,
            "services": services,
            "minutes": max(offers[pk]["minutes"] for pk in services),
        }
    return out


def _one_name(window, names, service_pk=None) -> str:
    """Имя мастера: у выбранной услуги — её мастер, без услуги — только если он один на всё."""
    masters = window["masters"]
    if service_pk in masters:
        return names.get(masters[service_pk], "")
    found = set(masters.values())
    return names.get(found.pop(), "") if len(found) == 1 else ""


def _shown(windows, chosen) -> list[list]:
    """Времена по частям дня: не чаще шага, не больше `PER_PART`, с выбранным гостем временем."""
    parts = [[], [], []]
    for start, w in windows.items():
        hour = timezone.localtime(start).hour
        parts[0 if hour < NOON else 1 if hour < EVENING else 2].append(w)
    out = []
    for rows in parts:
        kept = []
        for w in rows:
            step = timedelta(minutes=min(kept[-1]["minutes"], MAX_STEP)) if kept else None
            if not kept or w["start"] >= kept[-1]["start"] + step:
                kept.append(w)
        if len(kept) > PER_PART:
            kept = [kept[0], kept[len(kept) // 2], kept[-1]]
        mine = next((w for w in rows if w["start"] == chosen), None)
        if mine is not None and mine not in kept:  # выбранное не пропадает из-под пальца
            near = min(kept, key=lambda w: abs(w["start"] - chosen))
            kept = sorted([w for w in kept if w is not near] + [mine], key=lambda w: w["start"])
        out.append(kept)
    return out


def _says(window, offers, longest: int) -> dict:
    """Что помещается в окно — словами: всё, две услуги по именам или «и самая долгая из них»."""
    if window["minutes"] == longest and len(window["services"]) == len(offers):
        return {"all": True}
    names = [offers[pk] for pk in window["services"]]
    if len(names) <= 2:
        return {"names": names}
    return {"upto": max(names, key=lambda o: o["minutes"])}


def _picked(window, offers, params, day, tail) -> dict:
    """Услуги к выбранному времени с ценой ИМЕННО на него и ссылкой на запись."""
    from apps.promotions.price_layer import service_promos_map

    promos = service_promos_map(window["services"])
    asked = params.get("leistung") or ""
    rows, chosen = [], None
    for pk in window["services"]:
        o = offers[pk]
        cents = price_menu.amounts(o["service"], o["variant"], day)["cents"]
        row = {
            **o,
            "price": cents / 100,
            "per_person": o["service"].pricing_mode == "per_person",
            **price_menu.season_of(o["service"], day),
            **price_menu.promo_of(
                o["service"],
                o["variant"],
                window["start"],
                cents,
                window["masters"][pk],
                promos=promos.get(pk, []),
            ),
            "selected": str(pk) == asked,
            "href": _link(params, leistung=str(pk), slot=window["start"], day=day),
        }
        if row["selected"]:
            query = {"tag": day.isoformat(), "slot": window["start"].isoformat()}
            query["resource"] = str(window["masters"][pk])
            if o["variant"] is not None:
                query["variante"] = str(o["variant"].pk)
            row["book"] = "?" + urlencode(query) + tail
            chosen = row
        rows.append(row)
    return {"services": rows, "service": chosen}


def _link(params, *, day=None, slot=None, leistung="") -> str:
    return price_menu.link(
        params,
        tag=day.isoformat() if day else "",
        slot=slot.isoformat() if slot else "",
        leistung=leistung,
        zeiten="",
    )


def board(tenant, params, *, tail="") -> dict | None:
    """Всё для первого экрана: день, времена по частям дня, услуги к выбранному времени и
    ближайшие другие дни. None — онлайн свободного времени нет вовсе."""
    today = timezone.localdate()
    offers = _offers(tenant, today)
    asked_day = free_days._date(params.get("tag"))
    grid = _scan(offers, tenant, asked_day) if offers else {}
    if not grid:
        return None
    day = asked_day if asked_day in grid else min(grid)
    windows = _windows(grid[day], offers)
    asked = free_days._start(params.get("slot"))
    chosen = next((s for s in windows if s == asked), None)
    masters = {
        r.pk: r.name
        for r in Resource.objects.filter(is_active=True, type=Resource.TYPE_STAFF).only("name")
    }
    longest = max(o["minutes"] for o in offers.values())
    parts = []
    names = (("vm", _("Vormittag")), ("nm", _("Nachmittag")), ("ab", _("Abend")))
    for (key, name), rows in zip(names, _shown(windows, chosen), strict=True):
        times = [
            {
                **w,
                "master": _one_name(w, masters),
                "selected": w["start"] == chosen,
                "says": _says(w, offers, longest),
                # шире поле — дольше окно; ниже трети ширины подпись не помещается
                "width": max(34, round(100 * w["minutes"] / longest)),
                "href": _link(params, day=day, slot=w["start"], leistung=params.get("leistung")),
            }
            for w in rows
        ]
        if times:
            parts.append({"key": key, "name": name, "times": times})
    pick = None
    if chosen is not None:
        window = windows[chosen]
        pick = {"start": chosen, **_picked(window, offers, params, day, tail)}
        mine = pick["service"]["service"].pk if pick["service"] else None
        pick["master"] = _one_name(window, masters, mine)
    others = [
        {"day": d, "start": min(s for starts in grid[d].values() for s in starts)}
        for d in sorted(grid)
        if d != day
    ][:OTHER_DAYS]
    return {
        "day": day,
        "today": day == today,
        "next_day": day != today and day != asked_day,
        "parts": parts,
        "more": sum(len(p["times"]) for p in parts) < len(windows),
        "pick": pick,
        "lost": asked is not None and chosen is None,
        "others": [{**o, "href": _link(params, day=o["day"])} for o in others],
    }


def page(request, *, tail="") -> dict:
    """Доска для ответа с выбором в адресе и для куска `public_views.heute_frei`. Нет доски —
    называем настоящую причину: запись закрыта, слишком много запросов или времени нет."""
    from apps.core import readiness

    from . import salon_start

    if not readiness.sell_allowed(request.tenant, "termine"):
        return {"closed": True}
    if not salon_start.times_allowed(request, picked=True):
        return {"busy": True}
    return {"board": board(request.tenant, request.GET, tail=tail)}


def on_home(site) -> bool:
    """Стоит ли доска на главной: первый экран включён и показан видом «split»."""
    hero = any(s.get("key") == "hero" and s.get("enabled") for s in site.get("sections") or [])
    return hero and site.get("hero_style") == "split"


def features(tenant) -> list[dict]:
    """Услуги под доской: с фото, без времён (страница в кэше). Фото нет ни у одной — первая.
    Пусто — записаться сразу не на что (услуг нет или все по запросу)."""
    today = timezone.localdate()
    offers = list(_offers(tenant, today).values())
    shown = [o for o in offers if o["service"].image_url][:FEATURES] or offers[:1]
    out = []
    for o in shown:
        cents, more = price_menu.lowest(o["service"], today)
        out.append(
            {
                **o,
                "photo": o["service"].image_url,
                "price": cents / 100,
                "from": more,
                "per_person": o["service"].pricing_mode == "per_person",
                "text": o["service"].description_localized(),
                "text_lang": price_menu.lang_of(o["service"], "description"),
            }
        )
    return out


def by_minutes(sections, tenant, *, tail="", with_times=True) -> dict:
    """FB-34.50.7: строки прайса группами по длительности, у каждой — времена ближайшего дня;
    цена — на день этих времён, минуты — того варианта, который откроет ссылка. Выбора длины на
    странице нет, поэтому у услуги с вариантами цена «ab» и минуты «от — до»."""
    rows = [r for s in sections for r in s["rows"]]
    length = {r["service"].pk: pricing.effective_minutes(r["service"], r["variant"]) for r in rows}
    timed = [r for r in rows if not r["request"]]
    grid, today = {}, timezone.localdate()
    if with_times and timed:
        services = [r["service"] for r in timed]
        last = today + timedelta(days=SCAN_DAYS - 1)
        grid = availability.day_starts(
            services, today, last, minutes=length, tenant=tenant, limit=OTHER_DAYS + 1
        )
    day = min(grid, default=None)
    # не помещается в общий день — у услуги свой ближайший
    own_day, starts = {}, {}
    for d in sorted(grid):
        for (service_pk, _resource), found in grid[d].items():
            if own_day.setdefault(service_pk, d) == d:
                starts.setdefault(service_pk, set()).update(found)
    groups = {}
    for r in rows:
        service = r["service"]
        free = sorted(starts.get(service.pk, ()))
        shown = _apart(free)
        when = own_day.get(service.pk, day or today)
        span = price_menu.price_range(service, when)
        groups.setdefault(None if r["request"] else length[service.pk], []).append(
            {
                **r,
                **price_menu.season_of(service, when),
                **span,
                "span": (span["minutes"], span["minutes_to"])
                if span["minutes"] != span["minutes_to"]
                else None,
                "times": [
                    {"start": t, "query": price_menu._query(r["variant"], tail, t)} for t in shown
                ],
                "more": len(free) - len(shown),
                "other_day": when if free and when != day else None,
            }
        )
    order = sorted(groups, key=lambda m: (m is None, m or 0))  # «по запросу» — в конце
    return {
        "groups": [{"minutes": m, "rows": groups[m]} for m in order],
        "day": day,
        "today": day == today,
    }


def _apart(starts) -> list:
    """Первые времена дня не ближе часа друг к другу."""
    out = []
    for start in starts:
        if not out or start >= out[-1] + timedelta(minutes=MAX_STEP):
            out.append(start)
        if len(out) == PER_PART:
            break
    return out


def _day_word(day) -> str:
    """День внутри фразы: сегодня и завтра — словом."""
    ahead = (day - timezone.localdate()).days
    if ahead in (0, 1):
        return _("morgen") if ahead else _("heute")
    return pgettext("Tag im Satz", "am %(d)s") % {"d": date_format(day, "D j.n.")}


def sentence(visit, tenant, *, people: bool, chosen=None, tail="", with_times=True) -> dict:
    """FB-34.50.7: запись одной фразой. Переводится фраза целиком — порядок слов у языков свой;
    места в ней заполняют услуга, день, время и мастер, каждое меняется отдельно."""
    when = visit["when"]
    slot = when["slot"] if when else None
    words = {"service": visit["name"]}
    if when:
        words["day"] = _day_word(when["day"])
        words["time"] = date_format(timezone.localtime(slot), "H:i") if slot else _("Zeit wählen")
    if people:
        master = visit.get("master") or chosen  # времени ещё нет — мастер всё равно назван
        words["master"] = master.name_localized() if master else _("Egal")
    if slot is None:
        text = " ".join(f"%({key})s" for key in words)
    elif people:
        text = _("%(service)s %(day)s um %(time)s bei %(master)s")
    else:
        text = _("%(service)s %(day)s um %(time)s")
    parts = []
    for n, piece in enumerate(re.split(r"%\((\w+)\)s", text)):
        if n % 2:
            parts.append({"key": piece, "word": words.get(piece, "")})
        elif piece.strip():
            parts.append({"text": piece.strip()})
    return {
        "parts": parts,
        "services": _others(visit["service"], when, tenant, tail, chosen) if with_times else [],
    }


def _others(service, when, tenant, tail, chosen=None, *, longer=0) -> list[dict]:
    """Другие услуги для фразы: день остаётся, время — если услуга в него помещается, выбранный
    мастер — если он её делает (`without` — не делает, и это сказано до нажатия). `longer` —
    минуты уже выбранных доплат."""
    offers = _offers(tenant, timezone.localdate())
    offers.pop(service.pk, None)
    skills = {}
    if chosen is not None:
        for service_pk, resource_pk in Service.resources.through.objects.filter(
            service_id__in=list(offers)
        ).values_list("service_id", "resource_id"):
            skills.setdefault(service_pk, set()).add(resource_pk)
    keeps = {pk for pk in offers if chosen is not None and chosen.pk in skills.get(pk, {chosen.pk})}
    fits = {}
    if when and offers:
        day = when["day"]
        grid = availability.day_starts(
            [o["service"] for o in offers.values()],
            day,
            day,
            minutes={pk: o["minutes"] + longer for pk, o in offers.items()},
            tenant=tenant,
        )
        for (service_pk, resource_pk), starts in grid.get(day, {}).items():
            if service_pk not in keeps or resource_pk == chosen.pk:
                fits.setdefault(service_pk, set()).update(starts)
    out = []
    for pk, o in offers.items():
        same = bool(when and when["slot"] in fits.get(pk, ()))
        query = {"tag": when["day"].isoformat()} if pk in fits else {}
        if same:
            query["slot"] = when["slot"].isoformat()
        if pk in keeps:
            query["resource"] = str(chosen.pk)
        address = reverse("storefront-service-slots", args=[pk])
        out.append(
            {
                **o,
                "same": same,
                "without": chosen.name_localized() if chosen and pk not in keeps else "",
                "href": address + "?" + (urlencode(query) + tail).lstrip("&"),
            }
        )
    return out


def dial(times) -> dict | None:
    """Точки циферблата (12 часов, поле 200×200): часы по кругу и времена на ободе."""
    if not times:
        return None

    def at(minutes, radius):
        angle = math.radians(minutes / 2 - 90)
        return {
            "x": round(100 + radius * math.cos(angle), 1),
            "y": round(100 + radius * math.sin(angle), 1),
        }

    marks = []
    for t in times:
        local = timezone.localtime(t["start"])
        marks.append({**at(local.hour % 12 * 60 + local.minute, 86), "selected": t.get("selected")})
    return {"hours": [{"n": n, **at(n * 60, 62)} for n in range(1, 13)], "marks": marks}

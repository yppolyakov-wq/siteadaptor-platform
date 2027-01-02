"""FB-34.50.8: устройство «Team» — вход через человека: кто что умеет и когда свободен.

Своих правил здесь нет: люди — `team_link` (связь с мастером), цена и минуты — `price_menu`,
свободное время — `availability`. Время — подсказка для показа, запись проверяет его заново.
Цвет человека — его место в команде владельца; хранить его не нужно."""

from datetime import date, timedelta
from uuid import UUID

from django.http import QueryDict
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from . import (
    availability,
    free_days,
    next_free,
    price_menu,
    pricing,
    salon_start,
    salon_termin,
    today_free,
)
from .models import AvailabilityRule, Service

#: Пастельных цветов людей; шестой человек получает цвет первого.
TONES = 5
#: Времён у человека: первое — ближайшее, остальные — не ближе этого шага, чтобы был выбор.
PERSON_TIMES = 3
TIMES_GAP = timedelta(minutes=90)
#: Дней со временем, которые читаем для людей; свободные позже — из общей подсказки «frei ab».
SCAN_DAYS, SCAN_FREE_DAYS = 14, 5
HOME_SERVICES = 6
SERVICE_PEOPLE = 3
#: Услуг в полосе человека на странице команды; все — на его странице.
BAND_SERVICES = 6
MEMBER_DAYS = 6
MEMBER_DAY_TIMES = 4
OTHERS = 2


def _prices(tenant) -> tuple[dict, list, int]:
    """({услуга: строка прайса}, разделы, сколько услуг в прайсе всего); строки и разделы —
    только то, на что можно записаться сразу."""
    base = Service.objects.filter(is_active=True)
    data = price_menu.context(
        pricing.with_active_variants(base), base, tenant, QueryDict(), with_times=False
    )
    sections = [
        {**s, "rows": [r for r in s["rows"] if not r["request"]]} for s in data["price_sections"]
    ]
    total = sum(len(s["rows"]) for s in data["price_sections"])
    return {r["service"].pk: r for s in sections for r in s["rows"]}, sections, total


def _tone(pos: int) -> int:
    return pos % TONES + 1


def _person(member, prices) -> dict:
    master = member["booking"]["resource"]
    role = member.get("role") or ""
    return {
        "pos": member["pos"],
        "tone": _tone(member["pos"]),
        "resource": master,
        "name": member.get("name") or master.name_localized(),
        # роль — из команды сайта (перевод ищет `item_lang`), без неё — должность мастера
        "role": role,
        "title": "" if role else master.title_localized(),
        "title_lang": "" if role else price_menu.lang_of(master, "title"),
        "photo": member.get("photo") or master.photo_url,
        "text": master.bio_localized(),
        "text_lang": price_menu.lang_of(master, "bio"),
        "services": [r for pk, r in prices.items() if pk in member["booking"]["offered"]],
        "times": [],
    }


def people(team, tenant, prices=None) -> list[dict]:
    """Люди команды, к которым можно записаться, — в порядке владельца и без времени."""
    members = salon_start.people(team, tenant, with_free=False)
    if not members:
        return []
    prices = _prices(tenant)[0] if prices is None else prices
    return [_person(m, prices) for m in members]


def _when(start) -> dict:
    """Время словами: «heute», «morgen» или день недели с числом."""
    local, today = timezone.localtime(start), timezone.localdate()
    ahead = (local.date() - today).days
    day = _("heute") if ahead == 0 else _("morgen") if ahead == 1 else date_format(local, "D j.n.")
    return {"start": start, "day": day, "time": date_format(local, "H:i"), "date": local.date()}


def _spread(starts, count: int, gap=TIMES_GAP) -> list:
    kept = []
    for start in starts:
        if not kept or start >= kept[-1] + gap:
            kept.append(start)
        if len(kept) == count:
            break
    return kept


def _free(shown, tenant) -> dict:
    """{мастер: {старт: услуга}} — ближайшие времена людей; услуга — первая по прайсу, на
    которую это время годится."""
    rows = {r["service"].pk: r for p in shown for r in p["services"]}
    if not rows:
        return {}
    today = timezone.localdate()
    grid = availability.day_starts(
        [r["service"] for r in rows.values()],
        today,
        today + timedelta(days=SCAN_DAYS - 1),
        minutes={
            pk: pricing.effective_minutes(r["service"], salon_termin.default_variant(r["service"]))
            for pk, r in rows.items()
        },
        tenant=tenant,
        limit=SCAN_FREE_DAYS,
    )
    order = {pk: n for n, pk in enumerate(rows)}
    out = {}
    for day in sorted(grid):
        for service_pk, resource_pk in sorted(grid[day], key=lambda key: order[key[0]]):
            starts = out.setdefault(resource_pk, {})
            for start in grid[day][service_pk, resource_pk]:
                starts.setdefault(start, []).append(service_pk)
    # свободен позже прочитанных дней — только ближайшее время, из общего кэша
    seen = {(s, r) for r, starts in out.items() for found in starts.values() for s in found}
    last = max(grid, default=today - timedelta(days=1))
    for (service_pk, resource_pk), start in next_free.current(tenant).items():
        if service_pk in order and (service_pk, resource_pk) not in seen:
            if timezone.localtime(start).date() > last:
                out.setdefault(resource_pk, {}).setdefault(start, []).append(service_pk)
    return out


def board(shown, tenant, free=None) -> list[dict]:
    """Люди со временем: кто раньше свободен, тот выше. Без услуг — не показываем."""
    free = _free(shown, tenant) if free is None else free
    out = []
    for p in shown:
        if not p["services"]:
            continue
        starts = free.get(p["resource"].pk, {})
        times = [
            {**_when(s), "service": starts[s][0]} for s in _spread(sorted(starts), PERSON_TIMES)
        ]
        out.append({**p, "times": times, "free": times[0] if times else None})
    late = timezone.now() + timedelta(days=3650)
    return sorted(out, key=lambda p: p["free"]["start"] if p["free"] else late)


def _who_can(shown, free) -> list[dict]:
    """Услуги и люди к ним; `free` пуст — порядок команды, без времени."""
    first = {}  # (услуга, мастер): самое раннее время
    for resource_pk, starts in free.items():
        for start in sorted(starts):
            for service_pk in starts[start]:
                first.setdefault((service_pk, resource_pk), start)
    rows = {}
    for p in shown:
        for r in p["services"]:
            pk = r["service"].pk
            start = first.get((pk, p["resource"].pk))
            row = rows.setdefault(pk, {**r, "people": []})
            row["people"].append({**p, "free": _when(start) if start else None})
    late = timezone.now() + timedelta(days=3650)
    for row in rows.values():
        able = sorted(row["people"], key=lambda p: p["free"]["start"] if p["free"] else late)
        row["people"], row["more"] = able[:SERVICE_PEOPLE], max(0, len(able) - SERVICE_PEOPLE)
    return list(rows.values())


def _price_order(rows, prices) -> list[dict]:
    order = {pk: n for n, pk in enumerate(prices)}
    return sorted(rows, key=lambda r: order[r["service"].pk])


def home(team, tenant) -> dict | None:
    """Главная из кэша: люди и «кто что умеет» без времени. None — записаться не к кому."""
    prices, _sections, total = _prices(tenant)
    shown = [p for p in people(team, tenant, prices) if p["services"]]
    if not shown:
        return None
    services = _price_order(_who_can(shown, {}), prices)
    return {
        "people": shown,
        "services": services[:HOME_SERVICES],
        "total": total,
        "photo": next((r["service"].image_url for r in services if r["service"].image_url), ""),
    }


def fresh(team, tenant, *, with_times=True) -> dict | None:
    """То же со временем — для запроса мимо кэша."""
    prices = _prices(tenant)[0]
    shown = [p for p in people(team, tenant, prices) if p["services"]]
    if not shown:
        return None
    free = _free(shown, tenant) if with_times else {}
    services = _price_order(_who_can(shown, free), prices)
    return {
        "people": board(shown, tenant, free) if with_times else shown,
        "services": services[:HOME_SERVICES],
    }


def page(team, tenant, skill="", *, with_times=True) -> dict:
    """Страница команды: вся команда владельца; у кого есть запись — услуги и время.
    `skill` — раздел прайса: остаются те, кто оказывает хоть одну его услугу."""
    prices, sections, _total = _prices(tenant)
    able = {p["pos"]: p for p in people(team, tenant, prices)}
    if with_times and able:
        able.update({p["pos"]: p for p in board(list(able.values()), tenant)})
    rows = [
        able.get(pos)
        or {
            "pos": pos,
            "tone": _tone(pos),
            "name": m.get("name"),
            "role": m.get("role"),
            "photo": m.get("photo"),
        }
        for pos, m in enumerate(team or [])
        if isinstance(m, dict)
    ]
    skills = _skills(list(able.values()), sections)
    chosen = next((s for s in skills if s["slug"] == skill), None)
    only = {p["pos"] for p in chosen["people"]} if chosen else None
    wanted = chosen["services"] if chosen else ()
    return {
        "people": [
            {
                **p,
                # выбранное умение — первым, а не за «+ N weitere»
                "shown": sorted(
                    p.get("services") or [], key=lambda r: r["service"].pk not in wanted
                )[:BAND_SERVICES],
                "more": max(0, len(p.get("services") or []) - BAND_SERVICES),
            }
            for p in rows
            if only is None or p["pos"] in only
        ],
        "total": len(rows),
        "skills": [{**s, "selected": s is chosen} for s in skills] if len(skills) > 1 else [],
        "all": only is None,
        "bookable": bool(able),
        "week": week_table(list(able.values()), tenant),
    }


def _weekdays(resources, tenant) -> dict:
    """{мастер: {день недели}} по обычному расписанию. Отпуск и болезнь сюда не попадают:
    посетителю видно свободное время, а причина — дело сотрудника."""
    rules = {pk: [] for pk in resources}
    for rule in AvailabilityRule.objects.filter(resource_id__in=resources):
        rules[rule.resource_id].append(rule)
    hours = availability._business_hours(tenant) if any(not r for r in rules.values()) else {}
    today = timezone.localdate()
    week = [today + timedelta(days=n) for n in range(7)]
    return {
        pk: {d.weekday() for d in week if availability._windows(own, d, hours)}
        for pk, own in rules.items()
    }


def _weekday_name(number: int, form: str) -> str:
    return date_format(date(2024, 1, 1) + timedelta(days=number), form)  # 1.1.2024 — понедельник


def week_table(shown, tenant) -> dict | None:
    """«Wer ist wann da?»: дни недели, когда кто-то работает; часов по именам не показываем."""
    works = _weekdays([p["resource"].pk for p in shown], tenant)
    days = sorted(set().union(*works.values()) if works else ())
    if not days or len(shown) < 2:
        return None
    return {
        "days": [{"short": _weekday_name(d, "D"), "name": _weekday_name(d, "l")} for d in days],
        "rows": [{**p, "works": [d in works[p["resource"].pk] for d in days]} for p in shown],
    }


def _uuid(raw):
    try:
        return UUID(str(raw or ""))
    except ValueError:
        return None


def _calendar(service, minutes, person, tenant, first) -> dict | None:
    """Рабочие дни мастера колонками. `first` — с какого дня смотрит гость; None — с сегодня, а
    если до свободного дальше одной страницы — с него. None в ответе — времени нет совсем."""
    today, master = timezone.localdate(), person["resource"]
    last_day = availability.booking_window(service)[1]
    soon = availability.first_free(service, [master], duration_minutes=minutes, tenant=tenant)
    soon = soon.get(master.pk)
    nearest = timezone.localtime(soon).date() if soon else None
    if nearest is None and first is None:
        return None

    def read(start):
        end = max(start, min(last_day, start + timedelta(days=SCAN_DAYS * 2 - 1)))
        grid = availability.service_days(
            service, start, end, duration_minutes=minutes, tenant=tenant, resource=master
        )
        found = [d for d, i in grid.items() if i["state"] not in ("closed", "over", "early")]
        shown = found[:MEMBER_DAYS]
        # работает редко — страница неполная, но дальше прочитанного дни ещё есть
        after = (shown[-1] if len(shown) == MEMBER_DAYS else end) + timedelta(days=1)
        return grid, shown, after

    grid, shown, after = read(min(max(first, today), last_day) if first else today)
    if nearest and (not shown or (first is None and nearest > shown[-1])):
        grid, shown, after = read(nearest)
    days = [{"day": d, "starts": grid[d]["starts"], "state": grid[d]["state"]} for d in shown]
    soon = soon or next((s for d in days for s in d["starts"]), None)
    if soon is None:
        return None
    return {
        "days": days,
        "nearest": soon,
        "from_start": nearest is None or nearest >= shown[0],
        "later": after if after <= last_day else None,
    }


def _others(person, service, minutes, shown, tenant, mine) -> list[dict]:
    """Кто сделает то же в более ранний ДЕНЬ, чем этот мастер."""
    able = [
        p
        for p in shown
        if p["pos"] != person["pos"] and any(r["service"].pk == service.pk for r in p["services"])
    ]
    if not able:
        return []
    free = availability.first_free(
        service, [p["resource"] for p in able], duration_minutes=minutes, tenant=tenant
    )
    out = [{**p, "free": _when(free[p["resource"].pk])} for p in able if p["resource"].pk in free]
    if mine is not None:
        out = [p for p in out if p["free"]["date"] < timezone.localtime(mine).date()]
    return sorted(out, key=lambda p: p["free"]["start"])[:OTHERS]


def member(person, shown, tenant, params, *, with_times=True) -> dict:
    """Страница мастера: услуги, свободные дни под выбранную услугу и кто сделает раньше."""
    rows = person["services"]
    asked = _uuid(params.get("leistung"))
    row = next((r for r in rows if r["service"].pk == asked), None)
    if row is None and rows:
        # не названа — та, на которую у мастера самое раннее время: как «frei ab» на главной
        own = [r["service"].pk for r in rows]
        found = next_free.current(tenant) if with_times else {}
        mine = {s: t for (s, r), t in found.items() if r == person["resource"].pk and s in own}
        best = min(mine, key=lambda s: (mine[s], own.index(s)), default=own[0])
        row = rows[own.index(best)]
    days = sorted(_weekdays([person["resource"].pk], tenant)[person["resource"].pk])
    data = {
        "person": person,
        "picked": row,
        "works": [_weekday_name(d, "D") for d in days],
        "calendar": None,
        "slot": None,
        "lost": False,
        "others": [],
    }
    if row is None or not with_times:
        return data
    service = row["service"]
    minutes = pricing.effective_minutes(service, salon_termin.default_variant(service))
    wanted = free_days._start(params.get("slot"))
    # выбранное время сильнее дня: иначе свободное показалось бы пропавшим
    first = wanted.date() if wanted else free_days._date(params.get("tag"))
    calendar = _calendar(service, minutes, person, tenant, first)
    data["minutes"] = minutes
    data["calendar"] = calendar
    if calendar is not None:
        starts = {s for d in calendar["days"] for s in d["starts"]}
        data["lost"] = wanted is not None and wanted not in starts
        data["slot"] = _when(wanted if wanted in starts else calendar["nearest"])
        for d in calendar["days"]:
            d["times"] = _day_times(d["starts"], data["slot"]["start"])
            d["more"] = len(d["starts"]) - len(d["times"])
        # цена — на день записи: в сезон она другая, чем сегодня
        picked = _on_day(row, data["slot"]["date"])
        data["picked"] = picked
        data["person"] = {**person, "services": [picked if r is row else r for r in rows]}
    data["others"] = _others(
        person, service, minutes, shown, tenant, calendar and calendar["nearest"]
    )
    return data


def visit(data, team, tenant, chosen) -> dict | None:
    """Страница записи, когда мастер уже выбран: его услуги на то же время и кто ещё делает эту.
    `data` — `salon_termin.context`, `team` — команда на языке показа. None — мастера нет или он не из команды: обычный выбор."""
    if chosen is None:
        return None
    prices = _prices(tenant)[0]
    shown = {p["resource"].pk: p for p in people(team, tenant, prices)}
    person = shown.get(chosen.pk)
    if person is None:
        return None
    service, when, day = data["service"], data["visit"]["when"], data["visit"]["day"]
    params = data["choice"]
    same = {}
    if data["visit"]["asked_times"]:
        longer = sum(e["minutes"] for e in data["visit"]["extras"])  # доплаты остаются выбранными
        for o in today_free._others(service, when, tenant, "", chosen, longer=longer):
            same[o["service"].pk] = o["same"]
    services = []
    for r in person["services"]:
        pk = r["service"].pk
        if pk == service.pk:  # цена и минуты — выбранной длины, как в итоге
            now = price_menu.amounts(service, data["variant"], day)
            now = {**r, **now, "price": now["cents"] / 100, "from": False, "minutes_to": None}
            services.append({**now, "href": "", "same": True})
        elif pk in same:
            keep = {"variante": "", "tag": day.isoformat(), "resource": str(chosen.pk)}
            keep["slot"] = when["slot"].isoformat() if same[pk] else ""
            address = reverse("storefront-service-slots", args=[pk])
            href = address + price_menu.link(params, **keep)
            services.append({**_on_day(r, day), "href": href, "same": same[pk]})
    others, able = [], [p["resource"] for p in data["people"] if p["resource"]]
    for n, p in enumerate(p for p in data["people"] if p["resource"] and not p["selected"]):
        if not p["free"]:
            continue
        master = p["resource"]
        # на сайте в команде его может не быть, но услугу он делает — выбрать можно
        known = shown.get(master.pk) or _unlisted(master, len(shown) + n)
        free = _when(p["free"])
        ask = {"tag": free["date"].isoformat(), "slot": p["free"].isoformat()}
        href = reverse("storefront-service-slots", args=[service.pk])
        href += price_menu.link(params, resource=str(master.pk), **ask)
        others.append({**known, "free": free, "href": href})
    return {
        "person": person,
        "services": services if len(services) > 1 else [],
        "others": sorted(others, key=lambda p: p["free"]["start"]),
        "anyone": data["people"][0]["href"] if len(able) > 1 else "",
    }


def _unlisted(master, pos: int) -> dict:
    return {
        "pos": pos,
        "tone": _tone(pos),
        "resource": master,
        "name": master.name_localized(),
        "photo": master.photo_url,
    }


def menu(team, tenant) -> dict | None:
    """Раздел «Team» в панели меню: люди без времени и «Oder nach Wunsch» — раздел прайса и кто
    его умеет."""
    prices, sections, _total = _prices(tenant)
    shown = [p for p in people(team, tenant, prices) if p["services"]]
    if not shown:
        return None
    skills = _skills(shown, sections)
    return {"people": shown, "skills": skills if len(skills) > 1 else []}


def _skills(shown, sections) -> list[dict]:
    """Разделы прайса, которые можно назвать в адресе, и люди, что их оказывают."""
    out = []
    for s in sections:
        services = {r["service"].pk for r in s["rows"]}
        who = [p for p in shown if any(r["service"].pk in services for r in p["services"])]
        if who and s.get("slug"):
            named = {k: s[k] for k in ("name", "name_lang", "slug")}
            out.append({**named, "people": who, "count": len(who), "services": services})
    return out


def _on_day(row, day) -> dict:
    service = row["service"]
    out = {**row, **price_menu.price_on(service, row["variant"], day)}
    if row.get("minutes_to"):  # варианты показаны как «ab»
        out.update(price_menu.price_range(service, day))
    return out


def _day_times(starts, chosen) -> list:
    """Несколько времён дня вразбивку; выбранное гостем среди них есть всегда."""
    if len(starts) <= MEMBER_DAY_TIMES:
        return list(starts)
    step = (len(starts) - 1) / (MEMBER_DAY_TIMES - 1)
    kept = [starts[round(n * step)] for n in range(MEMBER_DAY_TIMES)]
    if chosen in starts and chosen not in kept:
        near = min(kept, key=lambda s: abs(s - chosen))
        kept = sorted([s for s in kept if s != near] + [chosen])
    return kept

"""FB-34.47.3: дизайн кафе «Wohnzimmer» — гость выбирает место, а не товар.

Уголок — обычный онлайн-стол: имя, места, «Bereich», фото и описание из кабинета. Страница — **одна
форма**: уголок, число гостей, день, время и контакт едут вместе, поэтому бронируется то, что видно.
Присланный `ecke` уважаем при любом дизайне: сменили его, пока гость писал, — другой стол молча не
даём. Правила брони прежние (`table_rules`, `public_views.tisch_book`). Чужое устройство — пусто."""

from __future__ import annotations

import re
import uuid
from datetime import timedelta

from django.http import QueryDict
from django.utils import timezone
from django.utils.translation import gettext as _

from . import availability, table_rules, table_wishes
from .breakfast_page import _day, _int, _time
from .models import Resource

LAYOUT = "wohnzimmer"
FOLDER = "storefront/wohnzimmer"
DEFAULT_PARTY = 2
#: из адреса берём только вход; контакт и согласие — никогда (ссылку мог прислать чужой)
ENTRY = ("ecke", "gaeste", "tag", "slot")
#: значение списка «уголок ушёл»: пока гость не выберет сам, ни один стол не подставляем
GONE = "weg"
#: значение скрытой первой кнопки: Enter в поле контакта без скрипта ещё не бронь
ENTER = "enter"
#: зон крупно на главной; остальные — строками уголков ниже
HOME_AREAS = 2
#: свои слова хозяина не переводим, а эти четыре — обычные
AREAS = {"Drinnen", "Draußen", "Terrasse", "Garten"}


def is_on(request, cfg=None) -> bool:
    """Это ли устройство страниц: сохранённое, а при примерке дизайна — то, что примеряют."""
    from apps.tenants import siteconfig, sitetemplates

    if cfg is None:
        cfg = siteconfig.normalize(getattr(request.tenant, "site_config", None))
    return sitetemplates.layout_of(sitetemplates.layout_config(request, cfg)) == LAYOUT


def has_form(request) -> bool:
    """Пришла форма уголка (поле `ecke` есть только в ней), выбран уголок или «egal»."""
    return request.method == "POST" and "ecke" in request.POST


# --- уголки ------------------------------------------------------------------------------


def _by_place(tables) -> list:
    return sorted(tables, key=lambda t: (t.sort_order, t.name))


def area(table) -> dict:
    """«Bereich» словами: обычное слово — на языке гостя, своё — как написал хозяин."""
    from apps.catalog.week_plan import text_lang

    zone = (table.zone or "").strip()
    if zone in AREAS:
        return {"key": zone, "name": _(zone), "lang": ""}
    return {"key": zone, "name": zone, "lang": text_lang({"de": zone})}


def _joined() -> dict:
    """{комбинация: её столы}."""
    out: dict = {}
    for whole, part in Resource.objects.filter(parts__isnull=False).values_list("pk", "parts"):
        out.setdefault(whole, set()).add(part)
    return out


def _shown(online) -> list:
    """Уголки для карточек: онлайн-столы (комбинация — если её показал хозяин) и снятые с онлайна, но
    с фото или описанием: сад зимой виден, кнопки у него нет."""
    from apps.catalog.week_plan import text_lang

    offline = Resource.objects.filter(
        is_active=True,
        type=Resource.TYPE_TABLE,
        seats__isnull=False,
        counts_party_size=False,
        bookable_online=False,
    )
    told = [t for t in offline if t.bio or t.photo_url]
    joined = _joined()
    rows = [t for t in online if t.pk not in joined or t.bio or t.photo_url]
    rows = _by_place([*rows, *told])
    numbered = not any(
        re.search(r"\d", t.name) for t in rows
    )  # «Tisch 4» со своим номером 3 сбил бы
    for n, table in enumerate(rows, 1):
        table.wz_n = n if numbered else 0
        table.wz_area = area(table)
        table.wz_parts = joined.get(table.pk, set())
        table.wz_online = table.bookable_online
        table.wz_lang = text_lang({"de": table.name, **(table.name_i18n or {})})
        table.wz_bio_lang = text_lang({"de": table.bio, **(table.bio_i18n or {})})
        table.wz_free = True
    return rows


def areas(rows) -> list:
    """Уголки по «Bereich» в порядке появления: [{name, lang, corners, seats, photo}]."""
    out: dict = {}
    here = {t.pk for t in rows}
    for table in rows:
        where = table.wz_area
        row = out.setdefault(where["key"], {**where, "corners": [], "seats": 0, "photo": ""})
        row["corners"].append(table)
        if not table.wz_parts & here:  # места комбинации уже посчитаны у её столов
            row["seats"] += table.seats or 0
        row["photo"] = row["photo"] or table.photo_url
    return list(out.values())


# --- главная и панель меню ------------------------------------------------------------------


def home(request, site, evening=None) -> dict:
    """Главная: «Wo möchten Sie sitzen?» — зоны, уголки, набор и ближайший вечер. Столов онлайн нет —
    прежняя главная. Страница кэшируется: сегодняшнее досылает `today`. `evening` — чем спросить
    ближайшее событие: приложение событий знает о бронях, обратной зависимости не заводим."""
    from apps.core import modules

    if not is_on(request, site) or not modules.is_module_active(request.tenant, "booking"):
        return {}
    tables = list(table_rules.online_tables())
    if not tables:
        return {}
    rows = _shown(tables)
    on = {s.get("key") for s in site.get("sections") or [] if s.get("enabled")}
    zones = areas(rows)
    return {
        "wohnzimmer": True,
        "wz_hero": "hero" in on,
        "wz_corners": rows,
        "wz_areas": zones,
        "wz_big": [z for z in zones if z["photo"] and z["name"]][:HOME_AREAS],
        "wz_combo": _combo(request.tenant),
        "wz_evening": evening(request.tenant) if evening and "events" not in on else None,
    }


def _combo(tenant):
    """Первый набор с ценой; «собери сам» цены не имеет, продажа выключена — набора нет."""
    from apps.catalog.combos import active_combos
    from apps.core import modules

    if not modules.is_module_active(tenant, "orders"):
        return None
    return active_combos().prefetch_related(None).filter(free_pool=False).first()


def menu_corners(tenant) -> list:
    """Уголки для панели меню — она на каждой странице, поэтому без свободных времён."""
    tables = list(table_rules.online_tables())
    return _shown(tables) if tables else []


def _opens_today(status, day) -> bool:
    from apps.tenants import openinghours

    return bool(status["next"]) and status["next"][0] == openinghours.weekday_abbr(day.weekday())


def today(request, tables) -> dict:
    """«Heute»: открыто ли и сколько уголков свободно в каждый час — для компании, с которой откроется
    ссылка. Комбинацию не считаем, если её столы посчитаны сами; в часе — начало, когда свободно
    больше всего: «10:30, 3 frei» правда и для 10:30, а не для часа вообще. Касса закрыта — пусто, а не «всё занято»."""
    from apps.core.readiness import sell_allowed

    if not sell_allowed(request.tenant, "tisch"):
        return {"wz_closed_shop": True}
    day = timezone.localdate()
    joined, online = _joined(), {t.pk for t in tables}
    single = [t for t in tables if not joined.get(t.pk, set()) & online]
    party = DEFAULT_PARTY
    if not table_rules.fitting_tables(party, single):
        party = min(t.min_seats or 1 for t in single)
    single = table_rules.fitting_tables(party, single)
    starts: dict = {}
    for slots in availability.free_slots_many(single, day)[day].values():
        for start, _end in slots:
            starts[start] = starts.get(start, 0) + 1
    hours: dict = {}
    for start in sorted(starts):
        row = hours.setdefault(timezone.localtime(start).hour, {"start": start, "n": 0})
        if starts[start] > row["n"]:
            row.update(start=start, n=starts[start])
    rows = [hours[h] for h in sorted(hours)]
    status = request.tenant.open_status()
    return {
        "wz_today": day,
        "wz_party": party,
        "wz_status": status,
        # сегодня рабочий день (уже открыто или ещё откроется), а часов нет — значит, всё занято
        "wz_full": not rows and (not status or status["open"] or _opens_today(status, day)),
        "wz_hours": [
            {
                "start": row["start"],
                "slot": row["start"].isoformat(),
                "n": row["n"],
                "part": round(100 * row["n"] / len(single)),
            }
            for row in rows
        ],
    }


# --- что выбрал гость ----------------------------------------------------------------------


def _fields(request) -> QueryDict:
    """Поля формы; адрес даёт только вход. Кнопка `setze=ecke:<стол>` меняет уголок."""
    if request.method == "POST":
        data = request.POST.copy()
        what, _sep, value = (data.get("setze") or "").partition(":")
        if what == "ecke":
            data["ecke"] = value
        return data
    data = QueryDict(mutable=True)
    for key in ENTRY:
        if key in request.GET:
            data[key] = request.GET[key]
    return data


def _asked_time(data):
    """Начало из радио («начало|конец|предоплата») или из адреса."""
    asked = data.get("zeit") or data.get("vorher") or data.get("slot") or ""
    return _time(asked.split("|")[0])


def _corner(tables, raw):
    """(стол, ушёл ли). Сверяем строкой с уже прочитанными столами: мусор в базу не идёт."""
    raw = (raw or "").strip()
    if not raw:
        return None, False
    found = next((t for t in tables if str(t.pk) == raw), None)
    return found, found is None


def _top(tenant, tables) -> int:
    biggest = max((t.seats for t in tables), default=DEFAULT_PARTY)
    return max(1, min(biggest, table_rules.rules(tenant).get("online_max", biggest), 50))


def _misfit(corner, party: int) -> str:
    """Почему уголок не для такой компании; "" — подходит."""
    if party > corner.seats:
        return _("„%(name)s“ hat %(n)s Plätze, Sie sind %(party)s.") % {
            "name": corner.name_localized(),
            "n": corner.seats,
            "party": party,
        }
    if party < (corner.min_seats or 1):
        return _("„%(name)s“ reservieren wir online ab %(n)s Personen.") % {
            "name": corner.name_localized(),
            "n": corner.min_seats,
        }
    return ""


def choice(request, tables, data) -> dict:
    """Уголок, число, день и время: что выбрано, из чего выбирать и что сказать, если не вышло."""
    tenant, today = request.tenant, timezone.localdate()
    last = today + timedelta(days=availability.DEFAULT_HORIZON_DAYS)
    says, others = [], []
    top = _top(tenant, tables)
    wanted = _int(data.get("gaeste"), min(DEFAULT_PARTY, top))
    party = min(max(wanted, 1), top)
    if wanted > top:
        says.append(
            _("Online reservieren wir bis %(n)s Personen. Für mehr rufen Sie uns bitte an.")
            % {"n": top}
        )
    corner, gone = _corner(tables, data.get("ecke"))
    fitting = table_rules.fitting_tables(party, tables)
    if gone:
        says.append(_("Diese Ecke ist nicht mehr online buchbar. Bitte wählen Sie eine andere."))
        fitting = []
    elif corner is not None:
        why = _misfit(corner, party)
        if why:
            says.append(why)
            others, fitting = _by_place(fitting), []
        else:
            fitting = [corner]
    elif not fitting:
        says.append(
            _(
                "Für %(n)s Personen haben wir online keinen passenden Tisch — bitte rufen Sie uns an."
            )
            % {"n": party}
        )
    free = availability.free_slots_many(tables, today, last)
    # уголок ушёл или мал — дни всё равно показываем, чтобы выбор гостя не исчез со страницы
    able = fitting or others or table_rules.fitting_tables(party, tables)
    open_days = [d for d in sorted(free) if any(free[d].get(t.pk) for t in able)]
    day, raw_day = _day(data.get("tag")), (data.get("tag") or "").strip()
    asked = _asked_time(data)
    if day is None and not raw_day and asked:
        day = asked.date()
    if raw_day and day is None or day and day < today:
        says.append(_("Diesen Tag gibt es nicht mehr. Bitte wählen Sie einen anderen."))
        day = None
    elif day and day > last:
        says.append(_("So weit im Voraus nehmen wir noch keine Reservierung an."))
        day = None
    named = day
    if day is None and open_days:
        day = open_days[0]
    days = sorted({*open_days, day}) if day else []
    times = table_rules.day_times(day, fitting) if day else []
    clock = asked.time() if asked else None
    chosen = next(
        (t for t in times if t["free"] and timezone.localtime(t["start"]).time() == clock), None
    )
    if fitting and not open_days:
        says.append(
            _("In den nächsten Wochen ist hier online nichts mehr frei. Rufen Sie uns bitte an.")
        )
    elif fitting and named and not times:
        says.append(
            _("An diesem Tag ist hier keine Reservierung möglich. Bitte wählen Sie einen anderen.")
        )
    elif fitting and named and not any(t["free"] for t in times):
        says.append(_("An diesem Tag ist hier nichts mehr frei. Bitte wählen Sie einen anderen."))
    elif fitting and clock and chosen is None:
        says.append(
            _("Um %(t)s Uhr ist hier nichts mehr frei. Bitte wählen Sie eine andere Zeit.")
            % {"t": f"{clock:%H:%M}"}
        )
    if corner is not None and fitting and day and chosen is None and (clock or not open_days):
        others = [t for t in _free_at(free, day, clock, party, tables) if t is not corner]
    pays = getattr(tenant, "payments_enabled", False)
    for t in times:
        t["on"] = t is chosen
        cents = t["tables"][0].deposit_cents if t["tables"] else 0
        t["deposit"] = f"{cents / 100:.2f}".replace(".", ",") if cents and pays else ""
        t["value"] = "|".join(
            (t["start"].isoformat(), t["end"].isoformat(), str(cents), "1" if pays else "0")
        )
    return {
        "wz_party": party,
        "wz_numbers": range(1, top + 1),
        "wz_top": top,
        "wz_rule": table_rules.rules(tenant),
        "wz_corner": corner,
        "wz_gone": gone,
        "wz_tables": _by_place(tables),
        "wz_day": day,
        "wz_days": [{"day": d, "free": d in open_days or not times} for d in days],
        "wz_times": times,
        "wz_time": chosen,
        # названное время сейчас не выбрать — помним: после другого уголка или числа оно вернётся
        "wz_before": asked.isoformat() if asked and chosen is None else "",
        # § 312j BGB: без скрипта кнопка одна на все времена — платное хотя бы одно, так и названа
        "wz_pays": any(t["free"] and t["deposit"] for t in times),
        "wz_says": says,
        "wz_others": others,
        "wz_open": {t.pk for t in tables if any(free[d].get(t.pk) for d in free)},
        "wz_phrase": phrase(),
        "wz_seen": seen(party, day, corner.pk if corner else GONE if gone else ""),
    }


def _free_at(free, day, clock, party: int, tables) -> list:
    """Другие годные уголки, свободные в этот день (и час, если он назван)."""
    out = []
    for table in _by_place(table_rules.fitting_tables(party, tables)):
        starts = {timezone.localtime(s).time() for s, _e in free.get(day, {}).get(table.pk) or ()}
        if clock in starts if clock else starts:
            out.append(table)
    return out


def phrase() -> list:
    """Фраза брони кусками: текст и места списков — порядок слов у каждого языка свой."""
    said = _("Wir sind %(gaeste)s, kommen am %(tag)s und sitzen gern hier: %(ecke)s.")
    parts = re.split(r"%\((gaeste|tag|ecke)\)s", said)
    return [{"text": p, "field": ""} if n % 2 == 0 else {"field": p} for n, p in enumerate(parts)]


def seen(party, day, ecke) -> str:
    """Отпечаток выбора, для которого показаны времена: сверяем при отправке."""
    return f"{party}|{day.isoformat() if day else ''}|{ecke or ''}"


def context(request, tables) -> dict:
    """Страница «Ecken» целиком."""
    from apps.core import extras as extras_engine
    from apps.core.readiness import NEUTRAL_MESSAGE, sell_allowed

    data = _fields(request)
    pick = choice(request, tables, data)
    if data.get("setze") == ENTER:
        pick["wz_says"].append(
            _(
                "Noch nicht reserviert. Bitte prüfen Sie Ihre Angaben und tippen Sie auf „Ecke reservieren“."
            )
        )
    if not sell_allowed(request.tenant, "tisch"):  # касса закрыта — говорим сразу, а не после формы
        pick.update(wz_shut=True, wz_times=[], wz_others=[], wz_says=[NEUTRAL_MESSAGE])
    rows = _shown(tables)
    for table in rows:
        table.wz_free = table.pk in pick["wz_open"]
    token = data.get("form_token", "")
    wrong = getattr(request, "booking_error", ("", ""))
    return {
        **pick,
        "wohnzimmer": True,
        "wz_corners": rows,
        "wz_areas": areas(rows),
        "wz_form": data,
        "wz_wishes": table_wishes.WISHES,
        "wz_marked": data.getlist("wunsch"),
        "form_token": token if re.fullmatch(r"[0-9a-f]{32}", token) else uuid.uuid4().hex,
        "event_input": {"extras": data.getlist("extra")},
        "extras": extras_engine.active_for("booking"),
        "error_field": wrong[0],
        "error_text": wrong[1],
    }


# --- отправка ------------------------------------------------------------------------------


def prepare(request) -> None:
    """Поля формы уголка → поля общего ядра брони (`start`, `end`, `party_size`, `kaution`)."""
    data = request.POST.copy()
    start, end, cents, _pays = [*data.get("zeit", "").split("|"), "", "", "", ""][:4]
    data["start"], data["end"], data["kaution"] = start, end, cents
    data["party_size"] = data.get("gaeste", "")
    request.POST = data


def refusal(request, candidates) -> tuple[list, str]:
    """(столы для брони, почему нельзя). Уголок назван — в списке только он: занят или ушёл — отказ,
    другой стол гость выбирает сам."""
    post = request.POST
    party = _int(post.get("party_size"), 1)
    tables = list(table_rules.online_tables())
    corner, gone = _corner(tables, post.get("ecke"))
    if gone:
        return [], _("Diese Ecke ist nicht mehr online buchbar. Bitte wählen Sie eine andere.")
    if corner is not None:
        why = _misfit(corner, party)
        if why:
            return [], why
        candidates = [corner]
    if not _time(post.get("start")) or not _time(post.get("end")):
        return [], _("Wählen Sie noch eine Uhrzeit.")
    if post.get("gesehen") != seen(party, _day(post.get("tag")), post.get("ecke")) or post["start"][
        :10
    ] != post.get("tag"):
        return [], _("Ihre Auswahl hat sich geändert. Bitte prüfen Sie die Zeiten noch einmal.")
    pays = "1" if getattr(request.tenant, "payments_enabled", False) else "0"
    if post["kaution"] != "0" and post.get("zeit", "").split("|")[3:] != [pays]:
        return [], _(
            "Die Anzahlung für diese Zeit hat sich geändert. Bitte prüfen Sie sie noch einmal."
        )
    return candidates, ""

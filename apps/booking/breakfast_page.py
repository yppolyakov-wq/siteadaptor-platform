"""FB-34.50: дизайн кафе «Frühstückstisch» — гость накрывает стол.

Страница стола — **одна форма**: число гостей, день, время, тарелки, имена, пожелания и контакт едут в
ней на каждом шаге, видимые или скрытые. Кнопка `setze` меняет стол и ничего не бронирует; бронь —
кнопка без `setze` (`public_views.tisch_book`, правила те же, что у всех столов). В адресе — только
вход: `?gaeste=4&tag=…&slot=…&teller=<товар>`. Сессию не пишем. Чужое устройство — пустой словарь."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timedelta

from django.utils import timezone
from django.utils.translation import get_language
from django.utils.translation import gettext as _

from . import availability, table_plates, table_rules, table_wishes

LAYOUT = "fruehstueck"
FOLDER = "storefront/fruehstueck"
#: «Welcher Morgen?»: столько ближайших дней со свободным столом
MORNINGS = 4
#: тарелок и общего на главной
HOME_TILES = 6
#: столько мест рисуем вокруг стола; больше — списком
DRAWN = 6
DEFAULT_PARTY = 2
#: поля последнего шага: на других шагах едут скрытыми
LATE_FIELDS = ("name", "phone", "email", "note", "pass_code", "marketing")
LATE_LISTS = ("wunsch", "extra")
#: места вокруг стола, % от его размера: (слева, сверху) центра тарелки
PLACES = {
    1: ((50, 74),),
    2: ((50, 21), (50, 74)),
    3: ((50, 20), (79, 66), (21, 66)),
    4: ((50, 18), (81, 47), (50, 76), (19, 47)),
    5: ((50, 17), (81, 39), (70, 76), (30, 76), (19, 39)),
    6: ((34, 19), (66, 19), (83, 48), (66, 76), (34, 76), (17, 48)),
}
WORDS = " einen zwei drei vier fünf sechs sieben acht neun zehn elf zwölf".split(" ")


def is_on(request, cfg=None) -> bool:
    """Это ли устройство страниц: сохранённое, а при примерке дизайна — то, что примеряют."""
    from apps.tenants import siteconfig, sitetemplates

    if cfg is None:
        cfg = siteconfig.normalize(getattr(request.tenant, "site_config", None))
    return sitetemplates.layout_of(sitetemplates.layout_config(request, cfg)) == LAYOUT


def words(n: int) -> str:
    """«vier» или «4» — словами только по-немецки."""
    if (get_language() or "de").startswith("de") and 0 < n < len(WORDS):
        return WORDS[n]
    return str(n)


# --- что выбрал гость ------------------------------------------------------------------


def _int(raw, default: int) -> int:
    found = re.fullmatch(r"[0-9]{1,3}", (raw or "").strip())
    return int(found[0]) if found else default


def _day(raw) -> date | None:
    try:
        return date.fromisoformat((raw or "").strip()[:10])
    except ValueError:
        return None


def _time(raw):
    """Время из формы или адреса; без смещения или мусор — None."""
    try:
        start = datetime.fromisoformat((raw or "").strip())
    except ValueError:
        return None
    return start if timezone.is_aware(start) else None


def _apply(data, plates):
    """Поля формы после нажатой кнопки `setze`: «platz:3», «teller:<товар>», «mitte:<товар>»…

    Замены открытой тарелки берём раньше любой кнопки: гость отметил «glutenfrei» и сразу нажал на
    соседнюю тарелку — выбор не пропадает."""
    from apps.catalog.modifiers import posted_ids, validate_selection

    by_pk = {str(p.pk): p for p in plates}
    open_seat = _int(data.get("anders"), 0)
    product = by_pk.get(data.get(f"t{open_seat}") or "")
    if product is not None:
        options, error = validate_selection(product, posted_ids(data))
        if error:
            data["fr_error"] = error
        else:
            data[f"o{open_seat}"] = ",".join(str(o.pk) for o in options)
    what, _sep, value = (data.get("setze") or "").partition(":")
    seat = _int(data.get("platz"), 1)
    if what == "gaeste":
        data["gaeste"] = value
    elif what == "tag":
        data["tag"] = value
    elif what == "tagfrei":
        data["tag"] = data.get("tag_frei", "")
    elif what == "slot":
        data["slot"] = value
    elif what == "platz":
        data["platz"], data["schritt"] = value, ""
    elif what == "leer":
        data[f"t{_int(value, 0)}"], data[f"o{_int(value, 0)}"] = "", ""
        data["platz"], data["schritt"] = value, ""
    elif what == "teller" and value in by_pk:
        data[f"t{seat}"] = value
        start = table_plates.start_options(by_pk[value])
        data[f"o{seat}"] = ",".join(str(o.pk) for o in start)
        if not by_pk[value].has_modifiers:  # замен нет — сразу следующая пустая тарелка
            data["platz"] = str(_next_empty(data, seat))
    elif what == "mitte":
        chosen = data.getlist("mitte")
        data.setlist(
            "mitte",
            [v for v in chosen if v != value] if value in chosen else [*chosen, value],
        )
    elif what in ("ende", "wahl"):
        data["schritt"] = "ende" if what == "ende" else ""
    return data


def _next_empty(data, seat: int) -> int:
    party = _int(data.get("gaeste"), DEFAULT_PARTY)
    around = [*range(seat + 1, party + 1), *range(1, seat)]
    return next((n for n in around if not data.get(f"t{n}")), seat)


def _asked(request, plates):
    """Поля стола: форма — как пришла; адрес — число, день, время и, может быть, одна тарелка."""
    if request.method == "POST":
        data = request.POST.copy()
        data["gaeste"] = data.get("gaeste") or data.get("party_size") or ""
        data["slot"] = data.get("slot") or data.get("start") or ""
        data["tag"] = data.get("tag") or data["slot"][:10]
        if "setze" not in data:  # отказ при отправке: остаёмся на последнем шаге
            data["schritt"] = "ende"
        return _apply(data, plates)
    data = request.GET.copy()
    wanted = data.get("teller", "")
    for key in [k for k in data if re.fullmatch(r"[tno][0-9]+|mitte|setze|anders", k)]:
        del data[key]  # тарелки и имена — только формой: в адресе им не место
    data["schritt"] = ""
    if wanted:
        data["platz"], data["setze"] = "1", f"teller:{wanted}"
        data = _apply(data, plates)
    return data


def _mornings(fitting, day, today) -> list:
    """Ближайшие дни со свободным столом и названный гостем день — виден всегда, хоть и занятый."""
    last = today + timedelta(days=availability.DEFAULT_HORIZON_DAYS)
    free = sorted(table_rules.free_days(today, last, fitting))
    shown = free[:MORNINGS]
    if day and day not in shown:
        shown = sorted([*shown, day])
    return [{"day": d, "free": d in free, "on": d == day} for d in shown]


def choice(tenant, tables, data) -> dict:
    """Число гостей, день и время: что выбрано, из чего выбирать и что сказать, если выбранное не
    вышло. Поправка — всегда вслух."""
    today = timezone.localdate()
    says = []
    biggest = max(t.seats for t in tables)
    rule = table_rules.rules(tenant)
    top = max(1, min(biggest, rule.get("online_max", biggest), table_plates.MAX_SEATS))
    wanted = _int(data.get("gaeste"), min(DEFAULT_PARTY, top))
    party = min(max(wanted, 1), top)
    if wanted > top:
        says.append(
            _("Für mehr als %(n)s Personen decken wir gern auf Anfrage — bitte rufen Sie uns an.")
            % {"n": top}
        )
    fitting = table_rules.fitting_tables(party, tables)
    raw = (data.get("tag") or "").strip()
    day = _day(raw)
    if raw and (day is None or day < today):
        says.append(_("Diesen Tag gibt es nicht mehr. Bitte wählen Sie einen anderen."))
        day = None
    elif day and day > today + timedelta(days=availability.DEFAULT_HORIZON_DAYS):
        says.append(_("So weit im Voraus nehmen wir noch keine Reservierung an."))
        day = None
    named = day
    mornings = _mornings(fitting, day, today)
    if day is None and mornings:
        day = mornings[0]["day"]
        mornings[0]["on"] = True
    times = table_rules.day_times(day, fitting) if day else []
    asked = _time(data.get("slot"))
    clock = timezone.localtime(asked).time() if asked else None
    chosen = next(
        (t for t in times if t["free"] and timezone.localtime(t["start"]).time() == clock), None
    )
    if chosen is None and asked is None:
        chosen = next((t for t in times if t["free"]), None)
    elif chosen is None and (named or not raw):
        says.append(
            _("Um %(t)s Uhr ist kein Tisch mehr frei. Bitte wählen Sie eine andere Zeit.")
            % {"t": f"{clock:%H:%M}"}
        )
    for t in times:
        t["on"] = t is chosen
    table = chosen["tables"][0] if chosen else None
    return {
        "fr_party": party,
        "fr_word": words(party),
        "fr_numbers": [{"n": n, "on": n == party} for n in range(1, top + 1)],
        "fr_top": top,
        "fr_rule": rule,
        "fr_day": day,
        "fr_mornings": mornings,
        "fr_times": times,
        "fr_time": chosen,
        "fr_says": says,
        "fr_deposit": table.deposit_cents if table else 0,
        "fr_min_day": today,
        "fr_max_day": today + timedelta(days=availability.DEFAULT_HORIZON_DAYS),
    }


def _lost_says(lost) -> list:
    out = []
    for n, what, why in lost:
        vals = {"n": n, "what": what, "why": why}
        if n and what:
            out.append(_("Teller %(n)s: „%(what)s“ — %(why)s.") % vals)
        elif n:
            out.append(_("Teller %(n)s: das Gericht — %(why)s.") % vals)
        else:
            out.append(_("Für die Mitte: „%(what)s“ — %(why)s.") % vals)
    return out


def _kept(data) -> list:
    """Поля последнего шага скрытыми: [(имя, значение)]."""
    pairs = [(key, data.get(key, "")) for key in LATE_FIELDS if data.get(key)]
    return pairs + [(key, v) for key in LATE_LISTS for v in data.getlist(key)[:50]]


def context(request, tables) -> dict:
    """Страница стола целиком."""
    from apps.core import extras as extras_engine

    tenant = request.tenant
    plates = table_plates.offer(table_plates.PLATE_COURSES)
    middles = table_plates.offer(table_plates.MIDDLE_COURSES)
    data = _asked(request, plates)
    pick = choice(tenant, tables, data)
    party, day = pick["fr_party"], pick["fr_day"] or timezone.localdate()
    table = table_plates.read(data, party, day, plates, middles)
    platz = _int(data.get("platz"), 1)
    platz = platz if 1 <= platz <= party else 1
    here = table.seats[platz - 1]
    for seat, place in zip(table.seats, PLACES.get(party, ()), strict=False):
        seat.left, seat.top = place
    waiting = [s for s in table.spare if s.product]
    says = [*pick["fr_says"], *_lost_says(table.lost)]
    if data.get("fr_error"):
        says.append(data["fr_error"])
    shared = {p.pk for p in table.middle}
    for p in middles:
        p.fr_on = p.pk in shared
        p.fr_off = table_plates.why_not(p, day)
    for p in plates:
        p.fr_on = here.product is not None and p.pk == here.product.pk
        p.fr_off = table_plates.why_not(p, day)
    token = data.get("form_token", "")
    wrong = getattr(request, "booking_error", ("", ""))
    late = data.get("schritt") == "ende" or not plates
    return {
        **pick,
        "fruehstueck": True,
        "fr_says": says,
        "fr_table": table,
        "fr_waiting": waiting,
        "fr_seat": here,
        "fr_drawn": party <= DRAWN,
        "fr_plates": plates,
        "fr_middles": middles,
        "fr_late": late,
        "fr_keep": [] if late else _kept(data),
        "fr_total": table.total,
        "fr_seen": int(table.total * 100),
        "fr_wishes": table_wishes.WISHES,
        "fr_form": data,
        "fr_marked": data.getlist("wunsch"),
        "form_token": token if re.fullmatch(r"[0-9a-f]{32}", token) else uuid.uuid4().hex,
        "event_input": {"extras": data.getlist("extra")},
        "extras": extras_engine.active_for("booking"),
        "error_field": wrong[0],
        "error_text": wrong[1],
    }


# --- отправка ---------------------------------------------------------------------------


def plates_of(request):
    """(стол, пожелания к нему) отправленной формы; None — формы с тарелками не было. Дизайн за это
    время могли сменить: тарелки всё равно доходят."""
    if not table_plates.sent(request.POST):
        return None
    start = _time(request.POST.get("start"))
    day = timezone.localtime(start).date() if start else timezone.localdate()
    plates = table_plates.offer(table_plates.PLATE_COURSES)
    middles = table_plates.offer(table_plates.MIDDLE_COURSES)
    party = _int(request.POST.get("party_size"), 1)
    return table_plates.read(request.POST, party, day, plates, middles)


def refusal(request, table) -> str:
    """Почему форму с тарелками нельзя отправить как есть; "" — можно."""
    if table.lost:
        return " ".join(_lost_says(table.lost))
    seen = request.POST.get("gesehen", "")
    if seen and seen != str(int(table.total * 100)):
        return _("Ein Preis hat sich gerade geändert. Bitte sehen Sie noch einmal über den Tisch.")
    if len(note_of(request, table)) > table_wishes.NOTE_MAX:
        return _("Ihre Nachricht ist zu lang. Bitte kürzen Sie sie etwas.")
    return ""


def note_of(request, table) -> str:
    wish_line = table_wishes.note_with_wishes(request.POST.getlist("wunsch"), "")
    return table_plates.note_text(table, wish_line, request.POST.get("note", ""))


# --- главная, меню, страница завтрака ---------------------------------------------------


def _has_tables(request) -> bool:
    from apps.tenants.templatetags.siteui import online_party_choices

    return bool(online_party_choices(request))


def home(request, site) -> dict:
    """Главная: «Wie viele?», шесть тарелок, общее. Столов онлайн нет — прежняя главная."""
    from apps.tenants.templatetags.siteui import online_party_choices

    if not is_on(request, site) or not _has_tables(request):
        return {}
    numbers = online_party_choices(request)
    plates = table_plates.offer(table_plates.PLATE_COURSES)
    middles = table_plates.offer(table_plates.MIDDLE_COURSES)
    party = min(DEFAULT_PARTY, numbers[-1])
    hero = any(s.get("key") == "hero" and s.get("enabled") for s in site.get("sections") or [])
    return {
        "fruehstueck": True,
        "fr_hero": hero,
        "fr_numbers": [{"n": n, "on": n == party} for n in numbers[:DRAWN]],
        "fr_more": len(numbers) > DRAWN,
        "fr_top": numbers[-1],
        "fr_tiles": plates[:HOME_TILES],
        "fr_shared": middles[:HOME_TILES],
    }


def times(request, tables) -> dict:
    """Кусок «утра и времена» для главной и панели меню."""
    data = request.GET.copy()
    pick = choice(request.tenant, tables, data)
    return {**pick, "fruehstueck": True}


def next_mornings(request, tables) -> dict:
    """«Nächste freie Morgen»: три ближайших дня и первое время каждого."""
    today = timezone.localdate()
    party = min(DEFAULT_PARTY, max(t.seats for t in tables))
    fitting = table_rules.fitting_tables(party, tables)
    rows = []
    for row in _mornings(fitting, None, today)[:3]:
        first = next((t for t in table_rules.day_times(row["day"], fitting) if t["free"]), None)
        if first:
            rows.append({"day": row["day"], "start": first["start"]})
    return {"fr_next": rows, "fr_party": party}


def product(request, cfg, item) -> dict:
    """Страница завтрака: «Tisch decken» с этой тарелкой. Не тарелка или столов нет — прежняя."""
    if not is_on(request, cfg):
        return {}
    plate = (
        item.course in table_plates.PLATE_COURSES
        and item.primary_action != "request"
        and not item.has_variants
        and _has_tables(request)
    )
    return {"fruehstueck": True, "fr_plate": plate}

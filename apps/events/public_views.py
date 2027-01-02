"""Витрина событий (A6c): список → страница события → покупка билета → оплата.

Гейтится модулем events (иначе 404). Защита формы — honeypot + rate-limit по IP
(как бронь/stays). Платное событие при подключённой оплате → Stripe Checkout на
счёт бизнеса (Connect, вариант B); бесплатное — сразу подтверждено; платное без
оплаты онлайн — pending (оплата на месте / подтверждает владелец).
"""

import logging
import re
import time
import uuid
from urllib.parse import quote

import stripe
from django.conf import settings
from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_cache_control
from django.utils.dates import MONTHS
from django.utils.translation import gettext as _

from apps.billing import connect
from apps.core import (
    design_samples,
    detail_parts,
    listing_composition,
    object_structure,
    option_trackers,
    page_settings,
    ratelimit,
    readiness,
)
from apps.stays.services import StayUnavailable

from . import installments, payments, registration, services
from .models import Event, Teacher, Ticket, Tour

logger = logging.getLogger(__name__)

RL_LIMIT = 5
RL_WINDOW = 600


def _require_events_active(request):
    tenant = getattr(request, "tenant", None)
    if tenant is None or not tenant.is_module_active("events"):
        raise Http404


def _schedule_config(request) -> dict | None:
    """FB-34.70.2: конфиг этого показа, если страницы событий рисует дизайн «Spielplan»."""
    from apps.tenants import siteconfig, sitetemplates

    from . import genres

    cfg = siteconfig.normalize(page_settings.raw_config(request))
    cfg = sitetemplates.layout_config(request, cfg)
    return cfg if sitetemplates.layout_of(cfg) in genres.LAYOUTS else None


def _schedule_month(request, cfg):
    """Лист месяца: `?monat=2027-03&cat=Musik&tage=wochenende`."""
    from urllib.parse import urlencode

    from . import schedule

    weekend = request.GET.get("tage") == "wochenende"
    sheet = schedule.month(
        cfg, request.tenant, request.GET.get("monat"), request.GET.get("cat"), weekend
    )
    sheet["all_on"] = not weekend and sheet["chosen"] is None
    carry = {}
    if sheet["chosen"]:
        carry["cat"] = sheet["chosen"]["key"]
    if weekend:
        carry["tage"] = "wochenende"
    return render(
        request,
        "storefront/spielplan/monat.html",
        {
            "month": sheet,
            "carry": "&" + urlencode(carry) if carry else "",
            # обычный месяц живёт на чистом адресе, пустой и чужой — тоже
            "storefront_canonical_query": ""
            if sheet["usual"] or not sheet["rows"]
            else f"?monat={sheet['first']:%Y-%m}",
        },
    )


def _kind_rows(event, kept=None) -> list[dict]:
    """FB-34.70.21: виды билета со счётчиком у каждого. Один продаваемый вид — прежняя форма ([]).
    Введённое до отказа возвращается; первый заход — один билет первого вида."""
    from . import ticket_lines

    rows, seen = [], set()
    for row in event.tiers_display:  # одноимённые виды (старые события) — одной строкой
        tier = ticket_lines.kind(event, row["label"])
        if row["label"] not in seen and all(row[key] == tier[key] for key in tier):
            seen.add(row["label"])
            rows.append(row)
    chosen = (kept or {}).get("kinds")
    open_kinds = sum(1 for row in rows if not row["sold_out"])
    if open_kinds < 2 and not (chosen and open_kinds):  # отказ при последнем виде — выбор цел
        return []
    house = event.seats_left
    for row in rows:
        limits = [n for n in (row["seats_left"], house, KIND_MAX) if n is not None]
        row["max"] = min(limits)
        row["number"] = (
            min(chosen.get(row["label"], 0), row["max"])
            if chosen
            else int(row["is_default"] and not kept)
        )
        if row["sold_out"]:
            row["number"] = 0
        asked = (chosen or {}).get(row["label"], 0)
        row["cut_from"] = asked if asked > row["number"] else 0  # сказать, а не уменьшить молча
    return rows


def _evening(event, cfg, agenda, extras, accommodation, kept=None) -> dict:
    """Страница вечера «Spielplan»: одетый вечер, ход по часам, соседи, цены для строки суммы."""
    from . import schedule
    from .genres import genres_of

    schedule.dress([event], genres_of(cfg))
    return {
        "event": event,
        "steps": schedule.evening(agenda),
        "kinds": _kind_rows(event, kept),
        "siblings": schedule.siblings(event, cfg),
        "prices": {
            "base": event.price_cents,
            "max": KIND_MAX if event.seats_left is None else min(event.seats_left, KIND_MAX),
            "tiers": {t["label"]: event.price_for_tier(t["label"]) for t in event.tier_list},
            "units": {str(o["unit"].pk): o["price_cents"] for o in accommodation},
            "extras": {str(x.pk): x.price_cents for x in extras},
        },
    }


def veranstaltung_index(request):
    _require_events_active(request)
    plan = _schedule_config(request)
    if plan is not None and not (request.GET.get("q") or "").strip():  # поиск — общим списком
        return _schedule_month(request, plan)
    # LB-3d: выборка, свёртка серий, отсчёт и места — общие с блоком «Liste»
    # (`events/listing.py`), чтобы две выдачи не разъехались.
    from . import listing

    base = listing.upcoming_events()
    # UB2-1: фасеты — через единый FacetProvider (делегирует _event_facets/_event_matches).
    from apps.core import facets as facets_registry

    provider = facets_registry.provider_for("event")
    facets = provider.present(base, request.GET)  # доступные значения (по факту наличия)
    selected = provider.selected(request.GET)
    events = provider.apply(base, request.GET)
    # UB2-2: поиск ?q= (как фасет — present считан ДО) + user-facing сортировка.
    q = (request.GET.get("q") or "").strip()
    # STU-15c: `?sort=` посетителя сильнее дефолта владельца (тот действует, пока
    # выбора нет). Сырой конфиг — значение клампится реестром сортировок провайдера.
    from apps.tenants import siteconfig as _sc

    _lcfg = page_settings.raw_config(request)
    sort = request.GET.get("sort") or (
        _lcfg.get("events_sort")
        if _lcfg.get("events_sort") in _sc.listing_sort_keys("events_sort")
        else ""
    )
    events = provider.sort(provider.search(events, q), sort)
    # 6c: серия/заезды тура — ОДНОЙ карточкой «+N Termine» (listing.group_dates).
    events = listing.group_dates(events)
    active_filters = any(selected.values()) or bool(q)
    # RV3: компактный отсчёт до старта (urgency-пилюля на карточке/гриде).
    listing.annotate_countdown(events)
    # LB-3d: места — одним запросом на выдачу (карточка спрашивает их 3–5 раз).
    listing.attach_seat_counts(events)
    # M20U-3: на маленькой витрине (≤ порога событий) фильтры — лишний шум.
    # Показываем панель фильтров, только если событий достаточно или фильтр уже
    # применён. Иначе — чистый список (анти-Битрикс простота).
    show_filters = len(base) > _FILTER_MIN_EVENTS or active_filters
    # M20U-7 (per-page): раскладка списка событий — список (дефолт) или сетка карточек.
    from apps.tenants import siteconfig

    # SE-2b-1: при ?preview=1 берём черновик из сессии (on-canvas правка раскладки).
    _raw = page_settings.raw_config(request)
    ev_layout = siteconfig.normalize(_raw)["events_index_layout"]
    events_is_list = ev_layout["preset"] == "list"
    # LAY-3a: раскладка уходит в шаблон целиком (`data-sf-*`), не только классами.
    events_grid = siteconfig.grid_class_string(ev_layout)
    # STU-18d: композиция страницы. Под-сущность листинга событий — ТЕМА
    # (`Event.category`): та же таксономия, что даёт фасет ?cat=, включая свои
    # категории владельца вне пресета (MX-6).
    _base_url = reverse("storefront-events")

    def _entries():
        return [
            {
                "label": label,
                "url": f"{_base_url}?cat={key}",
                "active": selected.get("cat") == key,
                "count": sum(1 for e in base if e.category == key),
            }
            for key, label in facets["cat"]
        ]

    def _shelves():
        out = []
        for key, label in facets["cat"]:
            items = [e for e in base if e.category == key]
            if not items:
                continue
            out.append(
                {
                    "label": label,
                    "slug": key,
                    "url": f"{_base_url}?cat={key}",
                    "items": items[:8],
                    "total": len(items),
                    "more": len(items) > 8,
                }
            )
        return out

    comp = listing_composition.context(
        _raw,
        "events",
        entries=_entries,
        shelves=_shelves,
        hero=lambda: listing_composition.hero_from_tenant(request.tenant, _raw),
        kind="event",
    )
    return render(
        request,
        "storefront/event_index.html",
        {
            **design_samples.listing_context(request, "events"),  # T4
            "events": events,
            "facets": facets,
            "f": selected,
            "active_filters": active_filters,
            "show_filters": show_filters,
            "total": len(base),
            "events_is_list": events_is_list,
            "events_grid": events_grid,
            "events_layout": ev_layout,
            # UB2-2: тулбар каркаса; активные фасеты несём в carry (поиск их не
            # сбрасывает), форма фасетов симметрично несёт q/sort.
            "show_listing_toolbar": True,
            "q": q,
            "sort": sort,
            "sort_options": provider.sort_options(),
            "toolbar_hidden": [(k, v) for k, v in selected.items() if v],
            **comp,
        },
    )


# Порог: панель фильтров каталога ретритов показываем только при > N событий.
_FILTER_MIN_EVENTS = 4


def _event_facets(events) -> dict:
    """Доступные значения фильтров по факту наличия среди событий (порядок каталога)."""
    from . import taxonomy

    present = {
        "cat": {e.category for e in events if e.category},
        "level": {e.level for e in events if e.level},
        "lang": {e.language for e in events if e.language},
        "dur": {e.duration_kind for e in events},
    }
    return {
        # MX-6: свои категории (вне пресета) показываются как есть — раньше
        # значение вне 9 wellness-тем молча выпадало из фильтра.
        "cat": [(k, v) for k, v in taxonomy.CATEGORIES if k in present["cat"]]
        + sorted((c, c) for c in present["cat"] if c not in dict(taxonomy.CATEGORIES)),
        "level": [(k, v) for k, v in taxonomy.LEVELS if k in present["level"]],
        "lang": [(k, v) for k, v in taxonomy.LANGUAGES if k in present["lang"]],
        "dur": [(k, v) for k, v in taxonomy.DURATIONS if k in present["dur"]],
        "city": sorted({e.city for e in events if e.city}),
        "month": sorted({e.starts_at.strftime("%Y-%m") for e in events}),
        "teacher": _teacher_facet(events),
    }


def _teacher_facet(events) -> list:
    """[(pk, name)] преподавателей, встречающихся среди событий (по имени)."""
    seen = {}
    for e in events:
        for t in e.teachers.all():
            seen[str(t.pk)] = t.name
    return sorted(seen.items(), key=lambda kv: kv[1])


def _event_matches(event, f) -> bool:
    if f["cat"] and event.category != f["cat"]:
        return False
    if f["level"] and event.level != f["level"]:
        return False
    if f["lang"] and event.language != f["lang"]:
        return False
    if f["city"] and event.city.lower() != f["city"].lower():
        return False
    if f["dur"] and event.duration_kind != f["dur"]:
        return False
    if f["month"] and event.starts_at.strftime("%Y-%m") != f["month"]:
        return False
    if f["teacher"] and f["teacher"] not in {str(t.pk) for t in event.teachers.all()}:
        return False
    return True


def veranstaltung_calendar(request):
    """R3b: годовой календарь ретритов — события, сгруппированные по месяцам."""
    _require_events_active(request)
    events = (
        Event.objects.filter(status=Event.STATUS_PUBLISHED, starts_at__gte=timezone.now())
        .prefetch_related("teachers")
        .order_by("starts_at")
    )
    groups, current = [], None
    for e in events:
        key = (e.starts_at.year, e.starts_at.month)
        if current is None or current["key"] != key:
            # 18d-3: месяц — на языке страницы (имена месяцев Django под активным языком)
            current = {"key": key, "label": f"{MONTHS[key[1]]} {key[0]}", "events": []}
            groups.append(current)
        current["events"].append(e)
    return render(request, "storefront/event_calendar.html", {"groups": groups})


def _ical_response(events, request, filename):
    from . import ical

    body = ical.render(
        events,
        url_for=lambda e: request.build_absolute_uri(reverse("storefront-event", args=[e.pk])),
        dtstamp=timezone.now(),
        host=request.get_host(),
    )
    resp = HttpResponse(body, content_type="text/calendar; charset=utf-8")
    resp["Content-Disposition"] = f'inline; filename="{filename}"'
    return resp


def veranstaltung_ical(request, pk):
    """R3b: .ics одного события («Zum Kalender hinzufügen»)."""
    _require_events_active(request)
    event = get_object_or_404(Event, pk=pk, status=Event.STATUS_PUBLISHED)
    return _ical_response([event], request, f"event-{pk}.ics")


def veranstaltung_ical_feed(request):
    """R3b: фид-подписка на все опубликованные будущие ретриты."""
    _require_events_active(request)
    events = Event.objects.filter(
        status=Event.STATUS_PUBLISHED, starts_at__gte=timezone.now()
    ).order_by("starts_at")
    return _ical_response(events, request, "retreats.ics")


def _guides_wording() -> bool:
    """MT-D4: бизнес с поездками называет людей гидами, а не преподавателями.

    Признак берём из данных (есть опубликованные туры), а не из типа бизнеса:
    список архетипов пришлось бы поддерживать вручную.
    """
    return Tour.objects.filter(is_published=True).exists()


def lehrer_index(request):
    """Витрина: список преподавателей/ведущих (R3). Гейтится модулем events."""
    _require_events_active(request)
    teachers = Teacher.objects.filter(is_active=True)
    return render(
        request,
        "storefront/lehrer_index.html",
        {"teachers": teachers, "as_guides": _guides_wording()},
    )


def lehrer_detail(request, pk):
    """Витрина: страница преподавателя — био, соцсети, ближайшие ретриты (R3)."""
    _require_events_active(request)
    teacher = get_object_or_404(Teacher, pk=pk, is_active=True)
    # FB-33 M6d2: блоки страницы учителя — общий хост `teacher_detail` либо своя копия
    own_page = detail_parts.object_page(
        request, page_settings.raw_config(request), "teacher", teacher
    )
    return render(
        request,
        "storefront/lehrer_detail.html",
        {
            "teacher": teacher,
            "own_page": own_page,
            "events": teacher.upcoming_events(),
            # MT-D4 («немного про гида»): какие поездки ведёт именно он.
            "tours": teacher.tours.filter(is_published=True),
            "as_guides": _guides_wording(),
        },
    )


def _event_dates(event, config):
    """FB-33 21a: данные раздела «Weitere Termine» (`listing.event_dates`) или None, если у серии
    нет других дат — ни будущих, ни прошедших (раздел не рисуется, как и раньше). Вид читается
    из конфига страницы (`config` — после подмены копией своей структуры, `request_page_config`)."""
    from . import listing

    data = listing.event_dates(event, listing.dates_view(config))
    return data if data["rows"] or data["past"] else None


def _parse_agenda(program) -> list:
    """RV2: разобрать плоский `program` (список строк «<Tag/Zeit> — <Text>») в записи
    тайм-лайна {lead, body}. lead — ведущий маркер времени/дня до тире (если есть)."""
    agenda = []
    for raw in program or []:
        s = str(raw).strip()
        if not s:
            continue
        lead, body = "", s
        for sep in (" — ", " – ", " - "):
            if sep in s:
                lead, body = s.split(sep, 1)
                break
        agenda.append({"lead": lead.strip(), "body": body.strip()})
    return agenda


def veranstaltung_detail(request, pk):
    _require_events_active(request)
    event = get_object_or_404(Event, pk=pk, status=Event.STATUS_PUBLISHED)
    from apps.core import extras as extras_engine

    tenant = getattr(request, "tenant", None)
    # R6: координаты для карты — события, иначе фолбэк на гео тенанта (RT2: не для онлайн)
    point = services.map_point(event, tenant)
    jobs_active = bool(tenant and tenant.is_module_active("jobs"))

    # SE-2b-2: при ?preview=1 берём черновик из сессии (on-canvas правка порядка/
    # видимости тематических секций детальной), иначе — сохранённый site_config.
    _raw = page_settings.raw_config(request)
    # FB-33 M6b1a: эффективная страница события (своя копия — её строки, разделы, шаблон)
    own_page = detail_parts.object_page(request, _raw, "event", event)
    _raw = detail_parts.request_page_config(request, _raw, own_page)
    _hidden = object_structure.effective_hidden(_raw, "events", event)

    from apps.core import detail_sections
    from apps.core.sellable import sellable_for
    from apps.reviews import services as review_services

    ctx = {
        "event": event,
        # FB-33 21i: событие прошло — форма брони и панель покупки скрыты
        "event_over": services.is_over(event),
        # отказ «прошло» уже стоит сообщением — постоянную строку не дублируем (другие сообщения не в счёт)
        "event_over_refused": any(
            EVENT_OVER_TAG in (m.extra_tags or "") for m in messages.get_messages(request)
        ),
        "own_page": own_page,
        # UA2-1 (U-A): единый контракт продаваемой сущности (шов UA3/UA4).
        "sellable": sellable_for("event", event),
        # UA4-4b: отзывы о событии (generic reviews.Review, только верифиц. участники).
        "reviews": list(review_services.published_for("event", event.pk)),
        "review_summary": review_services.summary("event", event.pk),
        "review_form_token": uuid.uuid4().hex,
        "review_action": reverse("storefront-event-review", args=[event.pk]),
        # MX-6: «одинаковые, разные даты — группируем» (владелец). series_id писался при
        # клонировании (RT3) и не читался НИГДЕ — курс из 12 занятий выглядел 12 несвязанными
        # карточками. FB-33 21a: вид (Zeilen/Kacheln/Kalender), остаток мест пачкой, прошедшие
        # свёрнуты — `listing.event_dates`; раздел скрыт (M2g) — без запроса.
        "event_dates": (
            _event_dates(event, _raw) if event.series_id and "more_dates" not in _hidden else None
        ),
        "agenda": _parse_agenda(event.program_localized()),  # RV2: тайм-лайн программы (I18N-12)
        # #7 доп-услуги; MX-2 — scope-wide + адресные ЭТОГО события.
        "extras": extras_engine.active_for("events", entity_kind="event", entity_id=str(event.pk)),
        "accommodation": services.accommodation_options(event),  # R5 типы номеров
        "jobs_active": jobs_active,  # R6 корп-запрос (Angebot)
        "map_point": None,
        "map_link": "",
        "installment_offer": _installment_offer(event),  # R10 предпросмотр рассрочки
        # M20U-4: порядок/видимость тематических секций детальной.
        # FB-29 R5: порядок общий, видимость — общая с отличиями этого события.
        "event_detail_order": object_structure.effective_order(_raw, "events", event),
        # FB-33 M2g: разделы «на месте» (группы, серия) — скрыты общей схемой или «nur hier»
        "event_detail_hidden": _hidden,
        # FB-31 P5: свои блоки между разделами (пусто — прежняя разметка)
        **_detail_flow(
            _raw, object_structure.effective_order(_raw, "events", event), "event", event
        ),
        # STU-15b: раскладка страницы события ("" | tabs | breit).
        "detail_layout": object_structure.effective_layout(_raw, "event", event),
        # STU-15b: пары «ключ + подпись» для раскладки «Tabs» (порядок тот же, что у
        # `event_detail_order` — вкладки не имеют права разойтись с обычным телом).
        # Фильтра-словаря в проекте нет, поэтому подписи приезжают готовым списком.
        "event_detail_tabs": [
            {"key": k, "label": detail_sections.section_labels("events").get(k, k)}
            for k in object_structure.effective_order(_raw, "events", event)
        ],
    }
    if point is not None:  # R6 карта
        lat, lng = point["lat"], point["lng"]
        # В3: своя карта точки (векторная подложка) вместо iframe-встройки osm.org —
        # встройка тянула растровые тайлы OSM, которые для нагрузки запрещены.
        ctx["map_point"] = point
        ctx["map_link"] = f"https://www.openstreetmap.org/?mlat={lat}&mlon={lng}#map=15/{lat}/{lng}"
    # FB-33 D6: введённое до ошибки поля — один раз в форму брони (без него разметка прежняя)
    kept = _take_event_input(request, event)
    if kept:
        ctx["event_input"] = kept
    template = "storefront/event_detail.html"
    plan = _schedule_config(request)
    if plan is not None:
        template = "storefront/spielplan/abend.html"
        ctx["evening"] = _evening(
            event, plan, ctx["agenda"], ctx["extras"], ctx["accommodation"], kept
        )
    response = render(request, template, ctx)
    if kept:
        patch_cache_control(response, no_store=True, private=True)
    return response


def event_review_submit(request, pk):
    """UA4-4b: приём отзыва о событии (только верифицированный участник — есть
    билет по e-mail). Один отзыв на (событие, email) — повтор обновляет."""
    _require_events_active(request)
    event = get_object_or_404(Event, pk=pk, status=Event.STATUS_PUBLISHED)
    from apps.reviews.submit import handle_review_submit

    return handle_review_submit(
        request,
        entity_kind="event",
        obj=event,
        detail_url=reverse("storefront-event", args=[event.pk]),
    )


def _installment_offer(event):
    """R10: предпросмотр рассрочки для витрины (по базовой цене места) или None.

    Репрезентативный график (1 место, from-цена) — для бейджа «in N Raten» и
    чекбокса на форме. Фактический график считается при брони по реальной сумме."""
    if not event.allow_installments:
        return None
    rep = event.from_price_cents
    today = timezone.localdate()
    start = event.starts_at.date()
    if not installments.installments_available(event, rep, today, start):
        return None
    sched = installments.build_schedule(event, rep, today, start)
    return {
        "count": len(sched),
        "first_eur": sched[0]["amount_cents"] / 100,
        "mode": event.installment_mode,
    }


def veranstaltung_memo(request, code):
    """R6: PDF «Teilnehmer-Memo» (памятка участника) по коду билета."""
    _require_events_active(request)
    # SEC-E1: страница по 6-символьному коду — лимит на IP против перебора (как у заказов).
    if ratelimit.hit("event_confirm", ratelimit.client_ip(request), limit=60, window=RL_WINDOW):
        return HttpResponse(status=429)
    ticket = get_object_or_404(
        Ticket.objects.select_related("event", "stay_booking__unit"), reference_code=code
    )
    from django.utils import translation

    from apps.core.documents import document_language

    from . import memo

    # I18N-7b: памятку скачивает гость — печатаем на языке, выбранном им на
    # витрине (или на явном `?lang=`, если ссылку прислали на другом языке).
    with translation.override(document_language(request)):
        pdf = memo.build_memo_pdf(ticket, request.tenant)
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'inline; filename="memo-{code}.pdf"'
    return resp


#: FB-33 D6: введённое в форму брони до ошибки поля — один слот `{pk, data, ts}` в сессии.
EVENT_INPUT_KEY = "event_input"
#: Сколько секунд слот ждёт гостя (дольше — введённое не возвращается).
EVENT_INPUT_TTL = 30 * 60
_EVENT_INPUT_FIELDS = ("name", "email", "phone")
#: Поля брони, которые отказ может назвать причиной (`aria-invalid` + текст отказа в карточке).
_EVENT_REFUSAL_FIELDS = ("name", "email", "phone", "voucher_code", "waiver_name")


def _live_session(request) -> bool:
    """E1: у гостя есть настоящая сессия — cookie прислан И сессия по нему нашлась в хранилище.
    Мусорный или протухший cookie даёт пустую сессию с новым ключом (как без cookie). Без
    cookie хранилище не трогаем (ни запросов, ни `Vary: Cookie`)."""
    if settings.SESSION_COOKIE_NAME not in request.COOKIES:
        return False
    session = request.session
    try:
        session.keys()  # загрузить: неизвестный ключ сбрасывается в None
    except Exception:  # noqa: BLE001 — хранилище сессий недоступно: как без сессии
        logger.warning("session store unavailable on event refusal", exc_info=True)
        return False
    return session.session_key is not None


def _keep_event_input(request, event, errors, message="") -> bool:
    """FB-33 D6: ошибка поля не стирает введённое. Берём только известное: имя, контакты,
        число мест, ответы на ВОПРОСЫ ЭТОГО события (`q0…`, не больше их числа) и годные поля
        анкеты (ключи реестра, без полей с ошибкой) — каждое не длиннее `VALUE_MAX`. Слот один
        на сессию: новый перезаписывает прежний. В журнал не пишется. E1: текст отказа (`message`)
    и поле-причина (`invalid`) — в том же слоте; сессию, созданную отказом, не держим дольше
    `EVENT_INPUT_TTL` (PII не живёт 14 дней). → удалось ли записать слот."""
    post = request.POST
    cap = registration.VALUE_MAX

    def _val(name):
        return (post.get(name) or "").strip()[:cap]

    try:
        qty = max(1, min(int(post.get("quantity", "1")), KIND_MAX))
    except (TypeError, ValueError):
        qty = 1
    data = {k: _val(k) for k in _EVENT_INPUT_FIELDS}
    data["quantity"] = qty
    data["questions"] = [{"value": _val(f"q{i}")} for i in range(len(event.questions or []))]
    collected = registration.collect(event.registration_fields, post)
    data["reg"] = {
        k: v for k, v in collected.items() if k not in errors and k not in registration.NO_ECHO_KEYS
    }
    data["errors"] = [k for k in errors if k in registration.VALID_KEYS]
    data["invalid"] = [k for k in errors if k in _EVENT_REFUSAL_FIELDS]
    data["error"] = str(message)
    data.update(_kept_choices(event, post))
    try:
        live = _live_session(request)
        request.session[EVENT_INPUT_KEY] = {
            "pk": str(event.pk),
            "data": data,
            "ts": int(time.time()),
        }
        if not live:
            request.session.set_expiry(EVENT_INPUT_TTL)
    except Exception:  # noqa: BLE001 — хранилище сессий недоступно: бронь всё равно отклонена
        logger.warning(
            "event input not kept in session (event %s): guest re-enters the form",
            event.pk,
            exc_info=True,
        )
        return False
    return True


class KindsInvalid(Exception):
    """Выбор видов билета не читается однозначно; текст — гостю."""


KIND_MAX = 50  # мест в одном заказе — тот же потолок, что у поля «Plätze»


def _posted_kinds(event, post) -> list | None:
    """FB-34.70.21: «вид → число» парами полей `kind` и `kind_qty`. None — форма одного вида
    (`tier` и `quantity`). Ничего не угадываем: непонятное число, чужой вид, ноль билетов —
    отказ, иначе гость заплатил бы не за то, что выбрал."""
    if "kind" not in post and "kind_qty" not in post:
        return None
    labels, numbers = post.getlist("kind"), [n.strip() for n in post.getlist("kind_qty")]
    known = {tier["label"] for tier in event.tier_list}
    if len(labels) != len(numbers) or not set(labels) <= known:
        raise KindsInvalid(_("Die Karten haben sich geändert. Bitte wählen Sie neu."))
    if not all(re.fullmatch(r"[0-9]{0,3}", n) for n in numbers):
        raise KindsInvalid(_("Bitte geben Sie die Anzahl der Karten als Zahl ein."))
    kinds = [(label, int(n)) for label, n in zip(labels, numbers, strict=True) if int(n or 0)]
    total = sum(number for _label, number in kinds)
    if not total:
        raise KindsInvalid(_("Bitte wählen Sie mindestens eine Karte."))
    if total > KIND_MAX:
        raise KindsInvalid(
            _("Höchstens %(n)s Karten in einer Bestellung. Für mehr schreiben Sie uns bitte.")
            % {"n": KIND_MAX}
        )
    return kinds


def _kept_kinds(post, tiers) -> dict:
    """Введённые числа по видам — только известные виды и годные числа."""
    kept: dict = {}
    for label, number in zip(post.getlist("kind"), post.getlist("kind_qty"), strict=False):
        if label in tiers and re.fullmatch(r"[0-9]{1,3}", number.strip()):
            kept[label] = kept.get(label, 0) + int(number)  # как в записи: вид дважды — сумма
    return kept


def _kept_choices(event, post) -> dict:
    """Выбор шага 1 — только известные значения ЭТОГО события: тариф, допы, номер, рассрочка.
    Код ваучера, подпись и галочка отказа не возвращаются (осознанно — вводятся заново)."""
    from apps.core import extras as extras_engine

    tier = (post.get("tier") or "").strip()
    tiers = {str(t.get("label")) for t in event.tier_list if isinstance(t, dict)}
    extras = [
        x["id"]
        for x in extras_engine.snapshot(
            post.getlist("extra")[:50], "events", entity_kind="event", entity_id=str(event.pk)
        )
    ]
    unit = (post.get("stay_unit") or "").strip()
    units = {str(o["unit"].pk) for o in services.accommodation_options(event)} if unit else set()
    return {
        "tier": tier if tier in tiers else "",
        "kinds": _kept_kinds(post, tiers),
        "extras": extras,
        "stay_unit": unit if unit in units else "",
        "pay_mode": "installments" if post.get("pay_mode") == "installments" else "",
    }


def _take_event_input(request, event):
    """Введённое до ошибки — один раз и только своему событию (слот чужого события остаётся
    в сессии). Протухший слот снимается. → данные формы для шаблона или None."""
    session = getattr(request, "session", None)
    # без cookie сессии слота быть не может — не трогаем сессию (иначе `Vary: Cookie`)
    if session is None or settings.SESSION_COOKIE_NAME not in request.COOKIES:
        return None
    slot = session.get(EVENT_INPUT_KEY)
    if slot is None:
        return None
    ts = slot.get("ts") if isinstance(slot, dict) else None
    if not isinstance(ts, int) or time.time() - ts > EVENT_INPUT_TTL:
        _drop_event_input(session)  # протухший или битый — снимаем на любой странице
        return None
    if slot.get("pk") != str(event.pk):
        return None
    _drop_event_input(session)
    data = slot.get("data")
    if not isinstance(data, dict):
        return None
    return _event_form_input(event, data)


def _drop_event_input(session) -> None:
    """Снять слот; срок сессии, укороченный слотом (`EVENT_INPUT_TTL`), — снова по умолчанию
    (корзина и вход гостя не живут 30 минут)."""
    session.pop(EVENT_INPUT_KEY, None)
    if session.get_expiry_age() <= EVENT_INPUT_TTL:
        session.set_expiry(None)


def _event_form_input(event, data) -> dict:
    """Контекст формы брони из сохранённого слота: значения полей и ошибки — в том же
    порядке, что и вопросы и поля анкеты события (`questions_localized`, `reg_fields`)."""
    reg = data.get("reg") if isinstance(data.get("reg"), dict) else {}
    errors = data.get("errors") if isinstance(data.get("errors"), list) else []
    kept_q = data.get("questions") if isinstance(data.get("questions"), list) else []
    questions = []
    for i, label in enumerate(event.questions_localized()):
        item = kept_q[i] if i < len(kept_q) and isinstance(kept_q[i], dict) else {}
        questions.append({"label": label, "value": str(item.get("value") or "")})
    fields, first = [], True
    for f in event.reg_fields:
        bad = f["key"] in errors
        fields.append(
            {
                **f,
                "value": "" if bad else str(reg.get(f["key"]) or ""),
                "error": registration.select_error(f["key"]) if bad else "",
                "autofocus": bad and first,  # только первое поле с ошибкой
            }
        )
        first = first and not bad
    extras = data.get("extras") if isinstance(data.get("extras"), list) else []
    invalid = data.get("invalid") if isinstance(data.get("invalid"), list) else []
    return {
        **{k: str(data.get(k) or "") for k in _EVENT_INPUT_FIELDS},
        "quantity": data.get("quantity") if isinstance(data.get("quantity"), int) else 1,
        "questions": questions,
        "fields": fields,
        "has_error": any(f["error"] for f in fields),
        "error": str(data.get("error") or ""),
        "invalid": [str(k) for k in invalid if k in _EVENT_REFUSAL_FIELDS],
        "tier": str(data.get("tier") or ""),
        "kinds": data["kinds"] if isinstance(data.get("kinds"), dict) else {},
        "extras": [str(x) for x in extras],
        "stay_unit": str(data.get("stay_unit") or ""),
        "pay_mode": str(data.get("pay_mode") or ""),
    }


def _event_anchor(event):
    return redirect(reverse("storefront-event", args=[event.pk]) + "#buchen")


def _refuse(request, event, message, errors=(), keep=True):
    """S13-event-early, S13-event-anchor: отказ брони — текст отказа и введённое ждут гостя
    в карточке брони (один раз, `_keep_event_input`), возврат к форме (`#buchen`), а не к
    началу страницы: без JS гость иначе не видит ни формы, ни ошибки. `keep=False` (лимит
    без настоящей сессии) или слот не записался — ни сессии, ни запросов к БД: текст уходит обычным сообщением."""
    if not keep or not _keep_event_input(request, event, list(errors), message):
        messages.error(request, message)  # без слота текст отказа не теряется
    return _event_anchor(event)


EVENT_OVER_TAG = (
    "event-over"  # тег сообщения-отказа «прошло»: страница прячет им свою постоянную строку
)


def _refuse_over(request, event):
    """FB-33 21i: событие прошло — отказ брони и листа ожидания. Введённое не храним (формы на
    странице прошедшего события нет), текст — обычным сообщением у якоря `#buchen`."""
    messages.error(
        request,
        _("Diese Veranstaltung hat bereits stattgefunden. Eine Buchung ist nicht mehr möglich."),
        extra_tags=EVENT_OVER_TAG,
    )
    return _event_anchor(event)


def _overlong_contact(post):
    """E1: имя, телефон, e-mail длиннее полей покупателя — поле-причина (иначе 500 в сервисе)."""
    from apps.promotions.models import Customer

    for field in ("name", "phone", "email"):
        cap = Customer._meta.get_field(field).max_length
        if len((post.get(field) or "").strip()) > cap:
            return field
    return None


def veranstaltung_book(request, pk):
    _require_events_active(request)
    if request.method != "POST":
        return redirect("storefront-event", pk=pk)
    event = get_object_or_404(Event, pk=pk, status=Event.STATUS_PUBLISHED)
    if request.POST.get("website"):  # honeypot
        return redirect("storefront-event", pk=pk)
    if ratelimit.hit("event", ratelimit.client_ip(request), limit=RL_LIMIT, window=RL_WINDOW):
        # без настоящей сессии не создаём её на каждый запрос сверх лимита (и не ходим в БД);
        # мусорный cookie — то же, что без cookie
        return _refuse(
            request,
            event,
            _("Zu viele Versuche. Bitte später erneut."),
            keep=_live_session(request),
        )
    if services.is_over(event):
        # FB-33 21i: POST напрямую (форма на странице скрыта) — отказ до разбора ввода;
        # решающая проверка — в `book_ticket` под блокировкой строки события
        return _refuse_over(request, event)

    name = request.POST.get("name", "").strip()
    if not name:
        return _refuse(request, event, _("Please tell us your name."), ("name",))
    overlong = _overlong_contact(request.POST)
    if overlong:
        return _refuse(request, event, registration.error_summary(1), (overlong,))
    try:
        qty = max(1, min(int(request.POST.get("quantity", "1")), KIND_MAX))
    except (TypeError, ValueError):
        qty = 1
    # FB-33 D6 (ревью M9): свободный ответ — с тем же потолком, что и поля анкеты
    answers = {
        q: request.POST.get(f"q{i}", "").strip()[: registration.VALUE_MAX]
        for i, q in enumerate(event.questions or [])
    }
    # FB-33 D6: select анкеты — только вариант из списка; иначе билета нет, введённое ждёт
    # гостя в форме (один раз), у поля — ошибка
    invalid = registration.invalid_selects(event.registration_fields, request.POST)
    if invalid:
        # одно сводное сообщение; что именно не так — у каждого поля
        return _refuse(request, event, registration.error_summary(len(invalid)), invalid)
    # R1: ответы на структурированные пресет-поля (страна/питание/опыт…).
    answers.update(registration.collect(event.registration_fields, request.POST))
    # A6 ценовой тир: цена/решение об оплате — по выбранному тиру (иначе единой цене).
    tier_label = request.POST.get("tier", "").strip()
    try:
        kinds = _posted_kinds(event, request.POST)
    except KindsInvalid as exc:
        return _refuse(request, event, str(exc))
    seats_total = (
        event.price_for_tier(tier_label) * qty
        if kinds is None
        else sum(event.price_for_tier(label) * number for label, number in kinds)
    )
    pay_mode = (request.POST.get("pay_mode") or "").strip()  # R10: "installments" | ""
    from apps.core import extras as extras_engine

    # MX-2: адресность — как в GET-контексте детали события.
    extras_snap = extras_engine.snapshot(
        request.POST.getlist("extra"), "events", entity_kind="event", entity_id=str(event.pk)
    )
    # R5: выбранный тип номера (проживание на даты ретрита) + его цена для решения
    # об оплате/авто-подтверждении (фактическая бронь — атомарно в book_ticket).
    stay_unit_id = (request.POST.get("stay_unit") or "").strip() or None
    acc_quote = services.accommodation_quote(event, stay_unit_id) if stay_unit_id else 0
    # R4: подарочный/промо-код — read-only оценка скидки для решения об оплате
    # (фактическое гашение — атомарно в book_ticket).
    voucher_code = (request.POST.get("voucher_code") or "").strip()
    gross = seats_total + extras_engine.total_cents(extras_snap) + acc_quote
    discount_quote = services.quote_voucher(voucher_code, gross) if voucher_code else 0
    # itog к оплате = брутто − скидка → auto-confirm при нулевом итоге.
    order_total = max(0, gross - discount_quote)

    if (
        pay_mode == "installments"
        and event.allow_installments
        and not request.POST.get("email", "").strip()
    ):
        # FB-33 25e (решение владельца, план стопки 25 §3.1 п.8): письма о сбое списания
        # доли идут только на e-mail — без адреса рассрочку не начинаем.
        return _refuse(
            request,
            event,
            _("Für die Ratenzahlung brauchen wir Ihre E-Mail-Adresse."),
            ("email",),
        )

    from apps.aggregator import conversions
    from apps.core import attribution

    found = attribution.resolve(request)
    try:
        ticket = services.book_ticket(
            event,
            channel="storefront",  # AIS W4-5d: гейт готовности кассы
            name=name,
            email=request.POST.get("email", "").strip(),
            phone=request.POST.get("phone", "").strip(),
            quantity=qty,
            answers=answers,
            source_channel=found.channel[:50],  # В5 V5-5 (было GET POST-а — всегда пусто)
            auto_confirm=(order_total == 0),  # бесплатно (билет + Extras + номер − код) — сразу
            tier_label=tier_label,
            tiers=kinds,
            extras=extras_snap,
            stay_unit_id=stay_unit_id,
            voucher_code=voucher_code,
            # R8: подпись отказа от ответственности (если событие требует).
            waiver_signed_name=(request.POST.get("waiver_name") or "").strip(),
            health_confirmed=bool(request.POST.get("health_confirmed")),
            signed_ip=ratelimit.client_ip(request),
        )
    except readiness.SellBlocked:
        return _refuse(request, event, readiness.NEUTRAL_MESSAGE)
    except services.EventOver:  # FB-33 21i: раньше общего `EventNotBookable` — свой текст
        return _refuse_over(request, event)
    except services.TierClosed:
        return _refuse(request, event, _("Dieser Frühbucherpreis ist abgelaufen."))
    except services.TierUnknown:
        return _refuse(
            request, event, _("Die Karten haben sich geändert. Bitte wählen Sie neu."), ("tier",)
        )
    except services.SoldOut as exc:
        if kinds is not None and exc.label:  # в заказе несколько видов — назвать, какого не хватает
            return _refuse(
                request,
                event,
                _("„%(label)s“: nur noch %(n)s frei.") % {"label": exc.label, "n": exc.available}
                if exc.available
                else _("„%(label)s“ ist leider ausverkauft.") % {"label": exc.label},
            )
        return _refuse(
            request,
            event,
            _("Sorry, only %(n)s seats left.") % {"n": exc.available}
            if exc.available
            else _("Sorry, this event is sold out."),
        )
    except StayUnavailable:
        return _refuse(request, event, _("Sorry, the selected room is no longer available."))
    except services.PromoInvalid:
        return _refuse(request, event, _("This voucher code is not valid."), ("voucher_code",))
    except services.WaiverRequired:
        return _refuse(request, event, _("Please sign the waiver to register."), ("waiver_name",))
    except option_trackers.PoolFull as exc:
        return _refuse(
            request,
            event,
            _("„%(label)s“ ist im gewählten Zeitraum leider ausgebucht.") % {"label": exc.label},
        )
    except option_trackers.OptionOutOfStock as exc:
        return _refuse(
            request, event, _("„%(label)s“ ist leider nicht mehr verfügbar.") % {"label": exc.label}
        )
    except (services.EventNotBookable, ValueError):
        return _refuse(request, event, _("This event is not available."))

    conversions.count(request, "deal", "ticket", ticket, attribution=found)  # В5 V5-5
    # Платный билет + подключённая оплата → Stripe Checkout (на счёт бизнеса).
    tenant = getattr(request, "tenant", None)
    payments_ready = getattr(tenant, "payments_enabled", False) and connect.is_connect_configured()
    # R10: рассрочка — гость выбрал «in Raten» и событие/сумма допускают → Checkout
    # первой доли (сохраняет мандат; остальные доли спишет beat).
    if (
        pay_mode == "installments"
        and payments_ready
        and installments.first_installment_cents(event, ticket.payable_cents) > 0
    ):
        ticket.payment_state = Ticket.PAYMENT_PENDING
        ticket.save(update_fields=["payment_state", "updated_at"])
        ok_url = (
            request.build_absolute_uri(
                reverse("storefront-ticket-ok", args=[ticket.reference_code])
            )
            + "?paid=1"
        )
        cancel_url = request.build_absolute_uri(reverse("storefront-event", args=[event.pk]))
        try:
            return redirect(
                payments.installment_checkout_url(
                    ticket, tenant, success_url=ok_url, cancel_url=cancel_url
                )
            )
        except stripe.error.StripeError as exc:
            connect.log_checkout_error("ticket", ticket.pk, exc)
            # рассрочка недоступна — билет остаётся pending
    if (
        ticket.amount_due_now_cents > 0  # R4: депозит или вся payable (после скидки кода)
        and payments_ready
    ):
        ticket.payment_state = Ticket.PAYMENT_PENDING
        ticket.save(update_fields=["payment_state", "updated_at"])
        ok_url = (
            request.build_absolute_uri(
                reverse("storefront-ticket-ok", args=[ticket.reference_code])
            )
            + "?paid=1"
        )
        cancel_url = request.build_absolute_uri(reverse("storefront-event", args=[event.pk]))
        try:
            return redirect(
                payments.ticket_checkout_url(
                    ticket, tenant, success_url=ok_url, cancel_url=cancel_url
                )
            )
        except stripe.error.StripeError as exc:
            connect.log_checkout_error("ticket", ticket.pk, exc)
            # оплата недоступна — билет остаётся (pending)
    return redirect("storefront-ticket-ok", code=ticket.reference_code)


def veranstaltung_waitlist(request, pk):
    """Записать в лист ожидания распроданного события (R1)."""
    _require_events_active(request)
    event = get_object_or_404(Event, pk=pk, status=Event.STATUS_PUBLISHED)
    if request.method != "POST" or request.POST.get("website"):  # honeypot
        return redirect("storefront-event", pk=pk)
    if ratelimit.hit(
        "event_waitlist",
        f"{ratelimit.client_ip(request)}:{pk}",
        limit=RL_LIMIT,
        window=RL_WINDOW,
    ):
        # E1: как у брони — к форме с сообщением (сообщение — cookie, сессию не пишем)
        messages.error(request, _("Zu viele Versuche. Bitte später erneut."))
        return _event_anchor(event)
    if services.is_over(event):  # FB-33 21i: в лист ожидания прошедшего события не пишем
        return _refuse_over(request, event)
    email = (request.POST.get("email") or "").strip()
    if not email:
        messages.error(request, _("Please enter a valid email."))
        return _event_anchor(event)
    try:
        qty = max(1, min(int(request.POST.get("quantity", "1")), KIND_MAX))
    except (TypeError, ValueError):
        qty = 1
    try:
        services.join_waitlist(
            event,
            name=(request.POST.get("name") or "").strip(),
            email=email,
            phone=(request.POST.get("phone") or "").strip(),
            party_size=qty,
        )
    except services.WaitlistEmailTooLong:  # A1b: e-mail длиннее поля — отказ у формы, а не 500
        messages.error(request, _("Please enter a valid email."))
        return _event_anchor(event)
    messages.success(request, _("We'll let you know as soon as a spot opens up."))
    return _event_anchor(event)  # A1b: сообщение — в карточке брони


def ticket_pay(request, code):
    """B2.3: «Jetzt bezahlen» — перегенерация Stripe Checkout для неоплаченного
    билета. Не pending/событие прошло → назад на подтверждение (FB-33 21i: «прошло» —
    `services.is_over`; страница подтверждения тогда без кнопки оплаты, Stripe не зовётся)."""
    _require_events_active(request)
    # SEC-E1: подбор кода + Stripe-сессия на каждый GET — лимит на IP.
    if ratelimit.hit("ticket_pay", ratelimit.client_ip(request), limit=20, window=RL_WINDOW):
        return HttpResponse(status=429)
    ticket = get_object_or_404(Ticket.objects.select_related("event"), reference_code=code)
    tenant = getattr(request, "tenant", None)
    from apps.core import balance_pay, payment_holds

    rest = balance_pay.redirect_to_checkout(request, "ticket", ticket)  # KA-12 E1.11
    if rest is not None:
        return rest
    payable = (
        ticket.status == Ticket.STATUS_PENDING
        and ticket.payment_state == Ticket.PAYMENT_PENDING
        and ticket.total_cents > 0
        and not services.is_over(ticket.event)
        # SEC-D3/D6 (ревью волны 1): не отменена и SEPA-оплата не в пути.
        and payment_holds.payable("ticket", ticket, tenant)
        and getattr(tenant, "payments_enabled", False)
        and connect.is_connect_configured()
    )
    if payable:
        ok_url = (
            request.build_absolute_uri(
                reverse("storefront-ticket-ok", args=[ticket.reference_code])
            )
            + "?paid=1"
        )
        cancel_url = request.build_absolute_uri(
            reverse("storefront-ticket-ok", args=[ticket.reference_code])
        )
        try:
            return redirect(
                payments.ticket_checkout_url(
                    ticket, tenant, success_url=ok_url, cancel_url=cancel_url
                )
            )
        except stripe.error.StripeError as exc:
            connect.log_checkout_error("ticket", ticket.pk, exc)
            messages.error(
                request, _("Payment is temporarily unavailable. Please try again later.")
            )
    return redirect("storefront-ticket-ok", code=ticket.reference_code)


def _participants_url(ticket) -> str:
    from . import participants as parts

    return parts.url(ticket) if parts.wanted(ticket) and parts.editable(ticket) else ""


def veranstaltung_confirmation(request, code):
    _require_events_active(request)
    # SEC-E1: страница по 6-символьному коду — лимит на IP против перебора (как у заказов).
    if ratelimit.hit("event_confirm", ratelimit.client_ip(request), limit=60, window=RL_WINDOW):
        return HttpResponse(status=429)
    ticket = get_object_or_404(
        Ticket.objects.select_related("event", "customer"), reference_code=code
    )
    from apps.telegram.notify import deep_link_for_page

    plan, template, evening = _schedule_config(request), "storefront/event_confirmation.html", None
    if plan is not None:
        from . import schedule
        from .genres import genres_of

        template = "storefront/spielplan/karten.html"
        evening = schedule.dress([ticket.event], genres_of(plan))[0]
    return render(
        request,
        template,
        {
            "ticket": ticket,
            "evening": evening,
            "event": ticket.event,
            "just_paid": request.GET.get("paid") == "1",
            "telegram_link": deep_link_for_page(request, ticket.customer),
            "cancel_state": services.cancellation_state(ticket),
            # FB-33 21i: событие прошло — вместо «Jetzt bezahlen» строка «Veranstaltung ist vorbei»
            "event_over": services.is_over(ticket.event),
            "cancel_url": cancel_url(ticket),
            # KA-12 T-5: ссылка на данные участников группы / анкету.
            "participants_url": _participants_url(ticket),
            # MT-F4: путь в группу поездки со страницы своего билета. Роль
            # считает тот же fail-closed резолвер, что и сама лента: без входа
            # в личный кабинет ссылка вела бы в 404, поэтому там показываем
            # приглашение войти.
            **_group_context(request, ticket.event),
        },
    )


def _group_context(request, event) -> dict:
    """MT-F4: {group_space, group_open} — пространство заезда и вправе ли смотреть."""
    from apps.community import access as community_access
    from apps.community.models import FeedSpace

    space = FeedSpace.objects.filter(ref_kind="event", ref_id=str(event.pk)).first()
    if space is None:
        return {"group_space": None, "group_open": False}
    role = community_access.role_of(request, space)
    return {"group_space": space, "group_open": community_access.can_read(role)}


def group_tours_by_country(tours) -> list[dict]:
    """MT-D2: [{key,label,anchor,tours}] в порядке появления туров.

    Группируем по БАЗОВОМУ значению `country` (ключ владельца), а показываем
    `country_text` — иначе на en/ru одна и та же страна разъехалась бы на
    несколько групп. Туры без страны собираются в безымянную группу.
    """
    from django.utils.text import slugify

    order: list[str] = []
    buckets: dict[str, list] = {}
    for tour in tours:
        key = (tour.country or "").strip()
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(tour)
    return [
        {
            "key": key,
            "label": buckets[key][0].country_text if key else "",
            "anchor": slugify(key) or "weitere",
            "tours": buckets[key],
        }
        for key in order
    ]


def _private_tour_url(request, subject: str = "") -> str:
    """MT-D3: ссылка на структурированную заявку (jobs) или пусто, если модуль
    выключен — тогда витрина оставляет обычное сообщение."""
    tenant = getattr(request, "tenant", None)
    if tenant is None or not tenant.is_module_active("jobs"):
        return ""
    url = reverse("storefront-anfrage")
    return f"{url}?betreff={quote(subject)}" if subject else url


def _page_layout(request, key: str, name: str) -> dict:
    """LAY-3a-2: контекст раскладки страницы (`<name>_grid` / `<name>_layout`)."""
    from apps.tenants import siteconfig

    cfg = page_settings.raw_config(request)
    return siteconfig.page_layout_ctx(siteconfig.normalize(cfg), key, name)


def _page_sort(request, key: str) -> str:
    """FB-31 P4 R6: порядок списка, выбранный владельцем ("" — как раньше)."""
    from apps.tenants import siteconfig

    value = page_settings.raw_config(request).get(key)
    return value if value in siteconfig.PAGE_SORTS.get(key, ()) else ""


def _name_key(text) -> str:
    """FB-31 P6: «по названию» как в словаре — «Ötztal» рядом с «Ostsee», а не после «Z»
    (умляут = базовая буква, ß = ss), без зависимости от локали сервера."""
    import unicodedata

    base = unicodedata.normalize("NFKD", (text or "").casefold().replace("ß", "ss"))
    return "".join(c for c in base if not unicodedata.combining(c))


def _sort_tours(tours: list, order: str) -> list:
    """Туры владельца по выбранному порядку — в Python по уже загруженным заездам (без
    лишних запросов). Тур без ближайшего заезда — в конце."""
    if order == "name":
        return sorted(tours, key=lambda t: _name_key(t.title_text))
    if order == "next":
        from datetime import timedelta

        far = timezone.now() + timedelta(days=36500)

        def _next(tour):
            starts = [getattr(d, "starts_at", None) for d in tour.upcoming_departures()]
            starts = [s for s in starts if s is not None]
            return min(starts) if starts else far

        return sorted(tours, key=_next)
    return tours


def _tours_flat(request) -> bool:
    from apps.core import listing_parts

    parts = listing_parts.effective(page_settings.raw_config(request), "tours")
    return parts.grouping == listing_parts.FLAT


def _detail_flow(raw, order, kind="", obj=None) -> dict:
    """FB-31 P5: поток тела детали события/тура и `part` хвоста блоков (R8: со своими
    блоками объекта между разделами)."""
    from apps.tenants import siteconfig

    rows = (siteconfig.normalize(raw).get("page_blocks") or {}).get("event_detail") or []
    full = (
        object_structure.effective_full_order(raw, "events", obj)
        if obj is not None
        else detail_parts.full_order(raw, "events")
    )
    own = detail_parts.own_anchors(raw, kind, obj, full) if obj is not None else None
    return {
        "detail_flow": detail_parts.flow(rows, "event_detail", order, full, own=own),
        "detail_tail_part": detail_parts.tail_part(rows, "event_detail", full),
    }


def touren_index(request):
    """MT-1: публичный список туров (тур = контент, заезды = даты продажи)."""
    _require_events_active(request)
    tours = list(
        Tour.objects.filter(is_published=True).prefetch_related(
            "teachers", Tour.upcoming_prefetch()
        )
    )
    tours = _sort_tours(tours, _page_sort(request, "tours_sort"))
    groups = group_tours_by_country(tours)
    named = [g for g in groups if g["key"]]
    return render(
        request,
        "storefront/tour_index.html",
        {
            "tours": tours,
            "country_groups": groups,
            # LAY-3a-2: раскладка сетки поездок (пусто → прежние классы шаблона).
            **_page_layout(request, "tours_layout", "tours"),
            # STU-18d: у поездок из композиций доступна только обложка — группировку
            # по странам страница делает сама (EXCLUDED_REASONS в реестре).
            **listing_composition.context(
                page_settings.raw_config(request),
                "tours",
                hero=lambda: listing_composition.hero_from_tenant(
                    request.tenant, page_settings.raw_config(request)
                ),
            ),
            # Разбивка по странам имеет смысл только когда стран НЕСКОЛЬКО —
            # иначе это лишний заголовок над единственным списком.
            # FB-31 P4 R6: ★ «Abschnitte» → «Ohne Abschnitte» — одним списком
            "grouped": len(named) > 1 and not _tours_flat(request),
            "private_tour_url": _private_tour_url(request),
        },
    )


def tour_detail(request, slug):
    """MT-1: страница тура — контент, маршрут (по видимости) и список заездов.

    Маршрут отдаётся УЖЕ отфильтрованным под аудиторию запроса: закрытые гидом
    остановки не доходят до шаблона, поэтому их нельзя случайно раскрыть
    разметкой (см. apps/events/access.py и itinerary.visible).
    """
    _require_events_active(request)
    tour = get_object_or_404(
        Tour.objects.prefetch_related("teachers"), slug=slug, is_published=True
    )

    from apps.core import detail_sections

    from . import itinerary as itinerary_mod
    from .access import route_audience

    audience = route_audience(request, tour)
    stops = tour.route(audience)
    raw = page_settings.raw_config(request)
    # FB-33 M6b1a: эффективная страница тура (своя копия — её строки, разделы, шаблон)
    own_page = detail_parts.object_page(request, raw, "tour", tour)
    raw = detail_parts.request_page_config(request, raw, own_page)
    order = object_structure.effective_order(raw, "events", tour)
    labels = detail_sections.section_labels("events")
    return render(
        request,
        "storefront/tour_detail.html",
        {
            "tour": tour,
            "own_page": own_page,
            "audience": audience,
            "route_days": itinerary_mod.by_day(stops),
            "route_points": itinerary_mod.map_points(stops),
            "route_km": itinerary_mod.total_km(stops),
            "route_hidden": tour.route_hidden_count(audience),
            "departures": list(tour.upcoming_departures()),
            # MT-D3: «не подходит ни одна дата» — заявка на приватный выезд с
            # темой этого тура (форма jobs); без модуля jobs ссылки нет.
            # FB-33 M2g: раздел «Privattour» скрыт — нет ни блока, ни кнопки в шапке (без
            # выездов шапка ведёт на «Termine anfragen»: путь к бизнесу остаётся)
            "private_tour_url": ""
            if "private_tour" in object_structure.effective_hidden(raw, "events", tour)
            else _private_tour_url(request, tour.title_text),
            # Порядок/скрытие тематических блоков — общий с событиями (M20U-4).
            # T1: видимость — с отличиями самого тура (`object_structure`).
            "event_detail_order": order,
            **_detail_flow(raw, order, "tour", tour),
            # FB-31 P5 R9: раскладка общая с событиями («Tabs» · «Volle Breite»), у тура — своя
            "detail_layout": object_structure.effective_layout(raw, "tour", tour),
            "event_detail_tabs": [{"key": k, "label": labels.get(k, k)} for k in order],
        },
    )


def blog_index(request):
    """RT4: публичный список опубликованных записей блога."""
    from .models import BlogPost

    posts = BlogPost.objects.filter(is_published=True)
    if _page_sort(request, "blog_sort") == "oldest":  # FB-31 P4 R6
        posts = posts.order_by("published_at", "created_at")  # ревью: устойчиво
    # STU-18d: под-сущностей (рубрик) у блога нет — из реестра доступна только
    # обложка; без фото сайта она проваливается в обычную сетку (NEEDS_PHOTO).
    _cfg = page_settings.raw_config(request)
    ctx = {
        "posts": posts,
        **_page_layout(request, "blog_index_layout", "blog_index"),
        **listing_composition.context(
            _cfg,
            "blog",
            hero=lambda: listing_composition.hero_from_tenant(request.tenant, _cfg),
        ),
    }
    return render(request, "storefront/blog_index.html", ctx)


def blog_detail(request, slug):
    """RT4: публичная детальная страница записи блога."""
    from .models import BlogPost

    post = get_object_or_404(BlogPost, slug=slug)
    # стопка 23, 23p (решение №11): черновик — только вошедшему с `website.edit` или
    # `marketing.edit` (решение владельца 2026-12-13, 23q); остальным тот же 404, что у
    # несуществующего адреса
    draft = not post.is_published
    if draft and not _may_see_blog_draft(request):
        raise Http404("No BlogPost matches the given query.")
    raw = page_settings.raw_config(request)
    # FB-33 M6d2: эффективная страница записи (своя копия — её строки и видимость разделов)
    own_page = detail_parts.object_page(request, raw, "blog_post", post)
    raw = detail_parts.request_page_config(request, raw, own_page)
    recent = []
    # FB-32 S6e: «More posts» скрыт строкой «Seitenaufbau» — без запроса
    if raw.get("blog_show_more") is not False:
        recent = BlogPost.objects.filter(is_published=True).exclude(pk=post.pk)[:4]
    ctx = {"post": post, "recent": recent, "own_page": own_page}
    if not draft:
        return render(request, "storefront/blog_detail.html", ctx)
    # черновик: вне индекса (мета `robots` базового шаблона и заголовок) и вне любого кэша —
    # как превью страницы 404 (`not_found_views.not_found_preview`)
    ctx["storefront_personal_noindex"] = True
    response = render(request, "storefront/blog_detail.html", ctx)
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Cache-Control"] = "private, no-store"
    response.no_store = True  # `pagecache._cacheable`: в общий кэш страниц не идёт
    return response


#: права, любое из которых открывает черновик записи блога на витрине (23p, 23q)
_BLOG_DRAFT_PERMS = ("website.edit", "marketing.edit")


def _may_see_blog_draft(request) -> bool:
    """Черновик записи блога на витрине — вошедшему члену команды с правом `website.edit`
    или `marketing.edit` (решение владельца №11; 2026-12-13, 23q). Сбой проверки — отказ (как
    `page_settings._may_preview`)."""
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False):
        return False
    from apps.core import permissions

    try:
        return any(permissions.has_perm(user, perm) for perm in _BLOG_DRAFT_PERMS)
    except Exception:  # noqa: BLE001 — fail closed (нет членства, публичная схема)
        logger.warning("blog draft: rights check failed", exc_info=True)
        return False


def ticket_qr(request, code):
    """RT1: персональный QR билета. Кодирует ссылку Check-in в кабинете —
    организатор сканирует штатной камерой и отмечает гостя пришедшим."""
    import io

    import segno

    if ratelimit.hit("ticket_qr", ratelimit.client_ip(request), limit=60, window=600):
        return HttpResponse(status=429)
    code = code.strip().upper()
    get_object_or_404(Ticket, reference_code=code)
    checkin_url = request.build_absolute_uri(reverse("events:checkin", args=[code]))
    buf = io.BytesIO()
    segno.make(checkin_url, error="m").save(buf, kind="svg", scale=6, border=2)
    return HttpResponse(buf.getvalue(), content_type="image/svg+xml")


_CANCEL_SALT = "event-ticket-cancel"


def cancel_token(ticket) -> str:
    from django.core import signing

    return signing.dumps(str(ticket.pk), salt=_CANCEL_SALT)


def cancel_url(ticket) -> str:
    return reverse("storefront-ticket-cancel", args=[cancel_token(ticket)])


def veranstaltung_cancel(request, token):
    """R12: самостоятельная отмена билета гостем по подписанной ссылке.

    GET — показать политику отмены (из события) и кнопку. POST — отменить через
    FSM; при бесплатной отмене (flexible до дедлайна) и онлайн-оплате вернуть
    деньги (Stripe Connect). Невозвратный тариф — отмена без возврата. Отмена
    освобождает место (привязанный номер + лист ожидания, как в кабинете).
    """
    _require_events_active(request)
    from django.core import signing

    try:
        pk = signing.loads(token, salt=_CANCEL_SALT)
    except signing.BadSignature as exc:
        raise Http404 from exc
    ticket = get_object_or_404(Ticket.objects.select_related("event", "customer"), pk=pk)
    state = services.cancellation_state(ticket)

    if request.method == "POST" and state["can_cancel"]:
        from django.db import transaction

        from apps.core.fsm import IllegalTransition

        from .state_machine import TicketSM

        # KA-H8: платная самоотмена — оплаченное остаётся бизнесу, это выручка;
        # сторно снимает только остальное (бесплатная — всё, деньги вернутся).
        # KA-12 T-4: шкала Stornogebühr — удерживается её процент, остальное назад.
        # Отмена — под блокировкой билета: второй (двойной) POST видит «cancelled»
        # и до возврата не доходит; доля считается по свежему состоянию оплаты.
        try:
            with transaction.atomic():
                ticket = (
                    Ticket.objects.select_for_update()
                    .select_related("event", "customer")
                    .get(pk=ticket.pk)
                )
                state = services.cancellation_state(ticket)
                if not state["can_cancel"]:
                    raise IllegalTransition("Ticket", ticket.status, Ticket.STATUS_CANCELLED)
                split = services.cancel_fee_split(ticket, state)
                TicketSM().apply(
                    ticket, Ticket.STATUS_CANCELLED, retained_cents=split["retained_cents"]
                )
        except IllegalTransition:
            messages.error(request, _("This ticket can no longer be cancelled."))
            return redirect(reverse("storefront-ticket-cancel", args=[token]))
        # R5/MX-0: номер освобождает TicketSM-хук; R1: уведомить лист ожидания.
        services.notify_event_waitlist(ticket.event)
        # Возврат: только при бесплатной отмене и онлайн-оплате (депозит/полная).
        tenant = getattr(request, "tenant", None)
        from apps.core import refunds

        if split["mode"] == "free":
            # KA-H4: общая функция возврата (захват + идемпотентность + письмо
            # владельцу при отказе Stripe). Платная отмена оплату не возвращает.
            refunds.refund_payment("ticket", ticket, tenant)
        elif split["mode"] == "partial":
            # KA-12 T-4: часть карты назад; отказ Stripe → письмо владельцу (внутри).
            result = refunds.refund_cancel_fee(
                "ticket", ticket, retained_cents=split["retained_cents"], tenant=tenant
            )
            if result not in (refunds.RefundResult.REFUNDED, refunds.RefundResult.NONE):
                messages.warning(
                    request,
                    _("Die Erstattung konnte nicht automatisch erfolgen — wir melden uns."),
                )
        messages.success(request, _("Your ticket has been cancelled."))
        return redirect(reverse("storefront-ticket-cancel", args=[token]))

    return render(
        request,
        "storefront/event_cancel.html",
        {
            "ticket": ticket,
            "event": ticket.event,
            "state": state,
            "token": token,
            "split": services.cancel_fee_split(ticket, state),
        },
    )


def veranstaltung_participants(request, token):
    """KA-12 T-5: покупатель вносит имена и анкету каждого участника группы.

    Подписанная ссылка (из подтверждения и письма); править можно, пока билет
    активен и событие не началось. Подделка токена → 404."""
    _require_events_active(request)
    from . import participants as parts

    ip = ratelimit.client_ip(request)
    if ratelimit.hit("event-participants", ip, limit=RL_LIMIT * 4, window=RL_WINDOW):
        return HttpResponse(_("Zu viele Anfragen — bitte kurz warten."), status=429)
    pk = parts.ticket_pk(token)
    if pk is None:
        raise Http404
    ticket = get_object_or_404(Ticket.objects.select_related("event", "customer"), pk=pk)
    editable = parts.editable(ticket)
    invalid = None
    if request.method == "POST":
        try:
            saved = parts.save(ticket, request.POST, source="guest", ip=ip)
        except parts.InvalidAnswers as exc:
            # FB-33 D6: вариант не из списка — ничего не сохранено; форма из присланного с
            # ошибкой у поля (200, не redirect: введённое не теряется и не ложится в сессию)
            invalid = exc.errors
            messages.error(
                request, registration.error_summary(sum(len(k) for k in invalid.values()))
            )
        else:
            if saved is None:
                messages.error(request, _("Die Angaben können nicht mehr geändert werden."))
            else:
                messages.success(request, _("Teilnehmerdaten gespeichert."))
            return redirect(reverse("storefront-ticket-participants", args=[token]))
    response = render(
        request,
        "storefront/event_participants.html",
        {
            "ticket": ticket,
            "event": ticket.event,
            # Данные (в т.ч. о здоровье) — только пока их можно править.
            "slots": (
                parts.slots(ticket, post=request.POST if invalid else None, errors=invalid)
                if editable
                else []
            ),
            "editable": editable,
            "token": token,
        },
    )
    if invalid:
        patch_cache_control(response, no_store=True, private=True)
    return response

"""Публичная date-range-бронь на витрине (Track E / E3+E4): /unterkunft/.

Флоу без JS: список юнитов → юнит (выбор Anreise/Abreise/Gäste через GET-форму,
показ доступности + цены) → POST buchen (honeypot + rate-limit по IP, диапазон
ре-валидируется, гонку закрывает services.book_stay) → подтверждение /s/<code>/.
Модуль stays выключен → 404. Депозит (E4): при заданном депозите и подключённом
Stripe Connect ведём на оплату, иначе обычная бронь.
"""

import hashlib
import uuid
from datetime import date, timedelta
from urllib.parse import urlencode

import stripe
from django.contrib import messages
from django.db import transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.billing import connect
from apps.core import (
    attribution,
    design_samples,
    detail_parts,
    listing_composition,
    option_trackers,
    page_settings,
    ratelimit,
    readiness,
    submit_once,
)
from apps.loyalty.public_views import gift_purchase_active as _gift_purchase_active
from apps.promotions.services import OutOfStock as PromoSoldOut

from . import (
    availability,
    booking_input,
    hotel_direkt,
    offers,
    payments,
    pricing,
    restrictions,
    services,
)
from . import rate_plans as rate_plans_mod
from .models import StayBooking, StaySettings, StayUnit

# Z-4: тариф не для этой категории / выключен / подделан — одна фраза гостю (Р-8).
RATE_PLAN_UNAVAILABLE_MSG = gettext_lazy(
    "Dieser Tarif ist für dieses Zimmer nicht verfügbar. Bitte wählen Sie erneut."
)

RL_LIMIT = 5  # попыток брони на IP
RL_WINDOW = 600  # за 10 минут
RL_SENDS = 30  # отправок формы на IP, с повторами (повтор попытку брони не тратит)
MAX_DAYS_AHEAD = 365  # горизонт заезда


def _horizon_days() -> int:
    """G12: горизонт date-инпутов = min(жёсткий кап, окно бронирования тенанта)."""
    from .models import StaySettings

    window = StaySettings.load().max_advance_days
    return min(MAX_DAYS_AHEAD, window) if window else MAX_DAYS_AHEAD


def _require_stays_active(request):
    from apps.core.storefront_state import stays_active

    if not stays_active(getattr(request, "tenant", None)):
        raise Http404


def _parse_date(raw):
    try:
        return date.fromisoformat(raw or "")
    except (TypeError, ValueError):
        return None


def _parse_guests(params):
    """(adults, children) из GET/POST (H5). Поля erw/kinder; фолбэк на legacy
    `gaeste` (= adults, 0 детей) — диплинки H2 продолжают работать."""

    def _i(key, default):
        try:
            return max(0, min(int(params.get(key, "")), 50))
        except (TypeError, ValueError):
            return default

    if params.get("erw") is not None or params.get("kinder") is not None:
        return max(1, _i("erw", 2)), _i("kinder", 0)
    return max(1, _i("gaeste", 2)), 0


def _parse_rooms(params, unit):
    """G5: число номеров из GET/POST, ограничено 1..quantity юнита."""
    try:
        n = int(params.get("rooms", "1"))
    except (TypeError, ValueError):
        n = 1
    return max(1, min(n, unit.quantity))


def _is_embed(request):
    return request.GET.get("embed") == "1" or request.POST.get("embed") == "1"


def _render_embed(request, template, ctx, embed):
    """G10: render витрины брони с минимальным шаблоном и разрешением кадрирования
    при ?embed=1 (для iframe на чужом сайте). Иначе — обычная витрина."""
    ctx = {
        **ctx,
        "embed": embed,
        "embed_qs": "&embed=1" if embed else "",
        "base_template": "storefront/_embed_base.html" if embed else "storefront/_base.html",
    }
    resp = render(request, template, ctx)
    if embed:
        resp.xframe_options_exempt = True  # XFrameOptionsMiddleware пропустит этот ответ
    return resp


def _parse_room_count(params, units) -> int:
    """Число номеров в поиске по всему дому: 1..самая большая категория."""
    try:
        asked = int(params.get("rooms") or 1)
    except ValueError:
        asked = 1
    return max(1, min(asked, max((u.quantity for u in units), default=1)))


def _payments_on(tenant) -> bool:
    return bool(getattr(tenant, "payments_enabled", False) and connect.is_connect_configured())


def _direkt_list(request, found, units, *, von, bis, searched, today, params, plans) -> dict:
    """Контекст списка «Direkt buchen»: с датами — суммы за поездку, без дат — номера."""
    attr = dict(attribution.query_tail(request))  # источник перехода живёт и в ссылках
    last = today + timedelta(days=_horizon_days())
    dates = {"von": von.isoformat(), "bis": bis.isoformat()} if searched else {}
    keep = {**dates, **params, **attr} if searched else {"embed": params["embed"], **attr}
    filters = {
        k: request.GET.get(k, "").strip() for k in ("q", "sort", "kollektion") if request.GET.get(k)
    }
    ctx = {
        "rooms": params["rooms"] or 1,
        "room_choices": hotel_direkt.room_choices(units),
        "attr": attr,
        "guests": params["erw"] + (params["kinder"] or 0),
        "chips_keep": urlencode({k: v for k, v in keep.items() if v}),
        "city_tax": bool(pricing.kurtaxe_total_cents(1, 1)),
    }
    if units:
        ctx["strip"] = hotel_direkt.strip(
            units,
            von=von if searched else None,
            bis=bis if searched else None,
            ab=_parse_date(request.GET.get("ab")),
            guests=ctx["guests"],
            rooms=ctx["rooms"],
            plans=plans,
            today=today,
            last=last,
            params={**params, **attr, **filters},
        )
    if searched:
        # доступные вперёд, дешевле сверху — как в обычном списке
        found = sorted(found, key=lambda o: (not o.available, o.from_cents))
        ctx["direkt"] = hotel_direkt.rooms_list(
            found,
            von=von,
            bis=bis,
            today=today,
            params={**dates, **params, **attr},
            payments_on=_payments_on(getattr(request, "tenant", None)),
        )
        return ctx
    ctx["overview"] = hotel_direkt.overview(units, plans, {"embed": params["embed"], **attr}, today)
    ctx["dates_wrong"] = bool(request.GET.get("von") or request.GET.get("bis"))
    return ctx


#: Поездка длиннее в строке дней главной не сравнивается — только в списке.
TAGE_MAX_NIGHTS = 30


def unterkunft_tage(request):
    """FB-34.90.3: календарь дома для главной «Direkt buchen» — мимо кэша страниц, с коротким
    своим. Без дат — ближайшие две ночи как предложение."""
    from django.conf import settings
    from django.core.cache import cache
    from django.db import connection
    from django.template.loader import render_to_string
    from django.utils.translation import get_language

    _require_stays_active(request)
    today = timezone.localdate()
    last = today + timedelta(days=_horizon_days())
    von, bis = _parse_date(request.GET.get("von")), _parse_date(request.GET.get("bis"))
    if not (von and bis and today <= von <= last and 0 < (bis - von).days <= TAGE_MAX_NIGHTS):
        von = today + timedelta(days=1)
        bis = von + timedelta(days=hotel_direkt.SUGGESTED_NIGHTS)
    ab = _parse_date(request.GET.get("ab"))
    adults, children = _parse_guests(request.GET)
    attr = dict(attribution.query_tail(request))
    units = list(StayUnit.objects.filter(is_active=True))
    rooms = _parse_room_count(request.GET, units)
    parts = (von, bis, ab or "", adults, children, rooms, sorted(attr.items()), today)
    digest = hashlib.sha256(repr(parts).encode()).hexdigest()
    key = f"hoteltage:{connection.schema_name}:{get_language()}:{digest}"
    ttl = getattr(settings, "HOUSE_CALENDAR_TTL", 60)
    html = cache.get(key) if ttl else None
    if html is None:
        params = {"erw": adults, "kinder": children or "", "rooms": rooms if rooms > 1 else ""}
        html = render_to_string(
            "storefront/hotel_direkt/_tage.html",
            {"attr": attr}
            | hotel_direkt.home_days(
                units,
                von=von,
                bis=bis,
                ab=ab,
                adults=adults,
                children=children,
                rooms=rooms,
                today=today,
                last=last,
                params={**params, **attr},
                payments_on=_payments_on(getattr(request, "tenant", None)),
            ),
        )
        if ttl:
            cache.set(key, html, ttl)
    response = HttpResponse(html)
    response["Cache-Control"] = "private, no-store"
    response["X-Robots-Tag"] = "noindex"
    return response


def unterkunft_index(request):
    _require_stays_active(request)
    # UB2-1/2-2: разбор date-search + поиск ?q= + сортировка — единый FacetProvider
    # (делегирует _parse_date/_parse_guests; движок наличия ниже не трогаем).
    from apps.core import facets as facets_registry

    provider = facets_registry.provider_for("stay")
    q = (request.GET.get("q") or "").strip()
    # STU-15c: `?sort=` посетителя сильнее дефолта владельца (тот действует, пока
    # выбора нет). Сырой конфиг — значение клампится реестром сортировок провайдера.
    from apps.tenants import siteconfig as _sc

    _lcfg = page_settings.raw_config(request)
    sort = request.GET.get("sort") or (
        _lcfg.get("stays_sort")
        if _lcfg.get("stays_sort") in _sc.listing_sort_keys("stays_sort")
        else ""
    )
    units_base = StayUnit.objects.filter(is_active=True)
    # UB3-2 (apply=подборка) → UB2-2 (поиск) → сортировка; чипы — из снимка ДО фасета.
    units = list(provider.sort(provider.search(provider.apply(units_base, request.GET), q), sort))
    collection_chips = provider.present(units_base, request.GET)["collection_chips"]
    today = timezone.localdate()
    _sel = provider.selected(request.GET)
    von, bis = _sel["von"], _sel["bis"]
    adults, children = _sel["adults"], _sel["children"]
    kollektion = _sel["kollektion"]
    guests = adults + children

    tenant = getattr(request, "tenant", None)
    embed = _is_embed(request)
    searched = bool(von and bis and von >= today and bis > von)
    # Один юнит без поиска — сразу на его страницу (как было); с датами — прокинем их.
    # UB2-2/3-2: при активном ?q=/?kollektion= не редиректим (фильтр сузил список —
    # это не «один юнит» у бизнеса).
    direkt = hotel_direkt.is_on(request, _lcfg)
    if direkt and searched and len(units) == 1 and not q and not kollektion:
        # «Direkt buchen»: один номер — выбирать не из чего, даты едут на его страницу
        url = reverse("storefront-unterkunft-unit", args=[units[0].pk])
        return redirect(f"{url}?{request.GET.urlencode()}")
    if len(units) == 1 and not searched and not q and not kollektion:
        url = reverse("storefront-unterkunft-unit", args=[units[0].pk])
        return redirect(f"{url}?embed=1" if embed else url)

    # FB-34.90.2: своё устройство страниц отеля — расчёт тот же, вид и слова свои
    rooms = _parse_room_count(request.GET, units) if direkt else 1
    results = None
    found = []
    plans = rate_plans_mod.active_plans() if direkt else []
    next_free_stay = None  # R3: ближайший свободный диапазон (empty-state)
    search_qs = ""  # UB1-2: query-хвост карточки результата (даты/гости + embed)
    if searched:
        search_qs = f"?von={von:%Y-%m-%d}&bis={bis:%Y-%m-%d}&erw={adults}&kinder={children}" + (
            "&embed=1" if embed else ""
        )
        plans = rate_plans_mod.active_plans()  # Z-4: тарифы с категориями, 2 запроса
        nights = (bis - von).days
        # FB-34.90.1: «ab …» — та же сумма, что на странице номера и в брони (с Kurtaxe)
        found = offers.offers_for(
            units,
            von,
            bis,
            adults=adults,
            children=children,
            rooms=rooms,
            plans=plans,
            today=today,
        )
        rows = [
            {
                "unit": offer.unit,
                "available": offer.available,
                "reason": offer.reason,
                "reason_n": offer.reason_n,  # G12: число для текста причины
                "from_eur": offer.from_cents / 100,
                "nights": nights,
            }
            for offer in found
        ]
        # Доступные — вперёд (UX); внутри — дешевле сверху.
        rows.sort(key=lambda r: (not r["available"], r["from_eur"]))
        results = rows
        # R3 empty-state: искомые даты полностью заняты → ближайший свободный
        # диапазон (перехват уходящего гостя вместо тупика «нет мест»).
        if not direkt and nights <= offers.MAX_NIGHTS and not any(r["available"] for r in rows):
            nf = availability.next_free_range(
                nights, guests=guests, from_day=von, max_days=MAX_DAYS_AHEAD
            )
            if nf:
                next_free_stay = {"von": nf[0], "bis": nf[1]}

    # M20U-7 (per-page): раскладка сетки номеров из конфига витрины.
    from apps.tenants import siteconfig

    # SE-2b-1: при ?preview=1 берём черновик из сессии (on-canvas правка раскладки).
    _raw = page_settings.raw_config(request)
    # LAY-3a: кроме классов отдаём саму раскладку — шаблон эмитит `data-sf-*`,
    # иначе «Verteilen / Volle Reihen» на этом листинге ничего не делают.
    rooms_layout = siteconfig.normalize(_raw)["stay_index_layout"]
    rooms_grid = siteconfig.grid_class_string(rooms_layout)
    # STU-18d: композиция страницы. Под-сущность листинга номеров — ПОДБОРКА
    # владельца (та же, что даёт чипы фасета ?kollektion=), второй таксономии не
    # заводим. Полки/вкладки исчезают сами, если подборок нет (resolve fail-safe).
    _base_url = reverse("storefront-unterkunft")
    _embed_q = "&embed=1" if embed else ""

    def _entries():
        return [
            {
                "label": c["label"],
                "url": f"{_base_url}?kollektion={c['slug']}{_embed_q}",
                "active": kollektion == c["slug"],
                "count": units_base.filter(collections__slug=c["slug"]).count(),
            }
            for c in collection_chips
        ]

    def _shelves():
        out = []
        for c in collection_chips:
            qs = units_base.filter(collections__slug=c["slug"])
            items = list(qs[:8])
            if not items:
                continue
            total = qs.count()
            out.append(
                {
                    "label": c["label"],
                    "slug": c["slug"],
                    "url": f"{_base_url}?kollektion={c['slug']}{_embed_q}",
                    "items": items,
                    "total": total,
                    "more": total > len(items),
                }
            )
        return out

    comp = listing_composition.context(
        _raw,
        "stays",
        entries=None if direkt else _entries,
        shelves=None if direkt else _shelves,
        hero=lambda: listing_composition.hero_from_tenant(tenant, _raw),
        kind="stay",
    )
    direkt_ctx = {}
    if direkt:
        direkt_ctx = _direkt_list(
            request,
            found,
            units,
            von=von,
            bis=bis,
            searched=searched,
            today=today,
            plans=plans,
            params={
                "erw": adults,
                "kinder": children or "",
                "rooms": rooms if rooms > 1 else "",
                "embed": "1" if embed else "",
            },
        )
    return _render_embed(
        request,
        "storefront/hotel_direkt/zimmer.html" if direkt else "storefront/stay_index.html",
        {
            **design_samples.listing_context(request, "stay_rooms"),  # T4
            "units": units,
            "today": today,
            "max_date": today + timedelta(days=_horizon_days()),  # G12: окно бронирования
            "von": von,
            "bis": bis,
            "adults": adults,
            "children": children,
            "searched": searched,
            "results": results,
            "next_free_stay": next_free_stay,  # R3: ближайший свободный диапазон
            "search_qs": search_qs,
            "rooms_grid": rooms_grid,
            "rooms_layout": rooms_layout,
            # UB2-2: тулбар каркаса. Даты/гостей несём в carry (поиск не сбрасывает
            # date-search); сортировка — только в browse (searched сортирует движок).
            "show_listing_toolbar": True,
            "q": q,
            "sort": sort,
            "sort_options": provider.sort_options() if not searched else [],
            "toolbar_hidden": [
                (k, request.GET.get(k))
                for k in ("von", "bis", "erw", "kinder", "kollektion", "embed")
                if request.GET.get(k)
            ],
            # UB3-2: чипы подборок (фасет ?kollektion=<slug>).
            "collection_chips": collection_chips,
            "active_kollektion": kollektion,
            # G1→B1.1 ссылка на гутшайны — единый гейт (модуль gift + оплата).
            "gift_active": _gift_purchase_active(tenant),
            **comp,
            **direkt_ctx,
        },
        embed,
    )


def unterkunft_unit(request, pk):
    _require_stays_active(request)
    unit = get_object_or_404(StayUnit, pk=pk, is_active=True)
    today = timezone.localdate()
    von = _parse_date(request.GET.get("von"))
    bis = _parse_date(request.GET.get("bis"))
    adults, children = _parse_guests(request.GET)
    guests = adults + children
    rooms = _parse_rooms(request.GET, unit)  # G5: число номеров
    typed = booking_input.read(request, unit)  # набранное до отказа (FB-34.90.0)

    # Z-4: только тарифы этой категории — и в карточках, и в предоплате (иначе
    # предоплата тарифа чужой категории включила бы онлайн-оплату).
    rate_plans = rate_plans_mod.plans_for(unit, rate_plans_mod.active_plans())
    # P6 «ценовой слой»: акция на номер — витрина считает ТЕМ ЖЕ кандидатом, что
    # спишет book_stay (иначе показали бы цену дороже реальной). Без дат — бейдж.
    from apps.promotions.price_layer import stay_promo as _stay_promo

    promo_hit = _stay_promo(unit, von)
    quote = None
    rate_options = []
    kurtaxe_eur = 0
    if von and bis and von >= today and bis > von:
        # FB-34.90.1: расчёт — общий с «ab …» списка и портала (`offers`), те же числа пишет бронь
        offer = offers.offers_for(
            [unit],
            von,
            bis,
            adults=adults,
            children=children,
            rooms=rooms,
            plans=rate_plans,
            today=today,
        )[0]
        nights, available, base = offer.nights, offer.available, offer.base
        kurtaxe_eur = base.kurtaxe_cents / 100 if base else 0  # H9: поверх проживания
        quote = {
            "von": von,
            "bis": bis,
            "guests": guests,
            "nights": nights,
            "total_eur": base.total_cents / 100 if base else 0,
            "auto_discount_eur": base.discount_cents / 100 if base else 0,
            "auto_discount_label": base.discount_label if base else "",
            # PAngV: разбивка цены — подытог проживания + базовая ставка за ночь
            # (за номер), чтобы показать «X € × N Nächte» рядом с Gesamtpreis.
            "accommodation_eur": base.lodging_cents / 100 if base else 0,
            "nightly_eur": base.lodging_cents / nights / rooms / 100 if base else 0,
            "available": available,
            "reason": offer.reason,
            "reason_n": offer.reason_n,  # G12: число для текста причины (окно/ночи)
        }
        if available and rate_plans:
            rate_options = [
                {
                    "rate": option.rate,
                    "total_eur": option.total_cents / 100,
                    "price_cents": option.total_cents,  # § 312j: `any_priced` в подписи кнопки
                    "auto_discount_label": option.discount_label,
                    "prepay_percent": option.rate.prepayment_percent,  # G7
                    "prepay_eur": option.prepay_cents / 100,
                }
                for option in offer.options
            ]
            # Батч B (решение владельца B-2): тарифы — абсолютная сумма + ДЕЛЬТА
            # к первому (базовому) тарифу («+84 € Frühstück») и метка «Bestpreis»
            # на самом дешёвом. Только презентация — поля/приёмник не меняются.
            if rate_options:
                base_eur = rate_options[0]["total_eur"]
                cheapest = min(ro["total_eur"] for ro in rate_options)
                for ro in rate_options:
                    ro["delta_eur"] = ro["total_eur"] - base_eur
                    ro["is_cheapest"] = ro["total_eur"] == cheapest
                # отказ вернул гостя сюда: отмечен его тариф; снятый с продажи молча не меняем
                wanted = typed.get("rate_plan")
                # тариф, выбранный в списке (FB-34.90.2); чужой или снятый — как без выбора
                asked = request.GET.get("tarif", "")
                if not wanted and any(str(ro["rate"].pk) == asked for ro in rate_options):
                    wanted = asked
                for ro in rate_options:
                    ro["checked"] = (
                        str(ro["rate"].pk) == wanted if wanted else ro is rate_options[0]
                    )
    tenant = getattr(request, "tenant", None)
    payments_on = _payments_on(tenant)
    # G7: оплата при брони нужна, если бизнес принимает платежи и есть депозит юнита
    # или хотя бы один тариф с предоплатой.
    any_prepay = any(getattr(rp, "prepayment_percent", 0) for rp in rate_plans)
    deposit_required = payments_on and (unit.deposit_cents > 0 or any_prepay)
    from apps.core import extras as extras_engine

    # H3: похожие номера — другие активные юниты, тот же тип вперёд, до 3.
    similar = list(StayUnit.objects.filter(is_active=True).exclude(pk=unit.pk))
    similar.sort(key=lambda u: (u.type != unit.type, u.price_cents))
    similar = similar[:3]

    from apps.core import detail_sections
    from apps.core.sellable import sellable_for
    from apps.reviews import services as review_services

    # UA4-1 slice C: скрытые секции детали номера (билдер) — под ?preview=1 из черновика.
    _raw = page_settings.raw_config(request)
    from apps.core import object_structure

    # FB-33 M6b1a: эффективная страница номера (своя копия — её строки, разделы, шаблон)
    own_page = detail_parts.object_page(request, _raw, "stay", unit)
    _raw = detail_parts.request_page_config(request, _raw, own_page)
    # FB-29 R5: общие настройки + отличия этого номера
    _hidden = object_structure.effective_hidden(_raw, "stays", unit)
    # UA4-2: data-driven секции ТЕЛА детали (description/amenities/reviews) — цикл в шаблоне
    # по реестру (stays), видимость = (контент присутствует) И (не скрыта в билдере).
    # H1.2: описание рендерим всегда (инлайн-правка); `similar` — в detail_wide (отдельно).
    _present = {
        "description": True,
        "amenities": bool(unit.area_sqm or unit.bed_type or unit.amenity_badges),
        "reviews": True,
    }
    _stay_templates = {
        "description": "storefront/sections/detail/_stay_description.html",
        "amenities": "storefront/sections/detail/_stay_amenities.html",
        "reviews": "storefront/_entity_reviews.html",
    }
    # STU-15b: подпись секции из единого реестра — заголовок вкладки в раскладке «Tabs».
    _labels = detail_sections.section_labels("stays")
    body_sections = [
        {
            "key": k,
            "label": _labels.get(k, k),
            "template": _stay_templates[k],
            "visible": _present.get(k, False) and k not in _hidden,
        }
        for k in detail_sections.section_keys("stays")
        if k in _stay_templates  # similar — не в body (detail_wide), исключаем из цикла
    ]
    show_similar = bool(similar) and "similar" not in _hidden
    cal_first_month, cal_month_days = _calendar_start(unit, von, today)

    ctx = {
        "unit": unit,
        "own_page": own_page,
        # UA2-1 (U-A): единый контракт продаваемой сущности (шов UA3/UA4).
        # UA3-2: buybox_ready = валидный выбор дат → _buybox рендерит POST-форму.
        "sellable": sellable_for("stay", unit, buybox_ready=bool(quote and quote["available"])),
        # UA4-4b: отзывы о номере (generic reviews.Review, только верифиц. гости).
        "reviews": list(review_services.published_for("stay", unit.pk)),
        "review_summary": review_services.summary("stay", unit.pk),
        "review_form_token": uuid.uuid4().hex,
        "review_action": reverse("storefront-stay-review", args=[unit.pk]),
        # UA4-1 slice C: скрытые секции (совместимость); UA4-2: рендер — через body_sections.
        "detail_hidden": _hidden,
        # UA4-2: упорядоченные секции тела (data-driven) + флаг блока «похожие» (detail_wide).
        "body_sections": body_sections,
        # STU-15b: раскладка страницы номера ("" | tabs | breit).
        "detail_layout": object_structure.effective_layout(_raw, "stay", unit),
        # HF-3: какие секции рендерить ПОД галереей (левая колонка), а не в теле —
        # рассказ о номере читается рядом с фото, под ним не остаётся пустоты.
        "under_gallery_keys": ("description", "amenities"),
        # FB-31 P5: свои блоки по местам страницы номера (пусто — прежняя разметка)
        **detail_parts.page_ctx(_raw, "stay_detail", "stay", unit),
        "show_similar": show_similar,
        "today": today,
        "max_date": today + timedelta(days=_horizon_days()),  # G12: окно бронирования
        "von": von,
        "bis": bis,
        "adults": adults,
        "children": children,
        "guests": guests,
        "rooms": rooms,  # G5: выбранное число номеров
        "room_choices": range(1, unit.quantity + 1),  # G5: варианты для селектора
        "max_party": unit.max_guests * unit.quantity,  # G5: верх для гостей
        "quote": quote,
        # P6: бейдж активной акции ДО выбора дат (с датами скидка видна в quote).
        "unit_promo": (
            {"percent": promo_hit[1], "title": promo_hit[0].title_text} if promo_hit else None
        ),
        "rate_options": rate_options,  # H1 тарифы для выбранного диапазона
        "kurtaxe_eur": kurtaxe_eur,  # H9 (в total уже включена)
        # #7 доп-услуги; MX-2 — scope-wide + адресные ЭТОЙ категории номера.
        "extras": extras_engine.active_for("stays", entity_kind="stay", entity_id=str(unit.pk)),
        "deposit_required": deposit_required,
        # SH-23c: способ оплаты и «кто покупает» — общий реестр.
        **_payment_ctx(tenant, "stay"),
        "deposit_eur": f"{unit.deposit_cents / 100:.2f}".replace(".", ","),
        "similar": similar,  # H3 похожие номера
        # LAY-4: «похожие» рисуются ОБЩЕЙ карточкой, а она клеит `query` к
        # detail_url — собираем строку здесь (в шаблоне даты не сцепить). Даты и
        # embed переносятся как раньше: гость не теряет выбранный период.
        "similar_qs": (
            f"?von={von:%Y-%m-%d}&bis={bis:%Y-%m-%d}&erw={adults}&kinder={children}"
            + ("&embed=1" if _is_embed(request) else "")
            if von and bis
            else ("?embed=1" if _is_embed(request) else "")
        ),
        # C3: встроенный календарь наличия — начальный месяц = месяц заезда, а без
        # дат — первый месяц, где ВООБЩЕ есть что выбрать (HF-0, см. _calendar_start).
        **_calendar_context(
            unit,
            cal_first_month,
            today,
            cal_month_days,
            embed_qs="&embed=1" if _is_embed(request) else "",
        ),
    }
    ctx["attr"] = attribution.context(request)  # В5 V5-5b: ch/cl в формы дат и брони
    if typed.get("payment") not in {m.get("code") for m in ctx.get("payment_methods") or ()}:
        typed = {**typed, "payment": ""} if typed else typed  # способа больше нет — отмечен первый
    ctx["typed"] = typed
    ctx["rate_gone"] = bool(rate_options) and not any(ro["checked"] for ro in rate_options)
    # повтор этой формы — та же бронь; пока первая отправка пишется, токен остаётся прежним
    kept_token = typed.get("token")
    ctx["form_token"] = kept_token if submit_once.valid(kept_token) else submit_once.new_token()
    if request.GET.get("buybox") == "1":
        # Батч B: fetch-своп из календаря дат — отдаём ТОЛЬКО фрагмент buy-box
        # (#stay-buybox на детали); партиалы диспатча — те же, что в шаблоне.
        # Ревью 2026-07-31: без buybox_in_modal фрагмент рендерил форму контактов
        # ИНЛАЙНОМ — а через него проходит ОСНОВНОЙ флоу (гость выбирает даты на
        # календаре), так что попап работал только при заходе с датами в URL.
        ctx.update(
            buybox_selector="storefront/_buybox_stay_select.html",
            buybox_form="storefront/_buybox_stay_form.html",
            buybox_fallback="storefront/_buybox_stay_unavailable.html",
            buybox_in_modal=True,
        )
        response = render(request, "storefront/_buybox.html", ctx)
    else:
        response = _render_embed(request, "storefront/stay_detail.html", ctx, _is_embed(request))
    if typed:  # контакты гостя в разметке: общий компьютер, «Назад» через час
        response["Cache-Control"] = "private, no-store"
    return response


def stay_review_submit(request, pk):
    """UA4-4b: приём отзыва о номере (только верифицированный гость — есть бронь
    этого юнита по e-mail). Один отзыв на (юнит, email) — повтор обновляет."""
    _require_stays_active(request)
    unit = get_object_or_404(StayUnit, pk=pk, is_active=True)
    from apps.reviews.submit import handle_review_submit

    return handle_review_submit(
        request,
        entity_kind="stay",
        obj=unit,
        detail_url=reverse("storefront-unterkunft-unit", args=[unit.pk]),
    )


def _calendar_start(unit, von, today):
    """HF-0 (#12): месяц, с которого открывать календарь, + его готовые дни.

    С датой заезда — её месяц (как раньше). Без дат раньше всегда показывался
    ТЕКУЩИЙ месяц: 31-го числа это ровно один кликабельный день, и гость
    (особенно на телефоне, где стрелка «›» — мелкая мишень) делал вывод «выбор
    дат не работает». Теперь без дат листаем вперёд до первого месяца, где есть
    что выбрать: нужны ДВА свободных дня (заезд + выезд) — иначе диапазон не
    собрать. Скан ограничен окном брони; в норме это один запрос (текущий месяц
    подходит), на стыке месяцев — два.
    """
    if von:
        return (von.replace(day=1), None)
    cur_first = today.replace(day=1)
    max_first = (today + timedelta(days=MAX_DAYS_AHEAD)).replace(day=1)
    first = cur_first
    while True:
        days = availability.month_availability(unit, first.year, first.month, today=today)
        if sum(1 for d in days if d["is_free"]) >= 2 or first >= max_first:
            return (first, days)
        m = first.month  # следующий месяц (1-е число)
        first = date(first.year + m // 12, m % 12 + 1, 1)


def _calendar_context(unit, first, today, days=None, *, embed_qs="") -> dict:
    """A5: контекст партиала `_stay_calendar.html` на месяц `first` (1-е число).
    Общий для встроенного календаря страницы номера (C3) и hx/fetch-свапа (C2).
    `days` — уже посчитанная доступность месяца (см. `_calendar_start`), чтобы не
    ходить в БД дважды за один и тот же месяц."""
    cur_first = today.replace(day=1)
    max_first = (today + timedelta(days=MAX_DAYS_AHEAD)).replace(day=1)
    clamped = min(max(first, cur_first), max_first)
    if clamped != first:
        days = None  # месяц подрезали окном — прежние дни не о нём
    first = clamped

    def _shift(d, delta):
        m = d.month - 1 + delta
        return date(d.year + m // 12, m % 12 + 1, 1)

    prev_first, next_first = _shift(first, -1), _shift(first, 1)
    if days is None:
        days = availability.month_availability(unit, first.year, first.month, today=today)
    return {
        "unit": unit,
        "cal_first": first,
        "cal_days": days,
        # HF-0: месяц без выбираемых дней — календарь честно скажет об этом и
        # позовёт листать дальше (иначе выглядит как «ничего не нажимается»).
        "cal_free_count": sum(1 for d in days if d["is_free"]),
        "cal_lead_blanks": range(first.weekday()),  # пустые ячейки до 1-го (Mo-первый)
        "cal_multi": unit.quantity > 1,  # показывать «N frei»
        "prev_year": prev_first.year,
        "prev_month": prev_first.month,
        "next_year": next_first.year,
        "next_month": next_first.month,
        "show_prev": first > cur_first,
        "show_next": next_first <= max_first,
        "embed_qs": embed_qs,
    }


def unterkunft_unit_calendar(request, pk):
    """A5/C2: визуальный календарь наличия номера — server-rendered месяц-сетка.

    Отдаёт ТОЛЬКО партиал `_stay_calendar.html` (для fetch-свапа при перелистывании
    месяца ‹ ›). Месяц — из `?year=&month=` (по умолчанию текущий). Окно ограничено:
    не раньше текущего месяца, не дальше `MAX_DAYS_AHEAD`. Гейт — модуль stays.
    """
    _require_stays_active(request)
    unit = get_object_or_404(StayUnit, pk=pk, is_active=True)
    today = timezone.localdate()
    try:
        first = date(int(request.GET.get("year") or today.year), int(request.GET["month"]), 1)
    except (TypeError, ValueError, KeyError):
        first = today.replace(day=1)
    ctx = _calendar_context(unit, first, today, embed_qs="&embed=1" if _is_embed(request) else "")
    return render(request, "storefront/_stay_calendar.html", ctx)


def _back_to_unit(pk, von, bis, adults, children, embed=False, tail=(), rooms=1):
    url = reverse("storefront-unterkunft-unit", args=[pk])
    pairs = (
        [("von", von), ("bis", bis), ("erw", adults), ("kinder", children)] if von and bis else []
    )
    if pairs and rooms > 1:  # иначе повтор после отказа взял бы один номер вместо двух
        pairs.append(("rooms", rooms))
    if embed:
        pairs.append(("embed", "1"))
    pairs += list(tail)  # В5 V5-5b: ch/cl каталога города переживают ошибку брони
    return f"{url}?{urlencode(pairs)}" if pairs else url


def unterkunft_book(request, pk):
    _require_stays_active(request)
    if request.method != "POST":
        return redirect("storefront-unterkunft-unit", pk=pk)
    unit = get_object_or_404(StayUnit, pk=pk, is_active=True)
    if request.POST.get("website"):  # honeypot
        return redirect("storefront-unterkunft-unit", pk=pk)
    embed = _is_embed(request)

    def to_booking(code):
        url = reverse("storefront-stay-ok", args=[code])
        return redirect(f"{url}?embed=1" if embed else url)

    def repeat(code):
        """Двойное нажатие, «Назад» из оплаты: та же поездка — та же бронь."""
        if not (
            StayBooking.objects.filter(reference_code=code)
            .exclude(status=StayBooking.STATUS_CANCELLED)
            .exists()
        ):
            return None
        messages.info(
            request,
            _(
                "Diese Buchung ist schon bei uns. Haben Sie im Formular noch etwas geändert, "
                "ist das nicht übernommen: Bitte schreiben Sie uns."
            ),
        )
        booking_input.forget(request)
        return to_booking(code)

    def busy():
        booking_input.keep(request, unit, token=token)
        messages.info(request, _("Ihre Reservierung wird gerade gespeichert. Einen Moment."))
        adults, children = _parse_guests(request.POST)
        return redirect(
            _back_to_unit(
                unit.pk,
                _parse_date(request.POST.get("von")),
                _parse_date(request.POST.get("bis")),
                adults,
                children,
                embed,
                tail=attribution.query_tail(request),
                rooms=_parse_rooms(request.POST, unit),
            )
        )

    if ratelimit.hit("stay_sends", ratelimit.client_ip(request), limit=RL_SENDS, window=RL_WINDOW):
        return HttpResponse(
            _("Zu viele Versuche. Bitte später erneut."), status=429, content_type="text/plain"
        )
    token = request.POST.get(submit_once.FIELD, "")
    # Ту же поездку называют номер, даты, гости и имя; другое пожелание её не меняет.
    fields = ("von", "bis", "erw", "kinder", "rooms", "name", "email")
    return submit_once.run(
        "stay_once",
        token,
        [str(unit.pk), *(request.POST.get(key, "").strip() for key in fields)],
        attempt=lambda settle: _book_once(request, unit, embed, to_booking, settle),
        repeat=repeat,
        busy=busy,
    )


def _await_payment(booking, unit, rooms, tenant) -> int:
    """Онлайн-оплата при брони: предоплата по тарифу (G7, % от итога) или, если её нет, депозит
    юнита (E4). Сумма > 0 и бизнес принимает оплату — бронь ждёт её (→ Stripe Checkout на счёт
    бизнеса); иначе 0 — обычная бронь без оплаты."""
    from apps.core import payment_methods

    prepay = pricing.prepayment_cents(booking.total_cents, booking.rate_plan)
    upfront = prepay if prepay > 0 else unit.deposit_cents * rooms  # G5: депозит × номера
    if (
        upfront <= 0
        or payment_methods.offline_payment(booking)  # CO-2d: «Rechnung» — без Stripe
        or not getattr(tenant, "payments_enabled", False)
        or not connect.is_connect_configured()
    ):
        return 0
    booking.deposit_cents = upfront
    booking.payment_state = StayBooking.PAYMENT_PENDING
    booking.save(update_fields=["deposit_cents", "payment_state", "updated_at"])
    return upfront


def _book_once(request, unit, embed, to_booking, settle):
    von = _parse_date(request.POST.get("von"))
    bis = _parse_date(request.POST.get("bis"))
    adults, children = _parse_guests(request.POST)
    rooms = _parse_rooms(request.POST, unit)  # G5
    if not (von and bis):
        raise Http404
    back = _back_to_unit(
        unit.pk,
        von,
        bis,
        adults,
        children,
        embed,
        tail=attribution.query_tail(request),
        rooms=rooms,
    )

    def refuse(text, without=(), choose_again=False):
        """Отказ: тот же номер, те же даты, набранное — в форме."""
        booking_input.keep(request, unit, without=without, choose_again=choose_again)
        messages.error(request, text)
        return redirect(back)

    if ratelimit.hit("stay", ratelimit.client_ip(request), limit=RL_LIMIT, window=RL_WINDOW):
        return refuse(_("Zu viele Versuche. Bitte später erneut."))
    name = request.POST.get("name", "").strip()
    if not name:
        return refuse(_("Please tell us your name."))
    limit = booking_input.too_long(request.POST)
    if limit:  # иначе база отвечала ошибкой, и страница падала
        return refuse(_("Bitte kürzen: höchstens %(n)s Zeichen.") % {"n": limit})
    from apps.core import extras as extras_engine

    extras_snap = extras_engine.snapshot(
        request.POST.getlist("extra"),
        "stays",
        nights=(bis - von).days,
        entity_kind="stay",
        entity_id=str(unit.pk),
    )

    def sold_out(label):
        return [e["id"] for e in extras_snap if e["label"] == label]

    # H1/Z-4: выбранный тариф. Пусто → первый применимый (паритет с отмеченным радио);
    # чужой/неактивный/мусорный pk → честный отказ, без тихой подмены другим тарифом.
    try:
        rate_plan = rate_plans_mod.resolve_choice(
            unit,
            request.POST.getlist("rate_plan"),
            plans=rate_plans_mod.active_plans(),
            empty="first",
        )
    except rate_plans_mod.RatePlanInvalid:
        return refuse(RATE_PLAN_UNAVAILABLE_MSG, choose_again=True)
    from apps.aggregator import conversions

    found = attribution.resolve(request)  # В5 V5-5b
    tenant = getattr(request, "tenant", None)
    booking = None
    try:
        # бронь и «ждём оплату» — вместе: сбой между ними терял предоплату
        with transaction.atomic():
            booking = services.book_stay(
                unit,
                channel="storefront",  # AIS W4-5d: гейт готовности кассы
                arrival=von,
                departure=bis,
                name=name,
                email=request.POST.get("email", "").strip(),
                phone=request.POST.get("phone", "").strip(),
                adults=adults,
                children=children,
                note=request.POST.get("note", "").strip()[:2000],
                source_channel=found.channel[:50],
                extras=extras_snap,
                rate_plan=rate_plan,
                voucher_code=request.POST.get("voucher_code", "").strip(),
                rooms=rooms,
                enforce_restrictions=True,  # G12: витрина уважает Verkaufsregeln
                dynamic_pricing=True,  # PMS-D: occupancy-правила цены (только витрина)
                # SH-23c: способ оплаты и «кто покупает» — общий разбор (счёт юрлицу
                # доступен только фирме, Р-3; срок оплаты по Р-2/Р-4).
                **_payment_kwargs(request, "stay"),
            )
            upfront = _await_payment(booking, unit, rooms, tenant)
    except readiness.SellBlocked:
        return refuse(readiness.NEUTRAL_MESSAGE)
    except services.RatePlanInvalid:  # Z-4: тариф сузили/выключили между формой и POST
        return refuse(RATE_PLAN_UNAVAILABLE_MSG, choose_again=True)
    except services.RestrictionViolated as exc:
        return refuse(restrictions.message(exc.code, exc.n))
    except services.MinStay:
        return refuse(_("Please book at least the minimum number of nights."))
    except services.MaxGuests:
        return refuse(_("Too many guests for this unit."))
    except services.PromoInvalid:
        return refuse(_("This promo code is not valid for this booking."))
    except option_trackers.PoolFull as exc:
        return refuse(
            _("„%(label)s“ ist im gewählten Zeitraum leider ausgebucht.") % {"label": exc.label},
            without=sold_out(exc.label),
            choose_again=True,
        )
    except option_trackers.OptionOutOfStock as exc:
        return refuse(
            _("„%(label)s“ ist leider nicht mehr verfügbar.") % {"label": exc.label},
            without=sold_out(exc.label),
            choose_again=True,
        )
    except PromoSoldOut:  # лимит акции забрали (или её сняли) между чтением цены и списанием
        return refuse(_("Diese Aktion ist leider ausverkauft."), choose_again=True)
    except (services.StayUnavailable, ValueError):
        return refuse(_("These dates are no longer available. Please pick another range."))
    finally:
        # Код — до писем и Stripe и даже при сбое на выходе из транзакции: повтор формы ведёт к
        # этой брони, а если она откатилась, `repeat` её не найдёт и запишет заново.
        if booking is not None:
            settle(booking.reference_code)

    booking_input.forget(request)
    conversions.count(request, "deal", "stay", booking, attribution=found)  # В5 V5-5b

    # PMS-B1 (UWG §7): галка согласия в воронке → Double-Opt-In письмо
    # (прямой opt-in не ставим; уже подписанным/отписанным — тишина).
    if request.POST.get("marketing") == "on":
        from apps.promotions.newsletter import maybe_send_doi

        maybe_send_doi(booking.customer, base_url=request.build_absolute_uri("/").rstrip("/"))

    if upfront:
        ok_url = (
            request.build_absolute_uri(reverse("storefront-stay-ok", args=[booking.reference_code]))
            + "?paid=1"
            + ("&embed=1" if embed else "")
        )
        # «назад» — к уже записанной брони с «Jetzt bezahlen» (как `stay_pay`): с пустого
        # номера гость бронировал второй раз
        cancel_url = request.build_absolute_uri(
            reverse("storefront-stay-ok", args=[booking.reference_code])
        ) + ("?embed=1" if embed else "")
        try:
            return redirect(
                payments.stay_deposit_checkout_url(
                    booking, tenant, success_url=ok_url, cancel_url=cancel_url
                )
            )
        except stripe.error.StripeError as exc:
            # оплата временно недоступна — бронь остаётся (pending), не теряем её
            connect.log_checkout_error("stay", booking.pk, exc)
    return to_booking(booking.reference_code)


def unterkunft_confirmation(request, code):
    _require_stays_active(request)
    # MEDIUM-6: троттлим перебор короткого reference_code.
    if ratelimit.hit("stay_confirm", ratelimit.client_ip(request), limit=60, window=RL_WINDOW):
        return HttpResponse(status=429)
    booking = get_object_or_404(StayBooking.objects.select_related("unit"), reference_code=code)
    from apps.telegram.notify import deep_link_for_page

    return _render_embed(
        request,
        "storefront/stay_confirmation.html",
        {
            "booking": booking,
            "telegram_link": deep_link_for_page(request, booking.customer),
            "cancel_url": cancel_url(booking),  # H4b
            "checkin_url": checkin_url(booking),  # G6 Online-Checkin
        },
        _is_embed(request),
    )


def stay_pay(request, code):
    """B2.3: «Jetzt bezahlen» — перегенерация Stripe Checkout для неоплаченной
    предоплаты проживания. Не pending/прошёл заезд → назад на подтверждение."""
    _require_stays_active(request)
    # SEC-E1: подбор кода + Stripe-сессия на каждый GET — лимит на IP.
    if ratelimit.hit("stay_pay", ratelimit.client_ip(request), limit=20, window=RL_WINDOW):
        return HttpResponse(status=429)
    booking = get_object_or_404(StayBooking, reference_code=code)
    tenant = getattr(request, "tenant", None)
    from apps.core import balance_pay, payment_holds

    rest = balance_pay.redirect_to_checkout(request, "stay", booking)  # KA-12 E1.11
    if rest is not None:
        return rest
    payable = (
        booking.payment_state == StayBooking.PAYMENT_PENDING
        and booking.deposit_cents > 0
        and booking.arrival >= timezone.localdate()
        # SEC-D3/D6 (ревью волны 1): не отменена и SEPA-оплата не в пути.
        and payment_holds.payable("stay", booking, tenant)
        and getattr(tenant, "payments_enabled", False)
        and connect.is_connect_configured()
    )
    if payable:
        ok_url = (
            request.build_absolute_uri(reverse("storefront-stay-ok", args=[booking.reference_code]))
            + "?paid=1"
        )
        cancel_url = request.build_absolute_uri(
            reverse("storefront-stay-ok", args=[booking.reference_code])
        )
        try:
            return redirect(
                payments.stay_deposit_checkout_url(
                    booking, tenant, success_url=ok_url, cancel_url=cancel_url
                )
            )
        except stripe.error.StripeError as exc:
            connect.log_checkout_error("stay", booking.pk, exc)
            messages.error(
                request, _("Payment is temporarily unavailable. Please try again later.")
            )
    return redirect("storefront-stay-ok", code=booking.reference_code)


def hausordnung(request):
    """H6: страница «Hausordnung» (правила проживания) — свободный текст из
    StaySettings + Kurtaxe-инфо. Гейт модулем stays; нет текста → 404."""
    _require_stays_active(request)
    from .models import StaySettings

    settings_obj = StaySettings.load()
    if not (settings_obj.house_rules or "").strip():
        raise Http404
    return render(
        request,
        "storefront/stay_hausordnung.html",
        {"settings": settings_obj},
    )


# --- G1: Geschenkgutscheine — вьюхи перенесены в apps/loyalty/public_views (B1.1) ---


_CANCEL_SALT = "stay-cancel"


def cancel_token(booking) -> str:
    from django.core import signing

    return signing.dumps(str(booking.pk), salt=_CANCEL_SALT)


def cancel_url(booking) -> str:
    return reverse("storefront-stay-cancel", args=[cancel_token(booking)])


def unterkunft_cancel(request, token):
    """H4b: самостоятельная отмена брони гостем по подписанной ссылке.

    GET — показать политику отмены (из снимка тарифа H1) и кнопку. POST —
    отменить через FSM; при бесплатной отмене (flexible до дедлайна) и оплаченном
    депозите вернуть его (Stripe Connect). Невозвратный тариф — отмена без возврата.
    """
    _require_stays_active(request)
    from django.core import signing

    try:
        pk = signing.loads(token, salt=_CANCEL_SALT)
    except signing.BadSignature as exc:
        raise Http404 from exc
    booking = get_object_or_404(StayBooking.objects.select_related("unit"), pk=pk)
    state = services.cancellation_state(booking)

    if request.method == "POST" and state["can_cancel"]:
        from django.db import transaction

        from apps.core.fsm import IllegalTransition

        from .state_machine import StayBookingSM

        # SEC (ревью волны 1): право на отмену и бесплатность — заново под блокировкой
        # строки. Иначе гость отменял уже отменённую владельцем бронь («nicht
        # erstatten»), переход был no-op, а возврат депозита всё равно уходил.
        try:
            with transaction.atomic():
                booking = (
                    StayBooking.objects.select_for_update(of=("self",))
                    .select_related("unit")
                    .get(pk=booking.pk)
                )
                state = services.cancellation_state(booking)
                if not state["can_cancel"]:
                    raise IllegalTransition("StayBooking", booking.status, "cancelled")
                StayBookingSM().apply(booking, "cancelled")
        except IllegalTransition:
            messages.error(request, _("This booking can no longer be cancelled."))
            return redirect(reverse("storefront-stay-cancel", args=[token]))
        # Возврат депозита: только при бесплатной отмене и оплаченном депозите.
        tenant = getattr(request, "tenant", None)
        if state["free"]:
            # KA-H4: общая функция возврата (захват + идемпотентность + письмо
            # владельцу при отказе Stripe). Платная отмена депозит не возвращает.
            from apps.core import refunds

            refunds.refund_payment("stay", booking, tenant)
        messages.success(request, _("Your booking has been cancelled."))
        return redirect(reverse("storefront-stay-cancel", args=[token]))

    return render(
        request,
        "storefront/stay_cancel.html",
        {"booking": booking, "state": state, "token": token},
    )


_CHECKIN_SALT = "stay-checkin"


def checkin_token(booking) -> str:
    from django.core import signing

    return signing.dumps(str(booking.pk), salt=_CHECKIN_SALT)


def checkin_url(booking) -> str:
    return reverse("storefront-stay-checkin", args=[checkin_token(booking)])


def unterkunft_checkin(request, token):
    """G6: Online-Checkin — гость заполняет цифровой Meldeschein (BMG) по
    подписанной ссылке. GET — форма (префилл из брони), POST — сохранить подпись
    (Ф.И.О. печатью + время + IP). Отменённую/прошедшую бронь не чек-иним."""
    _require_stays_active(request)
    from django.core import signing

    from .models import GuestRegistration

    try:
        pk = signing.loads(token, salt=_CHECKIN_SALT)
    except signing.BadSignature as exc:
        raise Http404 from exc
    booking = get_object_or_404(StayBooking.objects.select_related("unit", "customer"), pk=pk)
    reg = GuestRegistration.objects.filter(booking=booking).first()
    done = reg is not None and bool(reg.signed_at)
    cancelled = booking.status == StayBooking.STATUS_CANCELLED

    if request.method == "POST" and not done and not cancelled:
        if not request.POST.get("confirm") or not request.POST.get("signed_name", "").strip():
            messages.error(request, _("Please fill in your name and confirm."))
            return redirect(reverse("storefront-stay-checkin", args=[token]))
        reg = reg or GuestRegistration(booking=booking)
        from . import registration

        registration.fill(reg, request.POST)
        reg.signed_name = request.POST.get("signed_name", "").strip()[:200]
        reg.signed_at = timezone.now()
        reg.signed_ip = ratelimit.client_ip(request)
        reg.save()
        messages.success(request, _("Thank you! Your check-in is complete."))
        return redirect(reverse("storefront-stay-checkin", args=[token]))

    cust = booking.customer
    name_parts = (cust.name or "").rsplit(" ", 1)
    return render(
        request,
        "storefront/stay_checkin.html",
        {
            "booking": booking,
            "reg": reg,
            "done": done,
            "cancelled": cancelled,
            "prefill_first": reg.first_name if reg else (name_parts[0] if name_parts else ""),
            "prefill_last": reg.last_name
            if reg
            else (name_parts[1] if len(name_parts) > 1 else ""),
            "token": token,
        },
    )


_ICAL_SALT = "stay-ical"


def ical_token(unit) -> str:
    from django.core import signing

    return signing.dumps(str(unit.pk), salt=_ICAL_SALT)


def unterkunft_ical(request, token):
    """Публичный iCal-фид занятости юнита (A5b) — Booking.com/Airbnb/Google.

    Токен подписан (signing) и несёт pk юнита; гейтинг модулем stays. Отдаёт
    активные брони + блоки как all-day VEVENT.
    """
    _require_stays_active(request)
    from django.core import signing

    from . import ical
    from .models import UnitBlock

    try:
        unit_pk = signing.loads(token, salt=_ICAL_SALT)
    except signing.BadSignature as exc:
        raise Http404 from exc
    unit = get_object_or_404(StayUnit, pk=unit_pk)
    from apps.core import status_registry

    bookings = StayBooking.objects.filter(
        unit=unit, status__in=status_registry.active_statuses_for("stay")
    )
    blocks = UnitBlock.objects.filter(unit=unit)
    body = ical.build_feed(unit, bookings, blocks, host=request.get_host())
    return HttpResponse(body, content_type="text/calendar; charset=utf-8")


FEED_DAYS = 60  # горизонт фида цен/наличия для метапоиска (G8)


def _feed_rooms(rows, today, base) -> list[dict]:
    rooms = []
    end = today + timedelta(days=FEED_DAYS)
    plans = rate_plans_mod.active_plans()
    ids = [unit.pk for unit, _cells in rows]
    window = pricing.night_rates_window(ids, today, end)
    taken = availability.occupancy_rows(ids, today, end)
    for unit, cells in rows:
        seasons = list(unit.season_rates.all())
        # цена ночи — самый дешёвый тариф, который можно купить, с надбавкой за спрос
        unit_plans = rate_plans_mod.plans_for(unit, plans) or [None]
        occ = pricing.occupancy_kwargs(unit, today, end, occ_rows=taken[unit.pk])
        # KA-12 Z-2: цена дня и стоп-продажа — те же, что витрина и бронь (иначе
        # метапоиск показал бы цену/наличие, которые не забронировать).
        day_rates = window[unit.pk]
        nights = []
        for c in cells:
            nr = day_rates.get(c["day"])
            stop = bool(nr and nr.stop_sell)
            nights.append(
                {
                    "date": c["day"].isoformat(),
                    "units_free": 0 if stop else c["free"],
                    "available": c["free"] > 0 and not stop,
                    "price": round(
                        min(
                            pricing.night_cents(unit, c["day"], seasons, day_rates, rp, **occ)
                            for rp in unit_plans
                        )
                        / 100,
                        2,
                    ),
                    "min_nights": max(unit.min_nights, nr.min_nights if nr else 0),
                    "closed_to_arrival": bool(nr and nr.no_checkin),
                    "closed_to_departure": bool(nr and nr.no_checkout),
                }
            )
        rooms.append(
            {
                "id": str(unit.pk),
                "name": unit.name,
                "type": unit.get_type_display(),
                "max_guests": unit.max_guests,
                "quantity": unit.quantity,
                "min_nights": unit.min_nights,
                "deeplink": f"{base}{unit.pk}/",
                "nights": nights,
            }
        )
    return rooms


def stays_feed(request):
    """G8: машиночитаемый фид наличия и цен (rates & availability) для метапоиска
    /channel/Google Hotel Center. Публичный (те же данные, что и поиск), noindex.

    На каждый активный номер — посуточно на FEED_DAYS дней вперёд: число свободных
    юнитов и цена ночи — самый дешёвый тариф с надбавкой за спрос, как на сайте; Kurtaxe —
    отдельно (`city_tax`). Deep-link на прямую бронь с
    датами — чтобы метапоиск вёл сразу в наш движок (Free Booking Links)."""
    _require_stays_active(request)
    today = timezone.localdate()
    units = list(StayUnit.objects.filter(is_active=True).prefetch_related("season_rates"))
    _days, rows = availability.occupancy_grid(units, today, FEED_DAYS)
    base = request.build_absolute_uri(reverse("storefront-unterkunft"))
    tenant = getattr(request, "tenant", None)
    with StaySettings.memo():  # одна строка настроек на весь фид
        rooms = _feed_rooms(rows, today, base)
        city_tax = {  # цена ночи — без Kurtaxe; сколько она добавит к сумме — здесь
            "included": False,
            "per_adult_night": pricing.kurtaxe_total_cents(1, 1) / 100,
            "per_child_night": pricing.kurtaxe_total_cents(0, 1, children=1) / 100,
        }
    return JsonResponse(
        {
            "property": {
                "name": getattr(tenant, "name", "") or "",
                "url": request.build_absolute_uri("/"),
                "address": getattr(tenant, "address", "") or "",
                "city": getattr(tenant, "city", "") or "",
                "currency": "EUR",
            },
            "generated_at": timezone.now().isoformat(),
            "days": FEED_DAYS,
            "city_tax": city_tax,
            "search_deeplink": base + "?von={arrival}&bis={departure}&erw={adults}",
            "rooms": rooms,
        },
        json_dumps_params={"ensure_ascii": False},
    )


def _payment_ctx(tenant, kind):
    """SH-23c: контекст пикера оплаты и блока «Privat/Firma» для buy-box.

    Показ решает общий реестр (`apps.core.payment_methods`): пикер появляется
    только при выборе, счёт юрлицу — только когда бизнес его включил.
    """
    from apps.core import payment_methods as _pm

    return _pm.picker_context(tenant, kind)


def _payment_kwargs(request, kind):
    """SH-23c: платёжные поля сделки из POST — способ, тип покупателя, реквизиты
    фирмы и срок оплаты (Р-2/Р-4). Мусор и недоступный способ → первый доступный
    (fail-closed, как на чекауте корзины)."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.core import payment_methods as _pm

    tenant = getattr(request, "tenant", None)
    ctype = _pm.customer_type_of(request.POST.get("customer_type"))
    method = _pm.normalize(request.POST.get("payment"), tenant, kind, customer_type=ctype)
    days = _pm.hold_days(tenant, method)
    return {
        "payment_method": method,
        "customer_type": ctype,
        "billing_company": request.POST.get("billing_company", "").strip()[:200],
        "billing_vat_id": _pm.clean_vat_id(request.POST.get("billing_vat_id", "")),
        "billing_address": (
            request.POST.get("billing_address", "").strip()[:1000] if ctype == _pm.COMPANY else ""
        ),
        "payment_due_at": (timezone.now() + timedelta(days=days)) if days else None,
    }

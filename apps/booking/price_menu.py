"""FB-34.50.2: прайс салона (устройство «Preisliste»): разделы, строки, общий выбор длины и
«Ihr Besuch». Только показ: цена и минуты — из `pricing`, тех же функций, что у `service_book`;
выбор гостя живёт в адресе (`laenge`, `leistung`, `variante`), правил записи здесь нет."""

from collections import defaultdict
from urllib.parse import urlencode
from uuid import UUID

from django.conf import settings
from django.db.models import Prefetch
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import get_language
from django.utils.translation import gettext as _

from apps.core.archetypes import primary_service_action

from . import free_days, pricing

#: Общий выбор длины — только если одно имя варианта есть хотя бы у стольких услуг.
SHARED_MIN = 2
#: `?variante=` для «Standard»: услуга без варианта, даже если общая длина прайса выбрана.
PLAIN = "standard"


def _key(name: str) -> str:
    """Ключ длины — имя на ОСНОВНОМ языке: перевод адрес не меняет. Без slugify: он склеил бы
    «< 10 cm» и «> 10 cm», и гость увидел бы цену не своей длины."""
    return " ".join(str(name or "").casefold().split())


def plain_variant(variant) -> bool:
    """Вариант без доплаты и без лишних минут — это и есть сама услуга."""
    return not variant.price_delta_cents and not variant.duration_delta_minutes


def lang_of(obj, field: str) -> str:
    """Язык базы, если перевода на язык гостя нет (для `lang` в разметке); иначе ""."""
    base = settings.LANGUAGE_CODE.split("-")[0]
    now = (get_language() or base).split("-")[0]
    if (
        now == base
        or not getattr(obj, field)
        or (getattr(obj, field + "_i18n", None) or {}).get(now)
    ):
        return ""
    return base


def _with_menu_data(services, today):
    """Подборки и нынешние с будущими сезонами — без запроса на строку (варианты выдача листинга уже несёт)."""
    from .models import ServiceSeasonRate

    return services.prefetch_related(
        "collections",  # порядок — владельца (Meta), выключенные отсеивает `_sections`
        Prefetch(
            "season_rates",
            queryset=ServiceSeasonRate.objects.filter(end_date__gte=today).order_by("start_date"),
        ),
    )


def lengths(tenant) -> list[dict]:
    """Общие варианты прайса по всем услугам: [{key, name, lang, plain}] в порядке владельца.

    `plain` — вариант без доплаты у КАЖДОЙ услуги, где он есть: такой выбран сразу, и строка
    «Standard» рядом с ним не нужна."""
    from .models import ServiceVariant

    found = defaultdict(list)
    rows = (
        ServiceVariant.objects.filter(is_active=True, service__is_active=True)
        .select_related("service")
        .only(
            "name",
            "name_i18n",
            "price_delta_cents",
            "duration_delta_minutes",
            "service__primary_action",
        )
        .order_by("sort_order", "service__created_at", "id")
    )
    for v in rows:
        if _key(v.name) and primary_service_action(v.service, tenant) != "request":
            found[_key(v.name)].append(v)
    return [
        {
            "key": key,
            "name": vs[0].name_localized(),
            "lang": lang_of(vs[0], "name"),
            "plain": all(plain_variant(v) for v in vs),
        }
        for key, vs in found.items()
        if len({v.service_id for v in vs}) >= SHARED_MIN
    ]


def _variant_for(service, length_key: str, shared: set):
    """Вариант строки: выбранная длина, иначе вариант без доплаты, иначе сама услуга (None)."""
    variants = pricing.active_variants(service)
    if length_key in shared:
        for v in variants:
            if _key(v.name) == length_key:
                return v
    return next((v for v in variants if plain_variant(v)), None)


def amounts(service, variant, day) -> dict:
    seasons = service.season_rates.all()
    return {
        "variant": variant,
        "variant_name": variant.name_localized() if variant is not None else "",
        "variant_lang": lang_of(variant, "name") if variant is not None else "",
        "cents": pricing.variant_price_cents(service, day, variant, seasons),
        "minutes": pricing.effective_minutes(service, variant),
    }


def season_of(service, day) -> dict:
    """Цена сезонная — говорим, на какой она день: в другой спишется другая."""
    rates = service.season_rates.all()
    rate = next((r for r in rates if r.start_date <= day <= r.end_date), None)
    if rate is None:
        return {"season": "", "season_lang": ""}
    today = day == timezone.localdate()
    when = (
        _("Preis für heute")
        if today
        else _("Preis für den %(d)s") % {"d": date_format(day, "j.n.")}
    )
    return {
        "season": rate.label or when,
        "season_lang": lang_of(rate, "label") if rate.label else "",
    }


def _row(service, tenant, day, length_key: str, shared: set) -> dict:
    variants = pricing.active_variants(service)
    row = {
        "service": service,
        "name": service.name_localized(),
        "name_lang": lang_of(service, "name"),
        "text": service.description_localized(),
        "text_lang": lang_of(service, "description"),
        "request": primary_service_action(service, tenant) == "request",
        "from": False,
        **price_on(service, _variant_for(service, length_key, shared), day),
    }
    # Свои варианты услуги в общий выбор не попали: строка честно говорит «ab»,
    # сам вариант гость выбирает в «Ihr Besuch».
    if variants and not any(_key(v.name) in shared for v in variants):
        row.update(price_range(service, day))
    return row


def price_on(service, variant, day) -> dict:
    """Цена, минуты и подпись сезона варианта на этот день."""
    data = amounts(service, variant, day)
    return {**season_of(service, day), **data, "price": data["cents"] / 100}


def price_range(service, day) -> dict:
    """«ab» по всем вариантам услуги: низшая цена, минуты от и до."""
    offers = [amounts(service, v, day) for v in choices(pricing.active_variants(service))]
    cents = min(o["cents"] for o in offers)
    return {
        "from": len({o["cents"] for o in offers}) > 1,
        "cents": cents,
        "price": cents / 100,
        "minutes": min(o["minutes"] for o in offers),
        "minutes_to": max(o["minutes"] for o in offers),
    }


def choices(variants) -> list:
    """Что можно выбрать у услуги: без варианта — только если нет варианта без доплаты."""
    return list(variants) if any(plain_variant(v) for v in variants) else [None, *variants]


def lowest(service, day) -> tuple[int, bool]:
    """(низшая цена услуги в центах, бывает ли дороже) — для «ab» в меню."""
    cents = {amounts(service, v, day)["cents"] for v in choices(pricing.active_variants(service))}
    return min(cents), len(cents) > 1


def link(params, **changes) -> str:
    """Адрес этой же страницы: чужие параметры сохраняем, пустое значение убирает свой."""
    q = params.copy()
    q.pop("box", None)
    q.pop("start", None)
    for name, value in changes.items():
        q.pop(name, None)
        if isinstance(value, list):
            q.setlist(name, value)
        elif value:
            q[name] = value
    return "?" + q.urlencode()


def _query(variant, tail: str, slot=None) -> str:
    """Хвост ссылки на страницу услуги: показанный вариант, выбранное время, `embed` и `ch/cl`
    (`_flow_qs`)."""
    own = {"variante": str(variant.pk)} if variant is not None else {}
    if slot is not None:
        own.update(tag=timezone.localtime(slot).date().isoformat(), slot=slot.isoformat())
    query = (urlencode(own) + tail).lstrip("&")
    return "?" + query if query else ""


def _sections(rows, only: str) -> list[dict]:
    """Строки по подборкам владельца; услуга — один раз, без подборки — в конце."""
    groups, rest = {}, []
    for row in rows:
        own = [
            c
            for c in row["service"].collections.all()
            if c.is_active and (not only or c.slug == only)
        ]
        if own:
            groups.setdefault(own[0].pk, (own[0], []))[1].append(row)
        else:
            rest.append(row)
    out = []
    for col, items in sorted(groups.values(), key=lambda g: (g[0].sort_order, g[0].name)):
        photos = [i.get("url") for i in col.images or [] if isinstance(i, dict) and i.get("url")]
        out.append(
            {
                "anchor": f"preise-{col.slug}",
                "slug": col.slug,
                "name": col.name_localized(),
                "name_lang": lang_of(col, "name"),
                "text": col.description_localized(),
                "text_lang": lang_of(col, "description"),
                "photo": photos[0] if photos else _first_photo(items),
                "rows": items,
            }
        )
    if rest:
        out.append(
            {
                "anchor": "preise--weitere",
                "name": _("Weitere Leistungen") if out else _("Leistungen"),
                "photo": _first_photo(rest),
                "rows": rest,
            }
        )
    return out


def _first_photo(rows) -> str:
    return next((r["service"].image_url for r in rows if r["service"].image_url), "")


def _picked_service(services, services_base, raw, day):
    """Выбранная услуга — из выдачи; отсеял поиск — отдельно: визит от него не зависит."""
    try:
        pk = UUID(str(raw or ""))
    except ValueError:
        return None
    found = next((s for s in services if s.pk == pk), None)
    if found is not None:
        return found
    return _with_menu_data(pricing.with_active_variants(services_base.filter(pk=pk)), day).first()


def _visit(service, tenant, params, length_key: str, shared: set, *, with_times: bool):
    """«Ihr Besuch»: выбранная услуга, её вариант, день и время — и цена ИМЕННО на них."""
    if service is None or primary_service_action(service, tenant) == "request":
        return None
    variants = pricing.active_variants(service)
    raw = params.get("variante") or ""
    variant = pricing.resolve_variant(service, raw)[0]
    if variant is None and raw != PLAIN:
        variant = _variant_for(service, length_key, shared)
    when = None
    if with_times:
        when = free_days.choice(
            service,
            pricing.effective_minutes(service, variant),
            day=params.get("tag"),
            slot=params.get("slot"),
            tenant=tenant,
        )
    day = when["day"] if when else timezone.localdate()
    own = [v for v in variants if _key(v.name) not in shared]
    options = [
        {
            **amounts(service, v, day),
            "selected": v == variant,
            "price": pricing.variant_price_cents(service, day, v, service.season_rates.all()) / 100,
            # вариант из общего выбора меняет длину всего прайса, свой — только этот визит
            "href": link(params, laenge=_key(v.name), variante="", slot="")
            if v is not None and _key(v.name) in shared
            else link(params, variante=str(v.pk) if v is not None else PLAIN, slot=""),
        }
        for v in (choices(variants) if own else [])
    ]
    data = amounts(service, variant, day)
    visit = {
        **data,
        "service": service,
        "name": service.name_localized(),
        "name_lang": lang_of(service, "name"),
        "price": data["cents"] / 100,
        "per_person": service.pricing_mode == "per_person",
        **season_of(service, day),
        "day": day,
        "options": options,
        "when": when,
        "asked_times": with_times,
        "remove": link(params, leistung="", variante="", tag="", slot=""),
    }
    if when:
        for d in when["days"]:
            d["href"] = link(params, tag=d["day"].isoformat(), slot="")
        when["times"] = [
            {
                "start": t,
                "selected": t == when["slot"],
                "href": link(params, tag=day.isoformat(), slot=t.isoformat()),
            }
            for t in when["times"]
        ]
        if when["later"]:
            when["later"] = link(params, tag=when["later"].isoformat(), slot="")
        when["back"] = "" if when["from_start"] else link(params, tag="", slot="")
        visit.update(promo_of(service, variant, when["slot"], data["cents"]))
    return visit


def promo_of(service, variant, start, cents: int, resource_pk=None, promos=None) -> dict:
    """Акция на выбранное время — как на странице времени: мастера гость не выбрал — акции
    «только у этого мастера» не обещаем."""
    from apps.promotions.price_layer import promo_for_service, service_promos

    promos = service_promos(service) if promos is None else promos
    hit = promo_for_service(service, start, resource_pk, promos=promos)
    price = pricing.promo_with_variant(hit, variant)
    if price is None or price >= cents:
        return {}
    return {"price": price / 100, "old_price": cents / 100, "promo": hit[0].title_text}


def context(
    services,
    services_base,
    tenant,
    params,
    *,
    tail="",
    only="",
    default_order=True,
    with_times=True,
) -> dict:
    """Всё для страницы прайса. `services` — выдача листинга (поиск и фильтры уже применены),
    `services_base` — все активные услуги: выбор длины и визит от поиска не зависят."""
    today = timezone.localdate()
    if default_order:  # своего порядка у услуг нет: как владелец их завёл, а не по алфавиту
        services = services.order_by("created_at", "name", "id")
    services = list(_with_menu_data(services, today))
    options = lengths(tenant)
    shared = {o["key"] for o in options}
    plain = next((o["key"] for o in options if o["plain"]), "")
    length_key = _key(params.get("laenge") or "")
    if length_key not in shared:
        length_key = plain
    if options and not plain:
        options = [{"key": "", "name": _("Standard"), "lang": ""}, *options]
    visit = _visit(
        _picked_service(services, services_base, params.get("leistung"), today),
        tenant,
        params,
        length_key,
        shared,
        with_times=with_times,
    )
    # день выбран — весь прайс на него: цена строки не разойдётся с «Ihr Besuch»
    day = visit["day"] if visit is not None else today
    if visit is not None:
        when = visit["when"]
        visit["query"] = _query(visit["variant"], tail)
        visit["book"] = _query(visit["variant"], tail, when and when["slot"])
    rows = []
    for service in services:
        row = _row(service, tenant, day, length_key, shared)
        row["query"] = _query(row["variant"], tail)
        row["selected"] = visit is not None and visit["service"].pk == service.pk
        if row["selected"]:  # отмеченная строка показывает то же, что «Ihr Besuch»
            row.update({k: visit[k] for k in ("cents", "minutes", "price", "query")})
            row["old_price"] = visit.get("old_price")
            row.update({"from": False, "minutes_to": 0})
        row["href"] = (
            visit["remove"]
            if row["selected"]
            else link(params, leistung=str(service.pk), variante="", slot="")
        )
        rows.append(row)
    return {
        "price_sections": _sections(rows, only),
        # снять отбор или включить видео — выбор гостя и хвост адреса остаются
        "price_all": link(params, q="", kollektion="", video=""),
        "price_video": link(params, video="1"),
        "price_lengths": [
            {
                **o,
                "selected": o["key"] == length_key,
                "href": link(
                    params, laenge=o["key"] if o["key"] != plain else "", variante="", slot=""
                ),
            }
            for o in options
        ],
        "visit": visit,
    }

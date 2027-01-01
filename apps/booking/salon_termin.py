"""FB-34.50.4: страница услуги («Leistung») и страница записи («Termin») устройства «Preisliste».

Только показ. Цена, минуты, доплаты и свободное время — из тех же функций, что у `service_book`;
выбор гостя живёт в адресе (`variante`, `extra`, `resource`, `tag`, `slot`), правил записи здесь нет."""

from types import SimpleNamespace

from django.db.models import Prefetch, prefetch_related_objects
from django.http import QueryDict
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from apps.core import attribution
from apps.core import extras as extras_engine

from . import availability, free_days, price_menu, pricing

#: На странице записи места больше, чем в «Ihr Besuch».
DAYS = 9
NOON, EVENING = 12, 17
MAX_PERSONS = 50  # как в `service_book`


def params_from_post(request) -> QueryDict:
    """Выбор гостя из отправленной формы — чтобы показать ту же страницу после отказа. Личных
    данных в ссылках нет."""
    q = QueryDict(mutable=True)
    start = next((s for s in request.POST.getlist("start") if s), "")
    pairs = {
        "tag": start[:10],
        "slot": start,
        "variante": request.POST.get("variante", ""),
        "resource": request.POST.get("resource", ""),
        "personen": request.POST.get("personen", ""),
        "arbeit": request.POST.get("arbeit", ""),
        **dict(attribution.query_tail(request)),
    }
    for name, value in pairs.items():
        if value:
            q[name] = value
    q.setlist("extra", request.POST.getlist("extra"))
    return q


def is_people(resources) -> bool:
    """Гость выбирает только людей; комнаты и места назначаются сами (как у прежней страницы)."""
    return len(resources) > 1 and any(r.photo_url or r.title or r.bio for r in resources)


def _extras(service, picked, link) -> list[dict]:
    """Доплаты услуги; `href` включает или снимает одну, остальные остаются."""
    offered = extras_engine.active_for("booking", entity_kind="service", entity_id=str(service.pk))
    on = [str(e.pk) for e in offered if str(e.pk) in set(picked)]
    rows = []
    for e in offered:
        key = str(e.pk)
        rest = [k for k in on if k != key] if key in on else [*on, key]
        rows.append(
            {
                "id": key,
                "label": e.label_localized(),
                "lang": price_menu.lang_of(e, "label"),
                "photo": e.image_url,
                "cents": e.price_cents,
                "price": e.price_cents / 100,
                "minutes": e.minutes,
                "selected": key in on,
                "href": link(extra=rest),
            }
        )
    return rows


def _lengths(service, variant, day, link) -> list[dict]:
    variants = pricing.active_variants(service)
    if not variants:
        return []
    return [
        {
            **(a := price_menu.amounts(service, v, day)),
            "price": a["cents"] / 100,
            "selected": v == variant,
            "href": link(variante=str(v.pk) if v is not None else ""),
        }
        for v in price_menu.choices(variants)
    ]


def _people(service, resources, chosen, minutes, tenant, link) -> list[dict]:
    """«Egal» и мастера: кто когда свободен для визита этой длины."""
    free = availability.first_free(service, resources, duration_minutes=minutes, tenant=tenant)
    rows = [
        {
            "resource": None,
            "free": min(free.values(), default=None),
            "selected": chosen is None,
            "href": link(resource="", slot=""),
        }
    ]
    for r in resources:
        rows.append(
            {
                "resource": r,
                "title_lang": price_menu.lang_of(r, "title"),
                "free": free.get(r.pk),
                "selected": chosen is not None and r.pk == chosen.pk,
                "href": link(resource=str(r.pk), slot=""),
            }
        )
    return rows


def _parts(times) -> list[dict]:
    """Время по частям дня; пустую часть называем, а не прячем — видно, что она занята."""
    rows = [
        {"key": "vm", "name": _("Vormittag"), "times": []},
        {"key": "nm", "name": _("Nachmittag"), "times": []},
        {"key": "ab", "name": _("Abend"), "times": []},
    ]
    for t in times:
        hour = timezone.localtime(t["start"]).hour
        rows[0 if hour < NOON else 1 if hour < EVENING else 2]["times"].append(t)
    return rows


def _persons(service, params) -> int:
    if service.pricing_mode != "per_person":
        return 1
    try:
        return max(1, min(int(params.get("personen") or 1), MAX_PERSONS))
    except ValueError:
        return 1


def default_variant(service):
    """Длина не названа: вариант без доплаты и лишних минут — это и есть сама услуга."""
    found = pricing.active_variants(service)
    return next((v for v in found if price_menu.plain_variant(v)), None)


def context(
    service, tenant, params, *, variant, resources, chosen, detail: bool, with_times=True, days=DAYS
) -> dict:
    """Всё для обеих страниц. `detail` — страница услуги: длина и доплаты выбираются на ней,
    дни — короткой строкой; иначе страница записи: мастер, все времена дня и итог."""
    # одно чтение на все варианты и сезоны, а не запрос на строку
    variants = service.variants.model.objects.filter(is_active=True).order_by("sort_order", "id")
    prefetch_related_objects(
        [service],
        Prefetch("variants", queryset=variants, to_attr="active_variants"),
        "season_rates",
    )
    # выключенные вариант и мастер в адресе не кочуют из ссылки в ссылку
    params = params.copy()
    lost_master = chosen is None and bool(params.get("resource"))
    if chosen is None:
        params.pop("resource", None)
    if variant is None:
        params.pop("variante", None)
    persons = _persons(service, params)
    page = reverse("storefront-service-detail", args=[service.pk])
    book = reverse("storefront-service-slots", args=[service.pk])
    here = page if detail else book

    def link(**changes):
        return here + price_menu.link(params, **changes)

    variant = variant or default_variant(service)
    extras = _extras(service, params.getlist("extra"), link)
    picked = [e for e in extras if e["selected"]]
    base_minutes = pricing.effective_minutes(service, variant)
    minutes = base_minutes + sum(e["minutes"] for e in picked)  # свободное время — под весь визит
    when = None
    if with_times:
        when = free_days.choice(
            service,
            minutes,
            day=params.get("tag"),
            slot=params.get("slot"),
            tenant=tenant,
            resource=chosen,
            **({} if detail else {"shown_days": days, "shown_times": None, "strict": True}),
        )
    day = when["day"] if when else timezone.localdate()
    slot = when["slot"] if when else None
    data = price_menu.amounts(service, variant, day)
    visit = {
        **data,
        "minutes": minutes,
        "base_minutes": base_minutes,
        "service": service,
        "name": service.name_localized(),
        "name_lang": price_menu.lang_of(service, "name"),
        "price": data["cents"] / 100,
        "per_person": service.pricing_mode == "per_person",
        "persons": persons,
        **price_menu.season_of(service, day),
        "day": day,
        "when": when,
        "asked_times": with_times,
        "extras": picked,
    }
    if slot is not None:
        visit.update(
            price_menu.promo_of(service, variant, slot, data["cents"], chosen and chosen.pk)
        )
    # как в `service_book`: цена × люди, доплаты — один раз на визит
    service_total = visit["price"] * persons
    visit["total"] = service_total + sum(e["price"] for e in picked)
    if visit["per_person"]:
        visit["fewer"] = link(personen=str(persons - 1)) if persons > 1 else ""
        visit["more"] = link(personen=str(persons + 1)) if persons < MAX_PERSONS else ""
    if when:
        for d in when["days"]:
            d["href"] = link(tag=d["day"].isoformat(), slot="")
        when["times"] = [
            {
                "start": t,
                "selected": t == slot,
                "href": link(tag=day.isoformat(), slot=t.isoformat()),
            }
            for t in when["times"]
        ]
        if when["later"]:
            when["later"] = link(tag=when["later"].isoformat(), slot="")
        when["back"] = "" if when["from_start"] else link(tag="", slot="")
        when["months"] = " · ".join(
            dict.fromkeys(date_format(d["day"], "F Y") for d in when["days"])
        )
    keep = {"variante": str(variant.pk) if variant is not None else ""}
    if slot is not None:
        keep.update(tag=day.isoformat(), slot=slot.isoformat())
    visit["book"] = price_menu.link(params, **keep)
    people = []
    if not detail and is_people(resources):
        people = _people(service, resources, chosen, minutes, tenant, link)
        if slot is not None:  # «egal» — называем, кого назначит запись, если никто не опередит
            visit["master"] = chosen or availability.assign_resource(
                service, slot, duration_minutes=minutes
            )
    return {
        "service": service,
        "choice": params,  # выбор гостя из адреса — для ссылок других частей страницы
        "visit": visit,
        "lost_master": lost_master,
        # предоплата не больше цены записи — по той же цене, что спишет `service_book`
        "deposit": min(service.deposit_cents / 100, service_total),
        "variant": variant,
        "chosen_resource": chosen,
        "lengths": _lengths(service, variant, day, link) if detail else [],
        "extras": extras,
        "people": people,
        "parts": _parts(when["times"]) if when and not detail else [],
        "change_url": page + price_menu.link(params, **keep),
    }


def confirmation(booking) -> dict:
    """Подтверждение: когда (сегодня/завтра — словом), у кого, что и сколько — из снимка брони."""
    today = timezone.localdate()
    start = timezone.localtime(booking.start)
    master = booking.resource
    service = booking.service
    length = int((booking.end - booking.start).total_seconds() // 60)
    added = extras_engine.total_minutes(booking.extras)
    split = added < length  # в кабинете длину могли поменять — тогда только общая
    return {
        "over": booking.end < timezone.now(),
        "discount": (booking.discount_cents or 0) / 100,
        "day_word": {0: _("heute"), 1: _("morgen")}.get((start.date() - today).days, ""),
        "minutes": length - added if split else length,
        "name": service.name_localized() if service else master.name_localized(),
        "name_lang": price_menu.lang_of(service or master, "name"),
        "master": master if service and (master.photo_url or master.title or master.bio) else None,
        "title_lang": price_menu.lang_of(master, "title"),
        "extras": [
            {
                "label": e.get("label", ""),
                "price": (e.get("price_cents") or 0) / 100,
                "minutes": e.get("minutes") if split else 0,
            }
            for e in booking.extras or []
            if isinstance(e, dict)
        ],
    }


def ics(booking, tenant, *, host: str) -> str:
    from apps.core import ical

    what = (
        booking.service.name_localized() if booking.service else booking.resource.name_localized()
    )
    entry = SimpleNamespace(
        pk=booking.pk,
        starts_at=booking.start,
        tentative=booking.status == "pending",
        ends_at=booking.end,
        title=f"{what} — {tenant.name}",
        location=" ".join((tenant.address or "").split()),
        city="",
        description="",
    )
    return ical.render([entry], url_for=lambda _e: "", dtstamp=timezone.now(), host=host)

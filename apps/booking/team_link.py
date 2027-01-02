"""FB-34.11: человек из команды сайта ↔ мастер записи (`Resource`).

Связь — `site_config["team"][i]["resource"]` = pk мастера; нет связи — нет ключа, конфиг прежний.
Здесь её единственный писатель (`link`) и единственный читатель для витрины (`members`). Мастер
удалён, выключен, закрыт для онлайн-записи или запись выключена — человек показывается как раньше."""

import logging

from django.db.models import Prefetch
from django.utils.translation import gettext as _

from apps.core import config_write
from apps.core.storefront_state import booking_active

from .models import Resource, Service

logger = logging.getLogger(__name__)

#: сколько услуг мастера назвать по имени; остальные — числом
SHOWN_SERVICES = 3


class TeamChanged(ValueError):
    """Команда сайта изменилась, пока была открыта форма: выбранного человека на месте нет."""


def _rows(config) -> list:
    team = config.get("team") if isinstance(config, dict) else None
    return [m for m in team if isinstance(m, dict)] if isinstance(team, list) else []


def _name(row) -> str:
    return str(row.get("name") or "").strip()


def choices(tenant, resource) -> list[dict]:
    """Люди команды для выбора на странице мастера: `value`, `label`, `selected`, `taken_by`."""
    rows = _rows(tenant.site_config if tenant is not None else None)
    linked = {str(m["resource"]) for m in rows if m.get("resource")} - {str(resource.pk)}
    names = {}
    if linked:
        names = {str(r.pk): r.name for r in Resource.objects.filter(pk__in=_uuids(linked))}
    seen = [_name(m) for m in rows]
    return [
        {
            "value": f"{i}:{_name(m)}",
            # однофамильцев различает роль
            "label": f"{_name(m)} ({m['role']})"
            if seen.count(_name(m)) > 1 and m.get("role")
            else _name(m),
            "selected": str(m.get("resource") or "") == str(resource.pk),
            "taken_by": names.get(str(m.get("resource") or ""), ""),
        }
        for i, m in enumerate(rows)
        if _name(m)
    ]


def exists(tenant, value: str) -> bool:
    """Есть ли в команде человек `value`; пусто («не связан») — всегда можно."""
    config = getattr(tenant, "site_config", None)
    return not (value or "").strip() or _find(_rows(config), value.strip()) is not None


def link(tenant, resource, value: str) -> bool:
    """Связать мастера с человеком `value` («место:имя» из `choices`), пусто — снять связь.

    Мастер — у одного человека: прежняя связь снимается той же записью. Нет такого человека —
    `TeamChanged`, ничего не записано."""
    value = (value or "").strip()
    pk = str(resource.pk)

    def mutate(row):
        rows = _rows(row.site_config)
        target = _find(rows, value) if value else None
        if value and target is None:
            raise TeamChanged
        if [m for m in rows if str(m.get("resource") or "") == pk] == ([target] if target else []):
            return config_write.SKIP
        for m in rows:
            if str(m.get("resource") or "") == pk:
                del m["resource"]
        if target is not None:
            target["resource"] = pk
        return None

    return config_write.update_config(tenant, mutate)


def _find(rows, value):
    place, _sep, name = value.partition(":")
    if place.isascii() and place.isdigit() and len(place) < 4 and int(place) < len(rows):
        if _name(rows[int(place)]) == name:
            return rows[int(place)]
    same = [m for m in rows if name and _name(m) == name]
    return same[0] if len(same) == 1 else None  # людей переставили — имя ещё однозначно


def members(team, tenant, *, with_free=True, bookable_only=False) -> list:
    """Люди команды для показа: у связанных добавлен `booking` — услуги и «frei ab».

    Связей нет — возвращается сам `team`, без запросов. `with_free=False` — без времени:
    страница уходит в кэш, время придёт отдельно (FB-34.50.3). `bookable_only` — без услуг «на заявку»: времени у них
    на сайте нет."""
    rows = team if isinstance(team, list) else []
    wanted = _uuids({m.get("resource") for m in rows if isinstance(m, dict) and m.get("resource")})
    if not wanted or not booking_active(tenant):
        return team
    masters = {
        str(r.pk): r
        for r in Resource.objects.filter(
            pk__in=wanted, type=Resource.TYPE_STAFF, is_active=True, bookable_online=True
        )
    }
    if not masters:
        return team
    services = list(
        Service.objects.filter(is_active=True).prefetch_related(
            Prefetch("resources", queryset=Resource.objects.only("pk"))
        )
    )
    if bookable_only:
        from apps.core.archetypes import primary_service_action

        services = [s for s in services if primary_service_action(s, tenant) != "request"]
    allowed = {s.pk for s in services} if bookable_only else None
    free = _free(tenant, allowed) if with_free else {}
    by_pk = {s.pk: s for s in services}
    out = []
    for m in rows:
        master = masters.get(str(m.get("resource") or "")) if isinstance(m, dict) else None
        info = _booking(master, services, by_pk, free) if master is not None else None
        out.append({**m, "booking": info} if info else m)
    return out


def _booking(master, services, by_pk, free):
    # навыков у услуги нет — её оказывает любой мастер (как `availability.providers`)
    offered = [
        s for s in services if not (ids := {r.pk for r in s.resources.all()}) or master.pk in ids
    ]
    if not offered:
        return None
    start, service_pk = free.get(master.pk, (None, None))
    return {
        "resource": master,
        "offered": {s.pk for s in offered},
        "services": offered[:SHOWN_SERVICES],
        "more": max(0, len(offered) - SHOWN_SERVICES),
        "free": start,
        "free_service": by_pk.get(service_pk),
    }


def _free(tenant, allowed=None) -> dict:
    from . import availability, next_free

    try:
        found = next_free.current(tenant)
        if allowed is not None:
            found = {key: start for key, start in found.items() if key[0] in allowed}
        return availability.earliest_by_resource(found)
    except Exception:  # noqa: BLE001 — «frei ab» украшает команду, а не держит страницу
        logger.exception("team_link: next free time failed")
        return {}


def _uuids(values) -> list:
    from uuid import UUID

    out = []
    for value in values:
        try:
            out.append(UUID(str(value)))
        except ValueError:
            continue
    return out


def changed_note() -> str:
    return _("Das Team der Website wurde inzwischen geändert — bitte neu auswählen.")

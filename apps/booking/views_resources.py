"""UX-D D3.0: действия экрана ресурсов («Öffnungszeiten & Ressourcen») — один модуль.

Раньше 10 действий жили веткой `if/elif` внутри `views.resources()`. Здесь они 1:1, плюс
карта `ACTION_TAB` — на какой вкладке будущей страницы ресурса (D3.1) живёт действие.
Перенос без изменения поведения, кроме двух правок:
  * предоплата разбирается строго (`parse_money`): мусор — ошибка, прежнее значение цело
    (раньше `_eur_to_cents` молча давал 0, а поле рисовалось округлённым до евро);
  * удаление правила часов — только правила присланного ресурса (раньше — по любому pk).
"""

from __future__ import annotations

import re

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.utils.translation import gettext as _

from apps.core import drawer as drawer_mod
from apps.core.i18n_input import apply_i18n_overlay, save_row_translations
from apps.core.richtext import clean_input

from .models import AvailabilityRule, Resource

# Вкладки страницы ресурса (D3.1); здесь — только как адрес возврата действий.
RESOURCE_TABS = ("basis", "zeiten", "buchung", "tisch", "profil")


def _deposit_or_error(request, raw):
    """Предоплата в центах или None (ошибка уже показана; прежнее значение не трогаем)."""
    from . import views

    cents = views._deposit_cents_or_none(raw)
    if cents is None:
        messages.error(request, _("Bitte einen Betrag wie 25,00 angeben."))
    return cents


def _create(request):
    from . import views

    name = request.POST.get("name", "").strip()
    if not name:
        return None
    deposit = _deposit_or_error(request, request.POST.get("deposit_eur"))
    if deposit is None:
        return None
    resource = Resource(
        name=name,
        type=request.POST.get("type", Resource.TYPE_TABLE),
        capacity=views._bounded_int(request.POST.get("capacity"), 1, 1, 100),
        seats=views._seats_or_none(request.POST.get("seats")),
        zone=request.POST.get("zone", "").strip()[:40],
        counts_party_size=bool(request.POST.get("counts_party_size")),
        deposit_cents=deposit,
        require_manual_confirm=bool(request.POST.get("require_manual_confirm")),
    )
    # E9.10: переводы названия — до первого save, одной записью.
    apply_i18n_overlay(resource, request.POST, getattr(request, "tenant", None), ("name",))
    resource.save()
    messages.success(request, _("Resource created."))
    return None


def _i18n(request):  # E9.10: переводы названия стола/зала под строкой
    resource = get_object_or_404(Resource, pk=request.POST.get("resource"))
    save_row_translations(resource, request.POST, getattr(request, "tenant", None), ("name",))
    messages.success(request, _("Saved."))
    return None


def _rule(request):
    from datetime import time

    resource = get_object_or_404(Resource, pk=request.POST.get("resource"))
    try:
        weekday = int(request.POST.get("weekday", "0"))
        if not 0 <= weekday <= 6:
            raise ValueError(weekday)
        # Ревью D3.1: мусорное время давало ValidationError → 500 (ловили только int()).
        start = time.fromisoformat(request.POST.get("start_time") or "09:00")
        end = time.fromisoformat(request.POST.get("end_time") or "18:00")
        AvailabilityRule.objects.create(
            resource=resource,
            weekday=weekday,
            start_time=start,
            end_time=end,
            slot_minutes=max(5, min(int(request.POST.get("slot_minutes", "30")), 480)),
        )
        messages.success(request, _("Opening hours added."))
    except (TypeError, ValueError, ValidationError):
        messages.error(request, _("Invalid input."))
    return None


def _rules_from_hours(request):
    # KA-12 E4.1b: «Aus Öffnungszeiten übernehmen» — правила дня из часов бизнеса
    # (дни, где у ресурса уже есть правило, не трогаем).
    from apps.tenants import openinghours

    hours = openinghours.normalize(
        getattr(getattr(request, "tenant", None), "opening_hours_structured", None)
    )
    created = 0
    with transaction.atomic():  # двойной клик не плодит дубли правил
        try:
            resource = get_object_or_404(
                Resource.objects.select_for_update(), pk=request.POST.get("resource")
            )
        except (ValueError, ValidationError):  # кривой pk — 404, не 500
            raise Http404 from None
        have = set(resource.rules.values_list("weekday", flat=True))
        for wd, (o, c) in hours.items():
            if int(wd) not in have:
                AvailabilityRule.objects.create(
                    resource=resource, weekday=int(wd), start_time=o, end_time=c
                )
                created += 1
    if created:
        messages.success(request, _("Opening hours added."))
    else:
        messages.info(request, _("Keine Öffnungszeiten zum Übernehmen."))
    return None


def _rule_delete(request):
    # UX-D D3.0: только правило присланного ресурса (раньше — любое по pk).
    try:
        deleted, _detail = AvailabilityRule.objects.filter(
            pk=request.POST.get("rule"), resource_id=request.POST.get("resource")
        ).delete()
    except (ValueError, ValidationError):  # мусорный id — не 500 (ревью SP-3)
        deleted = -1
    if deleted < 0:
        messages.error(request, _("Invalid input."))
    elif not deleted:
        messages.error(request, _("Nicht gefunden."))
    return None


def _closed(request):
    from apps.core import closures

    from . import views

    day = views._parse_day_or_none(request.POST.get("date"))
    if not views._may_close_business(request):
        messages.error(request, views.CLOSE_BUSINESS_OWNER_ONLY)
    elif day is None:
        messages.error(request, _("Invalid date."))
    else:
        closures.set_range(day, day, reason=request.POST.get("reason", "").strip())
        messages.success(request, _("Closed date added."))
    return None


def _toggle(request):
    with transaction.atomic():  # ревью D3.1: двойной клик не переключает «мимо»
        resource = get_object_or_404(
            Resource.objects.select_for_update(), pk=request.POST.get("resource")
        )
        resource.is_active = not resource.is_active
        resource.save(update_fields=["is_active", "updated_at"])
    return None


def _settings(request):
    from apps.booking import occupancy

    from . import views

    resource = get_object_or_404(Resource, pk=request.POST.get("resource"))
    # Ревью D3.0: мусор в предоплате не отменяет остальные правки — предоплата остаётся
    # прежней (ошибка сказана), прочие поля сохраняются.
    from apps.core.permissions import has_perm

    resource.counts_party_size = bool(request.POST.get("counts_party_size"))
    fields = ["counts_party_size", "updated_at"]
    # Решение D3 (ревью D3.1): предоплата и ручная проверка — по праву цен и здесь.
    can_price = has_perm(request.user, "preise.edit")
    deposit = _deposit_or_error(request, request.POST.get("deposit_eur")) if can_price else 0
    if can_price:
        resource.require_manual_confirm = bool(request.POST.get("require_manual_confirm"))
        fields.append("require_manual_confirm")
    if can_price and deposit is not None:
        resource.deposit_cents = deposit
        fields.append("deposit_cents")
    # KA-12 GA-3: вместимость/места/зона правятся здесь же (presence-guard W0:
    # старая форма без этих полей их не трогает).
    if request.POST.get("seats_present"):
        resource.capacity = views._bounded_int(
            request.POST.get("capacity"), resource.capacity, 1, 100
        )
        resource.seats = views._seats_or_none(request.POST.get("seats"), resource.seats)
        resource.zone = request.POST.get("zone", "").strip()[:40]
        resource.sort_order = views._bounded_int(request.POST.get("sort_order"), 0, 0, 999)
        # GA-4: «ab N Personen» онлайн; не больше мест (иначе стол молча
        # пропал бы из онлайн-подбора).
        resource.min_seats = min(
            views._bounded_int(request.POST.get("min_seats"), 1, 1, 99), resource.seats or 99
        )
        resource.bookable_online = bool(request.POST.get("bookable_online"))
        fields += ["capacity", "seats", "zone", "sort_order", "min_seats", "bookable_online"]
    # GA-5 (ревью): стол в комбинации обязан остаться «1 бронь = 1 стол» —
    # иначе область занятости стала бы несимметричной (продажа в одну сторону).
    if (resource.parts.exists() or resource.combinations.exists()) and not occupancy._combinable(
        resource
    ):
        messages.error(
            request,
            _(
                "Dieser Tisch gehört zu einer Kombination: Kapazität 1 und "
                "kein Platz-Pool sind nötig. Bitte zuerst die Kombination auflösen."
            ),
        )
        return redirect("booking:resources")
    resource.save(update_fields=fields)
    if deposit is not None:
        messages.success(request, _("Deposit settings saved."))
    else:
        messages.info(request, _("Die übrigen Änderungen sind gespeichert."))
    return None


def _parts(request):
    # KA-12 GA-5: «Tisch 3+4» — из каких столов состоит комбинация.
    from apps.booking import occupancy

    resource = get_object_or_404(Resource, pk=request.POST.get("resource"))
    try:
        with transaction.atomic():
            parts = occupancy.set_parts(resource, request.POST.getlist("part"))
    except occupancy.ComboInvalid as exc:
        messages.error(request, str(exc))
    except (ValueError, ValidationError):
        messages.error(request, _("Invalid input."))
    else:
        messages.success(
            request,
            _("Kombination gespeichert.") if parts else _("Kombination aufgelöst."),
        )
    return None


def _profile(request):
    # A3: профиль мастера — должность, био, фото (загрузка/удаление).
    from . import views

    resource = get_object_or_404(Resource, pk=request.POST.get("resource"))
    resource.title = request.POST.get("title", "").strip()[:120]
    resource.bio = clean_input(request.POST.get("bio", "").strip()[:2000])
    fields = ["title", "bio", "updated_at"]
    # E9.10: переводы имени/роли/био мастера — в той же форме профиля.
    fields += apply_i18n_overlay(
        resource, request.POST, getattr(request, "tenant", None), ("name", "title", "bio")
    )
    new_photo = views._uploaded_image_ref(request, "photo", "staff")
    if new_photo or request.POST.get("remove_photo"):
        resource.photo = new_photo or {}
        fields.append("photo")
    resource.save(update_fields=fields)
    messages.success(request, _("Profile saved."))
    return None


HANDLERS = {
    "resource": _create,
    "i18n": _i18n,
    "rule": _rule,
    "rules_from_hours": _rules_from_hours,
    "rule_delete": _rule_delete,
    "closed": _closed,
    "toggle": _toggle,
    "resource_settings": _settings,
    "resource_parts": _parts,
    "resource_profile": _profile,
}

# Вкладка страницы ресурса, где живёт действие (None — действие не про один ресурс).
ACTION_TAB = {
    "resource": "basis",
    "i18n": "basis",
    "toggle": "basis",
    "rule": "zeiten",
    "rules_from_hours": "zeiten",
    "rule_delete": "zeiten",
    "resource_settings": "buchung",
    "resource_parts": "tisch",
    "resource_profile": "profil",
    "closed": None,
}


def dispatch(request, action: str):
    """Выполнить действие; ответ — только если обработчик сам решил, куда вести."""
    handler = HANDLERS.get(action)
    response = handler(request) if handler else None
    _refresh_site(request)
    return response


def _refresh_site(request):
    """Мастера выключили, переименовали или сняли с онлайн-записи — главная из кэша обновляется
    сразу (FB-34.50.8: человек на ней со ссылкой на свою страницу)."""
    from . import views

    transaction.on_commit(lambda: views._bump_storefront(request))


# --- UX-D D3.1: страница ресурса ----------------------------------------------------
#
# Вкладки рисует сервер (`?tab=`, белый список); «tisch» есть только у стола, «profil» —
# только у мастера. Всё редактируемое о ресурсе — ОДНА форма `resource_update` (инвариант
# W0: старые `resource_settings`/`resource_profile` писали поля безусловно, форма по
# вкладке обнулила бы соседние поля). Сначала проверка всего, потом одна запись.
# Мини-формы страницы (правила часов, комбинация, вкл/выкл) — прежние действия модуля.

PAGE_ACTIONS = frozenset(
    {"resource_update", "rule", "rules_from_hours", "rule_delete", "toggle", "resource_parts"}
)


def tabs_for(resource) -> tuple[str, ...]:
    """Вкладки ресурса по типу (у не-стола нет «tisch», у не-мастера — «profil»)."""
    return tuple(
        t
        for t in RESOURCE_TABS
        if (t != "tisch" or resource.type == Resource.TYPE_TABLE)
        and (t != "profil" or resource.type == Resource.TYPE_STAFF)
    )


def page_url(resource, tab: str | None = None) -> str:
    from django.urls import reverse

    url = reverse("booking:resource-edit", args=[resource.pk])
    if tab in tabs_for(resource) and tab != RESOURCE_TABS[0]:
        url += f"?tab={tab}"
    return url


class _Invalid(Exception):
    def __init__(self, tab: str, message: str):
        super().__init__(message)
        self.tab = tab
        self.message = message


#: FB-34.47.2: предел описания уголка вместе с разметкой — защита от вставленной книги
BIO_MAX = 10000
#: что у какого ресурса переводится на его странице
I18N_FIELDS = {Resource.TYPE_STAFF: ("name", "title", "bio"), Resource.TYPE_TABLE: ("name", "bio")}


def _corner_text(post, tenant) -> dict:
    """FB-34.47.2: описание стола и переводы, очищенные; слишком длинное — отказ, а не обрезка."""
    from apps.core.i18n_input import extra_locales

    names = ["bio", *(f"bio_{loc}" for loc in extra_locales(tenant))]
    out = {name: clean_input(post[name].strip()) for name in names if name in post}
    if any(len(text) > BIO_MAX for text in out.values()):
        raise _Invalid(
            "tisch",
            _("Bitte kürzen Sie die Beschreibung: höchstens %(n)s Zeichen.") % {"n": BIO_MAX},
        )
    return out


def _corner_photo(request):
    """Новое фото стола: FileRef, {} — убрать, None — не трогать. Негодный файл остальную форму не
    отменяет: фразу владельцу кладём в `request.corner_photo_problem`."""
    from . import views

    request.corner_photo_problem = ""
    if request.FILES.get("photo"):
        new = views._uploaded_image_ref(request, "photo", "tables")
        if not new:
            request.corner_photo_problem = _(
                "Das Foto wurde nicht gespeichert: Bitte ein Bild (JPG, PNG, WebP) hochladen."
            )
        return new
    return {} if request.POST.get("remove_photo") else None


def _update(request, resource):
    """Сохранить единую форму страницы ресурса: всё или ничего (под блокировкой строки)."""
    from apps.booking import occupancy, team_link
    from apps.catalog.images import delete_after_commit
    from apps.core import permissions

    from . import views

    post = request.POST
    tenant = getattr(request, "tenant", None)
    # FB-34.11: связь с командой сайта — только если выбор меняли здесь: старая вкладка чужую
    # правку не отменит. Проверка — до записи, сама запись — после неё: строку бизнеса не держим
    # под загрузкой фото (`config_write`)
    member = post.get("team_member")
    relink = (
        bool(post.get("profil_present"))
        and member is not None
        and member != post.get("team_member_was")
        and resource.type == Resource.TYPE_STAFF
        and permissions.has_perm(request.user, "website.edit")
    )
    if relink and not team_link.exists(tenant, member):
        raise _Invalid("profil", team_link.changed_note())
    with transaction.atomic():
        resource = get_object_or_404(Resource.objects.select_for_update(), pk=resource.pk)
        fields = ["updated_at"]
        if post.get("basis_present"):
            name = (post.get("name") or "").strip()[:120]
            if not name:
                raise _Invalid("basis", _("Bitte einen Namen angeben."))
            resource.name = name
            resource.sort_order = views._bounded_int(
                post.get("sort_order"), resource.sort_order, 0, 999
            )
            fields += ["name", "sort_order"]
        if post.get("buchung_present"):
            resource.capacity = views._bounded_int(post.get("capacity"), resource.capacity, 1, 100)
            resource.counts_party_size = bool(post.get("counts_party_size"))
            resource.bookable_online = bool(post.get("bookable_online"))
            fields += ["capacity", "counts_party_size", "bookable_online"]
            # Решение D3: предоплата и ручная проверка — по праву цен (как у услуги, D2).
            if permissions.has_perm(request.user, "preise.edit"):
                cents = views._deposit_cents_or_none(post.get("deposit_eur"))
                if cents is None:
                    raise _Invalid("buchung", _("Bitte einen Betrag wie 25,00 angeben."))
                resource.deposit_cents = cents
                resource.require_manual_confirm = bool(post.get("require_manual_confirm"))
                fields += ["deposit_cents", "require_manual_confirm"]
        if post.get("tisch_present") and resource.type == Resource.TYPE_TABLE:
            resource.seats = views._seats_or_none(post.get("seats"), resource.seats)
            resource.zone = (post.get("zone") or "").strip()[:40]
            fields += ["seats", "zone"]
        if post.get("buchung_present") and resource.type == Resource.TYPE_TABLE:
            # GA-4: «ab N Personen» онлайн; не больше мест (иначе стол пропал бы из подбора).
            resource.min_seats = min(
                views._bounded_int(post.get("min_seats"), resource.min_seats, 1, 99),
                resource.seats or 99,
            )
            fields.append("min_seats")
        if post.get("profil_present") and resource.type == Resource.TYPE_STAFF:
            resource.title = (post.get("title") or "").strip()[:120]
            resource.bio = (post.get("bio") or "").strip()[:2000]
            fields += ["title", "bio"]
        # GA-5: стол в комбинации обязан остаться «1 бронь = 1 стол».
        if (
            resource.parts.exists() or resource.combinations.exists()
        ) and not occupancy._combinable(resource):
            raise _Invalid(
                "buchung",
                _(
                    "Dieser Tisch gehört zu einer Kombination: Kapazität 1 und "
                    "kein Platz-Pool sind nötig. Bitte zuerst die Kombination auflösen."
                ),
            )
        # Фото — ПОСЛЕ всех проверок (ревью D3.1: файл не остаётся сиротой при отказе);
        # негодный файл — ошибка, а не тихое «Saved.».
        if post.get("profil_present") and resource.type == Resource.TYPE_STAFF:
            if request.FILES.get("photo"):
                new_photo = views._uploaded_image_ref(request, "photo", "staff")
                if not new_photo:
                    # причину уже назвал разбор фото (FB-34.80.1)
                    raise _Invalid("profil", _("Die Änderungen wurden nicht gespeichert."))
                resource.photo = new_photo
                fields.append("photo")
            elif post.get("remove_photo"):
                resource.photo = {}
                fields.append("photo")
        # FB-34.47.2: свой признак — открытая до выкатки вкладка описание и фото не сотрёт
        corner = bool(post.get("ecke_present")) and resource.type == Resource.TYPE_TABLE
        if corner:
            texts = _corner_text(post, tenant)
            post = post.copy()
            for name, text in texts.items():
                post[name] = text
            if "bio" in texts:
                resource.bio = texts["bio"]
                fields.append("bio")
            new_photo = _corner_photo(request)
            if new_photo is not None:
                delete_after_commit(
                    resource.photo or {}
                )  # старый файл уходит, когда строка записана
                resource.photo = new_photo
                fields.append("photo")
        i18n_fields = I18N_FIELDS.get(resource.type, ("name",))
        if resource.type == Resource.TYPE_TABLE and not corner:
            i18n_fields = ("name",)
        fields += apply_i18n_overlay(resource, post, tenant, i18n_fields)
        resource.save(update_fields=list(dict.fromkeys(fields)))
    if relink:
        try:
            team_link.link(tenant, resource, member)
        except team_link.TeamChanged:  # команду изменили в ту же секунду
            raise _Invalid("profil", team_link.changed_note()) from None
    _refresh_site(request)
    messages.success(request, _("Saved."))
    if getattr(request, "corner_photo_problem", ""):
        messages.error(request, request.corner_photo_problem)


@login_required
def resource_edit(request, pk):
    """UX-D D3.1: страница ресурса — шапка со сводкой и вкладки."""
    from django.shortcuts import render

    from apps.core import permissions
    from apps.core.i18n_input import i18n_inputs_for

    from . import hours_summary, team_link, views
    from .models import Service

    resource = get_object_or_404(Resource.objects.prefetch_related("rules", "parts"), pk=pk)
    tabs = tabs_for(resource)
    if request.method == "POST":
        action = request.POST.get("action", "")
        tab = request.POST.get("tab")
        # Страница правит только СВОЙ ресурс: чужой pk в POST — 404, не тихая правка.
        if action not in PAGE_ACTIONS or request.POST.get("resource") != str(resource.pk):
            raise Http404
        if action == "resource_update":
            try:
                _update(request, resource)
            except _Invalid as exc:
                messages.error(request, exc.message)
                tab = exc.tab
        else:
            dispatch(request, action)  # действия страницы сами ответ не выбирают
        if tab not in tabs:
            tab = ACTION_TAB.get(action)
        return redirect(page_url(resource, tab))

    tab = request.GET.get("tab")
    rule_groups = hours_summary.rule_groups(resource.rules.all())
    single_tables = []
    if resource.type == Resource.TYPE_TABLE:
        single_tables = [
            t
            for t in Resource.objects.filter(
                is_active=True,
                type=Resource.TYPE_TABLE,
                counts_party_size=False,
                capacity=1,
                parts__isnull=True,
            ).order_by("sort_order", "name")
            if t.pk != resource.pk
        ]
    tenant = getattr(request, "tenant", None)
    return render(
        request,
        "booking/resource_page.html",
        {
            "nav": "booking-resources",
            "r": resource,
            "tabs": tabs,
            "active_tab": tab if tab in tabs else tabs[0],
            "rule_groups": rule_groups,
            "hours_summary": hours_summary.summary(rule_groups),
            "business_hours": views._business_hours_of(tenant),
            "weekdays": AvailabilityRule.WEEKDAYS,
            "single_tables": single_tables,
            "part_ids": {p.pk for p in resource.parts.all()},
            "offered": Service.objects.filter(resources=resource).order_by("name")
            if resource.type == Resource.TYPE_STAFF
            else [],
            "i18n_inputs": i18n_inputs_for(
                resource,
                tenant,
                I18N_FIELDS.get(resource.type, ("name",)),
            ),
            "can_edit_prices": permissions.has_perm(request.user, "preise.edit"),
            "team_choices": team_link.choices(tenant, resource)
            if resource.type == Resource.TYPE_STAFF
            else [],
            "can_edit_site": permissions.has_perm(request.user, "website.edit"),
        },
    )


# --- UX-D D3.2: «＋ Ressource» шторкой ----------------------------------------------
#
# Короткая форма (имя, тип, вместимость; у стола — места и зона). Часы, предоплата,
# профиль мастера, комбинации — на странице ресурса после создания. Ввод строгий:
# ошибка у поля, введённое сохраняется (прецедент D2.2/D4.5).

NEW_FIELDS = ("name", "type", "capacity", "seats", "zone")


def _strict_int(raw, lo, hi, default):
    raw = (raw or "").strip()
    if not raw:
        return default
    # pitfalls §3: str.isdigit() пускает «²»/«٣», а int("²") падает 500 — только ASCII-цифры
    if not re.fullmatch(r"[0-9]{1,4}", raw):
        return None
    value = int(raw)
    return value if lo <= value <= hi else None


def parse_new(post) -> tuple[dict, dict]:
    """Поля «＋ Ressource» → (значения Resource, ошибки {поле: текст})."""
    errors, values = {}, {}
    name = (post.get("name") or "").strip()
    if not name:
        errors["name"] = _("Bitte einen Namen angeben.")
    values["name"] = name[:120]
    kind = post.get("type") or Resource.TYPE_TABLE
    values["type"] = kind if kind in dict(Resource.TYPES) else Resource.TYPE_TABLE
    capacity = _strict_int(post.get("capacity"), 1, 100, 1)
    if capacity is None:
        errors["capacity"] = _("Bitte eine Zahl von %(lo)s bis %(hi)s angeben.") % {
            "lo": 1,
            "hi": 100,
        }
    else:
        values["capacity"] = capacity
    if values["type"] == Resource.TYPE_TABLE:
        seats = _strict_int(post.get("seats"), 0, 99, 0)
        if seats is None:
            errors["seats"] = _("Bitte eine Zahl von %(lo)s bis %(hi)s angeben.") % {
                "lo": 0,
                "hi": 99,
            }
        else:
            values["seats"] = seats or None
        values["zone"] = (post.get("zone") or "").strip()[:40]
    return values, errors


@login_required
@drawer_mod.drawer_aware
def resource_new(request):
    from django.shortcuts import render
    from django.urls import reverse

    from apps.core.owner_login import local_next

    def render_form(values, errors=None):
        ctx = {
            "nav": "booking-resources",
            "rv": values,
            "rv_errors": errors or {},
            "types": Resource.TYPES,
            "next_url": drawer_mod.drawer_next(request, reverse("booking:resources")),
        }
        if request.method == "POST":
            ctx["next_url"] = local_next(request) or ctx["next_url"]
        if drawer_mod.is_drawer(request) or request.GET.get("box") == "1":
            return drawer_mod.fragment(render(request, "booking/_resource_new_drawer.html", ctx))
        return render(request, "booking/resource_new.html", ctx)

    if request.method == "POST":
        values, errors = parse_new(request.POST)
        if errors:
            if drawer_mod.is_drawer(request):  # шторка показывает его в role=alert
                messages.error(request, next(iter(errors.values())))
            return render_form({f: (request.POST.get(f) or "")[:120] for f in NEW_FIELDS}, errors)
        resource = Resource.objects.create(**values)
        messages.success(request, _("Resource created."))
        tab = "profil" if resource.type == Resource.TYPE_STAFF else "zeiten"
        return redirect(page_url(resource, tab))
    from apps.core.directions import TABLE_TYPES

    wanted = request.GET.get("type")
    if wanted not in dict(Resource.TYPES):
        # Стенд D3.5: салон/мастерская создают мастеров, гастро — столы.
        business = getattr(getattr(request, "tenant", None), "business_type", "")
        wanted = Resource.TYPE_TABLE if business in TABLE_TYPES else Resource.TYPE_STAFF
    return render_form({"type": wanted})

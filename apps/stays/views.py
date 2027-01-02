"""Кабинет date-range-броней (Track E / E2): /dashboard/stays/.

Календарь загрузки (юниты × ночи: свободно/занято/блок), действия по FSM
(confirm/fulfilled/no_show/cancelled) + перенос дат, ручная бронь (сразу
confirmed), управление юнитами (тип/цена/min_nights/max_guests/депозит) и
блокировками дат. Гейтинг — модуль «stays» из реестра (ModuleGatingMiddleware).
"""

import uuid
from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.core import deal_card, deal_links, option_trackers, payment_methods, refunds, vat
from apps.core import drawer as drawer_mod
from apps.core import transactions as core_transactions
from apps.core.fsm import GuestCheckedIn, IllegalTransition
from apps.core.i18n_input import apply_i18n_overlay, extra_locales, i18n_inputs_for
from apps.core.owner_login import local_next
from apps.core.permissions import has_perm
from apps.core.richtext import clean_input
from apps.core.roles import audit_export
from apps.core.templatetags.cabinet import can_open
from apps.core.view_perms import perm_required
from apps.promotions.services import OutOfStock as PromoSoldOut

from . import availability, capacity, front_desk, pricing, services, settings_actions
from . import rate_plans as rate_plans_mod
from . import restrictions as stay_restrictions
from .form_input import (  # D4.0: общие разборы полей форм кабинета номеров
    _int,
    amounts,
    keep_refused,
    price_cents,
    refused,
)
from .models import (
    _AMENITY_KEYS,
    AMENITIES,
    ICalSource,
    Room,
    SeasonRate,
    StayBooking,
    StayUnit,
    UnitBlock,
)
from .public_views import ical_token

HORIZON_DAYS = 30  # ширина окна календаря загрузки


@login_required
def stay_new(request):
    """Фидбэк 2026-07-28: «＋ Buchung» — отдельная вкладка раздела «Verkäufe»,
    ТОЛЬКО форма добавления брони/блокировки (та же walk-in форма партиалом;
    POST идёт в stay-create, бронь появляется на календаре).

    UX-D D1.3: `?box=1`/заголовок шторки → фрагмент «Neue Buchung» для шторки;
    GET `unit/arrival/departure/room` предзаполняют форму (клик по свободной клетке)."""
    if drawer_mod.is_box(request):
        return _new_booking_fragment(request, _walkin_prefill(request.GET))
    ctx = _walkin_ctx(request)
    return render(
        request,
        "stays/stay_new.html",
        {**ctx, "wf": _clean_prefill(_walkin_prefill(request.GET), ctx)},
    )


def _walkin_ctx(request) -> dict:
    return {
        "nav": "stays",
        "units": list(StayUnit.objects.filter(is_active=True).order_by("name")),
        "rate_plans": rate_plans_mod.active_plans(),  # Z-4: с категориями (data-units)
        "walkin_extras": _extras_for_walkin(),
        **_walkin_desk(request),
    }


def _iso_date(raw):
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        return None


def _walkin_prefill(data) -> dict:
    """UX-D D1.3: значения walk-in формы — из GET (клетка шахматки) или из POST (ошибка
    в шторке: введённое не теряется). Идентификаторы — только UUID (мусор → пусто),
    даты — только ISO; текст экранирует шаблон. Сервер всё равно проверяет всё заново."""
    arrival = _iso_date(data.get("arrival"))
    departure = _iso_date(data.get("departure"))
    if arrival and (departure is None or departure <= arrival) and "departure" not in data:
        departure = arrival + timedelta(days=1)
    unit = rate_plans_mod.parse_uuid(data.get("unit"))
    room = rate_plans_mod.parse_uuid(data.get("room"))
    rate = rate_plans_mod.parse_uuid(data.get("rate_plan"))
    posted = "auto_rabatt_present" in data
    wf = {
        "unit": str(unit) if unit else "",
        "room": str(room) if room else "",
        "arrival": arrival.isoformat() if arrival else "",
        "departure": departure.isoformat() if departure else "",
        "name": (data.get("name") or "")[:200],
        "erw": _int(data.get("erw", ""), 1, 1, 50),
        "kinder": _int(data.get("kinder", ""), 0, 0, 50),
        "phone": (data.get("phone") or "")[:50],
        "email": (data.get("email") or "")[:254],
        "rate_plan": str(rate) if rate else "",
        "extras": [x for x in data.getlist("extra") if 0 < len(x) <= 36],
        "rooms": _int(data.get("rooms", ""), 1, 1, 20),
        "voucher_code": (data.get("voucher_code") or "")[:40],
        "payment_method": "vorkasse" if data.get("payment_method") == "vorkasse" else "on_site",
        "auto_rabatt": (not posted) or bool(data.get("auto_rabatt")),
        "note": (data.get("note") or "")[:2000],
    }
    wf["more_open"] = bool(
        wf["extras"]
        or wf["rooms"] > 1
        or wf["voucher_code"]
        or wf["note"]
        or wf["payment_method"] != "on_site"
        or not wf["auto_rabatt"]
    )
    return wf


def _clean_prefill(wf, ctx) -> dict:
    """ECC-ревью D1.3: устаревшая/чужая категория не должна молча стать первой в списке
    (браузер выбрал бы её сам) — пусто = владелец выбирает явно. Номер — только своей
    категории."""
    units = {str(u.pk) for u in ctx["units"]}
    if wf["unit"] and wf["unit"] not in units:
        wf["unit"] = ""
        wf["unit_lost"] = True  # форма попросит выбрать явно
    rooms = {str(r.pk): str(r.unit_id) for r in ctx["walkin_rooms"]}
    if rooms.get(wf["room"]) != wf["unit"]:
        wf["room"] = ""
    return wf


# поле формы, к которому относится ошибка сервера (подсветка + фокус, WCAG 3.3.1);
# «Mehr»-поля раскрывают свёрнутый блок, иначе фокус ушёл бы в невидимое
_MORE_FIELDS = {"rooms", "voucher_code"}


def _new_booking_fragment(request, wf, error=None):
    """Фрагмент шторки «Neue Buchung» — та же walk-in форма, что на странице stay-new."""
    base = _walkin_ctx(request)
    wf = _clean_prefill(wf, base)
    if error:
        field, msg = error
        wf["errors"] = {field: msg}
        wf["more_open"] = wf["more_open"] or field in _MORE_FIELDS
    ctx = {
        **base,
        "wf": wf,
        "in_drawer": True,
        "next_url": drawer_mod.drawer_next(request, f"{reverse('verkaeufe')}?tab=stay"),
    }
    if request.method == "POST":  # ошибка: вернуться туда же, куда вела форма
        ctx["next_url"] = local_next(request) or ctx["next_url"]
    return drawer_mod.fragment(render(request, "stays/_new_booking_drawer.html", ctx))


def _warn_rate_mismatch(request, booking):
    """Z-4 Р-3: перенос в категорию, к которой тариф брони не относится, разрешён —
    бронь сохраняет согласованный тариф (питание/отмена/предоплата). Сотруднику —
    предупреждение. Категорию и тариф перечитываем после переноса. Для fetch-drag
    (204) не выводим: сообщение всплыло бы на чужом действии (известное ограничение)."""
    fresh = StayBooking.objects.select_related("unit", "rate_plan").filter(pk=booking.pk).first()
    if fresh is None or fresh.rate_plan is None or fresh.rate_plan.applies_to(fresh.unit):
        return
    messages.warning(
        request,
        _(
            "Der Tarif „%(rate)s“ gilt nicht für „%(unit)s“ — die Buchung behält den vereinbarten Tarif."
        )
        % {"rate": fresh.rate_plan.name, "unit": fresh.unit.name},
    )


def _extras_for_walkin():
    """PMS-A1: активные доп-услуги stays для walk-in формы (как на витрине)."""
    from apps.core import extras as extras_engine

    return extras_engine.active_for("stays")


def _walkin_desk(request) -> dict:
    """Z-5 Р-2/Р-3: физические номера (``data-unit`` — JS прячет чужие, решает
    сервер) и Vorkasse — только при заданном IBAN."""
    return {
        "walkin_rooms": list(
            Room.objects.filter(is_active=True, unit__is_active=True)
            .select_related("unit")
            .order_by("unit__name", "sort_order", "number")
        ),
        "walkin_vorkasse": bool(getattr(getattr(request, "tenant", None), "bank_iban", "")),
    }


def _finance_active(request) -> bool:
    tenant = getattr(request, "tenant", None)
    return bool(tenant is not None and tenant.is_module_active("finance"))


def _add_unit_photos(unit, uploaded, request=None) -> None:
    """Сохранить фото номера; несохранённые — сообщением владельцу (не молча)."""
    from apps.stays.photos import add_unit_photos

    _saved, failed = add_unit_photos(unit, uploaded)
    if failed and request is not None:
        messages.warning(request, " ".join(failed))


def _parse_day(raw) -> date:
    try:
        return date.fromisoformat(raw or "")
    except ValueError:
        return timezone.localdate()


def _is_uuid(raw) -> bool:
    try:
        uuid.UUID(str(raw))
        return True
    except (TypeError, ValueError, AttributeError):
        return False


def _booking_panel_ctx(request, booking) -> dict:
    """Контекст шторки брони (UX-D D1) — те же партиалы `_stay_*`, что у страницы брони.

    `next_url` — куда вернуться формам шторки без JS (POST идёт через fetch, ответ JSON):
    GET-`next` фрагмента, иначе страница продаж отеля."""
    try:
        registration = booking.registration
    except Exception:  # noqa: BLE001 — OneToOne может отсутствовать
        registration = None
    from apps.core import extras as extras_engine

    edit_extras = extras_engine.active_for(
        "stays", entity_kind="stay", entity_id=str(booking.unit_id)
    )
    chosen_extra_ids = {
        str(e.get("id")) for e in (booking.extras or []) if isinstance(e, dict) and e.get("id")
    }
    tenant = getattr(request, "tenant", None)
    return {
        "b": booking,
        "registration": registration,
        "can_delete": _can_delete_booking(booking),
        "units": list(StayUnit.objects.filter(is_active=True).order_by("name")),
        "free_rooms": services.free_rooms_for(booking),
        "extra_room_slots": services.extra_room_slots(booking),
        "edit_extras": edit_extras,
        "chosen_extra_ids": chosen_extra_ids,
        "crm_active": bool(tenant and tenant.is_module_active("crm")),
        "inbox_active": bool(tenant and tenant.is_module_active("inbox")),
        "desk": front_desk.state(booking, tenant=tenant),
        "can_front_desk": has_perm(request.user, "rezeption.edit"),
        "next_url": drawer_mod.drawer_next(request, f"{reverse('verkaeufe')}?tab=stay"),
        # FB-33 D3 (ревью): «Rückerstattung offen» и в панели — как на странице брони
        "deal_refund_open": deal_card.refund_open_flag("stay", booking, tenant),
        # FB-33 25f (ревью 25-B2): «Bezahlt — keine E-Mail-Adresse» и в панели
        "deal_paid_no_email": deal_card.paid_no_email_flag("stay", booking),
        "deal_paid_not_mailed": deal_card.paid_not_mailed_flag("stay", booking),
    }


@login_required
def calendar(request):
    """W10-6: легаси-вход Belegungsplan — 302 на вкладку stay единой страницы
    (GET сохраняется: ?von/?q/?buchung/?box живут на Verkäufe; тело по-прежнему
    собирает `calendar_context` — его зовёт вкладка stay)."""
    from apps.core.sales_page import legacy_redirect

    return legacy_redirect(request, tab="stay", view="kalender")


def calendar_context(request):
    """Контекст Belegungsplan (или HttpResponse-фрагмент при `?box=1`)."""
    start = _parse_day(request.GET.get("von"))
    units = list(StayUnit.objects.filter(is_active=True))
    days, rows = availability.occupancy_grid(units, start, HORIZON_DAYS)
    window_end = start + timedelta(days=HORIZON_DAYS)
    from apps.core import status_registry

    bookings = (
        StayBooking.objects.filter(
            status__in=status_registry.active_statuses_for("stay"),
            arrival__lt=window_end,
            departure__gt=start,
        )
        .select_related("unit", "customer", "room")
        .prefetch_related("extra_rooms")  # KA-12 E4.10b: полосы доп. номеров
        .order_by("arrival")
    )
    # Батч C (Belegungsplan): плашки броней/блокировок по дорожкам поверх сетки.
    blocks = UnitBlock.objects.filter(
        unit__in=units, start_date__lt=window_end, end_date__gte=start
    ).select_related("unit")
    # PMS-аудит 2026-07-27: цвет/drag плашки — по РОЛИ статуса из реестра
    # (кастом-статус «Anzahlung erhalten» был серым и терял drag). Встроенные
    # цвета байт-в-байт прежние; кастом-active — индиго и draggable.
    # Фидбэк 2026-07-28: сплошные цвета (полупрозрачные /80-классы не попадали
    # в собранный CSS → плашки выглядели бесцветным текстом под сеткой).
    _builtin_colors = {
        "confirmed": "bg-green-200 text-green-900",
        "pending": "bg-amber-200 text-amber-900",
    }
    for b in bookings:
        d = status_registry.resolve("stay", b.status)
        # Двигать можно бронь, занимающую ёмкость (pending/confirmed/кастом-active);
        # done/cancelled — статичные плашки.
        b.bar_draggable = bool(d and d.blocks_capacity)
        b.bar_color = _builtin_colors.get(
            b.status,
            "bg-indigo-200 text-indigo-900" if b.bar_draggable else "bg-gray-200 text-gray-600",
        )
    bars = availability.booking_bars(units, start, HORIZON_DAYS, bookings, blocks)
    # PMS-R3: у категорий с комнатами шахматка построчная — дорожка на КАЖДУЮ
    # комнату (🚪label, data-room = drop-цель назначения) + безымянные «ohne
    # Zimmer»; без комнат — прежние жадные лейны (адаптер к общему виду).
    rooms_by_unit = {}
    for _r in Room.objects.filter(unit__in=units, is_active=True):
        rooms_by_unit.setdefault(_r.unit_id, []).append(_r)
    grid = []
    for unit, cells in rows:
        unit_rooms = rooms_by_unit.get(unit.id)
        if unit_rooms:
            lane_rows = availability.room_lane_rows(
                unit, unit_rooms, start, HORIZON_DAYS, bookings, blocks
            )
        else:
            lane_rows = [
                {"label": "", "room_id": None, "cells": c} for c in (bars.get(unit.id) or [])
            ]
        grid.append((unit, cells, lane_rows))
    # KA-H6: овербукинг в видимом окне (брони × номера + блоки > номеров) — плашкой;
    # производное, без хранимой метки.
    overbooking = []
    for unit in units:
        nights = availability.overbooked_nights(unit, start, window_end)
        if nights:
            overbooking.append((unit, nights))
    # PMS-R2: брони «ohne Zimmer» (категория с комнатами, номер не назначен).
    _units_with_rooms = set(rooms_by_unit)
    ohne_zimmer = sum(1 for b in bookings if b.room_id is None and b.unit_id in _units_with_rooms)
    # Фидбэк 2026-07-28: поиск по гостю/почте/номеру брони (?q=) — панель
    # результатов над сеткой, любая дата/статус; ссылка открывает карточку.
    search_q = request.GET.get("q", "").strip()
    search_results = []
    if search_q:
        from django.db.models import Q as _Q

        from apps.core import contact_access as contacts

        cond = _Q(customer__name__icontains=search_q) | _Q(reference_code__icontains=search_q)
        if contacts.can_see(request.user):  # E6.7g
            cond |= _Q(customer__email__icontains=search_q)
        search_results = list(
            StayBooking.objects.filter(cond)
            .select_related("unit", "customer", "room")
            .order_by("-arrival")[:20]
        )
    # UX-D D1: бронь открывается ШТОРКОЙ (stays:booking-detail?box=1). ?buchung=<pk> на
    # шахматке — только признак «открыть шторку при загрузке» (редирект после действия,
    # ссылка из поиска без JS). Фрагмент ?buchung=&box=1 остаётся для совместимости.
    selected = None
    sel_pk = request.GET.get("buchung", "")
    if sel_pk and _is_uuid(sel_pk):
        selected = (
            StayBooking.objects.select_related("unit", "customer", "rate_plan")
            .filter(pk=sel_pk)
            .first()
        )
    if request.GET.get("box") == "1":
        if selected is None:
            return HttpResponse(status=404)
        return drawer_mod.fragment(
            render(request, "stays/_booking_drawer.html", _booking_panel_ctx(request, selected))
        )
    return {
        "overbooking": overbooking,
        **{
            "selected_booking": selected,
            # UX-D D1.3: свободная клетка — ссылка «Neue Buchung» только тому, кто может создать
            "can_create_stay": can_open("stays:stay-new", request),
            "ohne_zimmer": ohne_zimmer,
            "nav": "stays",
            "start": start,
            "prev": start - timedelta(days=HORIZON_DAYS),
            "next": start + timedelta(days=HORIZON_DAYS),
            "today": timezone.localdate(),
            "days": days,
            "rows": rows,
            "grid": grid,
            "bookings": bookings,
            "units": units,
            "finance_active": _finance_active(request),
            # Фидбэк 2026-07-28: поиск броней.
            "search_q": search_q,
            "search_results": search_results,
            # PMS-A1: паритет walk-in формы с витриной — тарифы и доп-услуги.
            "rate_plans": rate_plans_mod.active_plans(),  # Z-4: с категориями (data-units)
            "walkin_extras": _extras_for_walkin(),
            **_walkin_desk(request),
            # W9-8: мёртвые status_label_rows/transition_rows убраны (шаблон их не
            # рендерил — аудит 2026-08-05); настройки статусов — экран «Abläufe».
        },
    }


@login_required
@require_POST
@drawer_mod.drawer_aware
def stay_action(request, pk):
    booking = get_object_or_404(StayBooking, pk=pk)
    action = request.POST.get("action", "")
    back = f"{reverse('stays:calendar')}?von={booking.arrival.isoformat()}"
    # W7c: Belegungsplan/карточка встроены в Verkäufe — форма шлёт next=, после
    # действия остаёмся на той же поверхности (только внутренние пути; зеркало
    # booking_action).
    back = local_next(request) or back  # Z-5: `/\\host`, таб/CR/LF — отказ
    if action == "invoice":  # A5: черновик Rechnung из брони (модуль finance)
        if not _finance_active(request):
            messages.error(request, _("Enable the Finance module first."))
            return redirect(back)
        # KA-12 Z-1 (DF-Z2): общий счёт сделки (Bruttomethode, питание 19 %,
        # черновик переиспользуется) — тот же, что кнопка «Rechnung» карточки.
        from apps.core.deal_invoice import invoice_for_deal

        invoice, created = invoice_for_deal("stay", booking, tenant=request.tenant)
        if created:
            messages.success(request, _("Rechnungsentwurf erstellt."))
        return redirect(reverse("finance:invoice-detail", args=[invoice.pk]))
    if action == "move":
        # Батч C: drag на Belegungsplan шлёт fetch (X-Requested-With) + опц. целевой
        # юнит; цена при drag СОХРАНЯЕТСЯ (reprice=0 — решение владельца). Кнопки
        # «Move» из списка работают как раньше (без unit, с перерасчётом).
        is_fetch = request.headers.get("X-Requested-With") == "fetch"
        target_unit = None
        unit_pk = request.POST.get("unit", "")
        if unit_pk:
            target_unit = get_object_or_404(StayUnit, pk=unit_pk, is_active=True)
        reprice = request.POST.get("reprice", "1") != "0"
        try:
            arrival = date.fromisoformat(request.POST.get("arrival", ""))
            departure = date.fromisoformat(request.POST.get("departure", ""))
            # PMS-R3: drop на строку комнаты — назначение; конфликт проверяем
            # ДО переноса (иначе drag «отскочил», а даты уже переехали).
            room_obj = None
            room_param = request.POST.get("room", "")
            if room_param:
                from apps.core import status_registry

                dest = target_unit or booking.unit
                room_obj = Room.objects.filter(
                    pk=room_param, unit_id=dest.pk, is_active=True
                ).first()
                # KA-12 E4.10b (ревью): у брони на несколько номеров дорожка не говорит,
                # какой из номеров тянули — назначение только в карточке брони.
                if room_obj is not None and (booking.rooms or 1) > 1:
                    msg = _("Mehrere Zimmer — bitte die Zimmer in der Buchung zuweisen.")
                    if is_fetch:
                        return HttpResponse(msg, status=409)
                    messages.error(request, msg)
                    return redirect(back)
                from django.db.models import Q as _Q

                if room_obj is not None and (
                    StayBooking.objects.filter(
                        _Q(room=room_obj) | _Q(extra_rooms=room_obj),
                        status__in=status_registry.active_statuses_for("stay"),
                        arrival__lt=departure,
                        departure__gt=arrival,
                    )
                    .exclude(pk=booking.pk)
                    .exists()
                    # KA-12 E4.10a (ревью): блок ремонта этой комнаты тоже занимает её.
                    or UnitBlock.objects.filter(
                        room=room_obj, start_date__lt=departure, end_date__gte=arrival
                    ).exists()
                ):
                    if is_fetch:
                        return HttpResponse(_("This room is taken for those dates."), status=409)
                    messages.error(request, _("This room is taken for those dates."))
                    return redirect(back)
            services.move_stay(
                booking, arrival=arrival, departure=departure, unit=target_unit, reprice=reprice
            )
            if room_obj is not None:
                try:
                    services.assign_room(booking, room_obj)
                except services.RoomConflict:  # гонка — перенос состоялся, номер нет
                    # Прежняя комната на новые даты может быть занята — снимаем её,
                    # чтобы комната не оказалась занята дважды (ревью E4.10a).
                    services.drop_conflicting_rooms(booking)
            else:
                # Даты переехали в конфликт — снимаем занятые номера (все, E4.10b).
                services.drop_conflicting_rooms(booking)
            if is_fetch:
                return HttpResponse(status=204)
            messages.success(request, _("Stay moved."))
            _warn_rate_mismatch(request, booking)
        except ValueError:
            if is_fetch:
                return HttpResponse(_("Invalid dates."), status=409)
            messages.error(request, _("Invalid dates."))
        except services.MinStay:
            if is_fetch:
                return HttpResponse(_("Below the minimum number of nights."), status=409)
            messages.error(request, _("Below the minimum number of nights."))
        except services.MaxGuests:
            if is_fetch:
                return HttpResponse(_("Too many guests for this unit."), status=409)
            messages.error(request, _("Too many guests for this unit."))
        except services.StayUnavailable:
            if is_fetch:
                return HttpResponse(_("Those dates are no longer available."), status=409)
            messages.error(request, _("Those dates are no longer available."))
        except services.GuestCheckedInMove:
            if is_fetch:
                return HttpResponse(_checked_in_move_msg(), status=409)
            messages.error(request, _checked_in_move_msg())
        return redirect(back)
    if action == "update":
        # Фидбэк 2026-07-27: форма «Buchung bearbeiten» — даты/номер/гости/заметка
        # одним сохранением. Даты/номер — через move_stay (те же локи и
        # anti-oversell); гости валидируются вместимостью; walk-in-правки
        # владельца Verkaufsregeln НЕ гейтят (как и создание).
        if booking.status not in (StayBooking.STATUS_PENDING, StayBooking.STATUS_CONFIRMED):
            messages.error(request, _("This step is not possible in the current status."))
            return redirect(back)
        target_unit = booking.unit
        unit_pk = request.POST.get("unit", "")
        if unit_pk and str(booking.unit_id) != unit_pk:
            target_unit = get_object_or_404(StayUnit, pk=unit_pk, is_active=True)
        adults = _int(request.POST.get("adults", str(booking.adults)), booking.adults, 1, 50)
        children = _int(
            request.POST.get("children", str(booking.children)), booking.children, 0, 50
        )
        if adults + children > target_unit.max_guests * booking.rooms:
            messages.error(request, _("Too many guests for this unit."))
            return redirect(back)
        reprice = bool(request.POST.get("reprice"))
        try:
            arrival = date.fromisoformat(request.POST.get("arrival", ""))
            departure = date.fromisoformat(request.POST.get("departure", ""))
        except ValueError:
            messages.error(request, _("Invalid dates."))
            return redirect(back)
        # KA-12 E4.7a (Z8): правка — одно целое. Гости/заметка/допы/трекеры/перенос/
        # номер в одной транзакции: отказ любого шага откатывает всё (раньше гости и
        # допы оставались сохранёнными при «даты заняты»).

        old_total = booking.total_cents
        room_taken = False
        try:
            with transaction.atomic():
                # Номер — раньше брони (как перетаскивание, 34-CR) и раньше опций (34d2)
                services.lock_units(booking, target_unit)
                # Гости/заметка — ДО move_stay: перерасчёт (Kurtaxe по adults) увидит
                # свежие значения.
                booking.adults = adults
                booking.children = children
                booking.guests = adults + children
                booking.note = request.POST.get("note", "").strip()[:2000]
                booking.save(update_fields=["adults", "children", "guests", "note", "updated_at"])
                # MX-3: правка состава допов — только при сентинеле (форма без блока допов
                # ничего не стирает, инвариант W0). Изменённый состав ТРЕБУЕТ пересчёта.
                if request.POST.get("extras_present"):
                    from apps.core import extras as extras_engine

                    new_snap = extras_engine.snapshot(
                        request.POST.getlist("extra"),
                        "stays",
                        nights=max((departure - arrival).days, 1),
                        entity_kind="stay",
                        entity_id=str(target_unit.pk),
                    )
                    old_ids = [
                        str(e.get("id", "")) for e in (booking.extras or []) if isinstance(e, dict)
                    ]
                    if sorted(e["id"] for e in new_snap) != sorted(old_ids):
                        # MX-2e: убранные трекер-опции вернуть, добавленные — провести.
                        option_trackers.sync_options(
                            booking.extras, new_snap, kind="stay", deal=booking
                        )
                        booking.extras = new_snap
                        booking.save(update_fields=["extras", "updated_at"])
                        reprice = True
                services.move_stay(
                    booking,
                    arrival=arrival,
                    departure=departure,
                    unit=target_unit,
                    reprice=reprice,
                )
                _warn_rate_mismatch(request, booking)
                # PMS-R2: назначение физического номера (после переноса — даты
                # финальные). Селект другой категории (unit сменился) — устарел.
                room_obj = None
                room_pk = request.POST.get("room", "")
                if room_pk:
                    room_obj = Room.objects.filter(pk=room_pk, unit_id=booking.unit_id).first()
                # KA-12 E4.10b: мультиномерная бронь — селекты «Zimmer 2…N».
                extra_pks = [p for p in request.POST.getlist("room_extra") if p]
                by_pk = {
                    str(r.pk): r
                    for r in Room.objects.filter(pk__in=extra_pks, unit_id=booking.unit_id)
                }
                extra_objs = [by_pk[p] for p in extra_pks if p in by_pk]
                if room_obj is not None or not room_pk:
                    try:
                        with transaction.atomic():
                            if booking.rooms > 1 and "room_extra_present" in request.POST:
                                services.assign_rooms(booking, [room_obj, *extra_objs])
                            else:
                                services.assign_room(booking, room_obj)
                    except services.RoomConflict:
                        room_taken = True  # перенос состоялся, номер — нет
        except services.MinStay:
            booking.refresh_from_db()
            messages.error(request, _("Below the minimum number of nights."))
        except services.MaxGuests:
            booking.refresh_from_db()
            messages.error(request, _("Too many guests for this unit."))
        except services.StayUnavailable:
            booking.refresh_from_db()
            messages.error(request, _("Those dates are no longer available."))
        except ValueError:
            booking.refresh_from_db()
            messages.error(request, _("Invalid dates."))
        except services.GuestCheckedInMove:
            booking.refresh_from_db()
            messages.error(request, _checked_in_move_msg())
        except option_trackers.PoolFull as exc:
            messages.error(
                request,
                _("„%(label)s“ ist im gewählten Zeitraum leider ausgebucht.")
                % {"label": exc.label},
            )
            return redirect(back)
        except option_trackers.OptionOutOfStock as exc:
            messages.error(
                request,
                _("„%(label)s“ ist leider nicht mehr verfügbar.") % {"label": exc.label},
            )
            return redirect(back)
        else:
            if room_taken:
                messages.error(request, _("This room is taken for those dates."))
            messages.success(request, _("Stay updated."))
            # MX-3: оплаченная бронь + изменившийся итог — владельцу нужна
            # дельта (доплата/возврат вручную; авто-чарджа нет осознанно).
            booking.refresh_from_db()
            if booking.payment_state in (
                StayBooking.PAYMENT_PAID,
                StayBooking.PAYMENT_DEPOSIT,
            ) and (booking.total_cents != old_total):
                diff = (booking.total_cents - old_total) / 100
                messages.warning(
                    request,
                    _(
                        "Der Betrag hat sich um %(diff)s € geändert — Nachzahlung oder "
                        "Erstattung mit dem Gast klären."
                    )
                    % {"diff": f"{diff:+.2f}"},
                )
        # von — по АКТУАЛЬНОМУ заезду (move_stay мог его изменить); панель брони
        # остаётся открытой под календарём (?buchung=).
        nxt = local_next(request)
        if nxt:
            return redirect(drawer_mod.with_param(nxt, "buchung", booking.pk))
        return redirect(
            f"{reverse('stays:calendar')}?von={booking.arrival.isoformat()}&buchung={booking.pk}"
        )
    if action == "mark_paid":
        # PMS-A3: оплата на стойке (наличные/карта) — образец orders.mark_paid.
        # refunded не перетираем; Stripe-пути (вебхук/refund) не трогаются.
        if booking.payment_state == StayBooking.PAYMENT_REFUNDED:
            messages.error(request, _("This step is not possible in the current status."))
            return redirect(back)
        from apps.core import money_contract

        money_contract.settle_payment("stay", booking)  # KA-MC: единый путь
        messages.success(request, _("Marked as paid."))
        # Панель брони остаётся открытой (как у action=update).
        return redirect(drawer_mod.with_param(back, "buchung", booking.pk))
    if action in ("check_in", "check_in_undo", "check_out"):
        return _front_desk_action(request, booking, action, back)
    if action == "registration":
        return _registration_action(request, booking, back)
    if action in ("confirmed", "fulfilled", "no_show", "cancelled"):
        try:
            refund = core_transactions.apply_action(
                "stay",
                booking,
                action,
                actor=request.user,
                extra=request.POST,  # KA-D3: выбор «erstatten / nicht erstatten»
                tenant=getattr(request, "tenant", None),
            )
        except GuestCheckedIn:
            messages.error(request, _("Gast ist eingecheckt — zuerst Check-in zurücknehmen."))
            return redirect(back)
        except IllegalTransition:
            messages.error(request, _("This step is not possible in the current status."))
            return redirect(back)
        except refunds.RefundNotAllowed:
            messages.error(request, str(refunds.NOT_ALLOWED_MSG))
            return redirect(drawer_mod.with_param(back, "buchung", booking.pk))
        except refunds.RefundChoiceRequired:
            messages.error(
                request,
                _(
                    "Die Buchung ist bezahlt. Bitte in der Buchung wählen: "
                    "erstatten oder nicht erstatten."
                ),
            )
            return redirect(drawer_mod.with_param(back, "buchung", booking.pk))
        messages.success(request, _("Stay updated."))
        # KA-H4: возврат депозита при отмене — в apply_action (одна точка).
        refunds.flash(request, refund, "stay")
    else:
        messages.error(request, _("Unknown action."))
    return redirect(back)


def _checked_in_move_msg():
    return _("Gast ist eingecheckt — zuerst Check-in zurücknehmen.")


def _registration_action(request, booking, back):
    """KA-12 Z-6: Meldeschein со стойки (гость подписывает распечатку). Онлайн-подпись
    гостя (`signed_ip` задан) не перетираем — это его собственное заявление."""
    from . import registration
    from .models import GuestRegistration

    if not has_perm(request.user, "kunden.edit"):
        messages.error(request, _("Dafür fehlt Ihnen das Recht."))
        return redirect(back)
    reg = GuestRegistration.objects.filter(booking=booking).first()
    if reg is not None and not reg.entered_at_desk:
        messages.error(request, _("Der Gast hat den Meldeschein online ausgefüllt."))
        return redirect(back)
    if not request.POST.get("last_name", "").strip():
        messages.error(request, _("Bitte mindestens den Nachnamen angeben."))
        return redirect(back)
    reg = reg or GuestRegistration(booking=booking)
    registration.fill(reg, request.POST)
    reg.signed_name = f"{reg.first_name} {reg.last_name}".strip()[:200]
    reg.signed_at = timezone.now()
    reg.signed_ip = None
    reg.entered_at_desk = True
    reg.save()
    messages.success(request, _("Meldeschein gespeichert."))
    return redirect(back)


def _front_desk_action(request, booking, action, back):
    """KA-12 Z-5 (Р-6/Р-7): Check-in / Check-in zurücknehmen / Check-out.

    Право — «Rezeption: An- und Abreise buchen» (у сотрудника по умолчанию есть)."""
    if not has_perm(request.user, "rezeption.edit"):
        messages.error(request, _("Dafür fehlt Ihnen das Recht."))
        return redirect(back)
    tenant = getattr(request, "tenant", None)
    try:
        if action == "check_in":
            front_desk.check_in(booking, actor=request.user, tenant=tenant)
            messages.success(request, _("Gast eingecheckt."))
        elif action == "check_in_undo":
            front_desk.undo_check_in(booking, actor=request.user, tenant=tenant)
            messages.success(request, _("Check-in zurückgenommen."))
        else:
            front_desk.check_out(booking, actor=request.user, tenant=tenant, extra=request.POST)
            messages.success(request, _("Gast ausgecheckt."))
    except front_desk.FrontDeskError as exc:
        messages.error(request, str(exc))
    except IllegalTransition:
        messages.error(request, _("This step is not possible in the current status."))
    return redirect(back)


@login_required
@require_POST
@drawer_mod.drawer_aware
def stay_create(request):
    """Ручное добавление (телефонная/личная бронь): сразу confirmed.

    Батч C: та же форма умеет «Blockieren» (mode=block) — вместо брони создаёт
    UnitBlock на выбранный диапазон (ремонт/своё проживание); поле имени служит
    причиной. departure эксклюзивен → end_date = departure − 1 (включителен)."""
    unit = get_object_or_404(
        StayUnit, pk=rate_plans_mod.parse_uuid(request.POST.get("unit")), is_active=True
    )
    # W7c: walk-in-форма встроена и в Verkäufe — next= возвращает туда же
    # (только внутренние пути этого хоста; Z-5: `/\\host`, таб/CR/LF — отказ).
    back = local_next(request) or None

    def fail(msg, field="arrival"):
        # UX-D D1.3: в шторке — та же форма с введённым и ошибкой у поля (не «всё заново»)
        messages.error(request, msg)
        if drawer_mod.is_drawer(request):
            return _new_booking_fragment(request, _walkin_prefill(request.POST), (field, msg))
        return redirect(back or "stays:calendar")

    try:
        arrival = date.fromisoformat(request.POST.get("arrival", ""))
        departure = date.fromisoformat(request.POST.get("departure", ""))
    except ValueError:
        return fail(_("Invalid dates."))
    # Z-5 Р-2: физический номер — строго UUID и только своей активной категории.
    room = None
    if (request.POST.get("room") or "").strip():
        room = Room.objects.filter(
            pk=rate_plans_mod.parse_uuid(request.POST.get("room")), unit=unit, is_active=True
        ).first()
        if room is None:
            return fail(_("Dieses Zimmer gehört nicht zur gewählten Kategorie."), "room")
    if request.POST.get("mode") == "block":
        if departure <= arrival:
            return fail(_("Invalid dates."), "departure")
        # Z-5 Р-4: блок — только через сервис (лок категории + ёмкость + комната).
        try:
            services.create_block(
                unit,
                arrival,
                departure - timedelta(days=1),
                request.POST.get("name", "").strip(),
                room=room,
            )
        except (services.NoCapacity, services.RoomConflict) as exc:
            return fail(_block_error_msg(exc))
        messages.success(request, _("Dates blocked."))
        return redirect(back or f"{reverse('stays:calendar')}?von={arrival.isoformat()}")
    rooms_count = _int(request.POST.get("rooms", "1"), 1, 1, 20)
    if room is not None and rooms_count > 1:
        return fail(_("Mehrere Zimmer — bitte die Zimmer in der Buchung zuweisen."), "rooms")
    name = request.POST.get("name", "").strip() or _("Walk-in")
    # PMS-A1: паритет со витриной — взрослые/дети (Kurtaxe по взрослым!), тариф,
    # extras, несколько номеров, промокод. Легаси-поле guests остаётся фолбэком
    # (= взрослые). G12-ограничения на стойку осознанно НЕ действуют.
    adults = _int(request.POST.get("erw", "") or request.POST.get("guests", "1"), 1, 1, 50)
    children = _int(request.POST.get("kinder", "0"), 0, 0, 50)
    # Z-4 (E4.6c): тариф на стойке — явный выбор («— ohne Tarif —» = база); тариф
    # чужой категории/выключенный/подделанный — отказ, без тихой подмены первым.
    try:
        rate_plan = rate_plans_mod.resolve_choice(
            unit,
            request.POST.getlist("rate_plan"),
            plans=rate_plans_mod.active_plans(),
            empty="none",
        )
    except rate_plans_mod.RatePlanInvalid:
        return fail(_("Dieser Tarif gilt nicht für die gewählte Kategorie."), "rate_plan")
    from apps.core import extras as extras_engine

    extras_snap = extras_engine.snapshot(
        request.POST.getlist("extra"),
        "stays",
        nights=max((departure - arrival).days, 1),
        entity_kind="stay",
        entity_id=str(unit.pk),
    )
    try:
        with transaction.atomic():
            booking = services.book_stay(
                unit,
                arrival=arrival,
                departure=departure,
                name=name,
                email=request.POST.get("email", "").strip(),
                phone=request.POST.get("phone", "").strip(),
                adults=adults,
                children=children,
                note=request.POST.get("note", "").strip()[:2000],
                source_channel="manual",
                auto_confirm=True,
                extras=extras_snap,
                rate_plan=rate_plan,
                voucher_code=request.POST.get("voucher_code", "").strip(),
                rooms=rooms_count,
                # Z-5 Р-3: на месте / Vorkasse; payment_due_at не задаём — beat
                # expire_payment_holds не снимет телефонную бронь.
                payment_method=_desk_payment_method(request),
                # Z-5 Р-1: без сентинела (легаси-формы) — как прежде, авто-скидки вкл.
                apply_auto_discount=(
                    not request.POST.get("auto_rabatt_present")
                    or bool(request.POST.get("auto_rabatt"))
                ),
            )
            if room is not None:
                services.assign_room(booking, room)
    except services.RoomConflict:  # Z-5 Р-2: откат всей брони (atomic выше)
        return fail(_("Dieses Zimmer ist in diesem Zeitraum belegt."), "room")
    except services.RatePlanInvalid:  # Z-4: тариф изменили между формой и POST
        return fail(_("Dieser Tarif gilt nicht für die gewählte Kategorie."), "rate_plan")
    except services.MinStay:
        return fail(_("Below the minimum number of nights."), "departure")
    except services.MaxGuests:
        return fail(_("Too many guests for this unit."), "erw")
    except services.StayUnavailable:
        return fail(_("Those dates are no longer available."))
    except services.PromoInvalid:
        # Раньше неверный промокод на стойке ронял 500 — теперь честная ошибка.
        return fail(_("This promo code is not valid for this booking."), "voucher_code")
    except PromoSoldOut:  # FB-34.90.0: акцию забрали между чтением цены и списанием лимита
        return fail(_("Diese Aktion ist leider ausverkauft."))
    except option_trackers.PoolFull as exc:
        return fail(
            _("„%(label)s“ ist im gewählten Zeitraum leider ausgebucht.") % {"label": exc.label}
        )
    except option_trackers.OptionOutOfStock as exc:
        return fail(_("„%(label)s“ ist leider nicht mehr verfügbar.") % {"label": exc.label})
    except ValueError:
        return fail(_("Invalid dates."), "departure")
    messages.success(request, _("Stay created."))
    # UX-D D1.3: в шторке сразу открывается созданная бронь
    drawer_mod.open_after(request, reverse("stays:booking-detail", args=[booking.pk]))
    # Z-5 (О-2): правила продаж стойку не ограничивают, но нарушение видно сразу.
    hit = stay_restrictions.violation(unit, arrival, departure)
    if hit is not None:
        code, n = hit
        rule = _("Verkaufsstopp") if code == "stop_sell" else stay_restrictions.message(code, n)
        messages.warning(
            request,
            _(
                "Hinweis: Diese Buchung verletzt die Verkaufsregel (%(rule)s) — an der Rezeption erlaubt."
            )
            % {"rule": rule},
        )
    return redirect(back or f"{reverse('stays:calendar')}?von={booking.arrival.isoformat()}")


def _desk_payment_method(request) -> str:
    """Z-5 Р-3: белый список стойки — на месте (дефолт) и Vorkasse (только при IBAN).
    Онлайн/счёт/мусор → на месте: счёт фирме — в карточке («Rechnungsempfänger»)."""
    tenant = getattr(request, "tenant", None)
    if request.POST.get("payment_method") == payment_methods.VORKASSE and getattr(
        tenant, "bank_iban", ""
    ):
        return payment_methods.VORKASSE
    return payment_methods.ON_SITE


@login_required
def today_view(request):
    """W10-6: PMS-A2 «Heute» поглощён kind-агностичным видом единой страницы
    (verkaeufe?view=heute — Anreisen/Abreisen/Im Haus там же, W10-4/W10-6)."""
    from apps.core.sales_page import legacy_redirect

    return legacy_redirect(request, view="heute")


@login_required
def booking_detail(request, pk):
    """FB-11: карточка брони — кто/когда/сколько (гость, даты, суммы, оплата,
    тариф, источник, Meldeschein) + действия статуса. Ссылки: календарь, доска."""
    booking = get_object_or_404(
        StayBooking.objects.select_related("unit", "customer", "rate_plan"), pk=pk
    )
    if drawer_mod.is_box(request):
        # UX-D D1: шторка брони — фрагмент без тяжёлой сборки карточки сделки.
        return drawer_mod.fragment(
            render(request, "stays/_booking_drawer.html", _booking_panel_ctx(request, booking))
        )
    try:
        registration = booking.registration
    except Exception:  # noqa: BLE001 — OneToOne может отсутствовать
        registration = None
    return render(
        request,
        "stays/booking_detail.html",
        {
            "b": booking,
            "registration": registration,
            # Фидбэк 2026-07-30: разбивка цены ПО НОЧАМ (сезоны/выходные) —
            # владелец видит, из чего сложился итог мультисезонной брони.
            # KA-12 Z-1: из снимка брони (прайс после брони сделку не переписывает).
            "price_rows": pricing.booking_breakdown(booking),
            "nav": "stays",
            "can_delete": _can_delete_booking(booking),
            # Фидбэк 2026-07-27: селект номера в форме «Buchung bearbeiten».
            "units": list(StayUnit.objects.filter(is_active=True).order_by("name")),
            # PMS-R2: селект физического номера (пусто = у категории нет комнат).
            "free_rooms": services.free_rooms_for(booking),
            "extra_room_slots": services.extra_room_slots(booking),
            "assigned_room_numbers": ", ".join(r.number for r in services.assigned_rooms(booking)),
            # KA-12 Z-5: стойка — отметки заезда/выезда и кнопки.
            "desk": front_desk.state(booking, tenant=getattr(request, "tenant", None)),
            "can_front_desk": has_perm(request.user, "rezeption.edit"),
            # DC-1: общий скелет карточки сделки — голова, статус, клиент, связи
            # и Belegungsplan под сеткой приходят из одного источника.
            **deal_card.card_context(
                request,
                "stay",
                booking,
                sections=_stay_sections(request),
                # VS-3: прикреплённые услуги (велопрокат/трансфер к брони номера).
                links=deal_links.block_context("stay", booking.pk),
            ),
        },
    )


def _can_delete_booking(booking) -> bool:
    """Батч C (решение владельца): hard-delete ТОЛЬКО для ручных броней без денег —
    manual-канал, не оплачена, без Stripe-интента и без счёта (GoBD: брони с
    деньгами/документами не удаляются — только отмена, запись остаётся)."""
    return (
        booking.source_channel == "manual"
        and booking.payment_state not in (StayBooking.PAYMENT_PAID, StayBooking.PAYMENT_DEPOSIT)
        and not booking.stripe_payment_intent
        and booking.invoice_id is None
    )


@login_required
@require_POST
def room_clean(request, pk):
    """PMS-R4 (хаускипинг-lite): отметить комнату убранной (→ clean)."""
    room = get_object_or_404(Room, pk=pk)
    room.housekeeping = Room.HK_CLEAN
    room.save(update_fields=["housekeeping", "updated_at"])
    messages.success(request, _("Room marked clean."))
    # UX-D D1.4: «Sauber» живёт и на главной отеля — возвращаем туда, откуда нажали
    return redirect(local_next(request) or "stays:calendar")


@login_required
@require_POST
@drawer_mod.drawer_aware
def booking_delete(request, pk):
    """Батч C: удалить ручную бронь без денег (гейт _can_delete_booking)."""
    booking = get_object_or_404(StayBooking, pk=pk)
    if not _can_delete_booking(booking):
        messages.error(request, _("Only manual, unpaid bookings can be deleted."))
        return redirect("stays:booking-detail", pk=pk)
    back = f"{reverse('stays:calendar')}?von={booking.arrival.isoformat()}"
    booking.delete()
    messages.success(request, _("Booking deleted."))
    return redirect(back)


# Z-4 Р-7 (О-4): действия диспетчера units(), пишущие цены и ценообразующие правила
# (тарифы, сезоны, Kurtaxe, авто-скидки, занятость, Lücken-Deal, правила продаж,
# новый номер с ценой) — только владелец и admin. ``unit_settings`` гейтится по
# полям: сотрудник правит описание/фото/удобства, но не цены (см. ниже).
RATE_EDIT_ACTIONS = frozenset(
    {
        "unit",
        "rate",
        "rate_delete",
        "rateplan",
        "rateplan_units",
        "rateplan_toggle",
        "rateplan_delete",
        "kurtaxe",
        "stay_hours",  # Z-5 Р-8: час выезда задаёт момент признания выручки
        "autodiscount_add",
        "autodiscount_delete",
        "booking_window",
        "restriction_add",
        "restriction_delete",
        "occupancy_add",
        "occupancy_delete",
        "gap_deal",
    }
)


def _block_error_msg(exc) -> str:
    """Z-5 Р-4: одни тексты отказа блока дат — кабинет номеров и стойка."""
    if isinstance(exc, services.RoomConflict):
        return _(
            "In diesem Zimmer wohnt in diesem Zeitraum ein Gast — bitte den Gast "
            "zuerst in ein anderes Zimmer umbuchen."
        )
    return _(
        "In diesem Zeitraum sind alle Zimmer der Kategorie verkauft — "
        "der Block würde zu einer Überbuchung führen."
    )


def _capacity_msg(exc) -> str:
    return _("Am %(day)s sind %(sold)s Zimmer verkauft — weniger geht nicht.") % {
        "day": date_format(exc.day, "SHORT_DATE_FORMAT"),
        "sold": exc.sold,
    }


def _overlapping_season_ids(rates) -> set:
    """Z-4: pk сезонов, пересекающихся с другим сезоном той же категории (старые
    данные до гарда) — для бейджа «Überschneidung». В памяти, без запросов."""
    rates = sorted(rates, key=lambda r: (r.start_date, r.end_date))
    out, last = set(), None
    for r in rates:
        if last is not None and r.start_date <= last.end_date:
            out.update((r.pk, last.pk))
        if last is None or r.end_date > last.end_date:
            last = r
    return out


def _season_overlap_msg(conflict):
    from django.utils.formats import date_format

    params = {
        "label": conflict.label,
        "start": date_format(conflict.start_date, "SHORT_DATE_FORMAT"),
        "end": date_format(conflict.end_date, "SHORT_DATE_FORMAT"),
    }
    if conflict.label:
        return _("Überschneidet sich mit der Saison „%(label)s“ (%(start)s – %(end)s).") % params
    return _("Überschneidet sich mit einer Saison (%(start)s – %(end)s).") % params


def _scoped(manager, unit_pk):
    """UX-D D4.6 (ревью): действие со страницы номера трогает только ЕГО записи."""
    return manager.filter(unit_id=unit_pk) if unit_pk else manager.all()


def _removed(request, qs, obj_pk) -> None:
    """Удалить запись по pk и сказать об этом (раньше — молча, даже если не нашлось)."""
    try:
        deleted, _detail = qs.filter(pk=obj_pk).delete()
    except (ValueError, ValidationError):  # мусорный pk
        deleted = 0
    if deleted:
        messages.success(request, _("Entfernt."))
    else:
        messages.error(request, _("Nicht gefunden."))


#: Суммы номера: поле формы → поле модели (вкладка «Preise»)
ROOM_AMOUNTS = {
    "price_eur": "price_cents",
    "weekend_price_eur": "weekend_price_cents",
    "deposit_eur": "deposit_cents",
}


def _amounts_msg(bad) -> str:
    """Отказ по суммам номера; у цены ночи пустое поле — тоже отказ, 0 — только явный."""
    texts = []
    if "price_eur" in bad:
        texts.append(_("Bitte einen Preis eintragen, z. B. 4,90 – oder 0 für kostenlos."))
    if set(bad) - {"price_eur"}:
        texts.append(_("Bitte einen Betrag wie 25,00 angeben."))
    return " ".join(texts)


# UX-D D4.6: вкладки страницы номера (белый список) и вкладка по умолчанию для действий
# старых вкладок браузера без поля `tab` (каждая мини-форма живёт на одной вкладке).
ROOM_TABS = ("basis", "preise", "regeln", "zimmer", "ical")
ROOM_ACTION_TAB = {
    "unit_settings": "basis",
    "photo_delete": "basis",
    "toggle": "basis",
    "rate": "preise",
    "rate_delete": "preise",
    "block": "regeln",
    "block_delete": "regeln",
    "room_add": "zimmer",
    "room_delete": "zimmer",
    "ical_add": "ical",
    "ical_sync": "ical",
    "ical_delete": "ical",
}


def _room_page_url(pk, tab: str | None) -> str:
    """Адрес страницы номера на вкладке; мусор и первая вкладка — без ``?tab=``."""
    url = reverse("stays:unit-edit", args=[pk])
    if tab in ROOM_TABS and tab != ROOM_TABS[0]:
        url += f"?tab={tab}"
    return url


def _structure_ctx(request, kind, obj) -> dict:
    """FB-33 M6c4 (§9.3): строка «Seite im Shop» объекта в его форме (структуру форма не пишет)."""
    from apps.core import object_structure

    return {"page_row": object_structure.page_row(request, kind, obj)}


@login_required
def units(request, pk=None):
    """Юниты + блокировки дат — POST-формы. Фидбэк 2026-07-28: с pk —
    страница редактирования ОДНОГО номера (формы постят на неё же и
    возвращаются на неё); без pk — компактный список + глобальные настройки."""
    if request.method == "POST":
        action = request.POST.get("action", "")
        # Z-4 Р-7 (О-4): цены — тарифы и сезоны — правят только владелец и admin.
        # Гейт ДО чтения pk из POST (не различаем существующий/несуществующий pk).
        if action in RATE_EDIT_ACTIONS and not has_perm(request.user, "preise.edit"):
            messages.error(request, _("Preise und Tarife ändern nur Inhaber und Admins."))
            if pk:  # UX-D D4.6: на вкладку действия (сезоны — «Preise»)
                tab = request.POST.get("tab")
                return redirect(
                    _room_page_url(pk, tab if tab in ROOM_TABS else ROOM_ACTION_TAB.get(action))
                )
            return redirect("stays:units")
        # UX-D D4.3 (ревью): удобства на карточке — настройка экрана «Unterkunft»
        # (einstellungen.edit); старый адрес списка номеров (sortiment.edit) не обходит её.
        if action == "card_amenities" and not has_perm(request.user, "einstellungen.edit"):
            raise PermissionDenied
        # UX-D D6.8: Hausordnung — своё право; старый адрес его не обходит.
        if action == "house_rules" and not has_perm(request.user, "hausordnung.edit"):
            raise PermissionDenied
        if settings_actions.handle(request, action):
            pass  # UX-D D4.0: тарифы/правила/Kurtaxe — общий модуль действий
        elif action == "unit":
            name = request.POST.get("name", "").strip()
            cents, bad = amounts(request.POST, ROOM_AMOUNTS, required=("price_eur",))
            if name and bad:
                messages.error(request, _amounts_msg(bad))
            elif name:
                unit = StayUnit.objects.create(
                    name=name,
                    type=request.POST.get("type", StayUnit.TYPE_ROOM),
                    description=clean_input(request.POST.get("description", "").strip()[:5000]),
                    quantity=_int(request.POST.get("quantity", "1"), 1, 1, 999),
                    price_cents=cents["price_eur"],
                    weekend_price_cents=cents["weekend_price_eur"],
                    # DC-8: ставка НДС номера (DE — проживание 7 %).
                    vat_rate=vat.parse_rate(request.POST.get("vat_rate"), Decimal("7.00")),
                    min_nights=_int(request.POST.get("min_nights", "1"), 1, 1, 365),
                    max_guests=_int(request.POST.get("max_guests", "2"), 2, 1, 99),
                    deposit_cents=cents["deposit_eur"],
                    require_manual_confirm=bool(request.POST.get("require_manual_confirm")),
                    area_sqm=_int(request.POST.get("area_sqm", "0"), 0, 0, 9999),
                    bed_type=request.POST.get("bed_type", "").strip()[:80],
                    amenities=[a for a in request.POST.getlist("amenities") if a in _AMENITY_KEYS],
                )
                # L3d: переводы неосновных локалей (после create — поля JSON)
                if apply_i18n_overlay(unit, request.POST, getattr(request, "tenant", None)):
                    unit.save(update_fields=["name_i18n", "description_i18n", "updated_at"])
                _add_unit_photos(unit, request.FILES.getlist("photos"), request)
                messages.success(request, _("Unit created."))
                # Новый номер — сразу на его страницу редактирования.
                return redirect("stays:unit-edit", pk=unit.pk)
        elif action == "unit_settings":
            unit = get_object_or_404(StayUnit, pk=request.POST.get("unit"))
            unit.description = clean_input(request.POST.get("description", "").strip()[:5000])
            # L3d: name правится при явно присланном поле (presence-guard).
            _new_name = request.POST.get("name")
            if _new_name is not None and _new_name.strip():
                unit.name = _new_name.strip()[:120]
            # Z-4 Р-7: цены номера правят только владелец и admin (сотрудник — прочее).
            can_price = has_perm(request.user, "preise.edit")
            # Непонятная сумма или пустая цена — ошибка у поля и прежнее значение, остальное
            # сохраняем; поля нет в форме — сумму не трогаем.
            sent = [f for f in ROOM_AMOUNTS if can_price and f in request.POST]
            cents, bad_amounts = amounts(request.POST, sent, required=("price_eur",))
            for _field, _cents in cents.items():
                if _cents is not None:
                    setattr(unit, ROOM_AMOUNTS[_field], _cents)
            # DC-8: ставка НДС — presence-guard (поле только на странице номера).
            if can_price and request.POST.get("vat_rate") is not None:
                unit.vat_rate = vat.parse_rate(request.POST.get("vat_rate"), unit.vat_rate)
            unit.min_nights = _int(request.POST.get("min_nights", "1"), 1, 1, 365)
            unit.max_guests = _int(request.POST.get("max_guests", "2"), 2, 1, 99)
            # Фидбэк 2026-07-30: Lücken-Deal для КОНКРЕТНОГО номера (0 = как в
            # общих настройках). Presence-guard: поля приходят только со страницы
            # номера — на списке значения не затираются.
            if can_price and request.POST.get("gap_present"):
                unit.gap_max_nights = _int(request.POST.get("gap_max_nights", "0"), 0, 0, 14)
                unit.gap_discount_percent = _int(
                    request.POST.get("gap_discount_percent", "0"), 0, 0, 70
                )
            unit.require_manual_confirm = bool(request.POST.get("require_manual_confirm"))
            unit.area_sqm = _int(request.POST.get("area_sqm", "0"), 0, 0, 9999)
            unit.bed_type = request.POST.get("bed_type", "").strip()[:80]
            unit.amenities = [a for a in request.POST.getlist("amenities") if a in _AMENITY_KEYS]
            _uf = [
                "name",
                "description",
                "min_nights",
                "max_guests",
                "require_manual_confirm",
                "area_sqm",
                "bed_type",
                "amenities",
                "updated_at",
                # только принятые суммы: иначе сотрудник вернул бы цену, которую сменили рядом
                *(ROOM_AMOUNTS[f] for f, value in cents.items() if value is not None),
            ]
            if can_price and request.POST.get("vat_rate") is not None:
                _uf.append("vat_rate")
            if can_price and request.POST.get("gap_present"):
                _uf += ["gap_max_nights", "gap_discount_percent"]
            if "badge" in request.POST:  # FB-20: presence-guard (W0)
                from apps.core.labels import clean as clean_label

                unit.badge = clean_label(request.POST.get("badge"))
                _uf.append("badge")
            _uf += apply_i18n_overlay(unit, request.POST, getattr(request, "tenant", None))  # L3d
            # FB-33 M2b-2b: свои вопросы FAQ номера — по сентинелу, писателем `object_faq.put`
            from apps.core import object_faq

            unit.save(update_fields=_uf)
            # (ревью): под блокировкой и со сверкой отпечатка формы — пишет сам
            _faq_notes: list = []
            object_faq.save_from_form(
                unit, "stay", request.POST, getattr(request, "tenant", None), _faq_notes
            )
            for _note in _faq_notes:
                messages.warning(request, _note)
            _add_unit_photos(unit, request.FILES.getlist("photos"), request)
            capacity_error = None
            # Z-5 Р-5 (DF-Z3, О-8): ёмкость — отдельно и под локом категории; отказ
            # не теряет остальные поля. PMS-R1: при комнатах ёмкость = их число
            # (ручной ввод игнорируется); W0: без поля quantity не трогаем.
            if unit.rooms.exists():
                services.sync_room_quantity(unit)
            elif request.POST.get("quantity") is not None:
                try:
                    capacity.set_quantity(
                        unit,
                        _int(request.POST.get("quantity"), unit.quantity, 1, 999),
                        timezone.localdate(),
                    )
                except capacity.CapacityBelowSold as exc:
                    capacity_error = exc
            # UX-D D4.6 (ревью): не «сохранено» рядом с ошибкой ёмкости — одно сообщение
            refusals = [] if capacity_error is None else [_capacity_msg(capacity_error)]
            if bad_amounts:
                refusals.append(_amounts_msg(bad_amounts))
                keep_refused(request, f"room:{unit.pk}", bad_amounts, bad_amounts)
            if refusals:
                refusals.append(_("Die übrigen Änderungen sind gespeichert."))
                messages.error(request, " ".join(refusals))
            else:
                messages.success(request, _("Unit saved."))
            if bad_amounts:
                return redirect(_room_page_url(unit.pk, "preise"))  # поле с ошибкой — там
        elif action == "photo_delete":
            from apps.catalog.images import gallery_remove

            # Список — от строки под блокировкой: соседняя вкладка могла его изменить (33e2).
            with transaction.atomic():
                unit = get_object_or_404(
                    StayUnit.objects.select_for_update(), pk=request.POST.get("unit")
                )
                keep = gallery_remove(unit.images, request.POST.get("image"))
                removed = len(keep) < len(unit.images)
                if removed:
                    unit.images = keep
                    unit.save(update_fields=["images", "updated_at"])
            if removed:
                messages.success(request, _("Entfernt."))
            else:
                messages.error(request, _("Nicht gefunden."))  # UX-D D4.6: не молча
        elif action == "rate":  # A5a: сезонный тариф
            unit = get_object_or_404(StayUnit, pk=request.POST.get("unit"))
            season_cents = price_cents(request.POST.get("price_eur"))
            if season_cents is None:
                keep_refused(
                    request,
                    f"season:{unit.pk}",
                    ("start_date", "end_date", "price_eur", "label"),
                    ["price_eur"],
                )
                messages.error(request, _amounts_msg(["price_eur"]))
                return redirect(_room_page_url(unit.pk, "preise"))
            try:
                start_date = date.fromisoformat(request.POST.get("start_date", ""))
                end_date = date.fromisoformat(request.POST.get("end_date", ""))
                if end_date < start_date:
                    raise ValueError
                services.add_season_rate(  # Z-4: без пересечений, под локом категории
                    unit,
                    label=request.POST.get("label", "").strip()[:120],
                    start_date=start_date,
                    end_date=end_date,
                    price_cents=season_cents,
                )
                messages.success(request, _("Season rate added."))
            except services.SeasonOverlap as exc:
                messages.error(request, _season_overlap_msg(exc.conflict))
            except (TypeError, ValueError):
                messages.error(request, _("Invalid dates."))
        elif action == "rate_delete":
            # UX-D D4.6 (ревью): со страницы номера — только сезоны ЭТОГО номера
            _removed(request, _scoped(SeasonRate.objects, pk), request.POST.get("rate"))
        elif action == "toggle":
            unit = get_object_or_404(StayUnit, pk=request.POST.get("unit"))
            unit.is_active = not unit.is_active
            unit.save(update_fields=["is_active", "updated_at"])
            messages.success(
                request, _("Jetzt im Verkauf.") if unit.is_active else _("Nicht mehr im Verkauf.")
            )
        elif action == "block":
            unit = get_object_or_404(StayUnit, pk=request.POST.get("unit"))
            try:
                start_date = date.fromisoformat(request.POST.get("start_date", ""))
                end_date = date.fromisoformat(request.POST.get("end_date", ""))
                if end_date < start_date:
                    raise ValueError
                # KA-12 E4.10a: блок конкретной комнаты (ремонт) — опционально.
                room = None
                room_pk = (request.POST.get("room") or "").strip()
                if room_pk:
                    room = Room.objects.filter(
                        pk=rate_plans_mod.parse_uuid(room_pk), unit=unit
                    ).first()
                    if room is None:
                        raise ValueError
                services.create_block(
                    unit,
                    start_date,
                    end_date,
                    request.POST.get("reason", "").strip(),
                    room=room,
                )
                messages.success(request, _("Dates blocked."))
            except (services.NoCapacity, services.RoomConflict) as exc:
                messages.error(request, _block_error_msg(exc))
            except (TypeError, ValueError, ValidationError):
                messages.error(request, _("Invalid dates."))
        elif action == "block_delete":
            _removed(request, _scoped(UnitBlock.objects, pk), request.POST.get("block"))
        elif action == "room_add":  # PMS-R1: физический номер категории («101»)
            unit = get_object_or_404(StayUnit, pk=request.POST.get("unit"))
            number = request.POST.get("number", "").strip()[:40]
            if not number:
                messages.error(request, _("Bitte eine Zimmernummer angeben."))
            elif not Room.objects.get_or_create(unit=unit, number=number)[1]:
                messages.error(request, _("Zimmer %(number)s gibt es schon.") % {"number": number})
            else:
                services.sync_room_quantity(unit)
                messages.success(request, _("Room added."))
        elif action == "room_delete":  # PMS-R1: удалить комнату + синк ёмкости
            room = get_object_or_404(
                _scoped(Room.objects, pk), pk=rate_plans_mod.parse_uuid(request.POST.get("room"))
            )
            # KA-12 E4.10a (ревью): блок удалённой комнаты стал бы блоком категории
            # и вычитал бы номер второй раз — capacity.delete_room удаляет и его.
            # Z-5 Р-5 (О-8): занятая/проданная комната не удаляется.
            try:
                capacity.delete_room(room, timezone.localdate())
            except capacity.RoomAssigned as exc:
                messages.error(
                    request,
                    _(
                        "Zimmer %(number)s ist der Buchung %(code)s zugewiesen — bitte "
                        "zuerst umbuchen."
                    )
                    % {"number": room.number, "code": exc.booking.reference_code},
                )
            except capacity.CapacityBelowSold as exc:
                messages.error(request, _capacity_msg(exc))
            else:
                messages.success(request, _("Entfernt."))
        elif action == "ical_add":  # A5b: подписка на внешний iCal-фид
            unit = get_object_or_404(StayUnit, pk=request.POST.get("unit"))
            url = request.POST.get("url", "").strip()
            if url:
                ICalSource.objects.create(
                    unit=unit,
                    label=request.POST.get("label", "").strip()[:80],
                    url=url[:500],
                )
                messages.success(request, _("Calendar source added — will sync shortly."))
            else:
                messages.error(request, _("Please enter the calendar URL."))
        elif action == "ical_delete":
            src = _scoped(ICalSource.objects, pk).filter(pk=request.POST.get("source")).first()
            if src is None:
                messages.error(request, _("Nicht gefunden."))
            else:
                # убрать заведённые им блоки вместе с источником
                UnitBlock.objects.filter(unit=src.unit, source_id_ref=str(src.pk)).delete()
                src.delete()
                messages.success(request, _("Entfernt."))
        elif action == "ical_sync":
            src = get_object_or_404(_scoped(ICalSource.objects, pk), pk=request.POST.get("source"))
            n = services.sync_ical_source(src)
            messages.success(request, _("Synced: %(n)d blocked range(s).") % {"n": n})
        if pk:
            # UX-D D4.6: обратно на вкладку формы (поле `tab`; без него — вкладка действия)
            tab = request.POST.get("tab")
            if tab not in ROOM_TABS:
                tab = ROOM_ACTION_TAB.get(action)
            return redirect(_room_page_url(pk, tab))
        # Ревью 2026-07-28: кросс-страничные постеры (баннер Lücken-Deal на
        # Belegungsplan) возвращают владельца туда, откуда он пришёл. Только
        # относительный путь — guard от open-redirect (в т.ч. protocol-relative).
        nxt = request.POST.get("next", "")
        if nxt.startswith("/") and not nxt.startswith("//"):
            return redirect(nxt)
        # Фидбэк 2026-07-28 (№2/№3): Save глобальной настройки возвращает на её
        # таб И на её ПОД-ТАБ (секцию), чтобы владелец не искал место заново.
        if action in settings_actions.ACTIONS:
            return redirect(settings_actions.home_url(action))
        return redirect("stays:units")

    # UX-D D4.5: «＋ Neue Einheit» — короткая форма шторкой; старые ссылки ?neu=1 → туда
    # (значения помощника создания едут дальше в GET).
    if not pk and request.GET.get("neu") == "1":
        params = request.GET.copy()
        params.pop("neu", None)
        query = params.urlencode()
        return redirect(reverse("stays:unit-new") + (f"?{query}" if query else ""))
    # UX-D D4.2: правила продаж переехали — старые закладки «sec=regeln» ведут туда.
    if not pk and request.GET.get("sec") == "regeln":
        return redirect(reverse("stays:price-rules") + "?tab=regeln")
    if not pk and request.GET.get("sec") == "kurtaxe":  # UX-D D4.3
        return redirect("stays:stay-settings")
    if not pk and request.GET.get("sec") == "kanaele":  # UX-D D4.4
        return redirect("stays:channels")
    # UX-D D4.5: вкладки «Einstellungen» больше нет — цены и правила на своём экране
    if not pk and request.GET.get("tab") == "einstellungen":
        return redirect("stays:price-rules")
    if pk:
        unit_qs = StayUnit.objects.prefetch_related(
            "blocks__room", "season_rates", "ical_sources", "rooms"
        )
        return _render_room_page(request, get_object_or_404(unit_qs, pk=pk))
    # UX-D D4.5: список — строки-обзор; карточка номера целиком — на его странице (D4.6)
    units = list(StayUnit.objects.prefetch_related("rooms").order_by("-is_active", "name"))
    return render(
        request,
        "stays/units.html",
        {
            "nav": "units",  # X4: номер — сущность раздела «Sortiment» (не операция дня)
            "units": units,
            "can_edit_prices": has_perm(request.user, "preise.edit"),  # Z-4 Р-7
        },
    )


def _render_room_page(request, unit):
    """UX-D D4.6: страница одного номера — вкладки рисует сервер (``?tab=``)."""
    tenant = getattr(request, "tenant", None)
    unit.ical_export_url = request.build_absolute_uri(
        reverse("storefront-stay-ical", args=[ical_token(unit)])
    )
    from apps.core import object_faq

    unit.i18n_inputs = i18n_inputs_for(unit, tenant)  # L3d
    unit.season_overlaps = _overlapping_season_ids(unit.season_rates.all())  # Z-4
    tab = request.GET.get("tab")
    return render(
        request,
        "stays/unit_page.html",
        {
            "nav": "units",  # X4: номер — сущность раздела «Sortiment»
            "u": unit,
            **_structure_ctx(request, "stay", unit),
            "active_tab": tab if tab in ROOM_TABS else ROOM_TABS[0],
            "rooms_n": len(unit.rooms.all()),
            "season_n": len(unit.season_rates.all()),
            # непонятная сумма: набранное и ошибка у поля
            "am": refused(request, f"room:{unit.pk}"),
            "se": refused(request, f"season:{unit.pk}"),
            "extra_locales": extra_locales(tenant),
            # FB-33 M2b-2b: свои вопросы FAQ номера (общий редактор форм объекта)
            **object_faq.form_ctx(unit, "stay", tenant),
            "can_edit_prices": has_perm(request.user, "preise.edit"),  # Z-4 Р-7
            "amenities": AMENITIES,  # H3 чек-лист удобств
        },
    )


def _month_bounds(raw):
    """(start, end, label) месяца из 'YYYY-MM' (или текущий при кривом вводе)."""
    today = timezone.localdate()
    try:
        y, m = (int(x) for x in (raw or "").split("-", 1))
        if not 2000 <= y <= 2100:  # Z-6: ?month=9999-12 ронял 500 на расчёте конца
            raise ValueError
        start = date(y, m, 1)
    except (TypeError, ValueError):
        start = today.replace(day=1)
    end = date(start.year + (start.month == 12), (start.month % 12) + 1, 1)
    return start, end


def _market_position(tenant):
    """CP-1 «Marktposition» (одобрено владельцем): базовые цены «ab €» отелей
    платформы в том же городе (публичные данные листингов агрегатора).
    Схлопывание: отель = min(new_price) его KIND_STAY-листингов. Показываем
    только при ≥3 отелях (включая свой); рекомендаций цены НЕ даём (только
    факт позиции — картельный риск). Нет города/агрегатор пуст → None."""
    from statistics import median

    from apps.aggregator.models import AggregatorListing

    city = (getattr(tenant, "city", "") or "").strip()
    schema = getattr(tenant, "schema_name", "")
    if not city:
        return None
    # T-8.26: тот же пул, что видит житель (без приостановленных/внутренних/демо-скрытых) —
    # иначе тестовые отели попадали бы в бенчмарк настоящего владельца.
    listings = (
        AggregatorListing.objects.public()
        .filter(
            listing_kind=AggregatorListing.KIND_STAY,
            is_demo=False,
            city__iexact=city,
            new_price__isnull=False,
        )
        .values("tenant_schema", "business_name", "new_price")
    )
    per_hotel = {}
    for row in listings:
        cur = per_hotel.get(row["tenant_schema"])
        if cur is None or row["new_price"] < cur["price"]:
            per_hotel[row["tenant_schema"]] = {
                "name": row["business_name"],
                "price": row["new_price"],
                "own": row["tenant_schema"] == schema,
            }
    hotels = sorted(per_hotel.values(), key=lambda h: h["price"])
    if len(hotels) < 3 or not any(h["own"] for h in hotels):
        return None
    prices = [h["price"] for h in hotels]
    return {
        "city": city,
        "hotels": hotels,
        "position": next(i for i, h in enumerate(hotels, start=1) if h["own"]),
        "total": len(hotels),
        "min": min(prices),
        "median": median(prices),
        "max": max(prices),
    }


@login_required
def reports(request):
    """G9: отчёт загрузки/выручки за месяц (Belegung %, ADR, RevPAR, Umsatz)."""
    from . import reports as reports_mod

    start, end = _month_bounds(request.GET.get("month"))
    data = reports_mod.occupancy_report(start, end)
    prev_m = (start - timedelta(days=1)).replace(day=1)
    nxt = end  # первое число следующего месяца
    return render(
        request,
        "stays/reports.html",
        {
            "nav": "stays-reports",
            "start": start,
            "report": data,
            "occupancy_pct": round(data["occupancy"] * 100, 1),
            "prev_month": prev_m.strftime("%Y-%m"),
            "next_month": nxt.strftime("%Y-%m"),
            "is_current": start == timezone.localdate().replace(day=1),
            # PMS-C: разрезы канал/тариф/категория + Ø длина проживания.
            "breakdowns": reports_mod.breakdowns(start, end),
            "month_param": start.strftime("%Y-%m"),
            # CP-1: позиция цены среди отелей города (None → карточка скрыта).
            "market": _market_position(getattr(request, "tenant", None)),
        },
    )


@login_required
@perm_required("kunden.export")
def reports_export_csv(request):
    """PMS-C: CSV броней месяца (utf-8-sig для Excel) — считаемые статусы,
    те же выборки, что отчёт; персональные данные — файл владельца (DSGVO)."""
    import csv

    from apps.core.csv_safe import csv_safe

    from . import reports as reports_mod

    start, end = _month_bounds(request.GET.get("month"))
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = (
        f'attachment; filename="uebernachtungen_{start.strftime("%Y-%m")}.csv"'
    )
    response.write("\ufeff")  # BOM: Excel понимает умляуты
    writer = csv.writer(response)
    writer.writerow(
        [
            "reference",
            "guest",
            "unit",
            "room",
            "arrival",
            "departure",
            "nights",
            "adults",
            "children",
            "rooms",
            "channel",
            "rate",
            "total_eur",
            "payment",
            "status",
        ]
    )
    qs = (
        reports_mod._window_bookings(start, end)
        .select_related("unit", "room", "customer")
        .order_by("arrival")
    )
    rows = 0
    for b in qs.iterator():
        rows += 1
        writer.writerow(
            [
                b.reference_code,
                csv_safe(str(b.customer)),
                csv_safe(b.unit.name),
                csv_safe(b.room.number) if b.room else "",
                b.arrival.isoformat(),
                b.departure.isoformat(),
                b.nights,
                b.adults,
                b.children,
                b.rooms,
                csv_safe(b.source_channel or "direct"),
                csv_safe((b.rate_snapshot or {}).get("name") or ""),
                f"{b.total_cents / 100:.2f}",
                b.payment_state,
                b.status,
            ]
        )
    audit_export(request, "stays", rows, month=start.strftime("%Y-%m"))
    return response


@login_required
def checkins(request):
    """G6: список цифровых Meldescheine (Online-Checkins). Read-only обзор для
    стойки — кто заполнил данные регистрации. Гейтинг — модуль stays."""
    from apps.core.pagination import paginate_queryset

    from .models import GuestRegistration

    # KA-12 E10 (L-1): раньше — 200 последних; у отеля за год больше, а хранить их год.
    page = paginate_queryset(
        GuestRegistration.objects.select_related("booking", "booking__unit")
        .filter(signed_at__isnull=False)
        .order_by("-signed_at"),
        page_raw=request.GET.get("seite"),
    )
    return render(
        request,
        "stays/checkins.html",
        {"nav": "stays", "registrations": page.items, "page": page},
    )


@login_required
def channels(request):
    """G11: каналы продаж (Booking/Airbnb/Expedia) + ручной импорт брони из канала.

    iCal-импорт занятости (A5b) живёт на странице юнитов; здесь — учёт каналов и
    нормализованный занос брони из OTA (идемпотентно). Реальный API-синк — позже."""
    from .models import Channel

    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "channel_add":
            kind = request.POST.get("kind", Channel.KIND_OTHER)
            valid = {k for k, _ in Channel.KINDS}
            Channel.objects.create(
                kind=kind if kind in valid else Channel.KIND_OTHER,
                name=request.POST.get("name", "").strip()[:120],
            )
            messages.success(request, _("Channel added."))
        elif action == "channel_toggle":
            ch = get_object_or_404(Channel, pk=request.POST.get("channel"))
            ch.is_active = not ch.is_active
            ch.save(update_fields=["is_active", "updated_at"])
        elif action == "channel_delete":
            Channel.objects.filter(pk=request.POST.get("channel")).delete()
        elif action == "import_booking":
            unit = get_object_or_404(StayUnit, pk=request.POST.get("unit"), is_active=True)
            try:
                arrival = date.fromisoformat(request.POST.get("arrival", ""))
                departure = date.fromisoformat(request.POST.get("departure", ""))
            except ValueError:
                messages.error(request, _("Invalid dates."))
                return redirect("stays:channels")
            booking = services.import_external_booking(
                kind=request.POST.get("kind", Channel.KIND_OTHER),
                unit=unit,
                arrival=arrival,
                departure=departure,
                name=request.POST.get("name", "").strip(),
                external_ref=request.POST.get("external_ref", "").strip(),
                email=request.POST.get("email", "").strip(),
                guests=_int(request.POST.get("guests", "1"), 1, 1, 50),
            )
            if booking is None:
                messages.warning(
                    request,
                    _("Conflict — dates were blocked instead. Please resolve manually."),
                )
            else:
                messages.success(request, _("Reservation imported."))
        return redirect("stays:channels")

    return render(
        request,
        "stays/channels.html",
        {
            "nav": "channel-manager",
            # UX-D D4.4: виджет бронирования и фид метапоиска — здесь, среди каналов
            "embed_url": request.build_absolute_uri(reverse("storefront-unterkunft")) + "?embed=1",
            "feed_url": request.build_absolute_uri(reverse("storefront-stay-feed")),
            "channels": list(Channel.objects.all()),
            "kinds": Channel.KINDS,
            "units": list(StayUnit.objects.filter(is_active=True).order_by("name")),
            "imported": list(
                StayBooking.objects.exclude(external_ref="")
                .select_related("unit")
                .order_by("-created_at")[:50]
            ),
        },
    )


@login_required
@require_POST
def stay_inline_edit(request):
    """Инлайн-правка номера на канве — тонкий алиас единого диспетчера (UC2-4).

    Контракт/URL прежние: JSON {pk, field, value}; семантика — декларация
    INLINE_REGISTRY["stay"]: name (плоско, кламп 120, пустым нельзя)/
    description; price_eur → центы; bump на всех ветках."""
    from apps.core.inline_edit import dispatch

    return dispatch(request, "stay")


@login_required
@require_POST
def stay_photo_edit(request):
    """Пер-слайд правка галереи номера на канве (multipart: pk, op, image_id, image).
    op ∈ {replace, add, remove}. Зеркало catalog.product_photo_edit — StayUnit.images
    тот же FileRef-список, общий диспетчер apply_gallery_op. 204; ошибка — JSON {"error"} 400 (29b)."""
    from django.core.exceptions import ValidationError
    from django.db import transaction
    from django.http import HttpResponse, HttpResponseBadRequest

    from apps.catalog.images import apply_gallery_op, photo_error

    pk = request.POST.get("pk")
    op = request.POST.get("op", "replace")
    image_id = request.POST.get("image_id", "")
    uploaded = request.FILES.get("image")
    if not pk:
        return HttpResponseBadRequest()
    try:
        # Лок строки на read-modify-write images (анти-lost-update при параллельных правках).
        with transaction.atomic():
            unit = StayUnit.objects.select_for_update().get(pk=pk)
            unit.images = apply_gallery_op(
                unit.images, op=op, image_id=image_id, uploaded=uploaded, folder="stays"
            )
            unit.save(update_fields=["images", "updated_at"])
    except StayUnit.DoesNotExist:
        return HttpResponseBadRequest()
    except (ValidationError, ValueError) as exc:
        return photo_error(exc)  # FB-33 29b: причина владельцу JSON-ом
    schema = getattr(getattr(request, "tenant", None), "schema_name", None)
    if schema:
        from apps.core.pagecache import bump_storefront_cache

        bump_storefront_cache(schema)
    return HttpResponse(status=204)


@login_required
def unit_feature(request, pk):
    """D2.4: продвижение типа размещения в агрегаторе (self-serve featured,
    generic-зеркало promotion_feature — apps.aggregator.featuring)."""
    from apps.aggregator import featuring
    from apps.aggregator.models import AggregatorListing

    unit = get_object_or_404(StayUnit, pk=pk)
    return featuring.render_feature_page(
        request,
        obj_title=unit.name,
        kind=AggregatorListing.KIND_STAY,
        source_ref=str(unit.pk),
        listable=unit.is_active,
        not_listed_hint=_(
            "Nur aktive Unterkünfte erscheinen im Verzeichnis und können "
            "beworben werden. Aktivieren Sie die Unterkunft zuerst."
        ),
        back_url=reverse("stays:units"),
        checkout_url=reverse("stays:unit-feature-checkout", args=[unit.pk]),
        nav="stays",
    )


@login_required
@require_POST
def unit_feature_checkout(request, pk):
    """D2.4: разовый Stripe-Checkout за продвижение юнита → редирект на оплату."""
    from apps.aggregator import featuring
    from apps.aggregator.models import AggregatorListing
    from apps.aggregator.tasks import sync_stay_listing

    unit = get_object_or_404(StayUnit, pk=pk)
    return featuring.start_feature_checkout(
        request,
        kind=AggregatorListing.KIND_STAY,
        source_ref=str(unit.pk),
        title=unit.name,
        listable=unit.is_active,
        not_listable_msg=_("Nur aktive Unterkünfte können beworben werden."),
        sync=sync_stay_listing,
        feature_page_url=reverse("stays:unit-feature", args=[unit.pk]),
    )


def _stay_sections(request):
    """DF-1c: секция «Документы» — только при активном модуле Finanzen.

    Стенд поймал пустую рамку: у демо Finanzen выключен, счёта нет, а рамка
    рисовалась. Скелет обещает «секции по данным» — соблюдаем.
    """
    tenant = getattr(request, "tenant", None)
    try:
        finance = bool(tenant and tenant.is_module_active("finance"))
    except Exception:  # noqa: BLE001 — гейт fail-closed
        finance = False
    return (
        ("items", "discount", "totals", "payment")
        + (("documents",) if finance else ())
        + ("thread",)
    )


# --- KA-12 Z-6 (E1.15): Kurtaxe-Meldung + Meldescheine ------------------------------


@login_required
def kurtaxe_report(request):
    """Kurtaxe за месяц для общины: таблица по броням (без имён гостей) + CSV + PDF.
    Суммы — из снимков броней (`stays.kurtaxe`). Право — «Berichte» (view_perms)."""
    from django.utils import translation

    from apps.core.documents import document_language

    from . import kurtaxe as kurtaxe_mod

    start, end = _month_bounds(request.GET.get("month"))
    report = kurtaxe_mod.month_report(start, end, tenant=getattr(request, "tenant", None))
    fmt = request.GET.get("format", "")
    if fmt == "csv":
        import csv

        from apps.core.csv_safe import csv_safe

        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = (
            f'attachment; filename="kurtaxe_{start.strftime("%Y-%m")}.csv"'
        )
        response.write("﻿")
        writer = csv.writer(response, delimiter=";")
        writer.writerow(
            [
                "reference",
                "unit",
                "arrival",
                "departure",
                "nights_in_month",
                "adult_nights",
                "child_nights",
                "free_child_nights",
                "kurtaxe_eur",
            ]
        )
        for r in report["rows"]:
            b = r.booking
            writer.writerow(
                [
                    b.reference_code,
                    csv_safe(str(b.unit)),
                    b.arrival.isoformat(),
                    b.departure.isoformat(),
                    r.nights,
                    r.adult_nights,
                    r.child_nights,
                    r.free_child_nights,
                    f"{r.kurtaxe_cents / 100:.2f}",
                ]
            )
        audit_export(request, "stays.kurtaxe", len(report["rows"]), month=start.isoformat())
        return response
    if fmt == "pdf":
        from .pdf import build_kurtaxe_pdf

        with translation.override(document_language(request)):
            pdf = build_kurtaxe_pdf(report, request.tenant)
        audit_export(request, "stays.kurtaxe_pdf", len(report["rows"]), month=start.isoformat())
        resp = HttpResponse(pdf, content_type="application/pdf")
        resp["Content-Disposition"] = f'inline; filename="Kurtaxe-{start.strftime("%Y-%m")}.pdf"'
        return resp
    prev_m = (start - timedelta(days=1)).replace(day=1)
    return render(
        request,
        "stays/kurtaxe.html",
        {
            "nav": "stays-kurtaxe",
            "report": report,
            "month_param": start.strftime("%Y-%m"),
            "prev_month": prev_m.strftime("%Y-%m"),
            "next_month": end.strftime("%Y-%m"),
        },
    )


@login_required
def meldescheine_export(request):
    """Meldescheine за месяц (CSV) — персональные данные: право «Kundendaten exportieren»
    + запись в журнал. Номер документа НЕ выгружаем (О-10: только печатный Meldeschein)."""
    import csv

    from apps.core import status_registry
    from apps.core.csv_safe import csv_safe

    from .models import GuestRegistration

    start, end = _month_bounds(request.GET.get("month"))
    regs = (
        GuestRegistration.objects.select_related("booking", "booking__unit")
        .filter(
            booking__arrival__lt=end,
            booking__departure__gt=start,
            # Минимизация данных: отменённые/неявки в выгрузку не идут.
            booking__status__in=status_registry.counted_statuses_for(
                "stay", getattr(request, "tenant", None)
            ),
        )
        .order_by("booking__arrival")
    )
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = (
        f'attachment; filename="meldescheine_{start.strftime("%Y-%m")}.csv"'
    )
    response.write("﻿")
    writer = csv.writer(response, delimiter=";")
    writer.writerow(
        [
            "reference",
            "arrival",
            "departure",
            "last_name",
            "first_name",
            "birth_date",
            "nationality",
            "street",
            "postal_code",
            "city",
            "country",
            "doc_type",
            "accompanying",
            "signed_at",
        ]
    )
    rows = 0
    for reg in regs:
        b = reg.booking
        writer.writerow(
            [
                csv_safe(v)
                for v in [
                    b.reference_code,
                    b.arrival.isoformat(),
                    b.departure.isoformat(),
                    reg.last_name,
                    reg.first_name,
                    reg.birth_date.isoformat() if reg.birth_date else "",
                    reg.nationality,
                    reg.street,
                    reg.postal_code,
                    reg.city,
                    reg.country,
                    reg.doc_type,
                    reg.accompanying,
                    reg.signed_at.isoformat() if reg.signed_at else "",
                ]
            ]
        )
        rows += 1
    audit_export(request, "stays.meldescheine", rows, month=start.isoformat())
    return response


@login_required
def meldeschein_pdf(request, pk):
    """Meldeschein брони на подпись гостя (с номером документа — только в печати)."""
    from django.utils import translation

    from apps.core.documents import document_language

    from .models import GuestRegistration
    from .pdf import build_meldeschein_pdf

    booking = get_object_or_404(StayBooking, pk=pk)
    reg = GuestRegistration.objects.filter(booking=booking).first()
    with translation.override(document_language(request)):
        pdf = build_meldeschein_pdf(booking, reg, request.tenant)
    audit_export(request, "stays.meldeschein_pdf", 1, resource_id=booking.pk)
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'inline; filename="Meldeschein-{booking.reference_code}.pdf"'
    return resp

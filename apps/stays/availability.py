"""Доступность юнитов по датам (Track E / E1).

``range_available`` — пер-ночная проверка занятости (активные брони + блоки <
quantity). Источник истины при создании — services.book_stay (вызывает эту
функцию под блокировкой строки юнита); здесь же — UI-подсказка для витрины/
кабинета (E2/E3). ``free_units`` — подбор свободных юнитов на диапазон.
"""

import calendar
from datetime import date, timedelta

from apps.core import status_registry

from .models import StayBooking, StayUnit, UnitBlock


def nights_between(arrival, departure) -> list:
    """Список дат-ночей ``[arrival, departure)`` (день выезда не входит)."""
    out, day = [], arrival
    while day < departure:
        out.append(day)
        day += timedelta(days=1)
    return out


def occupancy_rows(unit_ids, start, end) -> dict:
    """{unit_id: (брони [(заезд, выезд, номера)], блоки [(с, по)])} за ночи ``[start, end)``.

    Два запроса на любое число номеров. Отдаётся аргументом ``rows`` в `range_available`,
    `occupancy_by_day` и `pricing.gap_discount` (FB-34.90.1) — запись брони его не передаёт и
    читает свежее под блокировкой."""
    out = {uid: ([], []) for uid in unit_ids}
    if not out:
        return out
    for unit_id, s_arr, s_dep, rooms in StayBooking.objects.filter(
        unit_id__in=list(out),
        status__in=status_registry.active_statuses_for("stay"),
        arrival__lt=end,
        departure__gt=start,
    ).values_list("unit_id", "arrival", "departure", "rooms"):
        out[unit_id][0].append((s_arr, s_dep, rooms))
    for unit_id, b_start, b_end in UnitBlock.objects.filter(
        unit_id__in=list(out), start_date__lt=end, end_date__gte=start
    ).values_list("unit_id", "start_date", "end_date"):
        out[unit_id][1].append((b_start, b_end))
    return out


def range_available(unit, arrival, departure, *, exclude_pk=None, needed=1, rows=None) -> bool:
    """Есть ли на КАЖДУЮ ночь ``[arrival, departure)`` место для ``needed`` номеров.

    Считает занятость по ночам в памяти (как booking.free_slots): активные брони
    юнита (каждая занимает свои ``rooms`` номеров, G5), пересекающие диапазон, +
    блоки. Под блокировкой строки юнита (её ставит services.book_stay) это и есть
    атомарная anti-overbook-гарантия. ``needed`` — сколько номеров нужно (мульти-
    бронь): свободно, если quantity − занятость ≥ needed на каждую ночь.
    """
    nights = nights_between(arrival, departure)
    if not nights:
        return False
    if rows is not None and exclude_pk is not None:
        raise ValueError("rows already contain the excluded booking")
    if rows is not None:  # готовая занятость окна (`occupancy_rows`), без запросов
        stays, blocks = rows
    else:
        last_night = nights[-1]
        stays = StayBooking.objects.filter(
            unit=unit,
            status__in=status_registry.active_statuses_for("stay"),
            arrival__lt=departure,
            departure__gt=arrival,
        )
        if exclude_pk is not None:
            stays = stays.exclude(pk=exclude_pk)
        stays = list(stays.values_list("arrival", "departure", "rooms"))

        blocks = list(
            UnitBlock.objects.filter(
                unit=unit, start_date__lte=last_night, end_date__gte=arrival
            ).values_list("start_date", "end_date")
        )

    for night in nights:
        occupied = sum(rooms for s_arr, s_dep, rooms in stays if s_arr <= night < s_dep)
        occupied += sum(1 for b_start, b_end in blocks if b_start <= night <= b_end)
        if occupied + needed > unit.quantity:
            return False
    return True


def overbooked_nights(unit, arrival, departure) -> list:
    """KA-H6: ночи ``[arrival, departure)``, где занято больше, чем есть номеров
    (брони × rooms + блокировки) — та же формула, что range_available."""
    from apps.core import status_registry

    from .models import StayBooking, UnitBlock

    nights = nights_between(arrival, departure)
    if not nights:
        return []
    last_night = nights[-1]
    stays = list(
        StayBooking.objects.filter(
            unit=unit,
            status__in=status_registry.active_statuses_for("stay"),
            arrival__lt=departure,
            departure__gt=arrival,
        ).values_list("arrival", "departure", "rooms")
    )
    blocks = list(
        UnitBlock.objects.filter(
            unit=unit, start_date__lte=last_night, end_date__gte=arrival
        ).values_list("start_date", "end_date")
    )
    out = []
    for night in nights:
        occupied = sum(rooms for s_arr, s_dep, rooms in stays if s_arr <= night < s_dep)
        occupied += sum(1 for b_start, b_end in blocks if b_start <= night <= b_end)
        if occupied > unit.quantity:
            out.append(night)
    return out


def free_by_night(unit, start, end, rows) -> dict:
    """{ночь: сколько номеров категории свободно} за ``[start, end)`` (`rows` — `occupancy_rows`)."""
    stays, blocks = rows
    free = dict.fromkeys(nights_between(start, end), unit.quantity)
    for s_arr, s_dep, rooms in stays:
        for night in nights_between(max(s_arr, start), min(s_dep, end)):
            free[night] -= rooms
    for b_start, b_end in blocks:  # конец блокировки — включительно
        for night in nights_between(max(b_start, start), min(b_end + timedelta(days=1), end)):
            free[night] -= 1
    return {night: max(0, n) for night, n in free.items()}


def free_rooms(unit, arrival, departure, rows) -> int:
    """Сколько номеров категории свободно КАЖДУЮ ночь диапазона."""
    return min(free_by_night(unit, arrival, departure, rows).values(), default=0)


def occupancy_by_day(unit, arrival, departure, *, rows=None) -> dict:
    """PMS-D: занятость ночей ``[arrival, departure)`` юнита в процентах (0..100).

    Та же семантика подсчёта, что range_available: активные брони × rooms +
    блокировки (блок выводит номер из продажи → дефицит честно растёт)."""
    nights = nights_between(arrival, departure)
    if not nights:
        return {}
    if rows is not None:
        stays, blocks = rows
    else:
        stays = list(
            StayBooking.objects.filter(
                unit=unit,
                status__in=status_registry.active_statuses_for("stay"),
                arrival__lt=departure,
                departure__gt=arrival,
            ).values_list("arrival", "departure", "rooms")
        )
        blocks = list(
            UnitBlock.objects.filter(
                unit=unit, start_date__lte=nights[-1], end_date__gte=arrival
            ).values_list("start_date", "end_date")
        )
    quantity = max(1, unit.quantity)
    out = {}
    for night in nights:
        occupied = sum(rooms for s_arr, s_dep, rooms in stays if s_arr <= night < s_dep)
        occupied += sum(1 for b_start, b_end in blocks if b_start <= night <= b_end)
        out[night] = min(100, round(occupied * 100 / quantity))
    return out


def free_units(arrival, departure, *, guests=1) -> list:
    """Активные юниты, свободные на весь диапазон и вмещающие ``guests`` гостей."""
    nights = (departure - arrival).days
    return [
        unit
        for unit in StayUnit.objects.filter(is_active=True, max_guests__gte=guests)
        if nights >= unit.min_nights and range_available(unit, arrival, departure)
    ]


def booking_bars(units, start_day, num_days, bookings, blocks):
    """Батч C (Belegungsplan, концепт 2026-07-27): render-ready плашки броней и
    блокировок по юнитам для tape-chart-сетки кабинета.

    Возвращает {unit_id: [lane, …]}, lane = список элементов слева направо:
      {"gap": N}                      — N пустых ячеек;
      {"seg": {...}, "span": N, ...}  — плашка на N ячеек:
         kind booking|block · obj · clip_left/clip_right (диапазон выходит за
         окно — на плашке рисуем ‹/›).

    Брони одного юнита могут пересекаться (quantity>1) → раскладываем жадно по
    «дорожкам» (первая, чей последний сегмент кончился к началу нового). Ночь
    выезда свободна (departure эксклюзивен); у UnitBlock end_date ВКЛЮЧИТЕЛЕН —
    конвертируем в эксклюзивный конец здесь, чтобы шаблон жил в одной системе.
    """
    window_end = start_day + timedelta(days=num_days)
    segs_by_unit = {u.id: [] for u in units}

    def _add(unit_id, kind, obj, seg_start, seg_end_excl):
        if unit_id not in segs_by_unit:
            return
        clip_start = max(seg_start, start_day)
        clip_end = min(seg_end_excl, window_end)
        if clip_end <= clip_start:
            return
        segs_by_unit[unit_id].append(
            {
                "kind": kind,
                "obj": obj,
                "offset": (clip_start - start_day).days,
                "span": (clip_end - clip_start).days,
                "clip_left": seg_start < start_day,
                "clip_right": seg_end_excl > window_end,
            }
        )

    for b in bookings:
        _add(b.unit_id, "booking", b, b.arrival, b.departure)
    for blk in blocks:
        _add(blk.unit_id, "block", blk, blk.start_date, blk.end_date + timedelta(days=1))

    bars = {}
    for unit_id, segs in segs_by_unit.items():
        bars[unit_id] = _pack_lanes(segs, num_days)
    return bars


def _pack_lanes(segs, num_days):
    """Жадная укладка сегментов по «дорожкам» + заполнение gap'ов (общая часть
    booking_bars и room_lane_rows)."""
    segs = sorted(segs, key=lambda s: (s["offset"], -s["span"]))
    lanes = []  # [(next_free_offset, [seg, …]), …]
    for seg in segs:
        for lane in lanes:
            if lane[0] <= seg["offset"]:
                lane[1].append(seg)
                lane[0] = seg["offset"] + seg["span"]
                break
        else:
            lanes.append([seg["offset"] + seg["span"], [seg]])
    rows = []
    for _end, lane_segs in lanes:
        cells, cursor = [], 0
        for seg in lane_segs:
            if seg["offset"] > cursor:
                cells.append({"gap": seg["offset"] - cursor})
            cells.append(seg)
            cursor = seg["offset"] + seg["span"]
        if cursor < num_days:
            cells.append({"gap": num_days - cursor})
        rows.append(cells)
    return rows


def _clipped_seg(kind, obj, seg_start, seg_end_excl, start_day, window_end):
    """Сегмент, обрезанный окном (None — целиком вне окна)."""
    clip_start = max(seg_start, start_day)
    clip_end = min(seg_end_excl, window_end)
    if clip_end <= clip_start:
        return None
    return {
        "kind": kind,
        "obj": obj,
        "offset": (clip_start - start_day).days,
        "span": (clip_end - clip_start).days,
        "clip_left": seg_start < start_day,
        "clip_right": seg_end_excl > window_end,
    }


def room_lane_rows(unit, rooms, start_day, num_days, bookings, blocks):
    """PMS-R3: render-ready строки дорожек юнита С КОМНАТАМИ — по строке на
    каждую комнату (назначенные брони; пустая комната = пустая строка) +
    безымянные дорожки «ohne Zimmer» (неназначенные брони + блокировки юнита).

    Возвращает [{"label": "101"|"", "room_id": pk|None, "cells": [...]}] —
    ячейки в той же системе, что booking_bars (gap/seg)."""
    window_end = start_day + timedelta(days=num_days)
    room_ids = {r.id for r in rooms}

    def _extra_ids(b):
        # KA-12 E4.10b: доп. номера (prefetch extra_rooms у вызывающего — без N+1).
        return {r.id for r in b.extra_rooms.all()} if getattr(b, "pk", None) else set()

    out = []
    for room in rooms:
        segs = [
            s
            for b in bookings
            if b.unit_id == unit.id and (b.room_id == room.id or room.id in _extra_ids(b))
            if (s := _clipped_seg("booking", b, b.arrival, b.departure, start_day, window_end))
        ]
        # KA-12 E4.10a: блок комнаты (ремонт) — в её полосе, не в «ohne Zimmer».
        segs += [
            s
            for blk in blocks
            if blk.unit_id == unit.id and getattr(blk, "room_id", None) == room.id
            if (
                s := _clipped_seg(
                    "block",
                    blk,
                    blk.start_date,
                    blk.end_date + timedelta(days=1),
                    start_day,
                    window_end,
                )
            )
        ]
        packed = _pack_lanes(segs, num_days) or [[{"gap": num_days}]]
        for cells in packed:
            out.append(
                {
                    "label": room.number,
                    "room_id": room.id,
                    "hk": room.housekeeping,  # PMS-R4: 🧹-бейдж на строке
                    "cells": cells,
                }
            )
    # KA-12 E4.7b: бронь на N номеров занимает N полос — назначенная комната несёт
    # одну, остальные N−1 (или все N без назначения) стоят в «ohne Zimmer» с
    # пометкой «Zimmer offen» (назначение N комнат — в E4.10).
    free_segs = []
    for b in bookings:
        if b.unit_id != unit.id:
            continue
        seg = _clipped_seg("booking", b, b.arrival, b.departure, start_day, window_end)
        if seg is None:
            continue
        rooms_n = max(1, getattr(b, "rooms", 1) or 1)
        n_assigned = int(b.room_id in room_ids) + len(_extra_ids(b) & room_ids)
        copies = max(0, rooms_n - n_assigned)
        for i in range(copies):
            free_segs.append({**seg, "open_room": bool(n_assigned) or i > 0})
    free_segs += [
        s
        for blk in blocks
        if blk.unit_id == unit.id and getattr(blk, "room_id", None) not in room_ids
        if (
            s := _clipped_seg(
                "block",
                blk,
                blk.start_date,
                blk.end_date + timedelta(days=1),
                start_day,
                window_end,
            )
        )
    ]
    for cells in _pack_lanes(free_segs, num_days):
        out.append({"label": "", "room_id": None, "cells": cells})
    return out


def next_free_range(nights, *, guests=1, from_day=None, max_days=60):
    """R3 «Nächste freie Nacht»: ближайший диапазон из ``nights`` ночей (начиная с
    ``from_day``, вкл.), где есть свободный юнит на ``guests`` гостей. Возвращает
    ``(arrival, departure)`` или ``None`` (нет в горизонте). Перехват уходящего
    гостя: искомые даты заняты → предлагаем ближайшие свободные."""
    from django.utils import timezone

    nights = max(1, int(nights or 1))
    start = from_day or timezone.localdate()
    for i in range(max_days + 1):
        arrival = start + timedelta(days=i)
        departure = arrival + timedelta(days=nights)
        # KA-12 Z-2: подсказка ведёт гостя на витрину — диапазон обязан проходить
        # её правила продаж (стоп-продажа/ограничения дня, G12), иначе ссылка
        # «nächste freie» заканчивалась бы отказом.
        from . import restrictions

        if any(
            not restrictions.violation(u, arrival, departure)
            for u in free_units(arrival, departure, guests=guests)
        ):
            return (arrival, departure)
    return None


def occupancy_grid(units, start_day, num_days):
    """Календарь загрузки для кабинета (E2): ``(days, rows)``.

    ``days`` — список дат окна; ``rows`` — список ``(unit, cells)``, где cell =
    ``{day, free, blocked}`` (free = quantity − занятость ночи, blocked — есть
    блокировка). Два запроса на окно (брони + блоки всех юнитов), занятость в памяти.
    """
    end_day = start_day + timedelta(days=num_days)
    days = [start_day + timedelta(days=i) for i in range(num_days)]
    units = list(units)
    # KA-12 Z-3: два запроса на всё окно (брони + блоки по unit__in), не по паре
    # на юнит — сетка цен и Belegungsplan не растут запросами с числом категорий.
    taken = occupancy_rows([u.pk for u in units], start_day, end_day)
    rows = []
    for unit in units:
        stays, blocks = taken[unit.pk]
        cells = []
        for day in days:
            occupied = sum(rooms for s_arr, s_dep, rooms in stays if s_arr <= day < s_dep)
            blocked = any(b_start <= day <= b_end for b_start, b_end in blocks)
            occupied += sum(1 for b_start, b_end in blocks if b_start <= day <= b_end)
            cells.append({"day": day, "free": max(0, unit.quantity - occupied), "blocked": blocked})
        rows.append((unit, cells))
    return days, rows


def month_availability(unit, year, month, *, today=None) -> list[dict]:
    """Доступность номера на КАЛЕНДАРНЫЙ месяц для витрины (визуальный календарь, C1).

    Список по дням месяца: ``{date, in_past, free, is_free}``. ``free`` = quantity −
    занятость ночи (активные брони × rooms + блоки), как в ``occupancy_grid`` (один
    проход по броням/блокам — переиспользуем его). ``is_free`` — свободно И не в
    прошлом (день нельзя выбрать как заезд, если он прошёл). ``today`` — «сегодня»
    (по умолчанию ``timezone.localdate()``; считаем через локаль, как RV3).
    """
    from django.utils import timezone

    if today is None:
        today = timezone.localdate()
    first = date(year, month, 1)
    days_in_month = calendar.monthrange(year, month)[1]
    _days, rows = occupancy_grid([unit], first, days_in_month)
    _u, cells = rows[0]
    # KA-12 Z-2: стоп-продажа витрины — день не предлагаем к выбору (иначе гость
    # выбрал бы свободный в календаре день и получил отказ при бронировании).
    from .pricing import night_rates_for

    stopped = {
        day
        for day, nr in night_rates_for(unit, first, first + timedelta(days=days_in_month)).items()
        if nr.stop_sell
    }
    out = []
    for cell in cells:
        in_past = cell["day"] < today
        out.append(
            {
                "date": cell["day"],
                "in_past": in_past,
                "free": cell["free"],
                "is_free": cell["free"] > 0 and not in_past and cell["day"] not in stopped,
            }
        )
    return out

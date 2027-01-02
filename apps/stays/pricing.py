"""Цена за ночь с учётом сезонных/выходных тарифов (A5a) и тарифа-плана (H1).

Приоритет посуточной базы: SeasonRate (диапазон дат) → выходная цена (Fr/Sa, если
задана) → базовая цена юнита. Поверх базы — модификатор RatePlan (процент + надбавка
за ночь). quote_total суммирует по ночам [arrival, departure).
"""

from datetime import timedelta

from django.utils.translation import gettext_lazy as _

from .availability import nights_between

WEEKEND_WEEKDAYS = (4, 5)  # ночь пятницы и субботы (Mo=0 … So=6)


def night_rates_for(unit, arrival, departure) -> dict:
    """KA-12 Z-2: {day: NightRate} окна [arrival, departure] — один запрос на окно.

    Кэш на экземпляре юнита (одна цена считается многими вызовами: тарифы,
    авто-скидка, снимок). Окно включает день выезда — ограничение «no_checkout»."""
    if not getattr(unit, "pk", None):
        return {}
    cache = unit.__dict__.setdefault("_night_rates_cache", {})
    key = (arrival, departure)
    if key not in cache:
        from .models import NightRate

        cache[key] = {
            nr.day: nr
            for nr in NightRate.objects.filter(
                unit_id=unit.pk, day__gte=arrival, day__lte=departure
            )
        }
    return cache[key]


def night_rates_window(unit_ids, start, end) -> dict:
    """KA-12 Z-3: {unit_id: {day: NightRate}} окна [start, end] для НЕСКОЛЬКИХ
    категорий — один запрос (сетка цен, массовая правка). Чтение NightRate живёт
    здесь и в ``restrictions`` (замок: не размазывать по модулям)."""
    from .models import NightRate

    out = {uid: {} for uid in unit_ids}
    if not out:
        return out
    for nr in NightRate.objects.filter(unit_id__in=list(out), day__gte=start, day__lte=end):
        out.setdefault(nr.unit_id, {})[nr.day] = nr
    return out


def price_source_mark(unit, day, seasons, night) -> str:
    """Источник цены ночи (без тарифа) тем же правилом, что ``night_snapshot``:
    "@night" / имя сезона или "@season" / "@weekend" / "" (база)."""
    if night is not None and night.price_cents is not None:
        return "@night"
    for rate in seasons:
        if rate.start_date <= day <= rate.end_date:
            return rate.label or "@season"
    if day.weekday() in WEEKEND_WEEKDAYS and unit.weekend_price_cents:
        return "@weekend"
    return ""


def source_label(mark) -> str:
    """Подпись источника цены для кабинета (переведённая)."""
    return _snapshot_label(mark)


def forget_night_rates(unit) -> None:
    """Сбросить кэш окон NightRate на экземпляре — писатель NightRate (Z-3) обязан
    звать после записи, если дальше считает цену на том же экземпляре юнита."""
    unit.__dict__.pop("_night_rates_cache", None)


def prime_night_rates(unit, arrival, departure, window) -> None:
    """Положить готовые цены дней (`night_rates_window`) в кэш окна, который читают
    `night_rates_for` и `restrictions.violation`."""
    cache = unit.__dict__.setdefault("_night_rates_cache", {})
    cache[(arrival, departure)] = {
        day: nr for day, nr in window.items() if arrival <= day <= departure
    }


def nightly_price_cents(unit, day, seasons=None, night_rates=None) -> int:
    """Цена ночи: NightRate (Z-2) → SeasonRate → выходные → база. ``night_rates`` —
    готовый словарь окна ({day: NightRate}); None — без поночного слоя."""
    night = (night_rates or {}).get(day)
    if night is not None and night.price_cents is not None:
        return night.price_cents
    seasons = unit.season_rates.all() if seasons is None else seasons
    for rate in seasons:
        if rate.start_date <= day <= rate.end_date:
            return rate.price_cents
    if day.weekday() in WEEKEND_WEEKDAYS and unit.weekend_price_cents:
        return unit.weekend_price_cents
    return unit.price_cents


def price_breakdown(
    unit, arrival, departure, rate_plan=None, *, occupancy_by_day=None, occupancy_rules=None
) -> list[dict]:
    """Фидбэк владельца 2026-07-30: прозрачная разбивка цены ПО НОЧАМ.

    Возвращает [{date, cents, label}] — label = имя сезона («Hochsaison»),
    «Wochenende» для выходной цены или "" для базовой. Сумма строк равна
    `quote_total_cents` с теми же аргументами (замок в тестах) — то есть это
    именно объяснение итога, а не второй расчёт. KA-12 Z-1: строится поверх
    `night_snapshot` — одна логика «сезон → выходные → тариф → occupancy».
    """
    return _rows(
        night_snapshot(
            unit,
            arrival,
            departure,
            rate_plan,
            occupancy_by_day=occupancy_by_day,
            occupancy_rules=occupancy_rules,
        )
    )


def _rows(snapshot, multiplier: int = 1) -> list[dict]:
    from datetime import date as _date

    rows = []
    for item in snapshot:
        cents = int(item[1]) * multiplier
        label = _snapshot_label(item[2] if len(item) > 2 else "")
        rows.append(
            {
                "date": _date.fromisoformat(item[0]),
                "cents": cents,
                "eur": cents / 100,
                "label": label,
            }
        )
    return rows


def night_snapshot(
    unit, arrival, departure, rate_plan=None, *, occupancy_by_day=None, occupancy_rules=None
) -> list[list]:
    """KA-12 Z-1: снимок цен ночей для `StayBooking.night_prices` — те же цены, что
    `price_breakdown`/`quote_total_cents` (сумма равна), на один номер. Метка — НЕ
    переведённый текст (язык запроса гостя != язык кабинета): имя сезона владельца,
    маркер «@season»/«@weekend» или ""."""
    seasons = list(unit.season_rates.all())
    nights = night_rates_for(unit, arrival, departure)
    rows = []
    for day in nights_between(arrival, departure):
        mark = ""
        night = nights.get(day)
        for rate in seasons if night is None or night.price_cents is None else ():
            if rate.start_date <= day <= rate.end_date:
                mark = rate.label or "@season"
                break
        else:
            if night is not None and night.price_cents is not None:
                mark = "@night"
            elif day.weekday() in WEEKEND_WEEKDAYS and unit.weekend_price_cents:
                mark = "@weekend"
        cents = night_cents(
            unit,
            day,
            seasons,
            nights,
            rate_plan,
            occupancy_by_day=occupancy_by_day,
            occupancy_rules=occupancy_rules,
        )
        rows.append([day.isoformat(), cents, mark])
    return rows


def _snapshot_label(mark) -> str:
    if mark == "@season":
        return _("Saisonpreis")
    if mark == "@weekend":
        return _("Wochenende")
    if mark == "@night":
        return _("Tagespreis")
    return mark or ""


def booking_breakdown(booking) -> list[dict]:
    """Разбивка цены брони по ночам: снимок брони × число номеров (сумма строк =
    проживание до авто-скидки, как в итоге); легаси-бронь без снимка — прайс
    сегодняшнего дня (прежнее поведение)."""
    rooms = max(1, booking.rooms or 1)
    if booking.night_prices:
        return _rows(booking.night_prices, rooms)
    if not booking.unit_id:
        return []
    return _rows(
        night_snapshot(booking.unit, booking.arrival, booking.departure, booking.rate_plan),
        rooms,
    )


def shift_snapshot(snapshot, arrival, departure) -> list[list]:
    """Перенос без пересчёта (E4.7a): те же цены ночей на новые даты; при другом
    числе ночей — средняя согласованная цена ночи (как масштабирует итог)."""
    nights = (departure - arrival).days
    if not snapshot or nights <= 0:
        return []
    days = [arrival + timedelta(days=i) for i in range(nights)]
    if len(snapshot) == nights:
        return [
            [d.isoformat(), int(row[1]), row[2] if len(row) > 2 else ""]
            for d, row in zip(days, snapshot, strict=True)
        ]
    avg = round(sum(int(row[1]) for row in snapshot) / len(snapshot))
    return [[d.isoformat(), avg, ""] for d in days]


def apply_rate_plan(base_cents, rate_plan) -> int:
    """Наложить тариф (H1) на посуточную базу: процент, затем надбавка за ночь.
    ``rate_plan`` — RatePlan или duck-объект с ``percent_adjust``/``surcharge_cents``
    (снимок при переносе); None → база без изменений. Не уходит ниже нуля."""
    if rate_plan is None:
        return base_cents
    percent = getattr(rate_plan, "percent_adjust", 0) or 0
    surcharge = getattr(rate_plan, "surcharge_cents", 0) or 0
    adjusted = round(base_cents * (100 + percent) / 100) + surcharge
    return max(0, adjusted)


def occupancy_adjust(cents, occupancy_pct, rules) -> int:
    """PMS-D: ±Y % к цене ночи по правилу с МАКСИМАЛЬНЫМ подходящим порогом.

    rules — из StaySettings.clean_occupancy_rules(); occupancy_pct 0..100
    (None → без изменений). Правила не суммируются (предсказуемо, паттерн G4)."""
    if occupancy_pct is None:
        return cents
    best = None
    for rule in rules:
        if occupancy_pct >= rule["occupancy"] and (
            best is None or rule["occupancy"] > best["occupancy"]
        ):
            best = rule
    if best is None:
        return cents
    return max(0, round(cents * (100 + best["percent"]) / 100))


def night_cents(
    unit, day, seasons, night_rates, rate_plan=None, *, occupancy_by_day=None, occupancy_rules=None
) -> int:
    """Цена одной ночи целиком: день/сезон/выходные → тариф → спрос."""
    cents = apply_rate_plan(nightly_price_cents(unit, day, seasons, night_rates), rate_plan)
    if occupancy_rules and occupancy_by_day is not None:
        cents = occupancy_adjust(cents, occupancy_by_day.get(day), occupancy_rules)
    return cents


def quote_total_cents(
    unit, arrival, departure, rate_plan=None, *, occupancy_by_day=None, occupancy_rules=None
) -> int:
    """Итог за диапазон с учётом сезон/выходных тарифов и тарифа-плана (сумма по ночам).

    PMS-D: occupancy_by_day ({date: 0..100}) + occupancy_rules включают ручную
    динамическую цену ПО НОЧАМ; оба None/пусто — итог байт-в-байт прежний
    (все существующие вызовы не меняются; включает только витрина stays)."""
    seasons = list(unit.season_rates.all())
    nights = night_rates_for(unit, arrival, departure)
    return sum(
        night_cents(
            unit,
            day,
            seasons,
            nights,
            rate_plan,
            occupancy_by_day=occupancy_by_day,
            occupancy_rules=occupancy_rules,
        )
        for day in nights_between(arrival, departure)
    )


def gap_discount(
    unit, arrival, departure, settings, today=None, *, occ_rows=None
) -> tuple[int, str]:
    """Lücken-Deal (план gap-deal-plan-2026-07-28): (percent, label) | (0, "").

    Промежуток = свободный отрезок ночей (free > 0 в семантике
    range_available), зажатый ПОЛНОСТЬЮ занятыми/блокированными ночами с
    обеих сторон, длиной ≤ gap_max_nights; диапазон гостя должен лежать в нём
    целиком. Передний край «сегодня» границей НЕ считается (иначе всё близкое
    дисконтилось бы)."""
    from datetime import timedelta

    # Фидбэк 2026-07-30: настройка номера перебивает глобальную (0 = наследовать).
    unit_max = int(getattr(unit, "gap_max_nights", 0) or 0)
    max_nights = unit_max or int(getattr(settings, "gap_max_nights", 0) or 0)
    if max_nights <= 0:
        return 0, ""
    nights = (departure - arrival).days
    if nights <= 0 or nights > max_nights:
        return 0, ""
    if today is None:
        from django.utils import timezone

        today = timezone.localdate()
    from . import availability

    scan_lo = arrival - timedelta(days=max_nights)
    scan_hi = departure + timedelta(days=max_nights)
    occ = availability.occupancy_by_day(unit, scan_lo, scan_hi, rows=occ_rows)

    def _free(day) -> bool:
        return occ.get(day, 0) < 100

    for day in (arrival + timedelta(days=i) for i in range(nights)):
        if not _free(day):  # запрошенные ночи должны быть свободны
            return 0, ""
    lo = arrival
    while lo > scan_lo and _free(lo - timedelta(days=1)):
        lo -= timedelta(days=1)
    hi = departure
    while hi < scan_hi and _free(hi):
        hi += timedelta(days=1)
    bounded_left = lo > scan_lo and not _free(lo - timedelta(days=1))
    bounded_right = hi < scan_hi and not _free(hi)
    if not (bounded_left and bounded_right):
        return 0, ""
    if lo <= today:  # отрезок упирается в «сегодня» — не люка между бронями
        return 0, ""
    if (hi - lo).days > max_nights:
        return 0, ""
    unit_pct = int(getattr(unit, "gap_discount_percent", 0) or 0)
    percent = max(1, min(unit_pct or int(getattr(settings, "gap_discount_percent", 0) or 0), 70))
    return percent, _("Lücken-Deal −%(pct)s%%") % {"pct": percent}


def label_locale() -> str:
    """Язык бизнеса для подписи скидки. Внутри ``StaySettings.memo()`` (расчёт «ab»
    каталога города по десяткам заездов) — один запрос к тенанту на весь расчёт."""
    from apps.notifications.services import tenant_locale

    from .models import _SETTINGS_MEMO

    memo = _SETTINGS_MEMO.get()
    if memo is None:
        return tenant_locale()
    if "locale" not in memo:
        memo["locale"] = tenant_locale()
    return memo["locale"]


def auto_discount(
    lodging_cents,
    nights,
    arrival,
    today=None,
    settings=None,
    *,
    unit=None,
    departure=None,
    extra=None,
    occ_rows=None,
) -> tuple[int, str]:
    """G4: авто-скидка на проживание (LOS / Frühbucher / Last-Minute), много правил.

    Возвращает (discount_cents, label). Из всех подходящих правил берём максимальный
    процент (предсказуемо, не суммируем). Считается от ``lodging_cents`` (проживание
    без Extras/Kurtaxe). ``arrival`` + ``today`` дают срок до заезда. Промокод (H4a)
    применяется отдельно, поверх этой скидки.

    Lücken-Deal: при переданных ``unit``+``departure`` скидка короткого
    промежутка между бронями участвует обычным кандидатом (без них — поведение
    байт-в-байт прежнее)."""
    if settings is None:
        from .models import StaySettings

        settings = StaySettings.load()
    if today is None:
        from django.utils import timezone

        today = timezone.localdate()
    from .models import StaySettings

    lead = (arrival - today).days  # дней до заезда
    candidates = []  # (percent, label)
    # I18N-13: подпись уходит в БД (`StayBooking.auto_discount_label`) и потом
    # видна и гостю, и владельцу — берём язык БИЗНЕСА, а не того, кто нажал
    # кнопку (иначе одна и та же бронь получала бы разный текст).
    from django.utils import translation

    with translation.override(label_locale()):
        for rule in settings.clean_auto_rules():
            kind, threshold, percent = rule["kind"], rule["threshold"], rule["percent"]
            if kind == StaySettings.KIND_LOS and nights >= threshold:
                candidates.append(
                    (percent, _("−%(pct)s%% ab %(n)s Nächten") % {"pct": percent, "n": threshold})
                )
            elif kind == StaySettings.KIND_EARLY and lead >= threshold:
                candidates.append((percent, _("Frühbucher −%(pct)s%%") % {"pct": percent}))
            elif kind == StaySettings.KIND_LAST and 0 <= lead <= threshold:
                candidates.append((percent, _("Last-Minute −%(pct)s%%") % {"pct": percent}))
        if unit is not None and departure is not None:
            gap_percent, gap_label = gap_discount(
                unit, arrival, departure, settings, today=today, occ_rows=occ_rows
            )
            if gap_percent:
                candidates.append((gap_percent, gap_label))
    # P4 «ценовой слой»: акция на номер — обычный кандидат (не суммируем, max).
    for percent, label in extra or ():
        if percent:
            candidates.append((percent, label))
    if not candidates:
        return 0, ""
    percent, label = max(candidates, key=lambda c: c[0])
    return round(max(0, lodging_cents) * percent / 100), label


def prepayment_cents(total_cents, rate_plan) -> int:
    """G7: сумма онлайн-предоплаты по тарифу (% от итога). 0 — тариф без предоплаты."""
    pct = (getattr(rate_plan, "prepayment_percent", 0) or 0) if rate_plan is not None else 0
    return round(max(0, total_cents) * pct / 100) if pct > 0 else 0


def kurtaxe_total_cents(adults, nights, settings=None, children=0) -> int:
    """Kurtaxe за бронь (H9): adults × ночи × ставка. Дети бесплатно по умолчанию;
    KA-12 Z-6: при ``kurtaxe_children_free=False`` — дети × ночи × ставка детей.
    settings — StaySettings (грузим, если не передан); 0/выключено → 0."""
    if settings is None:
        from .models import StaySettings

        settings = StaySettings.load()
    rate = getattr(settings, "kurtaxe_cents", 0) or 0
    nights = max(0, int(nights))
    total = max(0, int(adults)) * nights * rate
    if not getattr(settings, "kurtaxe_children_free", True):
        child_rate = getattr(settings, "kurtaxe_child_cents", 0) or 0
        total += max(0, int(children or 0)) * nights * child_rate
    return total


def occupancy_kwargs(unit, von, bis, *, occ_rows=None) -> dict:
    """PMS-D: kwargs динамической цены для quote_total_cents.

    {} пока правила не заведены (цена байт-в-байт прежняя); включает ТОЛЬКО
    витрина и каталог города — стойка/reprice кабинета остаются на базовой цене
    (план pms-d-occupancy-pricing-plan-2026-07-28)."""
    from . import availability
    from .models import StaySettings

    rules = StaySettings.load().clean_occupancy_rules()
    if not rules:
        return {}
    return {
        "occupancy_rules": rules,
        "occupancy_by_day": availability.occupancy_by_day(unit, von, bis, rows=occ_rows),
    }


def from_price_cents(unit, von, bis, rate_plans) -> int:
    """Минимальная цена за диапазон (H2): дешевейший тариф, иначе база (H1).
    G4: применяем авто-скидку (LOS/Frühbucher/Last-Minute), чтобы «ab … €» в поиске
    отражала реальную к оплате цену проживания. Зовёт
    только «ab … / Nacht» каталога города без дат (from_price); сумма на даты — `offers`."""
    occ = occupancy_kwargs(unit, von, bis)  # PMS-D: честная «ab …» при спросе
    if rate_plans:
        room = min(quote_total_cents(unit, von, bis, rate_plan=rp, **occ) for rp in rate_plans)
    else:
        room = quote_total_cents(unit, von, bis, **occ)
    # P6 «ценовой слой»: акция на номер участвует и в «ab …» поиска/листинга —
    # тот же кандидат, что спишет book_stay.
    from apps.promotions.price_layer import stay_promo as _stay_promo

    promo_hit = _stay_promo(unit, von)
    auto_cents, _label = auto_discount(
        room,
        (bis - von).days,
        von,
        unit=unit,
        departure=bis,
        extra=[(promo_hit[1], promo_hit[2])] if promo_hit else None,
    )
    return room - auto_cents

"""Свободные слоты ресурса на день (Track D / D3b).

Сетка из недельных правил (AvailabilityRule: окно + шаг), минус исключения
(ClosedDate), минус заполненные интервалы (активные брони >= capacity), минус
прошедшее время на сегодня. Источник истины при создании — services.book
(атомарная проверка); слоты здесь — UI-подсказка, гонку закрывает сервис.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from django.db import connection
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import MAX_BUFFER_MINUTES, AvailabilityRule, Booking, ClosedDate, Service

# Общий горизонт записи на витрине (услуга может задать свой `max_days_ahead`).
DEFAULT_HORIZON_DAYS = 30
# Скан «ближайшего свободного» не дальше этого (каждый день = запросы по пулу).
NEXT_FREE_SCAN_DAYS = 60

#: KA-12 E4.1b: шаг сетки, когда окно взято из часов работы бизнеса (у ресурса нет правил).
HOURS_FALLBACK_STEP = 30


def _business_hours(tenant=None) -> dict:
    from apps.tenants import openinghours

    tenant = tenant if tenant is not None else getattr(connection, "tenant", None)
    if tenant is not None and not hasattr(tenant, "opening_hours_structured"):
        # schema_context в Celery/команде даёт FakeTenant без часов — дочитать настоящий.
        from apps.tenants.models import Tenant

        tenant = Tenant.objects.filter(schema_name=connection.schema_name).first()
    return openinghours.normalize(getattr(tenant, "opening_hours_structured", None))


def day_windows(resource, day, tenant=None) -> list:
    """[(start_time, end_time, slot_minutes)] рабочих окон ресурса в день.

    О-4: правила ресурса сильнее; ресурс БЕЗ единого правила работает в часы бизнеса
    (раньше — ни одного слота, и витрина молча писала «keine freien Termine»)."""
    rules = list(resource.rules.all())
    return _windows(rules, day, None if rules else _business_hours(tenant))


def _windows(rules, day, hours) -> list:
    """Окна дня из уже прочитанных правил ресурса, без них — из часов бизнеса `hours`."""
    from apps.tenants import openinghours

    if rules:
        return [
            (r.start_time, r.end_time, r.slot_minutes) for r in rules if r.weekday == day.weekday()
        ]
    rng = (hours or {}).get(str(day.weekday()))
    if not rng:
        return []
    start, end = openinghours._parse_hhmm(rng[0]), openinghours._parse_hhmm(rng[1])
    return [(start, end, HOURS_FALLBACK_STEP)]


def within_hours(resource, start, end, tenant=None) -> bool:
    """Лежит ли [start, end] в рабочем окне ресурса (E4.3). Ни правил, ни часов — не
    знаем, значит не мешаем (True)."""
    if not resource.rules.exists() and not _business_hours(tenant):
        return True
    local_start, local_end = timezone.localtime(start), timezone.localtime(end)
    if local_start.date() != local_end.date():
        return False
    return any(
        w_start <= local_start.time() and local_end.time() <= w_end
        for w_start, w_end, _step in day_windows(resource, local_start.date(), tenant)
    )


def is_closed(resource, day) -> bool:
    from .occupancy import scope_ids

    # GA-5: закрытый стол закрывает и комбинации с ним.
    return (
        ClosedDate.objects.filter(date=day)
        .filter(Q(resource_id__in=scope_ids(resource)) | Q(resource__isnull=True))
        .exists()
    )


def free_slots_with_spots(
    resource, day, duration_minutes=None, buffer_minutes=0, earliest=None, exclude=None
) -> list[tuple[datetime, datetime, int]]:
    """[(start, end, spots_left), …] свободных слотов с остатком мест (G9).

    spots_left = capacity − активные пересечения; включаем только слоты, где есть
    место (spots_left > 0). Для групповых курсов (capacity>1) витрина показывает
    «N Plätze frei». duration_minutes (G10): длина слота = длительность услуги.
    KA-12 E4.4a: buffer_minutes — после слота ресурс занят ещё столько (уборка);
    в часы работы обязан уложиться только сам визит. earliest — минимальный
    срок записи (раньше — не предлагаем). exclude (B6) — pk записи, которую
    переносят: её собственный интервал слот не занимает.
    """
    if is_closed(resource, day):
        return []

    now = _cutoff(earliest)
    buffer = timedelta(minutes=int(buffer_minutes or 0))
    grid = list(_day_grid(day_windows(resource, day), day, duration_minutes, now))
    if not grid:
        return []

    # Заполненность: активные брони дня одним запросом, пересечения считаем в памяти.
    day_start = min(start for start, _end in grid)
    day_end = max(end for _start, end in grid)
    from apps.core import status_registry

    from .occupancy import scope_ids

    busy_qs = Booking.objects.exclude(pk=exclude) if exclude else Booking.objects
    bookings = list(
        busy_qs.filter(
            # KA-12 GA-5: область занятости (комбинация столов ↔ её части).
            resource_id__in=scope_ids(resource),
            # FB-3 Вариант B: built-in ∪ кастом-active тенанта.
            status__in=status_registry.active_statuses_for("booking"),
            start__lt=day_end + buffer,
            end__gt=day_start - timedelta(minutes=MAX_BUFFER_MINUTES),
        )
        .annotate(busy_until=Coalesce("occupied_until", "end"))
        .filter(busy_until__gt=day_start)
        .values_list("start", "busy_until", "party_size")
    )
    result = []
    for start, end in grid:
        left = _spots_left(resource, bookings, start, end + buffer)
        if left > 0:
            result.append((start, end, left))
    return result


def _cutoff(earliest=None) -> datetime:
    """Раньше этого момента слоты не предлагаем: сейчас или минимальный срок записи."""
    now = timezone.now()
    return earliest if earliest is not None and earliest > now else now


def _day_grid(windows, day, duration_minutes, now):
    """(start, end) сетки дня по окнам — единственное место правила шага и длины слота."""
    tz = timezone.get_current_timezone()
    for w_start, w_end, slot_minutes in windows:
        cursor = datetime.combine(day, w_start, tzinfo=tz)
        window_end = datetime.combine(day, w_end, tzinfo=tz)
        step = timedelta(minutes=slot_minutes)
        length = timedelta(minutes=duration_minutes) if duration_minutes else step
        while cursor + length <= window_end:
            if cursor > now:  # прошедшие слоты сегодня не предлагаем
                yield cursor, cursor + length
            cursor += step


def _spots_left(resource, bookings, start, busy_until) -> int:
    """Сколько мест остаётся на [start, busy_until) при бронях [(start, busy_until, party)]."""
    by_party = resource.counts_party_size  # G9: места = сумма party_size
    taken = sum(
        (party if by_party else 1)
        for b_start, b_end, party in bookings
        if b_start < busy_until and b_end > start
    )
    return resource.capacity - taken


def free_slots(
    resource, day, duration_minutes=None, buffer_minutes=0, earliest=None, exclude=None
) -> list[tuple[datetime, datetime]]:
    """[(start, end), …] свободных слотов (тонкая обёртка над free_slots_with_spots)."""
    return [
        (s, e)
        for s, e, _spots in free_slots_with_spots(
            resource,
            day,
            duration_minutes,
            buffer_minutes=buffer_minutes,
            earliest=earliest,
            exclude=exclude,
        )
    ]


def free_slots_many(resources, first, last=None) -> dict:
    """{день: {pk: [(start, end), …]}} — `free_slots` сразу для многих ресурсов и дней:
    закрытые дни, области занятости и брони читаются один раз, сколько бы столов ни было.
    Правило то же (замок `test_free_slots_many_equals_free_slots`)."""
    return {
        day: {pk: [(s, e) for s, e, free in rows if free] for pk, rows in tables.items()}
        for day, tables in slots_many(resources, first, last).items()
    }


def slots_many(resources, first, last=None) -> dict:
    """{день: {pk: [(start, end, свободно), …]}} — вся сетка вместе с занятым («voll»): закрытый
    день пуст, прошедшие времена не отдаём."""
    from django.db.models import prefetch_related_objects

    from .occupancy import scope_map

    last = last or first
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    resources = {r.pk: r for r in resources}
    if not resources:
        return {day: {} for day in days}
    prefetch_related_objects(list(resources.values()), "rules")
    rules = {pk: list(r.rules.all()) for pk, r in resources.items()}
    hours = _business_hours() if any(not r for r in rules.values()) else {}
    board = _Board(resources, rules, hours, scope_map(resources.values()), first, last)
    now = _cutoff()
    return {
        day: {
            pk: [
                (start, end, _spots_left(r, board._near(r, day), start, end) > 0)
                for start, end in _day_grid(board._day_windows(r, day), day, None, now)
            ]
            for pk, r in resources.items()
        }
        for day in days
    }


def booking_window(service):
    """KA-12 E4.4a: (earliest, last_day) записи на витрине — минимальный срок и
    горизонт услуги. None — без ограничения."""
    earliest = last_day = None
    lead = int(getattr(service, "min_lead_minutes", 0) or 0)
    if lead:
        earliest = timezone.now() + timedelta(minutes=lead)
    horizon = getattr(service, "max_days_ahead", None) or DEFAULT_HORIZON_DAYS
    last_day = timezone.localdate() + timedelta(days=int(horizon))
    return earliest, last_day


def service_slots(
    service, day, resource=None, duration_minutes=None, base_pool=None, exclude=None
) -> list[datetime]:
    """G10: объединённые свободные старты по ресурсам под услугу.

    Услуга бизнес-уровня — старт доступен, если ХОТЯ БЫ один ресурс свободен на
    [start, start+duration). Ресурс к старту назначается при брони (assign_resource).
    resource (#4) — ограничить выбранным мастером/ресурсом; None = любой.
    duration_minutes (HF-7) — переопределить длину: гость берёт услугу на НЕСКОЛЬКО
    единиц подряд («с 8:30 до 12:30»), тогда сюда приходит N × длительность."""

    length = duration_minutes or service.duration_minutes
    earliest, last_day = booking_window(service)
    if last_day is not None and day > last_day:
        return []
    pool = service_pool(service, resource, base=base_pool)
    buffer = getattr(service, "buffer_after_minutes", 0)
    starts = set()
    for r in pool:
        for start, _end in free_slots(
            r,
            day,
            duration_minutes=length,
            buffer_minutes=buffer,
            earliest=earliest,
            exclude=exclude,
        ):
            starts.add(start)
    return sorted(starts)


def service_pool(service, resource=None, base=None, own=None) -> list:
    """KA-12 E4.2a: ресурсы, которые оказывают услугу и доступны для записи НА САЙТЕ.

    Навыков не задано — все активные (паритет со старыми услугами). Заданы — только
    активные из них; все выключены → пусто (fail-closed: владелец явно ограничил
    услугу, отпуск мастера не открывает её мастерам без квалификации).
    `resource` задан — только он, и только если он в пуле (чужой мастер → пусто).
    `base` — уже посчитанный пул (страница слотов зовёт по дню месяца — без N+1).
    FB-34.50.40 (владелец, 2026-12-25): без отметки «Online buchbar» на сайте не записывают;
    кабинет спрашивает `has_skill` и её не смотрит. `own` — мастер уже сделанной записи: гость
    переносит время у него же."""
    if base is not None:
        pool = base
    else:
        pool = [
            r
            for r in providers(service)
            if r.bookable_online or (own is not None and r.pk == own.pk)
        ]
    if resource is not None:
        return [r for r in pool if r.pk == resource.pk]
    return pool


def providers(service) -> list:
    """Все, кто оказывает услугу, — и те, к кому записывают только в салоне. Для показа людей
    и для кабинета; что предложить для записи на сайте — `service_pool`."""
    from .models import Resource

    if service is not None and getattr(service, "pk", None):
        skills = list(service.resources.all())
        if skills:
            return [r for r in skills if r.is_active]
    return list(Resource.objects.filter(is_active=True))


def has_skill(service, resource) -> bool:
    """Ресурс оказывает услугу; запись через сайт у него может быть выключена (`service_pool`)."""
    if service is None or resource is None or not getattr(service, "pk", None):
        return True
    return any(r.pk == resource.pk for r in providers(service))


def next_free_slot(service, from_day=None, max_days=60, resource=None, duration_minutes=None):
    """R3 «Nächster freier Termin»: ближайший свободный старт услуги, скан вперёд
    от `from_day` (вкл.) до `max_days` дней. Возвращает datetime первого старта
    или None (нет свободных в горизонте). Перехват уходящего клиента в момент
    отказа (день без слотов → «ближайший свободный: …»)."""
    pool = service_pool(service, resource)
    found = _first_free(
        [_job(service, r, duration_minutes) for r in pool], from_day, max_days, any_one=True
    )
    return min(found.values(), default=None)


#: Первая порция скана: почти у всех свободное время есть уже на этой неделе.
_FIRST_CHUNK_DAYS = 7


def service_days(
    service, first, last, *, duration_minutes=None, tenant=None, resource=None
) -> dict:
    """FB-34.50.3: {день: {"starts": […], "state": …}} на период — то же, что `service_slots` по
    каждому дню (замок `test_fb34_50_free_days.py`), но одним чтением на весь период.

    `starts` — разные времена, а не сумма по мастерам. `state`: `free` · `closed` — никто не
    работает · `early` — записаться можно было раньше (срок записи) · `over` — рабочее время
    на сегодня прошло · `short` — визит длиннее окна · `full` — всё занято."""
    from .occupancy import scope_map

    pool = service_pool(service, resource)
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    if not pool:
        return {day: {"starts": [], "state": "closed"} for day in days}
    rules = {r.pk: [] for r in pool}
    for rule in AvailabilityRule.objects.filter(resource_id__in=rules):
        rules[rule.resource_id].append(rule)
    hours = _business_hours(tenant) if any(not r for r in rules.values()) else {}
    resources = {r.pk: r for r in pool}
    board = _Board(resources, rules, hours, scope_map(pool), first, last)
    window = booking_window(service)
    jobs = [_job(service, r, duration_minutes, window) for r in pool]
    out = {}
    for day in days:
        starts = sorted({s for job in jobs for s in board.starts(job, day)})
        out[day] = {"starts": starts, "state": "free" if starts else _why_not(board, jobs, day)}
    return out


def _why_not(board, jobs, day) -> str:
    """Почему в дне нет времени — чтобы «voll» значило «занято», а не «закрыто»."""
    windows = [w for job in jobs for w in board._day_windows(job.resource, day)]
    if not windows or day > jobs[0].last_day:
        return "closed"
    long_ago = datetime.min.replace(tzinfo=timezone.get_current_timezone())
    grid = [start for start, _stop in _day_grid(windows, day, jobs[0].length, long_ago)]
    if not grid:
        return "short"
    if max(grid) <= timezone.now():
        return "over"
    return "early" if max(grid) <= _cutoff(jobs[0].earliest) else "full"


@dataclass(frozen=True)
class _Job:
    """Что ищем: слот нужной длины на ресурсе не раньше `earliest` и не позже `last_day`."""

    key: tuple
    resource: object
    length: int
    buffer: timedelta
    earliest: datetime | None
    last_day: date


def _job(service, resource, duration_minutes=None, window=None) -> _Job:
    earliest, last_day = window or booking_window(service)
    return _Job(
        key=(service.pk, resource.pk),
        resource=resource,
        length=duration_minutes or service.duration_minutes,
        buffer=timedelta(minutes=int(getattr(service, "buffer_after_minutes", 0) or 0)),
        earliest=earliest,
        last_day=last_day,
    )


def next_free_map(services, *, from_day=None, max_days=NEXT_FREE_SCAN_DAYS, tenant=None) -> dict:
    """FB-34.10: {(service_pk, resource_pk): ближайший свободный старт} — сразу по всем
    услугам и мастерам. Нет времени в горизонте — нет ключа.

    То же, что `next_free_slot(service, resource=…)` для каждой пары, но число запросов не
    зависит от числа услуг, мастеров и дней. Подсказка для показа: запись проверяет заново."""
    return _first_free(_online_jobs(services), from_day, max_days, tenant=tenant)


def day_starts(services, first, last, *, minutes=None, tenant=None, limit=None) -> dict:
    """FB-34.50.6: {день: {(service_pk, resource_pk): [старты]}} — все времена всех услуг у всех
    мастеров одним чтением; то же, что `service_slots(…, resource=…)` для каждой тройки. Дня или
    пары без времени в ответе нет. `minutes` — {service_pk: длина визита}, `limit` — хватит
    стольких дней со временем. Услуги одной длины и условий считаются один раз на мастера."""
    from .occupancy import scope_map

    jobs = _online_jobs(services, minutes)
    if not jobs:
        return {}
    resources = {j.resource.pk: j.resource for j in jobs}
    rules = {pk: [] for pk in resources}
    for rule in AvailabilityRule.objects.filter(resource_id__in=resources):
        rules[rule.resource_id].append(rule)
    hours = _business_hours(tenant) if any(not r for r in rules.values()) else {}
    board = _Board(resources, rules, hours, scope_map(resources.values()), first, last)
    same = {}
    for job in jobs:
        # старты стоят на целых минутах: срок с точностью до минуты даёт тот же ответ
        since = job.earliest and job.earliest.replace(second=0, microsecond=0)
        same.setdefault((job.resource.pk, job.length, job.buffer, since, job.last_day), []).append(
            job
        )
    out = {}
    for n in range((last - first).days + 1):
        day = first + timedelta(days=n)
        found = {}
        for group in same.values():
            starts = sorted(set(board.starts(group[0], day)))
            if starts:
                found.update((job.key, starts) for job in group)
        if found:
            out[day] = found
            if limit and len(out) >= limit:
                break
    return out


def _online_jobs(services, minutes=None) -> list:
    """Пары «услуга — мастер, к которому записывают на сайте» с условиями записи услуги."""
    from .models import Resource

    services = list(services)
    if not services:
        return []
    active = {r.pk: r for r in Resource.objects.filter(is_active=True, bookable_online=True)}
    skills = {}
    for service_pk, resource_pk in Service.resources.through.objects.filter(
        service_id__in=[s.pk for s in services]
    ).values_list("service_id", "resource_id"):
        skills.setdefault(service_pk, set()).add(resource_pk)
    jobs, limits = [], {}
    for service in services:
        # одинаковый срок записи — одна и та же граница: такие услуги `_Board` считает разом
        terms = (service.min_lead_minutes, service.max_days_ahead)
        window = limits.setdefault(terms, booking_window(service))
        only = skills.get(service.pk)  # не заданы — любой активный (как `service_pool`)
        jobs += [
            _job(service, r, (minutes or {}).get(service.pk), window)
            for pk, r in active.items()
            if only is None or pk in only
        ]
    return jobs


def earliest_by_service(found: dict) -> dict:
    """{service_pk: самый ранний старт у любого мастера} из `next_free_map`."""
    out = {}
    for (service_pk, _resource_pk), start in found.items():
        if service_pk not in out or start < out[service_pk]:
            out[service_pk] = start
    return out


def first_free(service, resources, *, duration_minutes=None, tenant=None) -> dict:
    """{resource_pk: ближайший старт} для визита этой длины — одним чтением на всех."""
    window = booking_window(service)
    jobs = [_job(service, r, duration_minutes, window) for r in resources]
    found = _first_free(jobs, None, NEXT_FREE_SCAN_DAYS, tenant=tenant)
    return {resource_pk: start for (_service, resource_pk), start in found.items()}


def earliest_by_resource(found: dict) -> dict:
    """{resource_pk: (самый ранний старт, service_pk)} из `next_free_map` — «frei ab» мастера."""
    out = {}
    for (service_pk, resource_pk), start in found.items():
        best = out.get(resource_pk)
        if best is None or (start, str(service_pk)) < (best[0], str(best[1])):
            out[resource_pk] = (start, service_pk)
    return out


def _first_free(jobs, from_day, max_days, *, any_one=False, tenant=None) -> dict:
    """{job.key: первый свободный старт}. Правила, закрытые дни, области и брони читаются
    пачкой на период: первая неделя, затем — только если кому-то не хватило — остаток.
    `any_one` — хватит первого найденного (все задания — одна услуга)."""
    from .occupancy import scope_map

    if not jobs:
        return {}
    first = from_day or timezone.localdate()
    horizon = first + timedelta(days=min(max_days, NEXT_FREE_SCAN_DAYS))
    jobs = sorted(jobs, key=lambda j: (j.length, j.buffer))  # короткие первыми — см. `_Board.first`
    resources = {j.resource.pk: j.resource for j in jobs}
    rules = {pk: [] for pk in resources}
    for rule in AvailabilityRule.objects.filter(resource_id__in=resources):
        rules[rule.resource_id].append(rule)
    hours = _business_hours(tenant) if any(not r for r in rules.values()) else {}
    scopes = scope_map(resources.values())
    found = {}
    last = min(horizon, max(j.last_day for j in jobs))
    chunk_start = first
    chunk_end = first + timedelta(days=_FIRST_CHUNK_DAYS - 1)
    while jobs and chunk_start <= last:
        chunk_end = min(chunk_end, last)
        board = _Board(resources, rules, hours, scopes, chunk_start, chunk_end)
        for job in jobs:
            start = board.first(job)
            if start is not None:
                found[job.key] = start
        if any_one and found:
            break
        jobs = [j for j in jobs if j.key not in found and j.last_day > chunk_end]
        # дальше горизонта оставшихся услуг брони не читаем
        last = min(horizon, max((j.last_day for j in jobs), default=horizon))
        chunk_start, chunk_end = chunk_end + timedelta(days=1), last
    return found


class _Board:
    """Занятость и закрытые дни ресурсов на период — одним чтением."""

    def __init__(self, resources, rules, hours, scopes, first, last):
        self.rules, self.hours, self.scopes = rules, hours, scopes
        self.first_day, self.last_day = first, last
        ids = set().union(*scopes.values()) if scopes else set()
        self.closed = set(
            ClosedDate.objects.filter(date__range=(first, last))
            .filter(Q(resource_id__in=ids) | Q(resource__isnull=True))
            .values_list("resource_id", "date")
        )
        self.windows, self.near, self.answers = {}, {}, {}
        self.busy = self._bookings(ids)

    def _bookings(self, ids) -> dict:
        from apps.core import status_registry

        tz = timezone.get_current_timezone()
        begin = datetime.combine(self.first_day, time.min, tzinfo=tz)
        finish = datetime.combine(self.last_day + timedelta(days=1), time.min, tzinfo=tz)
        busy = {}
        rows = (
            Booking.objects.filter(
                resource_id__in=ids,
                status__in=status_registry.active_statuses_for("booking"),
                start__lt=finish + timedelta(minutes=MAX_BUFFER_MINUTES),
                end__gt=begin - timedelta(minutes=MAX_BUFFER_MINUTES),
            )
            .annotate(busy_until=Coalesce("occupied_until", "end"))
            .filter(busy_until__gt=begin)
            .values_list("pk", "resource_id", "start", "busy_until", "party_size")
        )
        for pk, resource_id, start, until, party in rows:
            # бронь через полночь (и буфер за ней) — в каждый день, который она задевает
            day, end_day = timezone.localtime(start).date(), timezone.localtime(until).date()
            while day <= end_day:
                busy.setdefault((resource_id, day), {})[pk] = (start, until, party)
                day += timedelta(days=1)
        return busy

    def _day_windows(self, resource, day):
        key = (resource.pk, day)
        if key not in self.windows:
            shut = (None, day) in self.closed or any(
                (pk, day) in self.closed for pk in self.scopes[resource.pk]
            )
            self.windows[key] = [] if shut else _windows(self.rules[resource.pk], day, self.hours)
        return self.windows[key]

    def _near(self, resource, day) -> list:
        key = (resource.pk, day)
        if key not in self.near:
            near = {}  # по pk: одна бронь в двух днях — одна, две одинаковые — две
            for pk in self.scopes[resource.pk]:
                near.update(self.busy.get((pk, day), {}))
                near.update(self.busy.get((pk, day + timedelta(days=1)), {}))
            self.near[key] = list(near.values())
        return self.near[key]

    def starts(self, job, day) -> list:
        """Все свободные старты задания в этот день — то же правило, что у `_search`."""
        if day > job.last_day:
            return []
        near, now = self._near(job.resource, day), _cutoff(job.earliest)
        grid = _day_grid(self._day_windows(job.resource, day), day, job.length, now)
        return [
            start
            for start, stop in grid
            if _spots_left(job.resource, near, start, stop + job.buffer) > 0
        ]

    def first(self, job):
        """Первый свободный старт задания в периоде доски.

        Где не помещается короткий визит, не поместится и длинный: поиск продолжается с ответа
        более лёгкого задания того же ресурса (`_first_free` подаёт их от коротких к длинным)."""
        now = _cutoff(job.earliest)
        end = min(self.last_day, job.last_day)
        known = self.answers.setdefault(job.resource.pk, [])
        for length, buffer, since, until, answer in known:
            if (
                length <= job.length
                and buffer <= job.buffer
                and (since is None or (job.earliest is not None and since <= job.earliest))
                and until >= end
            ):
                if answer is None:
                    return None
                now = max(now, answer - timedelta(microseconds=1))
        start = self._search(job, now, end)
        known.append((job.length, job.buffer, job.earliest, end, start))
        return start

    def _search(self, job, now, end):
        day = max(self.first_day, timezone.localtime(now).date())
        while day <= end:
            windows = self._day_windows(job.resource, day)
            if windows:
                # буфер последнего визита может перейти полночь — берём и брони завтрашнего дня
                near = self._near(job.resource, day)
                # окна ресурса могут пересекаться — старты всех окон по порядку времени
                for start, stop in sorted(_day_grid(windows, day, job.length, now)):
                    if _spots_left(job.resource, near, start, stop + job.buffer) > 0:
                        return start
            day += timedelta(days=1)
        return None


def assign_resource(service, start, resource=None, duration_minutes=None, exclude=None):
    """G10: ресурс под услугу на [start, start+duration); None если занят.

    resource задан → проверяем только его (выбор конкретного мастера, #4); иначе
    первый свободный из активных. duration_minutes (HF-7) — длина брони, если гость
    взял несколько единиц подряд."""

    length = duration_minutes or service.duration_minutes
    end = start + timedelta(minutes=length)
    pool = service_pool(service, resource)
    earliest, _last_day = booking_window(service)
    buffer = getattr(service, "buffer_after_minutes", 0)
    for r in pool:
        if (start, end) in free_slots(
            r,
            start.date(),
            duration_minutes=length,
            buffer_minutes=buffer,
            earliest=earliest,
            exclude=exclude,
        ):
            return r
    return None

"""FB-34.80.1: ход работы для клиента — встроенный путь заявки и текущий СВОЙ шаг бизнеса.

Раньше страница знала пять встроенных статусов: на «In Arbeit», «Teile bestellt» и
«Abholbereit» (`status_presets.py`) не отмечался ни один шаг. Только чтение: правила статусов —
`core/status_registry.py`, переходы — FSM.

Место своего шага — сразу после САМОГО РАННЕГО встроенного статуса, из которого к нему ведут
рёбра владельца: о непройденном («Beauftragt ✓» до сметы) не говорим."""

from __future__ import annotations

from django.conf import settings
from django.utils import timezone
from django.utils.translation import get_language
from django.utils.translation import gettext as _

from apps.core import status_registry

from .models import Job

#: встроенный путь; declined/cancelled и свои статусы отмены — конец, а не шаг
FLOW = (
    Job.STATUS_NEW,
    Job.STATUS_QUOTED,
    Job.STATUS_ACCEPTED,
    Job.STATUS_DONE,
    Job.STATUS_INVOICED,
)


def ended(job, tenant) -> bool:
    """Заявка отклонена или отменена — в том числе своим статусом отмены."""
    found = status_registry.resolve("job", job.status, tenant)
    return found is not None and found.role == "cancelled"


def label(job, tenant) -> dict:
    """Имя статуса клиенту: {text, lang}. Своё имя — одна строка на языке бизнеса (`lang`
    для чтения вслух); статус, который владелец удалил, — нейтральные слова, а не код."""
    builtin = dict(Job.STATUSES).get(job.status)
    if builtin is not None:
        return {"text": builtin, "lang": ""}
    found = status_registry.resolve("job", job.status, tenant)
    if found is None:
        return {"text": _("In Bearbeitung"), "lang": ""}
    return _own(found)


def _own(found) -> dict:
    base = settings.LANGUAGE_CODE.split("-")[0]
    now = (get_language() or base).split("-")[0]
    return {"text": found.label, "lang": "" if now == base else base}


def _reached(job, tenant) -> int:
    """Индекс последнего встроенного шага, который точно пройден: по рёбрам (см. докстринг
    модуля), а принятая смета — по отметке `accepted_at`, сколько бы рёбер ни вело к шагу."""
    status = job.status
    if status in FLOW:
        return FLOW.index(status)
    edges = status_registry.custom_edges(tenant, "job")
    seen, todo, found = {status}, [status], []
    while todo:
        here = todo.pop()
        for src, dst in edges:
            if dst != here or src in seen:
                continue
            seen.add(src)
            if src in FLOW:
                found.append(FLOW.index(src))
            else:
                todo.append(src)
    at = min(found, default=0)
    return max(at, FLOW.index(Job.STATUS_ACCEPTED)) if job.accepted_at else at


def accepted(job, tenant) -> bool:
    """Смета принята, работа идёт: «Beauftragt» или свой шаг после него. После отказа от
    договора — нет, даже если отменить заявку из своего шага нельзя (`withdrawal.withdraw`)."""
    if job.withdrawn_at is not None:
        return False
    if job.status in FLOW:
        return job.status == Job.STATUS_ACCEPTED
    return not ended(job, tenant) and _reached(job, tenant) >= FLOW.index(Job.STATUS_ACCEPTED)


def steps(job, tenant) -> list[dict]:
    """Шаги страницы: {label, lang, done, current}."""
    names = dict(Job.STATUSES)
    at = _reached(job, tenant)
    own = job.status not in FLOW
    out = [
        {
            "label": names[code],
            "lang": "",
            "done": i <= at if own else i < at,
            "current": not own and i == at,
        }
        for i, code in enumerate(FLOW)
    ]
    if own:
        name = label(job, tenant)
        out.insert(
            at + 1, {"label": name["text"], "lang": name["lang"], "done": False, "current": True}
        )
    return out


#: переходов одной заявки читаем не больше: страница открыта без входа
JOURNAL_MAX = 200


def _journal(job) -> list[tuple[str, object]]:
    """[(статус, когда вошли)] этой заявки этого бизнеса из общего журнала, по порядку."""
    from django.db import connection

    from apps.audit.models import AuditEvent

    schema = connection.schema_name
    found = (
        AuditEvent.objects.filter(
            tenant_schema="" if schema == "public" else schema,
            resource_type="job",
            resource_id=str(job.pk),
            changes__has_key="status",
        )
        .order_by("-created_at")
        .values_list("changes", "created_at")[:JOURNAL_MAX]
    )
    out = []
    for changes, at in reversed(found):
        pair = changes["status"]
        if isinstance(pair, list) and len(pair) == 2 and isinstance(pair[1], str):
            out.append((pair[1], at))
    return out


def _dated(job) -> dict:
    """Что точно было и когда: даты самой заявки, затем журнал. Повторный вход в статус —
    один раз, по последнему времени и на его месте."""
    seen = {Job.STATUS_NEW: job.created_at}
    for code, at in (
        (Job.STATUS_QUOTED, job.quoted_at),
        (Job.STATUS_ACCEPTED, job.accepted_at),
    ):
        if at is not None:
            seen[code] = at
    for code, at in _journal(job):
        seen.pop(code, None)
        seen[code] = at
    return dict(sorted(seen.items(), key=lambda row: (row[0] != Job.STATUS_NEW, row[1])))


def timeline(job, tenant) -> list[dict]:
    """FB-34.80.2: шаги со временем: {label, lang, done, current, at}. Отмечено только то, что
    БЫЛО: из «в работе» можно сразу в «готово», и «деталь заказана ✓» стала бы неправдой.
    Дальше — встроенные шаги после текущего места (счёт — не шаг клиента, пока его нет)."""
    names = dict(Job.STATUSES)
    at = _reached(job, tenant)
    seen = _dated(job)
    now_at = seen.pop(job.status, None)
    out = []
    for code, when in seen.items():
        if code in names:
            if code not in FLOW or FLOW.index(code) > at:
                continue  # вернули назад: пройденное позже текущего места больше не пройдено
            name = {"text": names[code], "lang": ""}
        else:
            found = status_registry.resolve("job", code, tenant)
            if found is None or found.role == "cancelled":
                continue
            name = _own(found)
        out.append(_row(name, done=True, at=when))
    out.append(_row(label(job, tenant), current=True, at=now_at))
    for code in FLOW[at + 1 :]:
        if code != Job.STATUS_INVOICED:
            out.append(_row({"text": names[code], "lang": ""}))
    return out


def _row(name, *, done=False, current=False, at=None) -> dict:
    return {"label": name["text"], "lang": name["lang"], "done": done, "current": current, "at": at}


def unsent(job, tenant) -> bool:
    """Смету клиенту ещё не отправляли: строки — черновик мастера. Ссылка на заявку у клиента
    есть уже из письма «заявка принята» (FB-34.80.41), адрес сметы — с тем же кодом."""
    if job.quoted_at is not None or job.accepted_at is not None:
        return False
    found = status_registry.resolve("job", job.status, tenant)
    return job.status == Job.STATUS_NEW or (found is not None and found.role == "intake")


def appointment(job):
    """Термин заявки, если он действует и впереди; прошлый, отменённый и ждущий подтверждения
    клиенту как назначенный не показываем."""
    booking = job.booking
    if booking is None or booking.end <= timezone.now() or booking.status == booking.STATUS_PENDING:
        return None
    return booking if booking.status in status_registry.active_statuses_for("booking") else None

"""FB-34.80.1: ход работы для клиента — встроенный путь заявки и текущий СВОЙ шаг бизнеса.

Раньше страница знала пять встроенных статусов: на «In Arbeit», «Teile bestellt» и
«Abholbereit» (`status_presets.py`) не отмечался ни один шаг. Только чтение: правила статусов —
`core/status_registry.py`, переходы — FSM.

Место своего шага — сразу после САМОГО РАННЕГО встроенного статуса, из которого к нему ведут
рёбра владельца: о непройденном («Beauftragt ✓» до сметы) не говорим."""

from __future__ import annotations

from django.conf import settings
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

"""Отказ брони не стирает набранное (FB-34.90.0).

Контакты, пожелание, тариф, доплаты, промокод и оплата ждут гостя на сервере, в его сессии —
только случайный номер записи: сессия живёт две недели, а контакты — полчаса. В адрес личное
не пишем. Страница номера читает запись, пока бронь не удалась: гость может выбрать другие
даты, и форма откроется уже заполненной (на другом номере — только то, кто едет).
"""

import logging
import uuid

from django.core.cache import cache
from django.db import connection

from apps.crm.models import Customer

logger = logging.getLogger(__name__)

KEY = "stay_input"
TTL = 1800

#: Поле формы → предел длины. Кто едет и платит — верно для любого номера.
PERSON = {
    "name": 200,
    "email": 254,
    "phone": 60,
    "note": 2000,
    "marketing": 2,
    "payment": 40,
    "customer_type": 20,
    "billing_company": 200,
    "billing_vat_id": 30,
    "billing_address": 1000,
}
#: Выбор на странице ЭТОГО номера.
CHOICE = {"rate_plan": 64, "voucher_code": 64}
MAX_EXTRAS = 50


def _cache_key(record) -> str:
    return f"{KEY}:{connection.schema_name}:{record}"


def _cached(call, *args):
    """Сбой кэша теряет набранное, но не ответ гостю."""
    try:
        return call(*args)
    except Exception:
        logger.exception("stay booking input: cache unavailable (%s)", connection.schema_name)
        return None


def keep(request, unit, *, without=(), choose_again=False, token="") -> None:
    """Запомнить отправленное. `without` — id доплат, которых больше нет; `choose_again` —
    изменились цена или выбор: форму покупки сразу не открываем; `token` — та же отправка ещё
    пишется, её повтор не должен стать новой бронью."""
    post = request.POST
    kept = {
        key: post[key].strip()[:limit]
        for key, limit in {**PERSON, **CHOICE}.items()
        if post.get(key, "").strip()
    }
    gone = {str(pk) for pk in without}
    extra = [pk[:64] for pk in post.getlist("extra") if pk not in gone]
    record = request.session.get(KEY)
    if not isinstance(record, str):
        record = request.session[KEY] = uuid.uuid4().hex
    kept.update(unit=str(unit.pk), extra=extra[:MAX_EXTRAS], choose_again=choose_again, token=token)
    _cached(cache.set, _cache_key(record), kept, TTL)


def read(request, unit) -> dict:
    """Набранное раньше для страницы номера ({} — нечего или вышло время)."""
    session = getattr(request, "session", None)
    record = session.get(KEY) if session is not None else None
    kept = _cached(cache.get, _cache_key(record)) if isinstance(record, str) else None
    if not isinstance(kept, dict):
        return {}
    if kept.get("unit") == str(unit.pk):
        return kept
    return {key: kept[key] for key in PERSON if key in kept}


def forget(request) -> None:
    record = request.session.pop(KEY, None)
    if isinstance(record, str):
        _cached(cache.delete, _cache_key(record))


def too_long(post) -> int:
    """Предел знаков, который превысили имя, почта или телефон (0 — всё ложится в базу)."""
    for key in ("name", "email", "phone"):
        limit = Customer._meta.get_field(key).max_length
        if limit and len(post.get(key, "").strip()) > limit:
            return limit
    return 0

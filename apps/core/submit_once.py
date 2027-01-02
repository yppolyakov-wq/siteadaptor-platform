"""Одна отправленная форма — одна сделка: двойное нажатие, «Назад» и повтор ведут к той же.

Ключ — токен показанной страницы (скрытое поле `form_token`) и данные, которые делают заявку
этой же самой: решает вызывающий. Без годного токена — обычная отправка (старые страницы).
Код сделки пишется сразу после её записи (`settle`), до писем и Stripe: его ответ может идти
десятки секунд. Отказ или сбой до записи ключ снимают: ту же форму можно отправить снова.
Кэш недоступен — отправка идёт без этой защиты: занятость держит база.
"""

import hashlib
import logging
import re
import time
import uuid

from django.core.cache import cache
from django.db import connection

logger = logging.getLogger(__name__)

FIELD = "form_token"
TTL = 3600  # сколько помнить сделку
BUSY_TTL = 240  # пометка «пишем»: чуть дольше таймаута воркера — убитый не держит форму час
WAITS, PAUSE = 10, 0.2  # сколько повтор ждёт первую отправку

_DOWN = object()


def new_token() -> str:
    return uuid.uuid4().hex


def valid(token) -> bool:
    return bool(re.fullmatch(r"[0-9a-f]{32}", token or ""))


def _cached(call, *args):
    try:
        return call(*args)
    except Exception:  # сбой кэша не должен отменить бронь или показать страницу ошибки
        logger.exception("submit_once: cache unavailable (%s)", connection.schema_name)
        return _DOWN


def run(prefix, token, data, *, attempt, repeat, busy):
    """`attempt(settle)` → ответ; `settle(код)` зовут сразу после записи сделки. `repeat(код)` →
    ответ повтору или None, если сделки больше нет (тогда пробуем заново); `busy()` — первая
    отправка ещё не записала."""
    if not valid(token):
        return attempt(lambda code: None)
    digest = hashlib.sha256("\n".join(data).encode()).hexdigest()
    key = f"{prefix}:{connection.schema_name}:{token}:{digest}"
    waited = 0
    while True:
        taken = _cached(cache.add, key, "", BUSY_TTL)
        if taken is _DOWN:
            return attempt(lambda code: None)
        if taken:
            break
        code = _cached(cache.get, key)
        if code and code is not _DOWN:
            response = repeat(code)
            if response is not None:
                return response
            # сделки больше нет: следующая — под своим ключом. Общий не удаляем — второй
            # повтор снял бы пометку первого и записал ещё одну
            _cached(cache.set, key, code, 2 * TTL)  # первый ключ живёт дольше второго
            key = f"{prefix}:{hashlib.sha256(f'{key}:{code}'.encode()).hexdigest()}"
            continue
        if waited == WAITS:
            return busy()
        waited += 1
        time.sleep(PAUSE)
    settled, kept = [], []

    def settle(code):
        if kept:
            return
        settled.append(code)
        if _cached(cache.set, key, code, TTL) is not _DOWN:
            kept.append(code)

    try:
        return attempt(settle)
    finally:
        if not settled:
            _cached(cache.delete, key)
        elif not kept:  # кэш моргнул: без кода повтор через BUSY_TTL записал бы вторую сделку
            settle(settled[0])

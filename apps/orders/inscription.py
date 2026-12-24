"""FB-34.14: надпись к позиции заказа («Alles Gute, Anna» на торте).

Товар говорит, сколько знаков можно (`Product.inscription_max`, 0 — надписи нет); текст покупателя
живёт в ключе позиции корзины и снимком — в `OrderItem.inscription`. Чистка и проверка — только здесь."""

from __future__ import annotations

import base64
import binascii
import logging
import unicodedata

log = logging.getLogger(__name__)

#: больше на торт не помещается, и столько вмещает снимок `OrderItem.inscription`
MAX_LENGTH = 80
#: разных надписей в одной корзине (корзина живёт в сессии)
MAX_LINES = 30
#: склейка составных эмодзи — единственный невидимый знак, который нужен тексту
_JOINER = "\u200d"
#: «буквы», которых не видно: без них пустая с виду надпись проходила бы
_BLANK = "\u3164\uffa0\u115f\u1160\u2800"
_MAX_RAW = 1000


def clean(raw) -> str:
    """Одна строка без управляющих и невидимых знаков (они ломают печать и меняют порядок букв).

    Вход обрезается ДО нормализации: она дорогая, а текст всё равно не пройдёт предел."""
    text = unicodedata.normalize("NFC", raw[:_MAX_RAW] if isinstance(raw, str) else "")
    text = "".join(" " if unicodedata.category(c) == "Cc" else c for c in text)
    text = "".join(
        c
        for c in text
        if c == _JOINER or (c not in _BLANK and unicodedata.category(c) not in ("Cf", "Cs"))
    )
    text = " ".join(text.split())
    return text if text.strip(_JOINER + " ") else ""


def problem(product, text: str) -> int | None:
    """Сколько знаков можно, если надпись не подходит товару; подходит — None."""
    limit = min(product.inscription_max or 0, MAX_LENGTH)
    return limit if text and len(text) > limit else None


def too_many(cart, key) -> bool:
    """Ещё одна надпись в корзину не поместится (та же позиция — не ещё одна)."""
    return (
        key.count(":") > 2 and key not in cart and sum(k.count(":") > 2 for k in cart) >= MAX_LINES
    )


def pack(text: str) -> str:
    """Надпись → часть ключа корзины: в ней не бывает разделителей ключа «:» и «,»."""
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def unpack(raw: str) -> str:
    try:
        return clean(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode())
    except (ValueError, binascii.Error):
        log.warning("cart key with a broken inscription")
        return ""

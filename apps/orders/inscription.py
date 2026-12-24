"""FB-34.14: надпись к позиции заказа («Alles Gute, Anna» на торте).

Товар говорит, сколько знаков можно (`Product.inscription_max`, 0 — надписи нет); текст покупателя
живёт в ключе позиции корзины и снимком — в `OrderItem.inscription`. Чистка и проверка — только здесь."""

from __future__ import annotations

import base64
import binascii
import unicodedata

#: больше на торт не помещается, и столько вмещает снимок `OrderItem.inscription`
MAX_LENGTH = 80
#: разных надписей в одной корзине (корзина живёт в сессии)
MAX_LINES = 30
#: склейка составных эмодзи — единственный невидимый знак, который нужен тексту
_JOINER = "\u200d"


def clean(raw) -> str:
    """Одна строка без управляющих и невидимых знаков (они ломают печать и меняют порядок букв)."""
    text = unicodedata.normalize("NFC", raw if isinstance(raw, str) else "")
    text = "".join(
        c if c == _JOINER or unicodedata.category(c) not in ("Cc", "Cf", "Cs") else " "
        for c in text
    )
    return " ".join(text.split())


def problem(product, text: str) -> int | None:
    """Сколько знаков можно, если надпись не подходит товару; подходит — None."""
    limit = min(product.inscription_max or 0, MAX_LENGTH)
    return limit if text and len(text) > limit else None


def pack(text: str) -> str:
    """Надпись → часть ключа корзины: в ней не бывает разделителей ключа «:» и «,»."""
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def unpack(raw: str) -> str:
    try:
        return clean(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode())
    except (ValueError, binascii.Error):
        return ""

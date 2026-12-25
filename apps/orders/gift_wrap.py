"""FB-34.D3: подарочная упаковка заказа — единственное место правил (план §17).

Настройка — `site_config["gift_wrap"] = {"price_cents": N}` (`siteconfig.normalize_gift_wrap`), ключ есть
= магазин предлагает. Выбор покупателя — в сессии, в заказе — одна свободная строка (`custom_lines`)
и текст открытки ответом `gift_card` в `Order.custom_answers` (зашифровано, стирается по DSGVO).
"""

from __future__ import annotations

import re
from decimal import Decimal

SESSION_KEY = "gift_wrap"
CARD_SESSION_KEY = "gift_card_draft"  # текст ждёт, пока поля нет на странице
SEEN_FIELD = "gift_wrap_seen"  # цена на экране покупателя, центы
CARD_FIELD = CARD_ID = "gift_card"
CARD_MAX = 300
# Снимки заказа — на основном языке, как названия товаров и подписи своих вопросов.
TITLE = "Geschenkverpackung"
CARD_LABEL = "Text für die Grußkarte"
# Управляющие, невидимые и меняющие порядок букв знаки; U+200D нужен составным эмодзи.
_JUNK = re.compile(
    "[\x00-\x09\x0b-\x1f\x7f-\x9f\u200b\u2028-\u202e\u2060\u2066-\u2069\ufeff\ud800-\udfff]"
)


def offered_cents(request) -> int | None:
    """Цена упаковки в центах или None — магазин её не предлагает (0 — бесплатно).
    Корзина-запрос — не продажа, заказ за столиком упаковывать некому."""
    from apps.tenants import siteconfig

    config = getattr(getattr(request, "tenant", None), "site_config", None) or {}
    if config.get("quote_cart") or request.session.get("table"):
        return None
    wrap = siteconfig.normalize_gift_wrap(config.get("gift_wrap"))
    return wrap["price_cents"] if wrap else None


def chosen_cents(request) -> int | None:
    """Сколько упаковка добавляет к этому заказу; None — не выбрана или не предлагается."""
    return offered_cents(request) if request.session.get(SESSION_KEY) else None


def choose(request, on: bool) -> bool:
    """False — просили включить, а магазин упаковку уже не предлагает."""
    if on and offered_cents(request) is not None:
        request.session[SESSION_KEY] = True
        return True
    request.session.pop(SESSION_KEY, None)
    return not on


def forget(request) -> None:
    request.session.pop(SESSION_KEY, None)
    request.session.pop(CARD_SESSION_KEY, None)


def cart_context(request, *, has_goods: bool) -> dict:
    """Для корзины: `gift_wrap` = {"price", "on"} или None. Пустая корзина забывает выбор."""
    if not has_goods:
        forget(request)
        return {"gift_wrap": None}
    cents = offered_cents(request)
    if cents is None:
        return {"gift_wrap": None}
    return {
        "gift_wrap": {
            "price": Decimal(cents) / 100,
            "cents": cents,
            "on": bool(request.session.get(SESSION_KEY)),
            "card_max": CARD_MAX,
        }
    }


def changed(request) -> bool:
    """Показанное покупателю не совпало с тем, что заказ возьмёт сейчас: другая цена, магазин
    выключил упаковку, выбор изменили в другой вкладке."""
    now = chosen_cents(request)
    return (request.POST.get(SEEN_FIELD) or "") != ("" if now is None else str(now))


def keep_card(request, gift_wrap: dict | None, kept: dict | None) -> str:
    """Текст открытки после отказа: поле на странице — вернуть в него, нет (упаковку сняли или
    магазин её выключил) — ждёт в сессии, а не пропадает при первом же показе корзины."""
    text = (kept or {}).get(CARD_FIELD) or request.session.get(CARD_SESSION_KEY) or ""
    if not text:
        return ""
    if gift_wrap and gift_wrap["on"]:
        request.session.pop(CARD_SESSION_KEY, None)
        return text
    if request.session.get(CARD_SESSION_KEY) != text:
        request.session[CARD_SESSION_KEY] = text
    return ""


def order_line(cents: int, rates) -> tuple:
    """Строка для `create_order(custom_lines=…)`: ставка — наибольшая у товаров, как у доставки."""
    rate = max((Decimal(str(r)) for r in rates if r is not None), default=None)
    return (TITLE, Decimal(cents) / 100, 1, None, None, [], rate)


def card_text(raw) -> str:
    """Текст открытки: переносы сохраняются, управляющие и невидимые знаки — нет."""
    text = str(raw or "").replace("\r\n", "\n").replace("\r", "\n")
    text = _JUNK.sub(" ", text)
    text = re.sub(
        r"\n(?:[ \t]*\n){2,}", "\n\n", text
    )  # пустые строки не растягивают кухню и письмо
    return text.strip()[:CARD_MAX].rstrip()


def card_answer(post) -> dict:
    text = card_text(post.get(CARD_FIELD))
    return {CARD_ID: {"label": CARD_LABEL, "value": text, "type": "textarea"}} if text else {}

"""Разбор полей форм кабинета номеров (UX-D D4.0: вынесено из views, чтобы модуль
настроечных действий `settings_actions` и экраны волны D4 разбирали ввод одинаково)."""

from __future__ import annotations

import re

from . import rate_plans as rate_plans_mod
from .models import StayUnit


def _int(raw, default, lo, hi) -> int:
    try:
        return max(lo, min(int(raw), hi))
    except (TypeError, ValueError):
        return default


def _cents(raw, *, empty) -> int | None:
    from apps.core.money import parse_amount, to_cents

    try:
        value = parse_amount(raw)
    except ValueError:
        return None
    return empty if value is None else to_cents(value)


def amount_cents(raw) -> int | None:
    """«80» / «79,50» / «1.234,50» → центы; пусто → 0; непонятная сумма → None: вызывающий
    отказывает и оставляет прежнее (FB-34.90.0: опечатка делала номер бесплатным)."""
    return _cents(raw, empty=0)


def price_cents(raw) -> int | None:
    """Цена ночи: как `amount_cents`, но пустое — тоже отказ (слово владельца 2027-01-02):
    забытая цена делала номер бесплатным. Пустое — и одинокий «€»; бесплатный — только явный «0»."""
    return _cents(raw, empty=None)


def amounts(post, names, *, required=()) -> tuple[dict, list]:
    """Суммы формы: ({поле: центы}, [поля с отказом]). `required` — пустое тоже отказ."""
    cents = {
        name: (price_cents if name in required else amount_cents)(post.get(name)) for name in names
    }
    return cents, [name for name in names if cents[name] is None]


_REFUSED = "stay_amounts"
MAX_TYPED = 300  # длиннее любого имени: обрезанное сохранилось бы вторым нажатием


def keep_refused(request, form: str, names, bad) -> None:
    """Отказ по сумме: набранное (`names`) ждёт показа той же формы — один раз."""
    request.session[_REFUSED] = {
        "form": form,
        "typed": {name: (request.POST.get(name) or "")[:MAX_TYPED] for name in names},
        "bad": list(bad),
    }


def refused(request, form: str) -> dict:
    """{"typed": {поле: набранное}, "bad": [поля]} для формы после отказа, иначе {}."""
    session = getattr(request, "session", None)
    kept = session.get(_REFUSED) if session is not None else None
    if not isinstance(kept, dict) or kept.get("form") != form:
        return {}
    del session[_REFUSED]
    return kept


_HOUR_RE = re.compile(r"[0-9]{1,2}")


def _parse_hour(raw):
    """Z-5: час 0..23 строго ASCII-цифрами (``"٣".isdigit()`` — True); иначе None."""
    raw = (raw or "").strip()
    if not _HOUR_RE.fullmatch(raw):
        return None
    hour = int(raw)
    return hour if 0 <= hour <= 23 else None


def _rateplan_pk(post):
    """pk тарифа из формы — строгий UUID; мусор → None (404/ничего), не 500."""
    return rate_plans_mod.parse_uuid(post.get("rateplan"))


def _rateplan_scope(post):
    """Охват тарифа из формы: None — поля нет (не трогать); (True, []) — все
    категории; (False, [StayUnit…]) — выбранные (только существующие pk)."""
    scope = post.get("rate_scope")
    if scope == "all":
        return (True, [])
    if scope != "some":
        return None
    pks = rate_plans_mod.parse_pks(post.getlist("units"))
    return (False, list(StayUnit.objects.filter(pk__in=pks)))

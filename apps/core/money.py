"""KA-M2: разбор суммы, введённой человеком, независимо от языка интерфейса.

«12,50» / «12.50» / «1.234,56» / «1 299» / «12,50 €» → Decimal. Встроенный
`DecimalField(localize=True)` тут не годится: его разбор зависит от активного языка, и при
кабинете на `en` «12,50» читался бы как 1250 (запятая — разделитель тысяч).

Правило (то же, что у `text_check.to_decimal`): группы по три цифры через пробел или
точку — это тысячи («1.234,56», «1 299», «1.234.567»); иначе запятая — десятичный знак.
Одиночная группа через точку без запятой («1.500», «0.125») неоднозначна — остаётся
десятичной, и поле с двумя знаками её отклоняет (ошибка лучше цены ×1000). Точка без групп по три
остаётся десятичной («12.50») — так приходят значения из тестов, Celery и API."""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.utils.translation import gettext_lazy

_THOUSANDS = re.compile(r"-?\d{1,3}(?:[ .]\d{3})+(?:,\d+)?")
_PLAIN = re.compile(r"-?\d+(?:\.\d+)?")


def _ambiguous_dot(s: str) -> bool:
    """«0.125», «1.500» без запятой: одна группа после точки — это может быть и тысяча, и
    дробь. Тихо читать как тысячи нельзя (цена ×1000); оставляем точку десятичной, и
    валидатор поля сам отклонит три знака после запятой — человек увидит ошибку."""
    if "," in s or " " in s:
        return False
    head, *groups = s.lstrip("-").split(".")
    return len(groups) == 1 or head.lstrip("0") == ""


def parse_money(raw) -> Decimal | None:
    """Сумма из строки. Пусто → None; не число → ValueError."""
    if raw is None:
        return None
    if isinstance(raw, Decimal):
        if not raw.is_finite():
            raise ValueError(raw)
        return raw
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        raw = str(raw)
    s = str(raw).replace(" ", " ").replace("€", "").strip()
    if not s:
        return None
    if _THOUSANDS.fullmatch(s) and not _ambiguous_dot(s):
        s = s.replace(".", "").replace(" ", "").replace(",", ".")
    else:
        s = s.replace(" ", "")
        if s.count(",") > 1 or ("," in s and "." in s):
            raise ValueError(raw)
        s = s.replace(",", ".")
    if not _PLAIN.fullmatch(s):
        raise ValueError(raw)
    try:
        return Decimal(s)
    except InvalidOperation as exc:  # pragma: no cover — regex уже отсёк
        raise ValueError(raw) from exc


# UX-D D6.0: верхняя граница суммы формы кабинета (цена допа, проводка журнала, строка
# счёта). Больше — почти наверняка ошибка ввода («123450» вместо «1234,50»).
MAX_FORM_AMOUNT = Decimal("1000000")

# FB-33 27e/27f (ответ владельца 11): общий текст ошибки формы на `ValueError` из
# `parse_amount` — мусор, `NaN`, лишние знаки («12,345») не округляются и не становятся 0 €.
FORM_ERROR = gettext_lazy(
    "Bitte einen gültigen Betrag angeben (z. B. 25,00, höchstens 2 Nachkommastellen)."
)


def parse_amount(raw, *, max_value=MAX_FORM_AMOUNT, allow_negative=False) -> Decimal | None:
    """Сумма формы кабинета: не больше двух знаков после запятой, конечная, в пределах.

    Пусто → None; иначе ValueError — вызывающий показывает ошибку и НЕ пишет запись.
    Раньше формы читали `float(…replace(",", "."))` / `Decimal(…)`: «1.234,50» и мусор
    молча давали 0 €, «1,234» — 1,234 €, а `NaN`/`Infinity` роняли страницу."""
    value = parse_money(raw)
    if value is None:
        return None
    if -value.as_tuple().exponent > 2:
        raise ValueError(raw)  # «1,234» / «1.500»: тысячи или дробь — спросим человека
    if value < 0 and not allow_negative:
        raise ValueError(raw)
    if abs(value) > max_value:
        raise ValueError(raw)
    return value


# --- 34g: сумма из ячейки файла (импорт, прайс-лист) ---------------------------------------

MAX_COLUMN_AMOUNT = Decimal("99999999.99")  # столбцы цен — numeric(10, 2)
_CELL_CURRENCY = re.compile(r"^(?:€|EUR) ?| ?(?:€|EUR)$")
# «1.200»: тысяча двести или один и двадцать. «0,500» и «1234.567» — только дробь.
_CELL_UNCLEAR = re.compile(r"[1-9][0-9]{0,2}[.,][0-9]{3}")
_CELL_SPACED = re.compile(r"[0-9]{1,3}(?: [0-9]{3})+(?:[.,][0-9]+)?")
_CELL_ENGLISH = re.compile(r"[0-9]{1,3}(?:,[0-9]{3})+\.[0-9]+|[0-9]{1,3}(?:,[0-9]{3}){2,}")
_CELL_MAX_LENGTH = 40


def parse_cell_amount(
    raw, *, places: int = 2, max_value: Decimal = MAX_COLUMN_AMOUNT
) -> Decimal | None:
    """FB-33 34g: сумма ячейки CSV или Excel, округлённая до столбца. Пусто → None.

    Файл приходит из чужих программ: сверх `parse_money` понятны «1,200.00», «12,5000»,
    «12,50 EUR», а число Excel — всегда число (формула 11,7691 → 11,77). Неясное («1.200»,
    «1 2»), отрицательное, не число и больше столбца — ValueError: строка идёт в ошибки."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError(raw)
    if isinstance(raw, float):
        value = Decimal(repr(raw))
    else:
        text = re.sub(r"[ \u00a0\u202f]", " ", str(raw)).strip()
        if not text:
            return None
        text = _CELL_CURRENCY.sub("", text, count=1).removeprefix("+")
        if len(text) > _CELL_MAX_LENGTH or not text.isascii() or _CELL_UNCLEAR.fullmatch(text):
            raise ValueError(raw)
        if _CELL_SPACED.fullmatch(text):
            text = text.replace(" ", "")
        elif _CELL_ENGLISH.fullmatch(text):
            text = text.replace(",", "")
        if " " in text:
            raise ValueError(raw)
        if text[:1] in (".", ","):
            text = f"0{text}"
        value = parse_money(text)
    if value is None or not value.is_finite() or value < 0 or value > max_value:
        raise ValueError(raw)
    amount = value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    if amount > max_value or (value and not amount):  # «0,004» стало бы бесплатным
        raise ValueError(raw)
    return amount


def to_cents(value: Decimal) -> int:
    """Сумма с ≤ 2 знаками → центы (без округления: знаки уже проверены)."""
    return int((value * 100).to_integral_value())


def lenient_cents(raw, *, default: int = 0, max_value=MAX_FORM_AMOUNT) -> int:
    """UX-D D6.0b: старые формы, где пусто/мусор = «суммы нет» (депозит, скидка → 0).

    Разбор тот же, что у ``parse_money`` (тысячи «1.234,50», запятая, «€», ведущий «+»):
    раньше эти формы читали ``float(raw.replace(",", "."))`` — «1.234,50» молча давало
    0 €, а «1e999» роняло страницу. Как и прежде, лишние знаки округляются до цента
    («19,999» → 20,00 €, а не 0 — ревью D6.0b); неконечное, отрицательное, больше
    потолка или мусор → ``default``."""
    if isinstance(raw, str):
        raw = raw.strip().lstrip("+")
    try:
        value = parse_money(raw)
    except ValueError:
        return default
    if value is None or not value.is_finite() or value < 0 or value > max_value:
        return default
    return int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

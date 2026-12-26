"""Базовый процессор импорта.

Каждый процессор реализует validate() (dry-run, без записи) и
create_or_update() (запись). Реестр по resource_type — в processors/__init__.py.
"""

import re

# Потолки — столбцы базы: IntegerField и PositiveSmallIntegerField.
MAX_COUNT = 2_147_483_647
MAX_SMALL_COUNT = 32_767

_SPACES = re.compile(r"[ \u00a0\u202f]")
# «12», «12,0», «12.00», «12,0000»; «0,000». Три нуля после другого числа («1.000») сюда не
# входят намеренно: это либо 1000, либо 1.
_PLAIN = re.compile(r"([0-9]+)(?:[.,](?:0{1,2}|0{4,}))?|(0)[.,]000")
# Тысячи, которые нельзя прочесть иначе: «1 200», «1.200,00», «1.234.567».
_THOUSANDS = re.compile(
    r"([0-9]{1,3}(?: [0-9]{3})+)(?:,0+)?"
    r"|([0-9]{1,3}(?:\.[0-9]{3})+),0+"
    r"|([0-9]{1,3}(?:\.[0-9]{3}){2,})"
)
_MAX_LENGTH = 40


def parse_count(value, *, maximum: int = MAX_COUNT) -> int | None:
    """FB-33 34e: целое число ячейки (остаток, количество, проценты). Пусто → None.

    Непонятное («12 Stk», «1.000», «-5», «12,5») — ValueError: строка идёт в ошибки превью,
    а не молча становится «остаток не ограничен»."""
    if value is None:
        return None
    if isinstance(value, float):  # Excel: 12.0, а у формулы и 11.999999999999998
        try:
            whole = round(value)
        except (OverflowError, ValueError) as exc:  # inf, nan
            raise ValueError("not a count") from exc
        if abs(value - whole) > 1e-6:
            raise ValueError("not a count")
        value = whole
    text = _SPACES.sub(" ", str(value)).strip()
    if not text:
        return None
    text = text.removeprefix("+")
    if len(text) > _MAX_LENGTH:
        raise ValueError("not a count")
    match = _PLAIN.fullmatch(text) or _THOUSANDS.fullmatch(text)
    if match is None:
        raise ValueError("not a count")
    digits = next(group for group in match.groups() if group is not None)
    number = int(digits.replace(" ", "").replace(".", ""))
    if number > maximum:
        raise ValueError("not a count")
    return number


def count_errors(data: dict, limits: dict) -> list[str]:
    """Ошибки целых колонок строки; `limits` — поле → потолок."""
    errors = []
    for key, maximum in limits.items():
        try:
            parse_count(data.get(key), maximum=maximum)
        except ValueError:
            errors.append(f"{key} is not a valid number")
    return errors


def cell_text(value) -> str:
    """Текст ячейки: артикул 4711 или размер 38 приходят из Excel числом. Пусто и 0 → ''."""
    return str(value).strip() if value else ""


def sent_fields(fields: dict, data: dict, sources: dict | None = None) -> dict:
    """FB-33 33h3: поля, чьи колонки есть в файле, — только их импорт пишет при ОБНОВЛЕНИИ.

    Нет колонки (или «— ignorieren —») → поле объекта прежнее; колонка есть, а ячейка
    пустая → значение процессора, как раньше. `sources` — поле → колонка, если имена
    разные."""
    sources = sources or {}
    return {key: value for key, value in fields.items() if sources.get(key, key) in data}


def merged_i18n(current: dict | None, data: dict, prefix: str) -> dict:
    """FB-33 33h3: текст по языкам при обновлении — меняются только языки с колонкой
    `<prefix>_<lang>` (пустая ячейка убирает свой язык), прочие остаются."""
    merged = dict(current or {})
    for lang in ("de", "en"):
        key = f"{prefix}_{lang}"
        if key not in data:
            continue
        merged.pop(lang, None)
        if data[key]:
            merged[lang] = str(data[key]).strip()
    return merged


def i18n_lags(before: dict | None, after: dict | None, data: dict, prefix: str) -> bool:
    """FB-33 34e: немецкий текст изменён, а перевод на другой язык остался прежним.

    Язык со своей колонкой в файле не отстал — его дал владелец. Не было немецкого — это
    новый текст, а не изменённый."""
    old = str((before or {}).get("de") or "").strip()
    new = str((after or {}).get("de") or "").strip()
    if not old or old == new:
        return False
    return any(
        str(text or "").strip()
        for lang, text in (after or {}).items()
        if lang != "de" and f"{prefix}_{lang}" not in data
    )


class BaseProcessor:
    model = None

    def validate(self, data: dict) -> list[str]:
        """Вернуть список ошибок для строки. Пустой список — строка валидна."""
        raise NotImplementedError

    def rows_to_lock(self, data: dict, *, update_existing: bool, match_field: str) -> tuple:
        """Что строка изменит из того, что двигает продажа: (акции, [(товар, вариант)]) — для
        `lock_for_sale` на всю пачку (34-CR): файл идёт в своём порядке, корзина — по ключу."""
        return [], []

    def create_or_update(self, data: dict, *, update_existing: bool, match_field: str = "sku"):
        """Создать или обновить объект по данным строки. Вернуть объект.

        match_field — по какому полю искать существующий объект при
        update_existing (поле синхронизации). У найденного объекта, чей перевод отстал от
        нового немецкого текста, — отметка `import_i18n_lagged` (34e, не поле базы).
        """
        raise NotImplementedError

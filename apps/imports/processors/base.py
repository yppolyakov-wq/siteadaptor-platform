"""Базовый процессор импорта.

Каждый процессор реализует validate() (dry-run, без записи) и
create_or_update() (запись). Реестр по resource_type — в processors/__init__.py.
"""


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


class BaseProcessor:
    model = None

    def validate(self, data: dict) -> list[str]:
        """Вернуть список ошибок для строки. Пустой список — строка валидна."""
        raise NotImplementedError

    def create_or_update(self, data: dict, *, update_existing: bool, match_field: str = "sku"):
        """Создать или обновить объект по данным строки. Вернуть объект.

        match_field — по какому полю искать существующий объект при
        update_existing (поле синхронизации).
        """
        raise NotImplementedError

"""Чтение .xlsx/.xlsm через openpyxl (read-only, потоково).

Заголовки берём из первой строки активного листа. Значения отдаём как
есть (числа/даты остаются нативными типами) — конвертация в процессоре.
"""

import datetime as dt
import io
import re

from openpyxl import load_workbook

# В формате ячейки «h» и «s» — часы и секунды; в кавычках, скобках и после «\» — просто текст.
_FORMAT_TEXT = re.compile(r'"[^"]*"|\[[^\]]*\]|[\\_*].')


def _value(cell):
    """Значение ячейки. Дату без времени Excel отдаёт как 00:00 — 34-S: если время в ячейке и не
    показано, это «2026-12-31», а не «2026-12-31 00:00:00» (конец акции — весь этот день)."""
    value = cell.value
    if isinstance(value, dt.datetime) and value.time() == dt.time():
        shown = _FORMAT_TEXT.sub("", (cell.number_format or "").split(";")[0]).lower()
        if "h" not in shown and "s" not in shown:
            return value.date()
    return value


def _cell(value):
    """None → '' (как пустая ячейка CSV); строки strip'аем.

    raw-строка сохраняется в JSONField, поэтому несериализуемые типы
    (datetime/date/time и пр.) приводим к строке. int/float/bool — оставляем.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool | int | float):
        return value
    return str(value)


def _workbook(django_file):
    django_file.open("rb")
    try:
        django_file.seek(0)
    except (OSError, ValueError):
        pass
    data = django_file.read()
    # BytesIO — seekable, нужно openpyxl для распаковки zip даже в read_only
    return load_workbook(io.BytesIO(data), read_only=True, data_only=True)


def read_headers(django_file) -> list[str]:
    """Первая строка активного листа как список заголовков."""
    wb = _workbook(django_file)
    try:
        ws = wb.active
        if ws is None:
            return []
        for row in ws.iter_rows(min_row=1, max_row=1, values_only=True):
            return [str(_cell(c)).strip() for c in row]
        return []
    finally:
        wb.close()


def read_rows(django_file):
    """Стримить строки как dict {header: value} (по аналогии с csv.DictReader)."""
    wb = _workbook(django_file)
    try:
        ws = wb.active
        if ws is None:
            return
        headers: list[str] | None = None
        for cells in ws.iter_rows():
            if headers is None:
                # 34-Z: имя колонки — ровно как в `read_headers`, без `_value`: по нему сопоставляют
                headers = [str(_cell(cell.value)).strip() for cell in cells]
                continue
            row = [_value(cell) for cell in cells]
            # пропускаем полностью пустые строки (xlsx часто тянет хвост)
            if all(c is None or (isinstance(c, str) and not c.strip()) for c in row):
                continue
            data: dict = {}
            for i, header in enumerate(headers):
                if not header:
                    continue
                data[header] = _cell(row[i]) if i < len(row) else ""
            yield data
    finally:
        wb.close()

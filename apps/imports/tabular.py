"""Единая точка чтения табличных файлов импорта (CSV и Excel).

Формат определяется по расширению имени файла. Для CSV учитывается
выбранный разделитель (delimiter_key), для Excel он игнорируется.
"""

import csv
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl.utils.exceptions import InvalidFileException

from . import csvutil, xlsxutil
from .csvutil import EXTRA_CELLS, apply_mapping  # noqa: F401 — реэкспорт для tasks.py

# 34g: файл не читается: не UTF-8 (обычный «CSV» немецкого Excel), битый или переименованный.
UNREADABLE = (ValueError, KeyError, csv.Error, BadZipFile, InvalidFileException, ParseError)

EXCEL_SUFFIXES = (".xlsx", ".xlsm")
CSV_SUFFIXES = (".csv",)


def is_excel(django_file) -> bool:
    name = (getattr(django_file, "name", "") or "").lower()
    return name.endswith(EXCEL_SUFFIXES)


def read_headers(django_file, delimiter_key: str | None = None) -> list[str]:
    if is_excel(django_file):
        return xlsxutil.read_headers(django_file)
    return csvutil.read_headers(django_file, delimiter_key)


def read_rows(django_file, delimiter_key: str | None = None):
    if is_excel(django_file):
        return xlsxutil.read_rows(django_file)
    return csvutil.read_rows(django_file, delimiter_key)

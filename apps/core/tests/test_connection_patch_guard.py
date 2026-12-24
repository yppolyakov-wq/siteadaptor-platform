"""Замок: тесты правят само соединение, а не прокси `django.db.connection`.

Правка прокси через `monkeypatch` запоминает прежнее значение по словарю прокси, где
его нет, и при откате (pytest ≥ 9.2) удаляет атрибут у настоящего соединения: следующие
тесты падают с «no attribute 'schema_name'» или теряют `connection.tenant`.
Править надо `connections["default"]`.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
# любое имя заплатки (`monkeypatch`, `mp`, `m`, `patch.object`) и прокси из любого модуля
# (`connection`, `db.connection`, `cmd.connection`); голый `setattr` прокси — тоже
_PROXY_PATCH = re.compile(
    r"\w\.(?:setattr|delattr|object)\(\s*(?:\w+\.)*connection\s*,"
    r"|(?<![\w.])(?:setattr|delattr)\(\s*(?:\w+\.)*connection\s*,"
)


@pytest.mark.parametrize(
    "call, caught",
    [
        ('monkeypatch.setattr({}, "commit", f)', True),
        ('mp.delattr({}, "tenant")', True),
        ('m.setattr(\n    cmd.{}, "set_tenant", f)', True),
        ('mock.patch.object(db.{}, "commit")', True),
        ('setattr({}, "tenant", None)', True),
        ('monkeypatch.setattr(connections["default"], "commit", f)', False),
        ('monkeypatch.setattr(module, "{}", fake)', False),
        ('getattr({}, "tenant", None)', False),
    ],
)
def test_guard_sees_any_spelling(call, caught):
    # слово подставляется: иначе сторож нашёл бы примеры в этом файле
    assert bool(_PROXY_PATCH.search(call.format("connection"))) is caught


def test_tests_do_not_monkeypatch_the_connection_proxy():
    files = [*(ROOT / "apps").rglob("test*.py"), *(ROOT / "apps").rglob("conftest.py")]
    offenders = []
    for path in sorted(files):
        text = path.read_text(encoding="utf-8")
        # по всему тексту: вызов может быть разбит на строки
        for found in _PROXY_PATCH.finditer(text):
            line = text.count("\n", 0, found.start()) + 1
            offenders.append(f"{path.relative_to(ROOT)}:{line}")
    assert not offenders, offenders

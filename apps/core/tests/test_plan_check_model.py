"""T-29: колонка «Модель» в таблице срезов (решение владельца 2026-12-02).

Механические срезы (мёртвый код, msgid, однотипная правка по образцу, перенос эталонов) — на
младшей модели; план, ревью и срезы с выбором поведения — на старшей. Модель среза пишется в
таблице плана, её читают `plan_check` (значение допустимо) и текст запуска (исполнитель — эта модель).
Таблица без колонки читается как раньше.
"""

import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


HEAD7 = "| Срез | Зависит от | Свои файлы | Общие файлы | Эталоны | Ветка | Модель |\n|---|---|---|---|---|---|---|\n"
PLAN7 = (
    "## Срезы\n\n" + HEAD7 + "| C1 | — | `apps/core/list_blocks.py` | — | 0 | | sonnet |\n"
    "| C2 | C1 | `apps/core/vat.py` | — | 0 | | |\n"
)
PLAN6 = (
    "## Срезы\n\n| Срез | Зависит от | Свои файлы | Общие файлы | Эталоны | Ветка |\n"
    "|---|---|---|---|---|---|\n| C1 | — | `apps/core/money.py` | — | 0 | |\n"
)


def test_model_column_is_read_and_optional():
    pc = _load("plan_check")
    got = {s.name: s.model for s in pc.parse(PLAN7)}
    assert got == {"C1": "sonnet", "C2": ""}
    assert not pc.table_errors(PLAN7)
    assert [s.model for s in pc.parse(PLAN6)] == [""] and not pc.table_errors(PLAN6)


def test_unknown_model_is_a_table_error():
    pc = _load("plan_check")
    bad = PLAN7.replace("| sonnet |", "| gpt |")
    assert any("модель" in e for e in pc.table_errors(bad))


def test_brief_names_the_executor_model():
    sb = _load("session_brief")
    cheap = sb.brief(PLAN7, "C1", "20", "docs/x.md", "claude/s20")
    assert "Исполнитель среза — `sonnet`" in cheap and 'model: "sonnet"' in cheap
    assert "механический" in cheap and "стоп и вопрос" in cheap
    default = sb.brief(PLAN7, "C2", "20", "docs/x.md", "claude/s20")
    assert "Исполнитель среза — `sonnet`" not in default

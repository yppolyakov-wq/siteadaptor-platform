"""Замок разбора таблицы шагов `scripts/agent_steps.py` (T-25.4, 2026-11-30).

Срез M6c2b: 85 $ за один срез; исполнитель на 401 шаг дошёл до 544 тыс. токенов контекста. Чтение
из кэша = шаги × контекст, а контекст растёт с каждым шагом — выходит квадрат числа шагов. Доли
считались вручную; теперь сессия видит своего самого дорогого агента сама.
"""

import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]

HANDOFF = (
    "- **Стопка 18 — срез M6c2b**\n"
    "    | Агент | Шагов (вызовов) | Контекст в конце (токены харнесса) |\n"
    "    |---|---|---|\n"
    "    | И1 черновик и писатель (3 захода) | 157 + 117 + 127 | 544 тыс. |\n"
    "    | И3 переводы | 46 | 207 тыс. |\n"
    "    | a11y-architect | 32 | 104 тыс. |\n"
    "    | координатор | ≈ 66 | счётчик контекста недоступен |\n"
    "- **Стопка 18 — срез M6c2a**\n"
    "    | Агент | Шагов | Контекст в конце |\n"
    "    |---|---|---|\n"
    "    | исполнитель M6c2a | 70 | 237 тыс. |\n"
)


def _mod():
    spec = importlib.util.spec_from_file_location(
        "agent_steps", ROOT / "scripts" / "agent_steps.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_parses_sums_of_passes_approximations_and_missing_context():
    rows = _mod().tables(HANDOFF)[0]
    assert [(r["agent"], r["steps"], r["context"]) for r in rows] == [
        ("И1 черновик и писатель (3 захода)", 401, 544_000),
        ("И3 переводы", 46, 207_000),
        ("a11y-architect", 32, 104_000),
        ("координатор", 66, None),
    ]
    # вторая таблица файла — отдельной группой, а не в общей куче
    assert [r["agent"] for r in _mod().tables(HANDOFF)[1]] == ["исполнитель M6c2a"]


def test_reading_grows_with_steps_times_context_and_shares_add_up():
    m = _mod()
    rows = m.shares(m.tables(HANDOFF)[0])
    by = {r["agent"]: r for r in rows}
    # чтение ≈ шаги × средний контекст (от базы до конечного)
    assert by["И3 переводы"]["read"] == 46 * (m.BASE_CONTEXT + 207_000) // 2
    assert rows[0]["agent"].startswith("И1") and rows[0]["share"] > 80
    assert by["координатор"]["read"] is None  # контекст не записан — не домысливаем
    assert sum(r["share"] for r in rows if r["share"] is not None) in (99, 100, 101)


def test_report_flags_agents_over_the_cap_and_unmeasured_ones():
    m = _mod()
    text = m.report(HANDOFF)
    assert "И1 черновик и писатель" in text and "выше потолка" in text
    assert f"{m.MAX_STEPS} шагов" in text and "250 тыс." in text
    # агент в пределах потолка не помечается; неизмеренный назван прямо
    assert "И3 переводы" in text and text.count("выше потолка") == 1
    assert "не измерен" in text
    assert "таблиц шагов не найдено" in m.report("# передача без таблиц\n")


# --- T-40 (2026-12-06): потолок по роли — координатор 200 шагов, `sonnet` только по контексту -----


def test_cap_depends_on_the_role_and_model():
    m = _mod()
    text = m.report(
        "| Агент | Шагов | Контекст в конце |\n|---|---|---|\n"
        "| Координатор 20c (opus) | 190 | 150 тыс |\n"
        "| Executor slice M7d (sonnet) | 180 | 244 тыс |\n"
        "| Executor slice X (sonnet) | 60 | 260 тыс |\n"
        "| Executor slice Y (opus) | 160 | 120 тыс |\n"
    )
    flagged = [ln for ln in text.splitlines() if "выше потолка" in ln]
    assert len(flagged) == 2 and "slice X" in " ".join(flagged) and "slice Y" in " ".join(flagged)


# --- T-67 (2026-12-13): заголовок в нижнем регистре (§44) читается; таблица agent_reads — нет ------


def test_lowercase_header_is_read_and_agent_reads_table_is_not():
    m = _mod()
    found = m.tables(
        "| агент | шагов | контекст в конце |\n|---|---|---|\n"
        "| исполнитель 23b | 120 | 200 тыс |\n"
        "\n"
        "| агент | модель | шагов | чтений до правки | карта | контекст в конце |\n|---|---|---|---|---|---|\n"
        "| ревьюер | sonnet | 40 | 12 | да | 90 тыс |\n"
    )
    assert found == [[{"agent": "исполнитель 23b", "steps": 120, "context": 200_000}]]
    assert m.tables(HANDOFF)[0][0]["steps"] == 157 + 117 + 127  # прежний заголовок с заглавной

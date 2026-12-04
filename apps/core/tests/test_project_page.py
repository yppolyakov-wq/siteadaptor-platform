"""T-34: страница-карта проекта для владельца — данные считаются из репозитория, а не пишутся.

Владелец видит проект по документам, которые пишут сессии; документ отстаёт молча (T-32).
`scripts/project_page.py` собирает области (из карт), связи (из импортов), правки (из git), находки
(из журнала) и расход (из статистики) в момент запуска и подставляет в шаблон страницы.
"""

import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]


def _mod():
    scripts = str(ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    spec = importlib.util.spec_from_file_location(
        "project_page", ROOT / "scripts" / "project_page.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["project_page"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_file_belongs_to_map_that_names_it_most():
    pp = _mod()
    maps = {
        "a": "`apps/x/one.py` и ещё `apps/x/one.py::f`, `apps/x/shared.py`",
        "b": "`apps/x/shared.py`, `apps/x/shared.py::g`, `apps/x/tests/test_one.py`",
    }
    assert pp.owners(maps) == {"apps/x/one.py": "a", "apps/x/shared.py": "b"}


def test_links_count_imports_between_areas_without_direction():
    pp = _mod()
    owner = {"apps/a.py": "a", "apps/b.py": "b", "apps/b2.py": "b"}
    index = {
        "apps/a.py": {"apps/b.py", "apps/b2.py", "apps/free.py"},
        "apps/b.py": {"apps/a.py", "apps/b2.py"},
        "__strings__": {},
        "__broken__": set(),
    }
    assert pp.links(index, owner) == {("a", "b"): 3}


STATS = (
    "| Дата | Стопка | Коммитов | Ревью | Доля | Коммитов плана | Находки: план | дифф | после мержа | Красных CI | Расход, $ | Исп. |\n"
    "|---|---|---|---|---|---|---|---|---|---|---|---|\n"
    "| 2026-11-21 | FB-33 стопки 4–6 (база) | 82 | 23 | 28 % | 0 | — | — | — | — | — | — |\n"
    "| 2026-11-22 | T-13 (инструменты) | 30 | 3 | 10 % | 2 | 0 | 0 | 1 | 0 | — | — |\n"
    "| 2026-11-24 | FB-33 стопка 13 | 82 | 35 | 43 % | 11 | 6 | 9 | 1 | 0 | 197.46 | ≈80 % |\n"
)


def test_stats_rows_take_product_stacks_only():
    pp = _mod()
    rows = pp.stats_rows(STATS)
    assert [r["stack"] for r in rows] == ["4–6", "13"]
    assert rows[0]["cost"] is None and rows[0]["after_merge"] is None
    assert rows[1] == {
        "stack": "13",
        "date": "2026-11-24",
        "commits": 82,
        "review": 35,
        "after_merge": 1,
        "red_ci": 0,
        "cost": 197.46,
    }


def test_queue_reads_stack_rows():
    pp = _mod()
    text = "| № | Статус | Вес | Срезы | Что |\n|---|---|---|---|---|\n| 19 | в main | 18 | M6d1 | Kombi |\n| 20 | дальше | 19 | M7 | уборка |\n"
    assert pp.queue(text) == [
        {"stack": "19", "status": "в main", "what": "Kombi"},
        {"stack": "20", "status": "дальше", "what": "уборка"},
    ]


def test_template_has_data_slot_and_both_themes():
    text = (ROOT / "scripts" / "project_page_template.html").read_text(encoding="utf-8")
    assert text.count("/*DATA*/null") == 1
    assert "prefers-color-scheme: dark" in text and ':root[data-theme="dark"]' in text

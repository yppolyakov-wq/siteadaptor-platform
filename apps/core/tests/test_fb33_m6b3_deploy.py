"""FB-33 M6b3 (план `docs/fb33-m6-plan-2026-11-27.md` §8.1, §15 №88): шаг деплоя переноса
своих структур `migrate_object_structures`.

Перенос идёт по всем схемам и пишет строки объектов, поэтому он — под общей блокировкой
операций над схемами (`run_locked`, как миграции схем) и ПОСЛЕДНИЙ из шагов переноса: его
кандидат строится по итогу `materialize_page_axes` и чисток формата блоков (Р3-A11).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
COMMAND = "migrate_object_structures"


def _manage_lines(text: str) -> list[tuple[int, str]]:
    return [
        (n, ln)
        for n, ln in enumerate(text.splitlines())
        if "manage.py" in ln and not ln.lstrip().startswith(("#", "echo"))
    ]


@pytest.mark.xfail(strict=True, reason="M6b3/C2: шаг деплоя переноса ещё не добавлен")
def test_deploy_sh_migrate_structures_locked_and_last():
    text = (ROOT / "scripts" / "deploy.sh").read_text()
    lines = _manage_lines(text)
    runs = [(n, ln) for n, ln in lines if re.search(rf"\b{COMMAND}\b(?!\s+--(residue|undo))", ln)]
    assert len(runs) == 1, runs
    at, line = runs[0]
    assert "run_locked" in line, line
    assert line.index("run_locked") < line.index(COMMAND), line
    # последний из шагов переноса: после него — только его собственный `--residue`
    after = [ln for n, ln in lines if n > at]
    assert all(COMMAND in ln for ln in after), after
    for step in ("materialize_page_axes", "detach_quick_links", "drop_stray_site_search"):
        assert any(step in ln for n, ln in lines if n < at), step
    # сбой не останавливает деплой молча: предупреждение в сводке
    tail = text[text.index(line) :]
    assert f'warn_step "{COMMAND}"' in tail
    assert "--undo" in text[: text.index(line)] or "--undo" in tail, "откат описан рядом"

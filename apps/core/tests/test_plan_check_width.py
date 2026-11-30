"""Замок ширины среза в `scripts/plan_check.py` (T-25.2, 2026-11-30).

Отдельным файлом: ветка стопки 18 дописывает свои замки в конец `test_plan_check.py`, общий хвост
файла давал конфликт слияния.
"""

import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]
HEAD = (
    "## 3. Срезы\n\n| Срез | Зависит от | Свои файлы | Общие файлы | Эталоны | Ветка |\n"
    "|---|---|---|---|---|---|\n"
)


def _mod():
    spec = importlib.util.spec_from_file_location("plan_check", ROOT / "scripts" / "plan_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _plan(*lines):
    return _mod().parse(HEAD + "\n".join(lines) + "\n")


def test_wide_slice_is_a_warning_not_a_failure():
    # Срез M6c2b: 13 файлов в строке, вырос до 41 файла и 4600 строк; исполнитель — 401 шаг.
    m = _mod()
    wide = ", ".join(f"`apps/core/f{n}.py`" for n in range(m.MAX_SLICE_FILES + 1))
    slices = _plan(f"| W | — | {wide} | — | 0 | |", "| N | — | `apps/core/z.py` | — | 0 | |")
    notes = m.width_notes(slices)
    assert len(notes) == 1 and notes[0].startswith("W:") and str(m.MAX_SLICE_FILES + 1) in notes[0]
    # идущая стопка не должна сломаться: в расхождения плана ширина не входит
    assert not any(
        "W" in found and "шир" in found for found in m.check(slices, exists=lambda p: True)
    )
    # срез, уже отданный на ветку, поздно делить — о нём молчим
    done = _plan(f"| W | — | {wide} | — | 0 | `claude/x-w` |")
    assert m.width_notes(done) == []

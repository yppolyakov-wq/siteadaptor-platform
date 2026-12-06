"""FB-33 M6b3 (план `docs/fb33-m6-plan-2026-11-27.md` §8.1, §15 №88): шаг деплоя переноса
своих структур `migrate_object_structures`.

Перенос идёт по всем схемам и пишет строки объектов, поэтому он — под общей блокировкой
операций над схемами (`run_locked`, как миграции схем) и ПОСЛЕДНИЙ из шагов переноса: его
кандидат строится по итогу `materialize_page_axes` и чисток формата блоков (Р3-A11).

Шаг — функция bash `migrate_structures_step`; замок (ревью №9) не только читает текст, но и
исполняет её с заглушками `$COMPOSE` / `warn_step`: код выхода ≠ 0 — предупреждение в сводке,
0 — нет; `--residue` — при коде ≠ 0 (по всем схемам, для сведения; O2/18d-5, ревью O2 №4).
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
COMMAND = "migrate_object_structures"
STEP = "migrate_structures_step"


def _text() -> str:
    return (ROOT / "scripts" / "deploy.sh").read_text()


def _manage_lines(text: str) -> list[tuple[int, str]]:
    return [
        (n, ln)
        for n, ln in enumerate(text.splitlines())
        if ("manage.py" in ln or ln.strip() == STEP) and not ln.lstrip().startswith(("#", "echo"))
    ]


def _step_body(text: str) -> str:
    found = re.search(rf"^{STEP}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
    assert found, f"функция {STEP} в deploy.sh"
    return found.group(0)


def test_deploy_sh_migrate_structures_locked_and_last():
    text = _text()
    body = _step_body(text)
    runs = [
        ln for ln in body.splitlines() if re.search(rf"\b{COMMAND}\b(?!\s+--(?:residue|undo))", ln)
    ]
    runs = [ln for ln in runs if "manage.py" in ln and not ln.lstrip().startswith("echo")]
    assert len(runs) == 1, runs
    line = runs[0]
    assert "run_locked" in line and line.index("run_locked") < line.index(COMMAND), line
    # вызов шага — в main, последним из шагов переноса
    main = text[text.index("\nmain() {") :]
    lines = _manage_lines(main)
    calls = [n for n, ln in lines if ln.strip() == STEP]
    assert len(calls) == 1, "шаг вызывается один раз"
    at = calls[0]
    assert not [ln for n, ln in lines if n > at], "после переноса шагов переноса нет"
    for step in ("materialize_page_axes", "detach_quick_links", "drop_stray_site_search"):
        assert any(step in ln for n, ln in lines if n < at), step


def _run_step(tmp_path, run_rc: int, residue_rc: int) -> tuple[list[str], list[str]]:
    log = tmp_path / "calls.log"
    script = "\n".join(
        [
            "set -euo pipefail",
            "DEPLOY_WARNS=()",
            'warn_step() { DEPLOY_WARNS+=("$1"); }',
            'LOCK_ENV="-e OPS_LOCK_TIMEOUT=9"',
            "fake_compose() {",
            f'  echo "$*" >> "{log}"',
            f'  case "$*" in *--residue*) return {residue_rc};; *) return {run_rc};; esac',
            "}",
            "COMPOSE=fake_compose",
            _step_body(_text()),
            STEP,
            'for w in "${DEPLOY_WARNS[@]+"${DEPLOY_WARNS[@]}"}"; do echo "WARN=$w"; done',
        ]
    )
    done = subprocess.run(
        [shutil.which("bash") or "bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    warns = [ln[5:] for ln in done.stdout.splitlines() if ln.startswith("WARN=")]
    return warns, log.read_text().splitlines()


@pytest.mark.parametrize(
    ("run_rc", "residue_rc", "want", "residue_runs"),
    [
        # O2/18d-5: перенос сам сверяет остаток (M6b3.1 R3) — «0» значит и остатка нет,
        # второй обход не нужен; сбой — одно предупреждение, остаток уже в его выводе
        (0, 0, [], False),
        (0, 1, [], False),
        # ревью O2 №4: сбой / срок — сверка переноса только по дошедшим схемам: остаток по
        # всем — для сведения, без второго WARN
        (1, 0, [COMMAND], True),
        (1, 1, [COMMAND], True),
        # блокировку не дождались — перенос не шёл: остаток — для сведения, без второго WARN
        (75, 0, [COMMAND], True),
        (75, 1, [COMMAND], True),
    ],
)
def test_deploy_step_warns_by_exit_code(tmp_path, run_rc, residue_rc, want, residue_runs):
    warns, calls = _run_step(tmp_path, run_rc, residue_rc)
    assert warns == want
    assert len(calls) == (2 if residue_runs else 1), calls
    assert "run_locked" in calls[0] and "OPS_LOCK_TIMEOUT" in calls[0]
    # O2/18c-5: шаг ограничен по времени — бюджет команде, она останавливается между схемами
    assert re.search(rf"\b{COMMAND} --max-seconds \S+$", calls[0].rstrip()), calls[0]
    if residue_runs:
        assert calls[1].rstrip().endswith(f"{COMMAND} --residue")


@pytest.mark.parametrize("run_rc", [1, 2])
def test_deploy_step_residue_for_failed_schema(tmp_path, run_rc):
    """Ревью O2 №4: перенос упал или не дошёл до схем (срок) — его остаток только по дошедшим;
    `--residue` по всем — для сведения, без второго предупреждения."""
    warns, calls = _run_step(tmp_path, run_rc, 1)
    assert warns == [COMMAND]
    assert len(calls) == 2, calls
    assert calls[1].rstrip().endswith(f"{COMMAND} --residue")

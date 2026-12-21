"""FB-33 30b: состояние CI по коммиту — одна точка для перехватчиков `stop-guard` и `push-burst-guard`.

Считаются только прогоны `ci.yml` (FB-33 31a: чужой workflow — не наш CI). `runs_state(sha)` — для просьбы
«своди» (T-47): состояние последнего прогона, прежний успех красный перезапуск не закрывает. `last_completed(sha)` — для пуша в ветку стопки (A5): итог последнего ЗАВЕРШЁННОГО прогона
верхушки, таймаут 5 с. Любой сбой (`gh` нет, сеть, разбор) — None, «не узнать»:
`stop-guard` называет это пунктом, `push-burst-guard` (подсказка) молчит.
"""

import json
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
REPO = "yppolyakov-wq/siteadaptor-platform"
PUSH_TIMEOUT = 5
#: итоги, при которых верхушка красная; `cancelled` — нет: прогон заместил более новый пуш
RED = ("failure", "timed_out", "startup_failure")


def _runs(query: str, timeout: float):
    """Список прогонов `actions/workflows/ci.yml/runs?<query>`; None — не узнать."""
    try:
        done = subprocess.run(
            ["gh", "api", f"repos/{REPO}/actions/workflows/ci.yml/runs?{query}"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            cwd=ROOT,
        )
        runs = json.loads(done.stdout or "{}").get("workflow_runs")
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return None
    return runs if isinstance(runs, list) else None


def runs_state(sha: str, timeout: float = 20):
    """(status, conclusion) последнего прогона коммита; («нет прогона», "") — прогонов нет; None — не узнать."""
    if not sha:
        return None
    runs = _runs(f"head_sha={sha}&per_page=1", timeout)
    if runs is None:
        return None
    if not runs:
        return ("нет прогона", "")
    if not isinstance(runs[0], dict):
        return None
    return (str(runs[0].get("status")), str(runs[0].get("conclusion") or ""))


def last_completed(sha: str, timeout: int = PUSH_TIMEOUT):
    """Итог (`conclusion`) последнего завершённого прогона коммита; None — нет такого или не узнать."""
    if not sha:
        return None
    runs = _runs(f"head_sha={sha}&status=completed&per_page=1", timeout)
    if not runs or not isinstance(runs[0], dict):
        return None
    return str(runs[0].get("conclusion") or "") or None

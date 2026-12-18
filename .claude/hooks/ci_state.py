"""FB-33 30b: состояние CI по коммиту — одна точка для перехватчиков `stop-guard` и `push-burst-guard`.

`runs_state(sha)` — для просьбы «своди» (T-47): успех любого прогона коммита — зелёный, иначе состояние
последнего. `last_completed(sha)` — для пуша в ветку стопки (A5): итог последнего ЗАВЕРШЁННОГО прогона
верхушки, таймаут 5 с. Любой сбой (`gh` нет, сеть, разбор) — None: перехватчик ведёт себя как без сети.
"""

import json
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
REPO = "yppolyakov-wq/siteadaptor-platform"
PUSH_TIMEOUT = 5


def _runs(query: str, timeout: int):
    """Список прогонов `actions/runs?<query>`; None — не узнать."""
    try:
        done = subprocess.run(
            ["gh", "api", f"repos/{REPO}/actions/runs?{query}"],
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


def runs_state(sha: str, timeout: int = 20):
    """(status, conclusion) прогонов коммита; («нет прогона», "") — прогонов нет; None — не узнать."""
    runs = _runs(f"head_sha={sha}&per_page=10", timeout)
    if runs is None:
        return None
    if not runs:
        return ("нет прогона", "")
    if any(run.get("conclusion") == "success" for run in runs):
        return ("completed", "success")
    return (str(runs[0].get("status")), str(runs[0].get("conclusion") or ""))


def last_completed(sha: str, timeout: int = PUSH_TIMEOUT):
    """Итог (`conclusion`) последнего завершённого прогона коммита; None — нет такого или не узнать."""
    if not sha:
        return None
    runs = _runs(f"head_sha={sha}&status=completed&per_page=1", timeout)
    if not runs or not isinstance(runs[0], dict):
        return None
    return str(runs[0].get("conclusion") or "") or None

"""FB-33 30b: состояние CI по коммиту — одна точка для перехватчиков `stop-guard` и `push-burst-guard`.

Считаются только прогоны `ci.yml` (FB-33 31a: чужой workflow — не наш CI; 34a: короткий прогон документов
`ci-docs.yml` — тоже не он, у коммита документов «нет прогона»). `runs_state(sha)` — для просьбы
«своди» (T-47): состояние последнего прогона, прежний успех красный перезапуск не закрывает. `last_completed(sha)` — для пуша в ветку стопки (A5): итог последнего ЗАВЕРШЁННОГО прогона
верхушки, таймаут 5 с. `branch_conclusion(ветка)` (34a) — то же, когда верхушка — документы: у неё
прогона нет, говорит последний прогон кода ветки. `not_green(sha)` (34a) — для свода в `main`: почему коммит
не имеет успешного полного прогона. Любой сбой (`gh` нет, сеть, разбор) — None, «не узнать»:
`stop-guard` называет это пунктом, `push-burst-guard` (подсказка) молчит.
"""

import json
import pathlib
import subprocess
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parents[2]
REPO = "yppolyakov-wq/siteadaptor-platform"
PUSH_TIMEOUT = 5
#: итоги, при которых верхушка красная; `cancelled` — нет: прогон заместил более новый пуш
RED = ("failure", "timed_out", "startup_failure")
NO_RUN = ("нет прогона", "")
#: как получить полный прогон, если верхушка — одни документы (FB-33 34a)
HOW_FULL = (
    "у коммита нет полного прогона ci.yml (менялись одни документы, или прогон ещё не создан). Полный прогон: "
    "закоммить файл `.github/full-ci/<ветка, «/» → «-»>.txt` и запушь ветку"
)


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
        return NO_RUN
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


def branch_conclusion(branch: str, timeout: float = PUSH_TIMEOUT):
    """Итог последнего прогона ветки, который что-то сказал: замещённые (`cancelled`) пропускаем; идущий или
    ждущий — None (итога ещё нет, старый красный под ним — уже не новость)."""
    if not branch:
        return None
    name = urllib.parse.quote(branch, safe="")
    for run in _runs(f"branch={name}&per_page=10", timeout) or []:
        if not isinstance(run, dict):
            return None
        if run.get("conclusion") != "cancelled":
            return str(run.get("conclusion") or "") or None
    return None


def not_green(sha: str, timeout: float) -> str:
    """Почему у коммита нет успешного полного прогона; пусто — есть. «Не узнать» — тоже причина."""
    state = runs_state(sha, timeout)
    if state is None:
        return "состояние CI не узнать (gh или сеть) — повтори команду"
    if state == NO_RUN:
        return HOW_FULL
    if state != ("completed", "success"):
        return f"полный прогон ci.yml не зелёный: {state[0]} {state[1]}".strip()
    return ""

#!/usr/bin/env python3
"""T-47: просьбу «своди» нельзя оставить последним словом хода, пока работа не доведена.

Stop-перехватчик. Сессия SE-5a.1 попросила «своди» при красном CI и красном списке закрытия; стопка 18
— не влив последний срез. Правило «перед просьбой о своде — зелёный CI, свежий main, закрытие» жило в
тексте задания. Здесь: последнее сообщение сессии называет «своди» → перехватчик сам смотрит факты
(незакоммиченное, незапушенное, свежий `origin/main` в ветке, CI на верхушке, список закрытия стопки,
чей план называет эту ветку) и, если что-то не так, возвращает сессию к работе со списком.

T-46.6: сессия, которая ждёт слова владельца «эталоны меняй» (в «ёлочках», раньше «своди»), заканчивает ход без
промежуточного пуша — незапушенное и CI не держат; незакоммиченное, свежий main и список закрытия — держат.

Держит один раз за ход (`stop_hook_active`): второй раз сессия останавливается — но уже увидев список,
и обязана написать владельцу честно, что не готово. Сбой перехватчика или «не знаю» (CI не ответил)
остановку не держит.
"""

import json
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
REPO = "yppolyakov-wq/siteadaptor-platform"
_ASK = re.compile(r"«своди»")
_TAIL = 600_000


# T-46.6: сессия просит у владельца «эталоны меняй» раньше «своди» — она ждёт пересъёма, а не просит свода
_WAIT = re.compile(r"«\s*эталоны\s+меняй\s*»", re.I)


def asks(text: str) -> bool:
    return bool(_ASK.search(text))


def waits(text: str) -> bool:
    """Сессия ждёт слова «эталоны меняй» (T-46.6): оно в «ёлочках» и стоит раньше просьбы «своди».

    Ревью T-46.6: «продолжай» и слово после «своди» ожиданием не считаются — иначе обычная фраза
    («пишите «своди»; если нужно — «продолжай»») снимала проверки стопа."""
    wait = _WAIT.search(text)
    ask = _ASK.search(text)
    return bool(wait) and (ask is None or wait.start() < ask.start())


def last_assistant(transcript: str) -> str:
    """Текст последнего сообщения сессии (не субагента) из журнала; пусто — не прочитать."""
    path = pathlib.Path(transcript) if transcript else None
    try:
        if not path or not path.is_file():
            return ""
        with path.open("rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - _TAIL))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        if '"assistant"' not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("type") != "assistant" or row.get("isSidechain"):
            continue
        content = (row.get("message") or {}).get("content")
        if isinstance(content, str):
            return content
        text = " ".join(
            str(b.get("text") or "")
            for b in content or []
            if isinstance(b, dict) and b.get("type") == "text"
        ).strip()
        if text:
            return text
    return ""


def problems(state: dict) -> list[str]:
    """Что не доведено. Ветка не впереди `main` — сводить нечего, вопросов нет."""
    if not state.get("ahead"):
        return []
    out = []
    if state.get("dirty"):
        out.append("есть незакоммиченные изменения")
    if state.get("unpushed"):
        out.append(f"верхний коммит не запушен (коммитов: {state['unpushed']})")
    if not state.get("has_main"):
        out.append("в ветку не влит свежий origin/main")
    ci = state.get("ci")
    if ci and tuple(ci) != ("completed", "success"):
        out.append(f"CI на верхушке не зелёный: {ci[0]} {ci[1] or ''}".strip())
    if state.get("close"):
        out.append("список закрытия красный: " + ", ".join(state["close"]))
    return out


def decision(payload: dict, text: str, state: dict):
    if payload.get("stop_hook_active") or not asks(text):
        return None
    if waits(text):
        # ждёт слова владельца: CI до пересъёма эталонов заведомо красный, промежуточный пуш не нужен
        # (26-C2, `85ce8ec`); незакоммиченное, свежий main и список закрытия держат и здесь
        state = {**state, "unpushed": 0, "ci": None}
    found = problems(state)
    if not found:
        return None
    return {
        "decision": "block",
        "reason": "Ты просишь «своди», но не доведено (T-47): "
        + "; ".join(found)
        + ". Доведи это сейчас. Если довести нельзя (ждёшь CI, нужен ответ владельца) — не проси "
        "«своди», а напиши владельцу честно: что готово, что нет и чего ждёшь.",
    }


def _git(*args: str, timeout: int = 15) -> tuple[int, str]:
    try:
        done = subprocess.run(
            ["git", *args], capture_output=True, text=True, timeout=timeout, check=False, cwd=ROOT
        )
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return done.returncode, done.stdout.strip()


def _ci(sha: str):
    try:
        done = subprocess.run(
            ["gh", "api", f"repos/{REPO}/actions/runs?head_sha={sha}&per_page=10"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            cwd=ROOT,
        )
        runs = json.loads(done.stdout or "{}").get("workflow_runs")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if runs is None:
        return None
    if not runs:
        return ("нет прогона", "")
    if any(run.get("conclusion") == "success" for run in runs):
        return ("completed", "success")
    return (str(runs[0].get("status")), str(runs[0].get("conclusion") or ""))


def _close(branch: str) -> list[str]:
    """Красные пункты списка закрытия стопки «в работе», чей план называет эту ветку."""
    try:
        text = (ROOT / "docs" / "fb33-map.md").read_text(encoding="utf-8")
    except OSError:
        return []
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not line.startswith("|") or len(cells) != 6 or cells[1] != "в работе":
            continue
        plan = re.search(r"`([\w.-]*plan[\w.-]*\.md)`", line)
        path = ROOT / "docs" / plan.group(1) if plan else None
        try:
            if not path or branch not in path.read_text(encoding="utf-8"):
                continue
            done = subprocess.run(
                [
                    sys.executable,
                    "scripts/stack_close.py",
                    "--stack",
                    cells[0],
                    "--plan",
                    str(path),
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
                cwd=ROOT,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        red = re.findall(r"^  ✗ ([^—\n]+?)(?: — |$)", done.stdout, re.M)
        return [name.strip() for name in red if name.strip() != "ветка в main"]
    return []


def gather() -> dict:
    code, branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    if code or branch in ("main", "HEAD", ""):
        return {"ahead": 0}
    _git("fetch", "-q", "origin", "main", timeout=20)
    ahead = int(_git("rev-list", "--count", "origin/main..HEAD")[1] or 0)
    code, count = _git("rev-list", "--count", f"origin/{branch}..HEAD")
    unpushed = int(count or 0) if code == 0 else ahead
    return {
        "dirty": bool(_git("status", "--porcelain")[1]),
        "unpushed": unpushed,
        "ahead": ahead,
        "has_main": _git("merge-base", "--is-ancestor", "origin/main", "HEAD")[0] == 0,
        "ci": _ci(_git("rev-parse", "HEAD")[1]) if ahead and not unpushed else None,
        "close": _close(branch) if ahead else [],
    }


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        text = last_assistant(str(payload.get("transcript_path") or ""))
        if payload.get("stop_hook_active") or not asks(text):
            return 0
        found = decision(payload, text, gather())
    except Exception:  # noqa: BLE001 — сбой перехватчика не должен держать сессию
        return 0
    if found:
        print(json.dumps(found, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

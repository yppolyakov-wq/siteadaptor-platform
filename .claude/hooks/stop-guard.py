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
и обязана написать владельцу честно, что не готово.

FB-33 31a: «не знаю» — не «всё в порядке». Сбой git, `gh`, карты, плана, списка закрытия или самого
перехватчика при просьбе «своди» — пункт «не определить» в том же отказе; сессию без сети он не запирает
(один раз за ход). Молча пропускается только то, где просьбы не видно: вход или журнал не прочитан.
Весь сбор укладывается в `DEADLINE` — таймаут самого хука клиент считает пропуском.
"""

import json
import pathlib
import re
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
REPO = "yppolyakov-wq/siteadaptor-platform"
DEADLINE = 100  # секунд на весь сбор; таймаут хука в `.claude/settings.json` — 120
FAILED = -1  # код `_git`, когда git не ответил: не путать с честной 1 у `merge-base --is-ancestor`
CI_UNKNOWN = ("unknown", "")  # спрашивали и не узнали; None — не спрашивали
FULL_CI = "верхушка из одних документов: полный прогон даёт коммит файла `.github/full-ci/<ветка>.txt` (34a)"
STALE = "fetch не удался — сверка по старым origin/*"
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
    """Что не доведено. Ветка честно не впереди `main` и всё запушено — сводить нечего, вопросов
    нет (31-ABR: ноль на origin при незапушенных коммитах — не «нечего»); None в любом
    поле — «не определить» (31a), отдельный пункт; `unknown` — готовые пункты сбора."""
    out = list(state.get("unknown") or [])
    ahead = state.get("ahead")
    if ahead is None:
        out.append("состояние ветки не определить (git)")
    elif not ahead and state.get("unpushed", 0) == 0:
        return out
    dirty, unpushed, has_main = (state.get(k) for k in ("dirty", "unpushed", "has_main"))
    if dirty is None:
        out.append("незакоммиченное не определить (git status)")
    elif dirty:
        out.append("есть незакоммиченные изменения")
    if unpushed is None:
        out.append("незапушенное не определить (git)")
    elif unpushed:
        out.append(f"верхний коммит не запушен (коммитов: {unpushed})")
    if has_main is None:
        out.append("не определить, влит ли свежий origin/main (git)")
    elif not has_main:
        out.append("в ветку не влит свежий origin/main")
    ci = tuple(state.get("ci") or ())
    if ci == CI_UNKNOWN:
        out.append(
            f"CI не узнать (gh/сеть) — сверь: gh api 'repos/{REPO}/actions/workflows/ci.yml/runs?head_sha=<sha>'"
        )
    elif ci and ci != ("completed", "success"):
        hint = f" — {FULL_CI}" if ci[0] == "нет прогона" else ""
        out.append(f"CI на верхушке не зелёный: {ci[0]} {ci[1] or ''}".strip() + hint)
    close = state.get("close")
    if close is None:
        out.append("список закрытия не прочитан (scripts/stack_close.py)")
    elif close:
        out.append("список закрытия красный: " + ", ".join(close))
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
    return _block(found)


def _block(found: list[str]) -> dict:
    return {
        "decision": "block",
        "reason": "Ты просишь «своди», но не доведено (T-47): "
        + "; ".join(found)
        + ". Доведи это сейчас. Если довести нельзя (ждёшь CI, нужен ответ владельца) — не проси "
        "«своди», а напиши владельцу честно: что готово, что нет и чего ждёшь.",
    }


_clock = {"end": None, "late": False}


def _left(limit: int) -> float:
    """Сколько секунд дать вызову: свой предел или остаток общего срока; 0 — срок вышел."""
    if _clock["end"] is None:
        return limit
    left = max(min(limit, _clock["end"] - time.monotonic()), 0)
    _clock["late"] = _clock["late"] or not left
    return left


def _git(*args: str, timeout: int = 15) -> tuple[int, str]:
    left = _left(timeout)
    if not left:
        return FAILED, ""
    try:
        done = subprocess.run(
            ["git", *args], capture_output=True, text=True, timeout=left, check=False, cwd=ROOT
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return FAILED, ""
    return done.returncode, done.stdout.strip()


def _load(path: pathlib.Path, name: str):
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _ci(sha: str):
    """Состояние CI коммита — общая точка `ci_state.runs_state` (FB-33 30b); сбой — `CI_UNKNOWN`."""
    left = _left(20)
    if not left:
        return CI_UNKNOWN
    try:
        ci_state = _load(pathlib.Path(__file__).with_name("ci_state.py"), "ci_state")
        return ci_state.runs_state(sha, timeout=left) or CI_UNKNOWN
    except Exception:  # noqa: BLE001 — не узнать CI: свой пункт, не «зелёный»
        return CI_UNKNOWN


def _active_plan(branch: str, unknown: list[str]):
    """(номер стопки, путь плана) стопки «в работе» в `docs/fb33-map.md`; нет — None. Их несколько —
    та, чей план объявляет `branch`, иначе первая (AB-L4). Карта не прочитана — пункт в `unknown`."""
    try:
        text = (ROOT / "docs" / "fb33-map.md").read_text(encoding="utf-8")
    except (OSError, ValueError):
        unknown.append("карта стопок не прочитана (docs/fb33-map.md)")
        return None
    active = []
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not line.startswith("|") or not (cells[1:] and cells[1].startswith("в работе")):
            continue
        plan = re.search(r"`([\w.-]*plan[\w.-]*\.md)`", line)
        if plan and len(cells) == 6 and cells[1] == "в работе":
            active.append((cells[0], ROOT / "docs" / plan.group(1)))
        else:  # 31-ABR: «не разобрал» — не «стопки нет»
            unknown.append(f"строка стопки {cells[0]} в карте не разобрана (docs/fb33-map.md)")
    for stack, path in active if len(active) > 1 else ():
        try:
            if _plan_branch(path) == branch:
                return stack, path
        except Exception:  # noqa: BLE001 — нечитаемый план: пункт, выбор — среди остальных
            unknown.append(f"план стопки {stack} не прочитан")
    return active[0] if active else None


def _plan_branch(path: pathlib.Path):
    """FB-33 30b (A3): ветка, объявленная планом (`plan_check.stack_branch`); нет — None."""
    scripts = (
        pathlib.Path(__file__).resolve().parents[2] / "scripts"
    )  # не `ROOT`: его подменяют тесты
    module = _load(scripts / "plan_check.py", "plan_check_stop_guard")
    return module.stack_branch(path.read_text(encoding="utf-8"))


def _run_close(stack: str, path: pathlib.Path, extra: list[str]) -> list[str] | None:
    """Красные пункты `stack_close` (коды 0 и 1); None — список не прочитан."""
    left = _left(60)
    if not left:
        return None
    try:
        done = subprocess.run(
            [
                sys.executable,
                "scripts/stack_close.py",
                "--stack",
                stack,
                "--plan",
                str(path),
                *extra,
            ],
            capture_output=True,
            text=True,
            timeout=left,
            check=False,
            cwd=ROOT,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    red = re.findall(r"^  ✗ ([^—\n]+?)(?: — |$)", done.stdout, re.M)
    if done.returncode not in (0, 1) or not done.stdout.strip() or (done.returncode and not red):
        return None
    return [name.strip() for name in red if name.strip() != "ветка в main"]


def _close(branch: str, active) -> list[str] | None:
    """Красные пункты списка закрытия стопки «в работе», чей план называет эту ветку (план без
    объявления одной ветки — прежний вызов, по `HEAD`); None — план или список не прочитан."""
    if not active:
        return []
    try:
        if branch not in active[1].read_text(encoding="utf-8"):
            return []
    except (OSError, ValueError):
        return None
    return _run_close(active[0], active[1], [])


def _count(span: str) -> int | None:
    """Сколько коммитов в диапазоне; None — git не ответил (не «ноль»)."""
    code, out = _git("rev-list", "--count", span)
    return int(out) if code == 0 and out.isdigit() else None


def _exists(ref: str) -> bool | None:
    code = _git("rev-parse", "--verify", "--quiet", ref)[0]
    return {0: True, 1: False}.get(code)


def _dirty() -> bool | None:
    code, out = _git("status", "--porcelain")
    return bool(out) if code == 0 else None


def _has_main(ref: str) -> bool | None:
    return {0: True, 1: False}.get(_git("merge-base", "--is-ancestor", "origin/main", ref)[0])


def _tip_ci(ref: str, ahead: int | None, unpushed: int | None):
    """CI верхушки; незапушенную и пустую ветку не спрашиваем (None)."""
    if not ahead or unpushed != 0:
        return None
    code, sha = _git("rev-parse", ref)
    return _ci(sha) if code == 0 and sha else CI_UNKNOWN


def _fetch_main(unknown: list[str]) -> bool:
    if _git("fetch", "-q", "origin", "main", timeout=20)[0] == 0:
        return True
    unknown.append(STALE)
    return False


def _gather_stack(
    stack: str, path: pathlib.Path, branch: str, head: str, unknown: list[str]
) -> dict | None:
    """FB-33 30b (A3, §7.1 п. 12): план объявил одну ветку — все пункты по `origin/<ветка>` после fetch;
    дерево сессии (`dirty`, незапушенное) — только если сессия на этой ветке. Нет ветки на origin — None
    (31a: её отсутствие — «незапушенное», а не сбой fetch; `main` уже обновил вызывающий)."""
    ref = f"origin/{branch}"
    if not unknown:  # origin отвечает — иначе сверяем по тому, что есть
        code = _git("ls-remote", "--exit-code", "origin", f"refs/heads/{branch}")[0]
        if code == 2:
            return None
        if code or _git("fetch", "-q", "origin", branch, timeout=20)[0]:
            unknown.append(STALE)
    if _exists(ref) is False:
        return None
    ahead = _count(f"origin/main..{ref}")
    local = head == branch
    unpushed = _count(f"{ref}..{branch}") if local else 0
    return {
        "dirty": _dirty() if local else False,
        "unpushed": unpushed,
        "ahead": ahead,
        "has_main": _has_main(ref),
        "ci": _tip_ci(ref, ahead, unpushed),
        "close": _run_close(stack, path, ["--ref", ref, "--one-branch"]) if ahead else [],
    }


def _gather_head(branch: str, active) -> dict:
    """Сбор по `HEAD`: план не объявил одну ветку или её ещё нет на origin."""
    ahead = _count("origin/main..HEAD")
    pushed = _exists(f"origin/{branch}")
    unpushed = ahead if pushed is False else _count(f"origin/{branch}..HEAD") if pushed else None
    return {
        "dirty": _dirty(),
        "unpushed": unpushed,
        "ahead": ahead,
        "has_main": _has_main("HEAD"),
        "ci": _tip_ci("HEAD", ahead, unpushed),
        "close": _close(branch, active) if ahead else [],
    }


def _gather(unknown: list[str]) -> dict:
    code, branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    if code or not branch:
        # ветку не узнать — прочие поля не спрашивали, пункт один
        return {**dict.fromkeys(("dirty", "unpushed"), 0), "has_main": True, "close": []}
    active = _active_plan(branch, unknown)
    try:
        declared = _plan_branch(active[1]) if active else None
    except Exception:  # noqa: BLE001 — план не прочитать: пункт и прежний сбор по HEAD
        unknown.append(f"план стопки {active[0]} не прочитан")
        declared = None
    stale: list[str] = []
    if declared:
        _fetch_main(stale)
        state = _gather_stack(active[0], active[1], declared, branch, stale)
        if state is not None:
            unknown.extend(stale)
            return state
        # 31-ABR: у сессии без своих коммитов «своди» — про ветку стопки, а её на origin нет
        if branch != declared and not _count("origin/main..HEAD"):
            stale.append(f"ветки стопки {declared} нет на origin")
    if branch == "HEAD" and _count("origin/main..HEAD") != 0:
        stale.append("отсоединённый HEAD с несведёнными коммитами")
    if branch in ("main", "HEAD"):
        unknown.extend(stale)
        return {"ahead": 0}
    if not declared:
        _fetch_main(stale)
    unknown.extend(stale)
    return _gather_head(branch, active)


def gather() -> dict:
    """Факты о ветке. None в поле — «не определить»; `unknown` — готовые пункты того же рода."""
    _clock.update(end=time.monotonic() + DEADLINE, late=False)
    unknown: list[str] = []
    try:
        state = _gather(unknown)
        if _clock["late"]:
            unknown.append(f"не успел проверить всё за {DEADLINE} с")
    finally:
        _clock["end"] = None
    return {**state, "unknown": list(dict.fromkeys(unknown))}


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        text = last_assistant(str(payload.get("transcript_path") or ""))
        if payload.get("stop_hook_active") or not asks(text):
            return 0
    except Exception:  # noqa: BLE001 — вход не прочитан: просьбы «своди» не видно, держать нечего
        return 0
    try:
        found = decision(payload, text, gather())
    except Exception as exc:  # noqa: BLE001 — «своди» вслепую не просят: отказ один раз за ход
        found = _block([f"состояние не определить (сбой stop-guard: {type(exc).__name__})"])
    if found:
        print(json.dumps(found, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

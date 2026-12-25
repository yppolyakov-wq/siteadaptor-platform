#!/usr/bin/env python3
"""T-60: один пуш на срез — документы не отдельным пушем поверх идущего прогона CI.

PreToolUse-перехватчик на Bash. CI ветки идёт по очереди (`cancel-in-progress: false`): идущий
прогон доигрывает, новый пуш ждёт, более новый замещает ждущий. Замер стопки 23
(`docs/t60-push-count-2026-12-13.md`): 36 из 116 прогонов отменены так — чаще всего пушем одних
документов через минуту после кода. Перехватчик смотрит только локальный git, без сети
(сеть — лишь у подсказки о красной верхушке ветки стопки, FB-33 30b):
- время прошлого пуша — журнал ссылки `refs/remotes/origin/<ветка>`, записи «update by push»
  (обновления от `fetch` не в счёт: чужой пуш эта сессия не видит надёжно);
- что уходит — `git diff --name-only origin/<ветка>...<источник>`.
Пуш одних документов (`docs/**`, `*.md`) меньше чем через `WINDOW_MIN` минут после своего пуша
в ту же ветку — отказ; обход — отметка `PUSH_BURST_OK=1` в команде (закрытие сессии, перезапуск
контейнера близко). Пуш кода в том же окне — только подсказка: нужный ли он, здесь не отличить.
Пуш, где каждый отправляемый коммит (`origin/<ветка>..<источник>`) несёт `[skip ci]`, прогона
не запускает — проходит молча (T-60.1). Пуш в `main` — дело `push-main-guard.py`. Любой сбой
разбора — молча пропустить.
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
import time

WINDOW_MIN = 20  # средний прогон CI стопки 23 — 22 минуты
MARK = "PUSH_BURST_OK=1"
MAIN_REFS = {"main", "refs/heads/main"}
SKIP_CI = "[skip ci]"
DENY = (
    "Отказ (T-60): пуш одних документов в {branch} через {age} мин после прошлого пуша — прогон CI "
    "по прошлому пушу ещё идёт или ждёт, этот пуш встанет в очередь и заместит ждущий. Документы "
    "(передача, build-log, каталог, журнал) — тем же пушем, что код среза, или со следующим срезом "
    "(скилл sa-increment, «CI: пуш на границе среза»). Это закрытие сессии и коммит иначе потеряется — "
    f"повторите с отметкой: {MARK} git push …"
)
WARN = (
    "T-60: пуш в {branch} через {age} мин после прошлого пуша. Прогон CI по прошлому пушу ещё идёт "
    "или ждёт: этот пуш встанет в очередь, а следующий пуш его заместит без итога. Пушить на границе "
    "среза; документы и правки ревью — одной пачкой."
)
#: FB-33 30b (A5): ветки стопок; пуш туда при красной верхушке — подсказка, не отказ
STACK_BRANCH = re.compile(r"claude/fb33-stack[0-9]+")
RED_TIP = (
    "FB-33 30b: верхушка {branch} красная — последний завершённый прогон CI на ней упал. Сначала "
    "починка: срез поверх красного — стоп-линия правил диспетчера (план стопки 30 §0 п. 4). Если этот "
    "пуш и есть починка — продолжай."
)
CONFIRMED = (
    "T-60: пуш одних документов в окне идущего прогона — сессия заявляет закрытие ({branch})."
)


def _load_main_guard():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "push-main-guard.py")
    spec = importlib.util.spec_from_file_location("push_main_guard", path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, os.path.dirname(path))
    spec.loader.exec_module(module)
    return module


def _load_ci_state():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ci_state.py")
    spec = importlib.util.spec_from_file_location("ci_state", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def tip_conclusion(cwd, branch):
    """Итог последнего завершённого прогона CI верхушки ветки на origin (`ci_state`); None — не узнать.

    FB-33 31a: верхушку даёт `ls-remote` — локальный `origin/<ветка>` не видит чужого пуша. 34a: у верхушки
    из документов полного прогона нет — отвечает последний прогон ветки, иначе красный код под ней молчит."""
    out = _git(cwd, "ls-remote", "origin", f"refs/heads/{branch}") or ""
    if not out:
        return None
    ci = _load_ci_state()
    return ci.last_completed(out.split()[0]) or ci.branch_conclusion(branch)


def red_stack_branch(command, cwd):
    """FB-33 30b (A5): ветка стопки, куда идёт пуш, если её верхушка красная; иначе None."""
    try:
        segments = list(_load_main_guard()._segments(command))
    except ValueError:
        return None
    for segment in segments:
        while segment and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", segment[0]):
            segment = segment[1:]
        if not segment or segment[0] != "git":
            continue
        target = _push_target(segment, cwd)
        if target is None or not STACK_BRANCH.fullmatch(target[2]):
            continue
        if tip_conclusion(target[0], target[2]) in _load_ci_state().RED:
            return target[2]
    return None


def _git(cwd, *args):
    done = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=5, check=False
    )
    return done.stdout.strip() if done.returncode == 0 else None


def _is_doc(path):
    return path.startswith("docs/") or path.endswith(".md")


def _all_skip_ci(cwd, branch, src):
    """Каждый отправляемый коммит несёт `[skip ci]` — такой пуш CI не запускает."""
    log = _git(cwd, "log", "--format=%B%x00", f"refs/remotes/origin/{branch}..{src}")
    bodies = [b for b in (log or "").split("\0") if b.strip()]
    return bool(bodies) and all(SKIP_CI in b for b in bodies)


def _push_target(segment, cwd):
    """(cwd, источник, ветка) для `git push`, иначе None."""
    rest = segment[1:]
    for i, token in enumerate(rest):  # `2>&1`, `> log` — перенаправление не аргумент
        if set(token) & set("<>"):
            rest = rest[: i - 1] if i and rest[i - 1].isdigit() else rest[:i]
            break
    while rest and rest[0].startswith("-"):
        if rest[0] == "-C" and len(rest) > 1:
            cwd = os.path.join(cwd, rest[1])
        rest = rest[2:] if rest[0] in ("-C", "-c") else rest[1:]
    if not rest or rest[0] != "push":
        return None
    args = [a for a in rest[1:] if not a.startswith("-")]
    if len(args) > 2 or any(a in ("--all", "--tags", "--mirror") for a in rest):
        return None
    if len(args) == 2:
        src, _, dst = args[1].lstrip("+").partition(":")
        dst = dst or src
    else:
        src = dst = _git(cwd, "rev-parse", "--abbrev-ref", "HEAD") or ""
    if src == "HEAD" and dst == "HEAD":
        dst = _git(cwd, "rev-parse", "--abbrev-ref", "HEAD") or ""
    dst = dst.removeprefix("refs/heads/")
    if not dst or dst in MAIN_REFS or dst == "HEAD":
        return None
    return cwd, src or "HEAD", dst


def _last_push_age_min(cwd, branch, now):
    log = _git(cwd, "reflog", "show", "--date=unix", f"refs/remotes/origin/{branch}", "--")
    for line in (log or "").splitlines():
        found = re.search(r"@\{(\d+)\}: (.*)$", line)
        if found and found.group(2).startswith("update by push"):
            return (now - int(found.group(1))) / 60
    return None


def verdict(command, cwd, now):
    """None — молчать; иначе (вид, ветка, возраст): «deny», «marked» или «warn»."""
    guard = _load_main_guard()
    try:
        segments = list(guard._segments(command))
    except ValueError:
        return None
    for segment in segments:
        marked = False
        while segment and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", segment[0]):
            marked = marked or segment[0] == MARK
            segment = segment[1:]
        if not segment or segment[0] != "git":
            continue
        target = _push_target(segment, cwd)
        if target is None:
            continue
        where, src, branch = target
        age = _last_push_age_min(where, branch, now)
        if age is None or age >= WINDOW_MIN:
            continue
        files = _git(where, "diff", "--name-only", f"refs/remotes/origin/{branch}...{src}")
        if not files or _all_skip_ci(where, branch, src):
            continue
        if all(_is_doc(f) for f in files.splitlines()):
            return ("marked" if marked else "deny"), branch, round(age)
        return "warn", branch, round(age)
    return None


def main():
    try:
        payload = json.load(sys.stdin)
        command = payload["tool_input"]["command"]
        cwd = payload.get("cwd") or os.getcwd()
        now = float(os.environ.get("PUSH_BURST_GUARD_NOW") or time.time())
    except (ValueError, KeyError, TypeError):
        return
    if not isinstance(command, str) or "push" not in command:
        return
    try:
        found = verdict(command, cwd, now)
    except (OSError, subprocess.SubprocessError, ImportError, AttributeError):
        found = None
    try:
        # готовый отказ сети не ждёт: таймаут хука (15 с) снял бы его вместе с подсказкой (31-ABR)
        red = None if found and found[0] == "deny" else red_stack_branch(command, cwd)
    except Exception:  # noqa: BLE001 — нет сети или `gh`: перехватчик прежний, без подсказки
        red = None
    red_text = RED_TIP.format(branch=red) if red else ""
    if found is None:
        if red_text:
            hint = {"hookEventName": "PreToolUse", "additionalContext": red_text}
            print(json.dumps({"hookSpecificOutput": hint}, ensure_ascii=False))
        return
    kind, branch, age = found
    if kind == "deny":
        answer = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": DENY.format(branch=branch, age=age),
            }
        }
    elif kind == "marked":
        answer = {"systemMessage": CONFIRMED.format(branch=branch)}
        if red_text:
            hint = {"hookEventName": "PreToolUse", "additionalContext": red_text}
            answer["hookSpecificOutput"] = hint
    else:
        text = WARN.format(branch=branch, age=age) + (" " + red_text if red_text else "")
        answer = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}
    print(json.dumps(answer, ensure_ascii=False))


if __name__ == "__main__":
    main()

#!/usr/bin/env python
"""Состояние диспетчера стопки — файлом на служебной ветке, а не письмом по памяти (T-55).

    uv run python scripts/dispatch_state.py show                      # вход новому диспетчеру
    uv run python scripts/dispatch_state.py init --stack 23 --branch claude/fb33-stack23 --plan docs/<план>.md
    uv run python scripts/dispatch_state.py slice 23k готов --session <id> --note "eb54aa9, CI зелёный"
    uv run python scripts/dispatch_state.py queue 23a 23d 23p         # порядок оставшихся срезов
    uv run python scripts/dispatch_state.py current <id сессии> 23o3 --waits "2 ответа владельца"
    uv run python scripts/dispatch_state.py current <id сессии> --note "разведка, ID — после плана"  # без ID среза
    uv run python scripts/dispatch_state.py current --clear
    uv run python scripts/dispatch_state.py note решение|урок|вопрос "<текст>"
    uv run python scripts/dispatch_state.py close вопрос 1            # номер — из `show`
    uv run python scripts/dispatch_state.py set dispatcher|tools <id сессии>

Диспетчера хватает примерно на пять рабочих сессий; передача следующему шла длинным письмом через
третью сессию. Состояние лежит одним файлом `dispatcher.json` на ветке `state/dispatcher` (слово
владельца 2026-12-12): она вне `claude/**`, поэтому запись не запускает CI. Программа не трогает
рабочее дерево и текущую ветку — коммит собирается из объектов git и уходит обычным пушем; при
гонке двух записей проигравший перечитывает состояние и повторяет свою правку (force не нужен).
Записывать после каждого события (срез принят, сессия запущена, владелец ответил), а не в конце.
"""

from __future__ import annotations

import argparse
import datetime
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
BRANCH = "state/dispatcher"
FILE = "dispatcher.json"
REMOTE = "origin"
STATUSES = ("готов", "в работе", "ждёт владельца", "отложен")
NOTE_KINDS = {"решение": "decisions", "урок": "lessons", "вопрос": "questions"}
SETTABLE = ("dispatcher", "tools")
PUSH_ATTEMPTS = 4
SHORT_SHA = 9


def empty():
    return {
        "stack": "",
        "branch": "",
        "plan": "",
        "head": "",
        "dispatcher": "",
        "tools": "",
        "slices": {},
        "queue": [],
        "current": {},
        "decisions": [],
        "lessons": [],
        "questions": [],
        "updated": "",
    }


# --- правки состояния (чистые) --------------------------------------------------------------


def init(state, *, stack, branch, plan):
    state.update(stack=str(stack), branch=branch, plan=plan)


def set_slice(state, slice_id, status, *, session=None, note=None):
    if status not in STATUSES:
        raise ValueError(f"статус «{status}» не из списка: {', '.join(STATUSES)}")
    row = {"status": status}
    if session:
        row["session"] = session
    if note:
        row["note"] = note
    state["slices"][slice_id] = row
    if status == "готов":
        state["queue"] = [s for s in state["queue"] if s != slice_id]


def set_queue(state, slice_ids):
    state["queue"] = list(dict.fromkeys(slice_ids))


def set_current(state, *, session, slice_id="", waits=None, note=None):
    """Идущая сессия. Без ID среза (сессию запустили раньше, чем дали ID, T-59) — с заметкой, что она
    делает; `problems` такую запись не считает противоречием, а запись со срезом заменяет её целиком."""
    state["current"] = {"session": session, "slice": slice_id}
    if waits:
        state["current"]["waits"] = waits
    if note:
        state["current"]["note"] = note


def clear_current(state):
    state["current"] = {}


def _kind(kind):
    if kind not in NOTE_KINDS:
        raise ValueError(f"вид записи «{kind}» — не из списка: {', '.join(NOTE_KINDS)}")
    return NOTE_KINDS[kind]


def add_note(state, kind, text, *, today):
    state[_kind(kind)].append({"date": today, "text": text.strip()})


def close_note(state, kind, number):
    rows = state[_kind(kind)]
    if not 1 <= number <= len(rows):
        raise ValueError(f"{kind} №{number}: в списке их {len(rows)}")
    del rows[number - 1]


def problems(state):
    """Противоречия, с которыми состояние не записывается."""
    found = []
    if not (state["stack"] and state["branch"] and state["plan"]):
        found.append("нет стопки, ветки или плана — сначала `init --stack … --branch … --plan …`")
    for slice_id in state["queue"]:
        if state["slices"].get(slice_id, {}).get("status") == "готов":
            found.append(f"срез {slice_id} готов, но стоит в очереди")
    current = state["current"]
    if current.get("slice"):
        status = state["slices"].get(current["slice"], {}).get("status")
        if status not in ("в работе", "ждёт владельца"):
            found.append(
                f"идущая сессия ведёт срез {current['slice']}, а его статус — "
                f"«{status or 'не записан'}»: отметить «в работе» или «ждёт владельца»"
            )
    return found


# --- текст входа ----------------------------------------------------------------------------


def _notes(title, rows, *, numbered=False):
    if not rows:
        return []
    lines = [f"{title}:"]
    for number, row in enumerate(rows, 1):
        mark = f"{number}." if numbered else "-"
        lines.append(f"  {mark} {row['text']} ({row['date']})")
    return lines


def render(state, *, head=""):
    """Всё, с чего новый диспетчер начинает работу, — одним текстом."""
    if not state["stack"]:
        return "состояние диспетчера пусто — `init --stack … --branch … --plan …`"
    lines = [
        f"стопка {state['stack']} · ветка {state['branch']} · план {state['plan']}",
        f"записано: {state['updated'] or '—'} · верхушка ветки при записи: {state['head'] or '—'}",
    ]
    if head and head != state["head"]:
        lines.append(
            f"⚠ ветка ушла вперёд после записи: сейчас {head} — сверить, чьи коммиты, до запуска"
        )
    elif head:
        lines.append(f"верхушка ветки сейчас: {head} (как при записи)")
    for key, title in (("dispatcher", "диспетчер"), ("tools", "сессия инструментов")):
        if state[key]:
            lines.append(f"{title}: {state[key]}")
    lines.append("")
    for status in STATUSES:
        ids = [s for s, row in state["slices"].items() if row["status"] == status]
        if ids:
            lines.append(f"{status} ({len(ids)}): {', '.join(ids)}")
    lines.append(f"очередь: {', '.join(state['queue']) or '—'}")
    noted = [(s, row) for s, row in state["slices"].items() if row.get("note")]
    open_rows = [(s, row) for s, row in noted if row["status"] != "готов"]
    for slice_id, row in open_rows:
        session = f" · {row['session']}" if row.get("session") else ""
        lines.append(f"  {slice_id} ({row['status']}{session}): {row['note']}")
    current = state["current"]
    lines.append("")
    if current:
        waits = f" — ждёт: {current['waits']}" if current.get("waits") else ""
        what = f"срез {current['slice']}" if current.get("slice") else "ID среза ещё нет"
        note = f" ({current['note']})" if current.get("note") else ""
        lines.append(f"идёт сессия {current['session']}, {what}{note}{waits}")
    else:
        lines.append("идущей рабочей сессии нет")
    for title, key, numbered in (
        ("вопросы владельцу (открыты)", "questions", True),
        ("решения владельца", "decisions", False),
        ("уроки", "lessons", False),
    ):
        block = _notes(title, state[key], numbered=numbered)
        if block:
            lines += ["", *block]
    return "\n".join(lines)


# --- хранение: ветка `state/dispatcher`, без рабочего дерева ---------------------------------


def _git(repo, *args, stdin=None, check=True):
    result = subprocess.run(
        ["git", *args], cwd=repo, input=stdin, capture_output=True, text=True, check=False
    )
    if check and result.returncode:
        raise SystemExit(f"git {' '.join(args[:2])}: {result.stderr.strip()[-400:]}")
    return result


def _remote_sha(repo, ref):
    out = _git(repo, "ls-remote", REMOTE, f"refs/heads/{ref}").stdout.split()
    return out[0] if out else ""


def load(*, repo=ROOT):
    """(состояние, коммит-родитель). Ветки ещё нет — пустое состояние и пустой родитель."""
    parent = _remote_sha(repo, BRANCH)
    if not parent:
        return empty(), ""
    _git(repo, "fetch", "-q", REMOTE, f"refs/heads/{BRANCH}")
    shown = _git(repo, "show", f"{parent}:{FILE}", check=False)
    if shown.returncode:  # ветка заведена, файла ещё нет
        return empty(), parent
    return {**empty(), **json.loads(shown.stdout)}, parent


def _commit(repo, state, parent, message):
    body = json.dumps(state, ensure_ascii=False, indent=1) + "\n"
    blob = _git(repo, "hash-object", "-w", "--stdin", stdin=body).stdout.strip()
    tree = _git(repo, "mktree", stdin=f"100644 blob {blob}\t{FILE}\n").stdout.strip()
    args = ["commit-tree", tree, "-m", message]
    if parent:
        args += ["-p", parent]
    return _git(repo, *args).stdout.strip()


def update(change, message, *, repo=ROOT):
    """Прочитать, применить `change(state)`, записать; при гонке — перечитать и повторить."""
    for _attempt in range(PUSH_ATTEMPTS):
        state, parent = load(repo=repo)
        try:
            change(state)
        except ValueError as exc:
            raise SystemExit(f"не записано: {exc}") from exc
        found = problems(state)
        if found:
            raise SystemExit("не записано:\n  " + "\n  ".join(found))
        state["head"] = _remote_sha(repo, state["branch"])[:SHORT_SHA]
        state["updated"] = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d %H:%M UTC")
        commit = _commit(repo, state, parent, message)
        # Без force: если ветку успели сдвинуть, пуш откажет — берём свежее и повторяем правку.
        pushed = _git(repo, "push", "-q", REMOTE, f"{commit}:refs/heads/{BRANCH}", check=False)
        if not pushed.returncode:
            return state
        if _remote_sha(repo, BRANCH) == parent:  # ветка на месте — отказ не из-за гонки
            raise SystemExit(f"не записано, пуш отклонён: {pushed.stderr.strip()[-400:]}")
    raise SystemExit(f"не записано: {PUSH_ATTEMPTS} попытки подряд ветку сдвигал другой писатель")


# --- команда --------------------------------------------------------------------------------


def _parser():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=str(ROOT), help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("show")
    p = sub.add_parser("init")
    p.add_argument("--stack", required=True)
    p.add_argument("--branch", required=True)
    p.add_argument("--plan", required=True)
    p = sub.add_parser("slice")
    p.add_argument("slice_id")
    p.add_argument("status", choices=STATUSES)
    p.add_argument("--session")
    p.add_argument("--note")
    p = sub.add_parser("queue")
    p.add_argument("slice_ids", nargs="*")
    p = sub.add_parser("current")
    p.add_argument("session", nargs="?")
    p.add_argument("slice_id", nargs="?")
    p.add_argument("--waits")
    p.add_argument("--note", help="что делает сессия без ID среза (T-59)")
    p.add_argument("--clear", action="store_true")
    p = sub.add_parser("note")
    p.add_argument("kind", choices=tuple(NOTE_KINDS))
    p.add_argument("text")
    p = sub.add_parser("close")
    p.add_argument("kind", choices=tuple(NOTE_KINDS))
    p.add_argument("number", type=int)
    p = sub.add_parser("set")
    p.add_argument("key", choices=SETTABLE)
    p.add_argument("value")
    return parser


def _change(args):
    """(правка состояния, тема коммита) по разобранной команде."""
    today = datetime.date.today().isoformat()
    if args.command == "init":
        return (
            lambda s: init(s, stack=args.stack, branch=args.branch, plan=args.plan),
            f"стопка {args.stack}: начало",
        )
    if args.command == "slice":
        return (
            lambda s: set_slice(
                s, args.slice_id, args.status, session=args.session, note=args.note
            ),
            f"{args.slice_id}: {args.status}",
        )
    if args.command == "queue":
        return (lambda s: set_queue(s, args.slice_ids), "очередь: " + ", ".join(args.slice_ids))
    if args.command == "current":
        if args.clear:
            return clear_current, "идущей сессии нет"
        if not args.session or not (args.slice_id or args.note):
            raise SystemExit(
                "current: нужны <id сессии> <срез>, <id сессии> --note «что делает» "
                "(ID среза ещё нет) или --clear"
            )
        return (
            lambda s: set_current(
                s,
                session=args.session,
                slice_id=args.slice_id or "",
                waits=args.waits,
                note=args.note,
            ),
            f"идёт {args.slice_id or args.session + ' (без ID среза)'}",
        )
    if args.command == "note":
        return (
            lambda s: add_note(s, args.kind, args.text, today=today),
            f"{args.kind}: {args.text[:60]}",
        )
    if args.command == "close":
        return (
            lambda s: close_note(s, args.kind, args.number),
            f"{args.kind} №{args.number} закрыт",
        )
    return (lambda s: s.__setitem__(args.key, args.value), f"{args.key}: {args.value}")


def main(argv=None):
    args = _parser().parse_args(argv)
    repo = pathlib.Path(args.repo)
    if args.command == "show":
        state, _parent = load(repo=repo)
        head = _remote_sha(repo, state["branch"])[:SHORT_SHA] if state["branch"] else ""
        print(render(state, head=head))
        return 0
    change, subject = _change(args)
    state = update(change, f"T-55 состояние: {subject}", repo=repo)
    print(f"записано ({BRANCH}): {subject}")
    for line in problems(state):
        print(f"  ⚠ {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

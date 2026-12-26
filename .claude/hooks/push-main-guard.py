#!/usr/bin/env python3
"""T-27: запись в `main` — только после подтверждения владельца.

PreToolUse-перехватчик на Bash. Команда, которая пишет в `main` (`git push … main`,
`…:main`, `gh api` на ссылку `main` или слияние в неё), получает отказ. Решение «ask»
в облачных сессиях запрос владельцу не показывает (проверено 2026-12-02), поэтому отказ
снимается только явной отметкой в самой команде: `OWNER_SAID_SVODI=1 git push origin HEAD:main`.
Отметка — заявление сессии «владелец написал „своди“ на этот свод»; владелец видит её
строкой в ленте. T-46 / T-46.6: решает журнал сессии — «своди» владельца пропускает и без отметки, без слова
отказ и с отметкой; отметка — запасной путь, когда журнал не прочитать; агенту-исполнителю — отказ всегда.
FB-33 34a: кроме слова нужен успешный ПОЛНЫЙ прогон CI (`ci.yml`) у того самого коммита, который уходит:
короткий прогон документов — не он. Прогона нет, красный, идёт, не узнать, коммит по команде не определить —
отказ, и с отметкой тоже. Остальные команды проходят без ответа; сбой разбора работу не блокирует.
"""

import json
import os
import re
import shlex
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ci_state  # noqa: E402
import owner_word  # noqa: E402

MAIN_REFS = {"main", "refs/heads/main"}
SEPARATORS = set(";&|()")
GH_WRITE_FLAGS = {"-f", "-F", "--field", "--raw-field", "--input"}
MARK = "OWNER_SAID_SVODI=1"
REASON = (
    "Отказ: команда пишет в main. Свод в main — только по слову владельца «своди», данному в этой "
    "сессии на этот свод после зелёного CI (CLAUDE.md §5, T-27). Слова не было — остановитесь и "
    f"спросите владельца. Слово было — повторите команду с отметкой: {MARK} git push origin HEAD:main"
)
NO_WORD = (
    "Отказ: команда пишет в main с отметкой, но в последнем сообщении владельца слова «своди» нет (T-46: "
    "перехватчик читает ленту сессии). Отметка — не разрешение. Остановитесь и спросите владельца; свод — "
    "после его сообщения «своди»."
)
CONFIRMED = "Свод в main: слово владельца «своди» в журнале сессии (T-46.6)."
CONFIRMED_MARK = (
    "Свод в main: журнал сессии не прочитан — пропуск по отметке, сессия заявляет, что владелец написал "
    "«своди» на этот свод (T-27)."
)
GIT_TIMEOUT = 3
CI_TIMEOUT = (
    12  # вместе с git — внутри таймаута хука (30 с): не уложился — клиент считает пропуском
)
NO_CI = (
    "Отказ: у коммита, который уходит в main, нет зелёного полного прогона CI (FB-33 34a) — {why}."
)
NO_COMMIT = (
    "по команде не определить, какой коммит уйдёт в main. Слияние, коммит и пуш — разными командами; "
    "пуш — `git push origin HEAD:main` из папки репозитория"
)
#: команды git, после которых `HEAD` и ветки те же: перехватчик видит команду целиком, ДО её запуска
STILL = {
    "diff",
    "fetch",
    "log",
    "ls-remote",
    "merge-base",
    "push",
    "remote",
    "rev-list",
    "rev-parse",
    "show",
    "status",
}
_ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.S)
_RAW_PUSH = re.compile(
    r"git\s[^\n;&|]*?\bpush\b[^\n;&|]*?[\s:+](?:refs/heads/)?main(?=[\s\"';&|)]|$)"
)


def _segments(command):
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    segment = []
    for token in lexer:
        if token and set(token) <= SEPARATORS:
            if segment:
                yield segment
            segment = []
        else:
            segment.append(token)
    if segment:
        yield segment


def _current_branch(cwd=None):
    forced = os.environ.get("PUSH_MAIN_GUARD_BRANCH")
    if forced is not None:
        return forced
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            check=False,
            cwd=cwd,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip()


def _git_parts(segment):
    """(опции до команды git, команда и её аргументы) — без перенаправлений: `2>&1` — не ветка."""
    rest, skip = [], False
    for token in segment[1:]:
        # 34-BR: оператор — только знаки оболочки; `<`/`>` внутри кавычек («Имя <адрес>») — обычное слово
        if set(token) & set("<>") and set(token) <= set("<>&|()"):
            if rest and rest[-1].isdigit():
                rest.pop()
            skip = True  # следующее слово — куда перенаправили; ветка может стоять и после него
        elif skip:
            skip = False
        else:
            rest.append(token)
    options = []
    while rest and rest[0].startswith("-"):
        size = 2 if rest[0] in ("-C", "-c") else 1
        options.append(rest[:size])
        rest = rest[size:]
    return options, rest


def _where(options, cwd):
    """Папка, где сработает git: `-C` поверх папки команды."""
    for option in options:
        if option[0] == "-C" and len(option) == 2:
            cwd = os.path.join(cwd or os.getcwd(), option[1])
    return cwd


def _main_sources(segment, cwd=None):
    """Что `git push` кладёт в `main`: источники («HEAD», ветка, коммит); «» — удаление; пусто — не в main."""
    options, rest = _git_parts(segment)
    if not rest or rest[0] != "push":
        return []
    args = [a for a in rest[1:] if not a.startswith("-")]
    out = []
    for spec in args[1:] or ["HEAD"]:
        spec = spec.lstrip("+")
        target = spec.rsplit(":", 1)[-1]
        if target in ("HEAD", "@") and ":" not in spec:
            here = {_current_branch(cwd), _current_branch(_where(options, cwd))}
            target = "main" if "main" in here else ""
        if target in MAIN_REFS:
            out.append("" if {"-d", "--delete"} & set(rest) else spec.partition(":")[0])
    return out


def _git_push_to_main(segment, cwd=None):
    return bool(_main_sources(segment, cwd))


def _gh_write_to_main(segment):
    if segment[1:2] != ["api"]:
        return False
    method = ""
    for flag, value in zip(segment, segment[1:], strict=False):
        if flag in ("-X", "--method"):
            method = value.upper()
    writes = method not in ("", "GET") or any(t in GH_WRITE_FLAGS for t in segment)
    if not writes:
        return False
    joined = " ".join(segment)
    if "refs/heads/main" in joined or re.search(r"/pulls/\d+/merge\b", joined):
        return True
    return "/merges" in joined and "base=main" in segment


def writes_to_main(command, cwd=None):
    """None — не пишет в main; иначе True, если запись помечена словом владельца."""
    try:
        segments = list(_segments(command))
    except ValueError:
        return MARK in command if _RAW_PUSH.search(command) else None
    verdict = None
    for segment in segments:
        marked = False
        while segment and _ENV.fullmatch(segment[0]):
            marked = marked or segment[0] == MARK
            segment = segment[1:]
        if not segment:
            continue
        hit = (segment[0] == "git" and _git_push_to_main(segment, cwd)) or (
            segment[0] == "gh" and _gh_write_to_main(segment)
        )
        if hit and not marked:
            return False
        if hit:
            verdict = True
    return verdict


def _commit(cwd, ref):
    """Полный номер коммита; None — такого нет или git не ответил."""
    if not ref or ref.startswith("-"):
        return None
    done = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", ref + "^{commit}"],
        capture_output=True,
        text=True,
        timeout=GIT_TIMEOUT,
        check=False,
        cwd=cwd,
    )
    return done.stdout.strip() or None


def _pushed_commits(command, cwd):
    """Коммиты, которые команда кладёт в `main`; None — по команде не определить (это отказ).

    Команда читается до запуска: всё, что двигает `HEAD` или ветку раньше пуша, делает ответ неверным."""
    commits, moved = set(), False
    for segment in _segments(command):
        while segment and _ENV.fullmatch(segment[0]):
            segment = segment[1:]
        if not segment:
            continue
        if segment[0] == "cd":
            cwd = os.path.join(cwd, os.path.expanduser(segment[1])) if len(segment) == 2 else ""
            moved = moved or not os.path.isdir(cwd)
        elif segment[0] == "git":
            options, rest = _git_parts(segment)
            sources = _main_sources(segment, cwd)
            if sources and (moved or any(o[0] not in ("-C", "-c") for o in options)):
                return None
            commits |= {_commit(_where(options, cwd), source) for source in sources}
            name = rest[0] if rest else ""
            if name not in STILL or (name == "fetch" and any(":" in a for a in rest[1:])):
                moved = True
        elif segment[0] == "gh" and _gh_write_to_main(segment):
            shas = {t.partition("=")[2] for t in segment if t.startswith("sha=")}
            if not any("refs/heads/main" in t for t in segment) or len(shas) != 1:
                return None  # слияние на GitHub создаёт новый коммит, прогона у него ещё нет
            commits |= shas
    return None if not commits or None in commits else commits


def full_run_problem(command, cwd) -> str:
    """Почему этому своду отказать по CI; пусто — у коммита есть успешный полный прогон (34a)."""
    try:
        commits = _pushed_commits(command, cwd)
        if commits is None or len(commits) != 1:
            why = NO_COMMIT
        else:
            why = ci_state.not_green(commits.pop(), CI_TIMEOUT)
    except Exception as error:  # noqa: BLE001 — сбой проверки не открывает main
        why = f"состояние CI не узнать ({type(error).__name__})"
    return NO_CI.format(why=why) if why else ""


AGENT = (
    "Отказ: агент-исполнитель пишет в main. Свод в main делает только сессия-координатор по слову владельца "
    "«своди» (T-27, T-46.6): остановись и сообщи координатору."
)


def judge(marked: bool, payload: dict) -> tuple[bool, str]:
    """(пропустить ли запись в main, причина отказа или сообщение о пропуске). T-46.6: слово «своди» в журнале — разрешение и без
    отметки (её не нужно ставить себе в команду); журнал не прочитать (None) — запасной путь по отметке;
    слова нет — отказ и с отметкой; агенту-исполнителю — отказ всегда."""
    if payload.get("agent_id"):
        return False, AGENT
    word = owner_word.said(str(payload.get("transcript_path") or ""), "svodi")
    if word:
        return True, CONFIRMED
    if word is False:
        return False, NO_WORD if marked else REASON
    return marked, CONFIRMED_MARK if marked else REASON


def main():
    try:
        payload = json.load(sys.stdin)
        command = payload["tool_input"]["command"]
    except (ValueError, KeyError, TypeError):
        return
    cwd = payload.get("cwd") or os.getcwd()
    verdict = writes_to_main(command, cwd) if isinstance(command, str) else None
    if verdict is None:
        return
    verdict, reason = judge(verdict, payload)
    if verdict:
        problem = full_run_problem(command, cwd)
        verdict, reason = not problem, problem or reason
    if verdict:
        answer = {"systemMessage": reason}
    else:
        answer = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
    print(json.dumps(answer, ensure_ascii=False))


if __name__ == "__main__":
    main()

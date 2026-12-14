#!/usr/bin/env python3
"""T-27: запись в `main` — только после подтверждения владельца.

PreToolUse-перехватчик на Bash. Команда, которая пишет в `main` (`git push … main`,
`…:main`, `gh api` на ссылку `main` или слияние в неё), получает отказ. Решение «ask»
в облачных сессиях запрос владельцу не показывает (проверено 2026-12-02), поэтому отказ
снимается только явной отметкой в самой команде: `OWNER_SAID_SVODI=1 git push origin HEAD:main`.
Отметка — заявление сессии «владелец написал „своди“ на этот свод»; владелец видит её
строкой в ленте. T-46 / T-46.6: решает журнал сессии — «своди» владельца пропускает и без отметки, без слова
отказ и с отметкой; отметка — запасной путь, когда журнал не прочитать; агенту-исполнителю — отказ всегда.
Остальные команды проходят без ответа; сбой разбора работу не блокирует.
"""

import json
import os
import re
import shlex
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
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


def _current_branch():
    forced = os.environ.get("PUSH_MAIN_GUARD_BRANCH")
    if forced is not None:
        return forced
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip()


def _git_push_to_main(segment):
    rest = segment[1:]
    while rest and rest[0].startswith("-"):
        rest = rest[2:] if rest[0] in ("-C", "-c") else rest[1:]
    if not rest or rest[0] != "push":
        return False
    args = [a for a in rest[1:] if not a.startswith("-")]
    refspecs = args[1:]
    if not refspecs:
        return _current_branch() == "main"
    return any(spec.lstrip("+").rsplit(":", 1)[-1] in MAIN_REFS for spec in refspecs)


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


def writes_to_main(command):
    """None — не пишет в main; иначе True, если запись помечена словом владельца."""
    try:
        segments = list(_segments(command))
    except ValueError:
        return MARK in command if _RAW_PUSH.search(command) else None
    verdict = None
    for segment in segments:
        marked = False
        while segment and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", segment[0]):
            marked = marked or segment[0] == MARK
            segment = segment[1:]
        if not segment:
            continue
        hit = (segment[0] == "git" and _git_push_to_main(segment)) or (
            segment[0] == "gh" and _gh_write_to_main(segment)
        )
        if hit and not marked:
            return False
        if hit:
            verdict = True
    return verdict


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
    verdict = writes_to_main(command) if isinstance(command, str) else None
    if verdict is None:
        return
    verdict, reason = judge(verdict, payload)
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

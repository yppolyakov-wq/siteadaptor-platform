#!/usr/bin/env python3
"""T-40: отпечаток сторожа эталонов (`GUARD_DIGEST`) пересчитывает только координатор.

PreToolUse-перехватчик на Bash. `git commit`, в который идёт изменённая строка `GUARD_DIGEST = …`,
получает отказ: сторож красный — стоп и вопрос координатору (сессия 20c, срез A1b: исполнитель
пересчитал отпечаток сам, чтобы пройти проверку). Отказ снимается отметкой в самой команде —
`COORDINATOR_GUARD_OK=1 git commit …`: это заявление координатора, что пересчёт согласован с
владельцем. T-46: заявления мало — последнее сообщение владельца в ленте сессии должно содержать
«эталоны меняй» (`owner_word.py`); агенту-исполнителю отказ всегда. T-46.6: слово в журнале пропускает и без
отметки; отметка — только запасной путь, когда журнал не прочитать. T-61: коммит слияния сравнивается с обеими сторонами — отпечаток, равный HEAD или MERGE_HEAD, не пересчёт. Остальные команды проходят без ответа; сбой разбора работу не блокирует, а сбой `git diff` — отказ (24o).
"""

import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import owner_word  # noqa: E402

MARK = "COORDINATOR_GUARD_OK=1"
_COMMIT = re.compile(r"(?:^|[\s;&|(])git\s+(?:-C\s+\S+\s+|-c\s+\S+\s+)*commit\b")
_LINE = re.compile(r"^[+-]\s*GUARD_DIGEST\s*=", re.M)
REASON = (
    "Отказ: коммит меняет отпечаток сторожа эталонов (GUARD_DIGEST). Сторож красный — стоп и вопрос "
    "координатору: пересчитывает отпечаток только координатор после ответа владельца (T-40). "
    f"Координатору, если пересчёт согласован: повторите команду с отметкой {MARK} git commit …"
)


def is_commit(command: str) -> bool:
    return bool(_COMMIT.search(command))


def changes_guard(diff: str) -> bool:
    return bool(_LINE.search(diff))


NO_WORD = (
    "Отказ: коммит меняет GUARD_DIGEST с отметкой, но в последнем сообщении владельца разрешения нет (T-46: "
    "перехватчик читает ленту сессии; стопка 22 — отпечаток пересчитан «по решению владельца», которого не "
    "было). Покажите владельцу, какие охраняемые эталоны и почему меняются, и ждите его сообщения "
    "«эталоны меняй» или ответа «Да» в диалоге вопроса об эталонах."
)
AGENT = (
    "Отказ: коммит меняет GUARD_DIGEST у агента-исполнителя. Отпечаток пересчитывает только координатор "
    "после слова владельца (T-40, T-46): остановись и сообщи координатору."
)


def _deny(reason: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def decision(command: str, diff: str, payload: dict | None = None, changed: bool | None = None):
    if not is_commit(command):
        return None
    if not (changes_guard(diff) if changed is None else changed):
        return None
    payload = payload or {}
    if payload.get("agent_id"):
        return _deny(AGENT)
    # T-46.6: слово в журнале — разрешение само по себе, отметка в команде не нужна (коммит с отметкой
    # отклонял классификатор авто-режима); журнал не прочитать (None) — запасной путь по отметке
    word = owner_word.said(str(payload.get("transcript_path") or ""), "etalon")
    if word:
        return None
    if MARK not in command:
        return _deny(REASON)
    if word is False:
        return _deny(NO_WORD)
    return None


def _merge_head() -> str:
    done = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "MERGE_HEAD"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    return done.stdout.strip() if done.returncode == 0 else ""


def diff_bases(merge_head: str) -> list[str]:
    """С чем сравнивать. Обычный коммит — с HEAD (`git commit -a` берёт и неиндексированное). Слияние —
    со своей стороной (HEAD) и с приходящей (MERGE_HEAD): отпечаток, равный любой из них, согласован там,
    где его меняли (T-61: `main` в стопку со своим отпечатком; свод стопки 20 в `main` — приходящая).
    Значение, которого нет ни у одной стороны, — пересчёт, прежнее требование слова владельца."""
    return ["HEAD", merge_head] if merge_head else ["HEAD"]


class DiffFailed(Exception):
    """`git diff` не отработал (нет HEAD, вне репозитория): пустой дифф — не «отпечаток не менялся»."""


DIFF_FAILED = (
    "Отказ: перехватчик не смог сравнить коммит с HEAD (git diff: {err}), а без сравнения не видно, "
    "меняется ли GUARD_DIGEST (24o, T-61-guard-rest: раньше сбой давал пропуск). Повторите коммит из "
    "корня репозитория с готовым HEAD; если отпечаток правда меняется — с отметкой "
    f"{MARK} после слова владельца «эталоны меняй»."
)


def _diff(base: str) -> str:
    """Индекс против base (что возьмёт `git commit`) и рабочее дерево против base (`git commit -a`)."""
    out = []
    for extra in (["--cached"], []):
        done = subprocess.run(
            ["git", "diff", *extra, base, "-U0", "--", "*.py"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if done.returncode != 0:
            raise DiffFailed((done.stderr or "").strip()[:200] or f"код {done.returncode}")
        out.append(done.stdout)
    return "".join(out)


def guard_changed() -> bool:
    """Строка отпечатка изменена против каждой стороны коммита."""
    return all(changes_guard(_diff(base)) for base in diff_bases(_merge_head()))


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        command = str((payload.get("tool_input") or {}).get("command") or "")
        if not is_commit(command):
            return 0
        try:
            found = decision(command, "", payload, changed=guard_changed())
        except (DiffFailed, OSError, subprocess.SubprocessError) as err:
            # сбой сравнения — как изменённый отпечаток: отметка и слово владельца пропускают
            found = decision(command, "", payload, changed=True)
            if found and (MARK not in command or payload.get("agent_id")):
                found = _deny(DIFF_FAILED.format(err=err))
    except Exception:  # noqa: BLE001 — сбой перехватчика не должен останавливать работу
        return 0
    if found:
        print(json.dumps(found, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

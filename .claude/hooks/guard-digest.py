#!/usr/bin/env python3
"""T-40: отпечаток сторожа эталонов (`GUARD_DIGEST`) пересчитывает только координатор.

PreToolUse-перехватчик на Bash. `git commit`, в который идёт изменённая строка `GUARD_DIGEST = …`,
получает отказ: сторож красный — стоп и вопрос координатору (сессия 20c, срез A1b: исполнитель
пересчитал отпечаток сам, чтобы пройти проверку). Отказ снимается отметкой в самой команде —
`COORDINATOR_GUARD_OK=1 git commit …`: это заявление координатора, что пересчёт согласован с
владельцем. T-46: заявления мало — последнее сообщение владельца в ленте сессии должно содержать
«эталоны меняй» (`owner_word.py`); агенту-исполнителю отказ всегда. Остальные команды проходят без ответа; сбой разбора работу не блокирует.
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


def decision(command: str, diff: str, payload: dict | None = None):
    if not is_commit(command) or not changes_guard(diff):
        return None
    payload = payload or {}
    if payload.get("agent_id"):
        return _deny(AGENT)
    if MARK not in command:
        return _deny(REASON)
    if owner_word.said(str(payload.get("transcript_path") or ""), "etalon") is False:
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


def diff_base(merge_head: str) -> str:
    """С чем сравнивать: при слиянии — с приходящей веткой (её отпечаток уже согласован там, где его
    меняли; своя правка поверх неё останется видна), иначе — с HEAD (`git commit -a` берёт и
    неиндексированное)."""
    return merge_head or "HEAD"


def _diff() -> str:
    done = subprocess.run(
        ["git", "diff", diff_base(_merge_head()), "-U0", "--", "*.py"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return done.stdout


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        command = str((payload.get("tool_input") or {}).get("command") or "")
        if not is_commit(command):
            return 0
        found = decision(command, _diff(), payload)
    except Exception:  # noqa: BLE001 — сбой перехватчика не должен останавливать работу
        return 0
    if found:
        print(json.dumps(found, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""T-46: сказал ли владелец слово — по журналу сессии, а не по отметке в команде.

Отметки `OWNER_SAID_SVODI=1` и `COORDINATOR_GUARD_OK=1` сессия ставит себе сама (стопка 22: отпечаток
сторожа пересчитан «по решению владельца», которого не было). Настоящее сообщение владельца в журнале
сессии — запись `type: user` с `origin.kind == "human"`; отчёты субагентов (`peer`), уведомления задач и
вывод команд к ним не относятся. Считается только ПОСЛЕДНЕЕ сообщение владельца: слово, после которого
он написал другое, относилось к прежнему шагу.

`said()` → True / False, либо None, когда журнал не прочитать (тогда перехватчик решает по отметке).
"""

import json
import pathlib
import re

_TAIL = 8_000_000
WORDS = {
    # «своди», но не «сводить?» и не «не своди»
    "svodi": lambda t: bool(re.search(r"\bсводи\b", t)) and not re.search(r"\bне\s+своди\b", t),
    # «эталоны меняй / пересчитай / принимаю», но не «не меняй»
    "etalon": lambda t: (
        bool(re.search(r"эталон", t))
        and bool(re.search(r"\b(меняй|пересчитай|принимаю)\b", t))
        and not re.search(r"\bне\s+(меняй|пересчитывай|пересчитай|принимаю)\b", t)
    ),
}
HINT = {"svodi": "своди", "etalon": "эталоны меняй"}


def _text(row: dict) -> str:
    content = (row.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(b.get("text") or "")
            for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


def last_human(transcript: str) -> str | None:
    """Текст последнего сообщения владельца; None — журнал не прочитать или сообщений нет."""
    if not transcript:
        return None
    path = pathlib.Path(transcript)
    try:
        if not path.is_file():
            return None
        with path.open("rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - _TAIL))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if '"human"' not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("type") == "user" and (row.get("origin") or {}).get("kind") == "human":
            return _text(row)
    return None


def said(transcript: str, word: str) -> bool | None:
    text = last_human(transcript)
    if text is None:
        return None
    return WORDS[word](text.lower().replace("ё", "е"))

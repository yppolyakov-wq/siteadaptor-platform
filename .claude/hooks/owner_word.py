"""T-46: сказал ли владелец слово — по журналу сессии, а не по отметке в команде.

Отметки `OWNER_SAID_SVODI=1` и `COORDINATOR_GUARD_OK=1` сессия ставит себе сама (стопка 22: отпечаток
сторожа пересчитан «по решению владельца», которого не было). Настоящее сообщение владельца в журнале
сессии — запись `type: user` с `origin.kind == "human"`; отчёты субагентов (`peer`), уведомления задач и
вывод команд к ним не относятся. Ответ владельца в диалоге вопроса (AskUserQuestion: запись с
`toolUseResult.answers`) — тоже его слово (T-46.1: так был разрешён пересчёт в стопке 22). Сообщение,
присланное посреди хода, Claude Code пишет вложением `type: attachment` с `attachment.type == "queued_command"`
(текст — `attachment.prompt`); оно — слово владельца только с `attachment.origin.kind == "human"` (T-46.6: в 26-C
«эталоны меняй» посреди хода не засчитано). Запись очереди `queue-operation` источника не несёт — не слово. Считается
только ПОСЛЕДНЕЕ слово владельца: слово, после которого
он написал другое, относилось к прежнему шагу.

`said()` → True / False, либо None, когда журнал не прочитать (тогда перехватчик решает по отметке).
Журнал без единого сообщения человека (сессию создала другая сессия) — False, не None (T-48).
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
    # «продолжай» — снять потолок контекста координатора до следующего сообщения (T-47)
    "dalshe": lambda t: (
        bool(re.search(r"\bпродолжай\b", t)) and not re.search(r"\bне\s+продолжай\b", t)
    ),
}
_YES = r"^\s*да\b"
# Ответ в диалоге вопроса (AskUserQuestion): (о чём вопрос, какой ответ — согласие)
DIALOG = {
    "svodi": (r"свести|свод|своди", r"\bmain\b", _YES + r"|\bсводи\b"),
    "etalon": (r"эталон|guard_digest", r"", _YES + r"|пересчита|меняй|принима"),
    "dalshe": (r"контекст|потолок", r"", _YES + r"|продолжай"),
}
HINT = {"svodi": "своди", "etalon": "эталоны меняй", "dalshe": "продолжай"}


def _text(row: dict) -> str:
    return _blocks((row.get("message") or {}).get("content"))


def _blocks(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(b.get("text") or "")
            for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


def _dialog(row: dict) -> list[tuple[str, str]] | None:
    """Пары (вопрос, ответ) из ответа владельца в диалоге вопроса; None — запись не такая."""
    result = row.get("toolUseResult")
    if row.get("type") != "user" or row.get("isSidechain") or not isinstance(result, dict):
        return None
    answers = result.get("answers")
    if not isinstance(answers, dict) or "questions" not in result:
        return None
    return [(str(q), str(a)) for q, a in answers.items()]


def _queued_human(row: dict) -> str | None:
    """Текст сообщения владельца, доставленного посреди хода; None — запись не такая (T-46.6)."""
    att = row.get("attachment")
    if row.get("type") != "attachment" or row.get("isSidechain") or row.get("isMeta"):
        return None
    if not isinstance(att, dict) or att.get("type") != "queued_command" or att.get("isMeta"):
        return None
    if (att.get("origin") or {}).get("kind") != "human":
        return None
    return _blocks(att.get("prompt"))


def _owner_row(line: str):
    if '"human"' not in line and '"answers"' not in line:
        return None
    try:
        row = json.loads(line)
    except ValueError:
        return None
    if not isinstance(row, dict):
        return None
    if row.get("type") == "user" and (row.get("origin") or {}).get("kind") == "human":
        return "text", _text(row)
    queued = _queued_human(row)
    if queued is not None:
        return "text", queued
    pairs = _dialog(row)
    return ("dialog", pairs) if pairs is not None else None


def last_owner(transcript: str):
    """Последнее слово владельца: ("text", сообщение) или ("dialog", пары вопрос-ответ).

    None — журнал не прочитать. Журнал читается, а человека в нём нет (сессию создала другая сессия,
    задание и письма приходят с origin «task-notification») — ("text", ""): слова нет (T-48)."""
    if not transcript:
        return None
    path = pathlib.Path(transcript)
    try:
        if not path.is_file():
            return None
        with path.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - _TAIL))
            lines = fh.read().decode("utf-8", "replace").splitlines()
        for line in reversed(lines):
            found = _owner_row(line)
            if found:
                return found
        if size > _TAIL:  # слово старше хвоста — читаем журнал целиком, потоком
            last = None
            with path.open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    last = _owner_row(line) or last
            if last:
                return last
    except OSError:
        return None
    return "text", ""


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


def _norm(text: str) -> str:
    return text.lower().replace("ё", "е")


def said(transcript: str, word: str) -> bool | None:
    found = last_owner(transcript)
    if found is None:
        return None
    kind, value = found
    if kind == "text":
        return WORDS[word](_norm(value))
    about, also, yes = DIALOG[word]
    return any(
        bool(re.search(about, _norm(q)))
        and bool(re.search(also, _norm(q)))
        and bool(re.search(yes, _norm(a)))
        and not re.search(r"^\s*нет\b", _norm(a))
        for q, a in value
    )

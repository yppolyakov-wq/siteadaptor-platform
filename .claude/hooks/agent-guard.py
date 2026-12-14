#!/usr/bin/env python3
"""T-42: заслоны на обход перехватчиков и на широкий pytest у агента-исполнителя.

PreToolUse-перехватчик на Bash. Два правила, которые в тексте задания были и не сработали
(сессии 20d и 21-1):

1. `git commit` / `git push` с `--no-verify` (у коммита и `-n`) — отказ всем: перехватчик упал —
   чинить причину, а не обходить.
2. Агенту (в данных перехватчика есть `agent_id`) — отказ на pytest без файлов тестов или по
   каталогу: исполнителю — `preflight.py --slice` или полный `preflight.py` (T-66: бриф и скиллы
   велят полный гейт с i18n до первого пуша) и свои файлы тестов. Координатора правило не касается.

3. Агенту — потолок контекста (T-43): с 200 тыс. токенов — предупреждение (закоммитить, записка,
   сдать), с 250 тыс. разрешён только git: сохранить сделанное и сдать срез запиской. В 20d, 21-1 и
   21-2 исполнители проходили потолок без записки.

4. T-44: ревьюеру (`agent_type` из `REVIEWERS`) pytest по каталогу разрешён — эталоны среза он обязан
   прогнать сам (21g: HIGH показал только CI); pytest без путей и полный preflight — отказ и ему.
   Список файлов подстановкой (`pytest $(grep -rl …)`) — файлы поимённо, не широкий прогон.
5. T-44: каждый отказ и предупреждение пишется в журнал рядом с журналом сессии
   (`<сессия>/agent-guard.jsonl`); `agent-guard.py --report` — счёт по видам и ролям для передачи.

6. T-47: координатору (главная сессия) — то же, что было строкой задания и не сработало в SE-5a.1
   (330 тыс. при правиле 250): с 200 тыс. напоминание на каждые 10 тыс., с 250 тыс. отказ на запуск
   новых агентов, пока владелец не написал «продолжай». Ревьюер на младшей модели — отказ. Перед
   запуском ревьюера и исполнителя — напоминание вставкой (правило рядом с действием, а не в начале ТЗ).

7. T-68: рабочей сессии (создана диспетчером через `create_session`: `CLAUDE_CODE_CHILD_SESSION=1`) —
   потолок `EXEC_SESSION_STOP` (180 тыс.; волны стопки 24 доходили до 245–276 тыс. при строке задания).
   С потолка — отказ на правку кода, запуск агентов и всё, кроме git; разрешены git, правка `docs/`
   (передача) и `send_message` (MCP — сюда не попадает). Размер — как у T-47: журнал главной сессии.
   Диспетчер верхнего уровня переменной не имеет и живёт по T-47; диспетчер-преемник — тоже дочерняя
   сессия, но его передача (~150 тыс.) ниже потолка. «продолжай» владельца снимает потолок.

Остальные команды проходят без ответа; сбой разбора или журнала работу не блокирует.
"""

import datetime
import json
import os
import pathlib
import re
import shlex
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import owner_word  # noqa: E402

_SPLIT = re.compile(r"\|\||&&|[;|&\n]")
_GIT = re.compile(r"^git(?:\s+-[Cc]\s+\S+)*\s+(commit|push)\b")
_SHORT_N = re.compile(r"^-[A-Za-z]*n[A-Za-z]*$")
# опции pytest, у которых следующий аргумент — значение, а не путь
_VALUE_OPTS = {"-k", "-m", "-p", "-n", "-o", "-c", "-W", "--deselect", "--ignore", "--rootdir"}
_NARROW_PREFLIGHT = ("--slice", "--fast", "--plan")
_ENV_BASE = re.compile(r"(?<![A-Za-z0-9_])PREFLIGHT_BASE=['\"]?([^\s'\";&|]*)")
_BASE_OK = re.compile(r"origin/(?:main|claude/[A-Za-z0-9_./-]+)")

NO_VERIFY = (
    "Отказ: коммит или пуш в обход перехватчиков (--no-verify / -n). Перехватчик упал — чини причину "
    "или остановись и сообщи координатору (T-42)."
)
#: T-66: правило прогонов исполнителя — одно место правды; бриф (`scripts/session_brief.py`) берёт отсюда
EXECUTOR_RUNS = (
    "исполнителю — `preflight.py --slice` или полный `uv run python scripts/preflight.py` (гейт с i18n — "
    "до первого пуша; база — только `origin/main` или ветка `origin/claude/…`, 24o) и свои файлы тестов поимённо (`pytest путь/test_x.py -n 0 --reuse-db`); pytest без "
    "файлов тестов или по каталогу вне `preflight` — отказ перехватчика `agent-guard` (T-42, T-66)"
)
WIDE = (
    "Отказ: широкий pytest у исполнителя (без файлов тестов или по каталогу). Правило: "
    + EXECUTOR_RUNS
    + ". В 20d и 21-1 широкий прогон съел 254 и 325 тыс. контекста (T-42)."
)
WIDE_REVIEWER = (
    "Отказ: pytest без путей или полный preflight у ревьюера. Ревьюеру разрешён прогон по каталогу и по "
    "файлам — эталоны и тесты ТРОНУТОГО срезом (`pytest apps/<приложение>/tests -k golden -n 0 --reuse-db -q`); "
    "весь набор — CI ветки среза (T-44)."
)


_HEREDOC = re.compile(r"<<-?\s*['\"]?\w+['\"]?")
# перенаправления вывода и ввода: `2>&1`, `&> файл`, `> файл`, `>> файл`, `< файл`
_REDIRECT = re.compile(r"\d*>&\d+|&>>?\s*\S+|\d*>>?\s*\S+|<\s*\S+")


# подстановка команды: `$(…)` без вложенных скобок и обратные кавычки
_SUBST = re.compile(r"\$\([^()]*\)|`[^`]*`")
REVIEWERS = {"a11y-architect", "silent-failure-hunter"}


def is_reviewer(payload: dict) -> bool:
    kind = str(payload.get("agent_type") or "")
    return kind.endswith("-reviewer") or kind in REVIEWERS


def _segments(command: str, subst: bool = False, env: bool = False):
    # тело heredoc — данные, а не команды; перенаправления — не аргументы
    found = _HEREDOC.search(command)
    if found:
        command = command[: found.start()]
    if subst:  # результат подстановки — список путей, разобрать его нельзя: как путь в переменной
        command = _SUBST.sub(" $SUBST ", command)
    command = _REDIRECT.sub(" ", command)
    for part in _SPLIT.split(command):
        try:
            tokens = shlex.split(part)
        except ValueError:
            tokens = part.split()
        # переменные окружения перед командой (`A=1 git …`) не мешают разбору
        while not env and tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
            tokens.pop(0)
        if tokens:
            yield tokens


def skips_hooks(command: str) -> bool:
    for tokens in _segments(command):
        found = _GIT.match(" ".join(tokens))
        if not found:
            continue
        args, skip = [], False
        for tok in tokens[1:]:
            if skip:  # значение `-m`, `-F`, `-C` — текст, а не флаг
                skip = False
                continue
            if tok in ("-m", "-F", "-C", "-c", "--message", "--file"):
                skip = True
                continue
            args.append(tok)
        if "--no-verify" in args:
            return True
        if found.group(1) == "commit" and any(_SHORT_N.match(a) for a in args):
            return True
    return False


def _pytest_args(tokens: list[str]):
    """Аргументы после слова pytest, или None, если это не запуск pytest."""
    for i, tok in enumerate(tokens):
        if tok == "pytest" or tok.endswith("/pytest"):
            runner = tokens[:i]
            if (
                not runner
                or runner[-1] in ("run", "-m")
                or runner[0] in ("uv", "python", "python3")
            ):
                return tokens[i + 1 :]
    return None


def _script(tokens: list[str]) -> str:
    """Файл, который запускает python (`uv run python x.py …`, `python3 x.py …`), иначе пусто."""
    for i, tok in enumerate(tokens[:-1]):
        if tok in ("python", "python3") or tok.endswith(("/python", "/python3")):
            return tokens[i + 1] if tokens[i + 1].endswith(".py") else ""
    return ""


def _preflight_bases(tokens: list[str]) -> list[str]:
    """Базы полного `preflight.py` в аргументах: `--base X`, `--base=X` (`PREFLIGHT_BASE=X` перед
    командой `_segments` снимает — его ищет `_ENV_BASE` по всей строке)."""
    out = []
    for i, tok in enumerate(tokens):
        name, eq, value = tok.partition("=")
        # argparse принимает сокращения (`--bas`, `--ba`, `--b`) — ревью 24o HIGH
        if len(name) < 3 or not "--base".startswith(name):
            continue
        out.append(value if eq else (tokens[i + 1] if i + 1 < len(tokens) else ""))
    return out


def _base_ok(base: str) -> bool:
    """24o (T-66-preflight-base, решение владельца): полный preflight исполнителю — только с базой
    `origin/main` или веткой (`origin/claude/…`); старый коммит раздувает набор почти до всех приложений."""
    # суффикс ревизии (`~40`, `^`, `@{…}`, `..`) снова даёт старую базу — ревью 24o HIGH
    return bool(_BASE_OK.fullmatch(base)) and ".." not in base


def wide_run(command: str, dirs_ok: bool = False, preflight_ok: bool = False) -> bool:
    """Широкий ли прогон. `preflight_ok` — полный `preflight.py` не широкий (исполнителю, T-66)."""
    for tokens in _segments(command, subst=True):
        if _script(tokens).endswith("preflight.py"):
            if any(t in _NARROW_PREFLIGHT for t in tokens):
                continue
            bases = _preflight_bases(tokens) + _ENV_BASE.findall(command)
            if not preflight_ok or not all(_base_ok(b) for b in bases):
                return True
            continue
        args = _pytest_args(tokens)
        if args is None:
            continue
        paths, skip = [], False
        for tok in args:
            if skip:
                skip = False
                continue
            if tok in _VALUE_OPTS:
                skip = True
                continue
            if tok.startswith("-"):
                continue
            paths.append(tok)
        # путь в переменной (`$T`) не разобрать — не отказывать
        if not paths:
            return True
        if not dirs_ok and any(".py" not in p and "$" not in p for p in paths):
            return True
    return False


WARN_AT, STOP_AT, BAND = 200_000, 250_000, 10_000
OVER = (
    f"Отказ: контекст исполнителя выше {STOP_AT // 1000} тыс. токенов — потолок (T-43). Разрешён только git: "
    "закоммить и запушь сделанное, затем сдай срез последним сообщением — записка «сделано / осталось / где "
    "остановился». Остаток доделает свежий исполнитель."
)
NEAR = (
    f"Контекст исполнителя прошёл {WARN_AT // 1000} тыс. токенов из {STOP_AT // 1000} тыс. (T-43): доведи текущий шаг, "
    "закоммить и запушь, напиши записку «сделано / осталось / где остановился» и сдай срез. После "
    f"{STOP_AT // 1000} тыс. останется только git."
)


COORD_NEAR = (
    "Контекст координатора — {now} тыс. токенов; потолок {stop} тыс. (T-47). Каждый шаг оплачивает весь "
    "контекст заново. Доведи текущий срез до пуша и ревью, новых срезов не начинай; логи и длинные "
    "отчёты читает агент. С {stop} тыс. запуск новых агентов закрыт: запиши передачу (сделано / осталось / "
    "где остановился / что не проверено) и остановись — остаток доделает новая сессия."
)
COORD_OVER = (
    "Отказ: контекст координатора {now} тыс. токенов — выше потолка {stop} тыс. (T-47; в SE-5a.1 "
    "координатор дошёл до 330 тыс. и не довёл закрытие). Новых агентов не запускать: закоммить и запушь "
    "сделанное, запиши передачу (сделано / осталось / где остановился / что не проверено) и напиши "
    "владельцу, что остаток — новой сессии. Продолжить здесь можно только после сообщения владельца "
    "«продолжай»."
)
#: T-68: потолок рабочей сессии, созданной диспетчером (не субагента и не координатора верхнего уровня)
EXEC_SESSION_STOP = 180_000
WORKER_OVER = (
    "Отказ: контекст рабочей сессии {now} тыс. токенов — выше потолка {stop} тыс. (T-68; волны стопки 24 "
    "доходили до 245–276 тыс., вызов ≈0,05 $). Правки кода, прогоны и агенты закрыты. Осталось: коммит и "
    "пуш сделанного, передача в `docs/` (сделано / осталось / где остановился / что не проверено), "
    "сообщение диспетчеру (`send_message`) — и стоп. Остаток доделает свежая сессия."
)
_EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def worker_session() -> bool:
    """Сессия создана другой сессией (`create_session`) — рабочая, у неё потолок T-68."""
    return os.environ.get("CLAUDE_CODE_CHILD_SESSION") == "1"


def _project() -> pathlib.Path:
    return pathlib.Path(
        os.environ.get("CLAUDE_PROJECT_DIR") or pathlib.Path(__file__).resolve().parents[2]
    )


def _docs_path(path: str) -> bool:
    """Передача и журналы — файл внутри `docs/` проекта (`..` и чужие `…/docs/` — нет; ревью T-68 HIGH)."""
    if not path:
        return False
    root = _project().resolve()
    try:
        return (root / path).resolve().is_relative_to(root / "docs")
    except (OSError, ValueError):
        return False


def _worker_over(payload: dict):
    """T-68: отказ рабочей сессии на всё, кроме сохранения и передачи; None — пропустить."""
    if payload.get("agent_id") or not worker_session():
        return None
    sizes = main_contexts(payload)
    if not sizes or sizes[-1] < EXEC_SESSION_STOP:
        return None
    args = payload.get("tool_input") or {}
    tool = payload.get("tool_name")
    if tool in _EDIT_TOOLS:
        path = str(args.get("file_path") or args.get("notebook_path") or "")
        if _docs_path(path):
            return None
    elif tool not in ("Agent", "Task") and git_only(str(args.get("command") or "")):
        return None
    if owner_word.said(str(payload.get("transcript_path") or ""), "dalshe"):
        return None
    reason = WORKER_OVER.format(now=sizes[-1] // 1000, stop=EXEC_SESSION_STOP // 1000)
    return "worker_over", _deny(reason)


JUNIOR = {"sonnet", "haiku"}
JUNIOR_REVIEW = (
    "Отказ: ревьюер на младшей модели. Ревью — суждение: зови с `model: 'opus'` (или без `model`, "
    "если координатор на старшей модели). В стопках до 19 ревью на младшей модели пропускало HIGH (T-31, T-47)."
)
REVIEW_HINT = (
    "Перед запуском ревьюера (T-47) — в его задании должно быть: «пройди свои разделы "
    "`docs/review-checklist.md` по каждому вопросу, на каждый — „чисто“ или находка с file:line»; "
    "«прогони тесты и эталоны тронутого: `pytest <файлы или каталог> -n 0 --reuse-db -q`»; код и вопрос, "
    "а не готовый вывод. Нет этого в задании — допиши ревьюеру следующим сообщением."
)
EXEC_HINT = (
    "Перед запуском исполнителя (T-47) — в его задании должно быть: красные замки первым коммитом; "
    "`preflight.py --slice` или полный `preflight.py` и свои файлы тестов поимённо; ID среза в теме каждого "
    "коммита; к 200 тыс. контекста — коммит, пуш и записка «сделано / осталось / где остановился»; "
    "вопросы — первым сообщением. Нет этого в задании — допиши исполнителю следующим сообщением."
)
#: кому напоминание исполнителя: агенты, которые пишут код
EXECUTORS = {"", "general-purpose", "claude", "fork", "tdd-guide", "django-build-resolver"}


def _sizes(log: pathlib.Path) -> list[int]:
    """Размеры контекста на последних двух ответах из журнала (хвост файла)."""
    if not log.is_file():
        return []
    with log.open("rb") as fh:
        fh.seek(0, 2)
        fh.seek(max(0, fh.tell() - 400_000))
        tail = fh.read().decode("utf-8", "replace").splitlines()
    sizes = []
    for line in tail:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("isSidechain"):
            continue
        usage = (row.get("message") or {}).get("usage") or {}
        size = sum(
            int(usage.get(k) or 0)
            for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        )
        if size:
            sizes.append(size)
    return sizes[-2:]


def contexts(payload: dict) -> list[int]:
    """Размер контекста агента на последних двух ответах — из его журнала рядом с журналом сессии."""
    if not payload.get("transcript_path"):
        return []
    session = pathlib.Path(str(payload["transcript_path"]))
    return _sizes(session.with_suffix("") / "subagents" / f"agent-{payload.get('agent_id')}.jsonl")


def main_contexts(payload: dict) -> list[int]:
    """То же для главной сессии (координатора) — из её журнала."""
    if not payload.get("transcript_path"):
        return []
    return _sizes(pathlib.Path(str(payload["transcript_path"])))


def _hint(text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}


def _crossed(sizes: list[int]) -> bool:
    now, before = sizes[-1], (sizes[-2] if len(sizes) > 1 else 0)
    return now >= WARN_AT and (before < WARN_AT or before // BAND != now // BAND)


def _launch(payload: dict):
    """Запуск агента координатором: модель ревьюера, потолок контекста, напоминание к заданию."""
    args = payload.get("tool_input") or {}
    kind, model = str(args.get("subagent_type") or ""), str(args.get("model") or "").lower()
    reviewer = is_reviewer({"agent_type": kind})
    if reviewer and model in JUNIOR:
        return "junior", _deny(JUNIOR_REVIEW)
    sizes = main_contexts(payload)
    if sizes and sizes[-1] >= STOP_AT:
        if not owner_word.said(str(payload.get("transcript_path") or ""), "dalshe"):
            return "coord_over", _deny(
                COORD_OVER.format(now=sizes[-1] // 1000, stop=STOP_AT // 1000)
            )
    prompt = str(args.get("prompt") or "")
    if reviewer:
        ready = "review-checklist" in prompt and "pytest" in prompt
        return None if ready else ("", _hint(REVIEW_HINT))
    return ("", _hint(EXEC_HINT)) if kind in EXECUTORS else None


_FILTERS = {"head", "tail", "grep", "cut", "wc", "cat", "echo", "cd"}


_COMMIT_FROM_STDIN = re.compile(
    r"^git(?:\s+-C\s+\S+)*\s+commit\b.*\s(?:-F|--file)(?:\s+|=)-(?:\s|$)"
)


def _quote_state(text: str) -> str:
    """Состояние кавычек bash в конце `text`: "out" / "single" / "double"."""
    state, i = "out", 0
    while i < len(text):
        ch = text[i]
        if state == "single":
            if ch == "'":
                state = "out"
        elif ch == "\\":
            i += 1
        elif state == "double":
            if ch == '"':
                state = "out"
        elif ch == "'":
            state = "single"
        elif ch == '"':
            state = "double"
        i += 1
    return state


def _msg_subst(command: str) -> str:
    """`-m "$(cat <<'EOF' … EOF)"` → `-m "MSG"` — только когда подстановка стоит в двойных кавычках
    сразу после `-m "`/`--message="` и за `)` идёт `"` (повтор ревью T-68.2 HIGH-1: регулярка по
    сырому тексту принимала кусок в одинарных кавычках за heredoc)."""

    def repl(m):
        head, after = command[: m.start()], command[m.end() : m.end() + 1]
        if (
            head.endswith(('-m "', '--message="'))
            and _quote_state(head) == "double"
            and after == '"'
        ):
            return "MSG"
        return m.group(0)

    return _MSG_SUBST.sub(repl, command)


def _quoted_heredoc(command: str) -> bool:
    """`<<` внутри кавычек — для bash не heredoc: «тело» исполнилось бы командами (отказ)."""
    return any(_quote_state(command[: m.start()]) != "out" for m in re.finditer("<<", command))


def _executes(text: str) -> bool:
    """Подстановка, которую исполнит bash: `$(…)` и обратные кавычки вне `'…'` (и внутри `"…"`),
    `<(…)`/`>(…)` вне кавычек. Разбор слева направо с состоянием кавычек и `\\` — регулярка
    принимала апостроф внутри `"…"` за одинарную кавычку (ревью T-68.2 security HIGH-1)."""
    state, i = "out", 0
    while i < len(text):
        ch, nxt = text[i], text[i + 1 : i + 2]
        if state == "single":
            if ch == "'":
                state = "out"
        elif ch == "\\":
            i += 1
        elif ch == "`" or (ch == "$" and nxt == "("):
            return True
        elif state == "double":
            if ch == '"':
                state = "out"
        elif ch == "'":
            state = "single"
        elif ch == '"':
            state = "double"
        elif ch in "<>" and nxt == "(":
            return True
        i += 1
    return state != "out"  # незакрытая кавычка — сомнительный разбор, отказ


def _writes(command: str) -> bool:
    """Команда пишет файл или исполняет вложенное (ревью T-68 HIGH): перенаправление в файл, heredoc
    не в `git commit -F -`, подстановка `$(…)` или обратные кавычки вне одинарных кавычек."""
    head = command
    found = _HEREDOC.search(command)
    if found:
        head = command[: found.start()]
        if not _COMMIT_FROM_STDIN.match(head.strip()):
            return True
    if _executes(head):
        return True
    try:
        lex = shlex.shlex(head, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return True
    for i, tok in enumerate(tokens):
        if tok.startswith("<>"):
            return True  # `<>` создаёт файл (ревью T-68.2 MEDIUM)
        if tok in (">&", "&>", "&>>") or (tok.startswith(">") and tok != ">&"):
            follow = tokens[i + 1] if i + 1 < len(tokens) else ""
            if tok == ">&" and follow.isdigit():
                continue
            if tok.startswith(">") and tok.endswith("&") and follow.isdigit():
                continue
            return True
    return False


#: T-68.1: тело heredoc с кавычками у разделителя — текст без подстановок (`-m "$(cat <<'EOF' … EOF)"`)
_HEREDOC_DOC = re.compile(r"<<-?\s*(['\"])(\w+)\1")
_MSG_SUBST = re.compile(  # тело — до ПЕРВОЙ строки-разделителя (как bash; ревью 25-B2 HIGH-2)
    r"\$\(cat\s+<<-?\s*(['\"])(\w+)\1\n(?:(?!\t*\2)[^\n]*\n)*?\t*\2\n\s*\)"
)


def _commit_heredoc(command: str):
    """T-68.1: (команда без тела heredoc, ok). Тело — только у `git commit -F -` последним звеном перед
    `<<` (`cd … && git add … && git commit -F - <<'EOF'`) и только с кавычками у разделителя (без них
    тело исполняет `$(…)`); остаток первой строки после `<<'EOF'` остаётся в команде на проверку
    (ревью 25-B2 HIGH: `<<'EOF'; touch x`, `<<'EOF' > x`), хвост после разделителя — отдельно."""
    found = _HEREDOC.search(command)
    if not found:
        return command, True
    quoted = _HEREDOC_DOC.match(command, found.start())
    head = command[: found.start()]
    if not quoted or not _COMMIT_FROM_STDIN.match(_SPLIT.split(head)[-1].strip()):
        return head, False
    tail = command[quoted.end() :]
    line, _, body = tail.partition("\n")
    end = re.search(rf"^\t*{re.escape(quoted.group(2))}$", body, re.M)  # `<<-` снимает табы
    rest = body[end.end() :] if end else ""
    return head + " " + line, not rest.strip() or git_only(rest)


#: T-68.2: белый список над потолком (повторное ревью 25-B2: чёрный список обходили переменные окружения,
#: подстановка процесса и `push --receive-pack`). Флаги подкоманд записи — только перечисленные.
_READ_ONLY = {"status", "diff", "log", "show", "rev-parse", "merge-base"}
_ADD_FLAGS = {"-A", "--all", "-u", "--update", "-q", "--quiet", "--"}
_COMMIT_FLAGS = {"-q", "--quiet"}
_COMMIT_VALUE = {"-m", "--message", "-F", "--file"}
_PUSH_FLAGS = {"-u", "--set-upstream", "-q", "--quiet"}
_BRANCH = re.compile(
    r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$"
)  # без `:` и ведущего `-`; свод в main держит owner_word


# путь `-C`/`cd` — только простые символы: `~`, `$VAR`, `{a,b}`, `*` раскрывает bash уже после
# проверки, и сырой текст «внутри проекта» уводит в чужой `.git/config` (ревью §51 CRITICAL-2)
_PLAIN_PATH = re.compile(r"^[A-Za-z0-9_./-]+$")


def _inside_project(path: str) -> bool:
    if not path or not _PLAIN_PATH.match(path) or ".." in path.split("/"):
        return False
    root = _project().resolve()
    target = pathlib.Path(path)
    target = (target if target.is_absolute() else pathlib.Path.cwd() / target).resolve()
    return target == root or root in target.parents


def _expands(token: str) -> bool:
    """Аргумент, который bash раскроет: скобки, `$`, `~` в начале слова (`HEAD~1` — нет)."""
    return bool(set(token) & set("{}$")) or token.startswith("~")


def _non_message(args: list[str]) -> list[str]:
    """Аргументы без текста сообщения (`-m <текст>`, `--message=<текст>`): текст — данные."""
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a in ("-m", "--message"):
            skip = True
        elif not a.startswith("--message="):
            out.append(a)
    return out


def _git_allowed(tokens: list[str]) -> bool:
    """`git [-C путь] <подкоманда> …` из белого списка: чтение состояния, `add <пути>`, `commit -m/-F -`,
    `push [-u] origin <ветка>`. Прочие глобальные опции (`-c`, `--git-dir`, `--exec-path`) — нет."""
    i = 1
    while i < len(tokens) and tokens[i] == "-C":
        if not _inside_project(tokens[i + 1] if i + 1 < len(tokens) else ""):
            return (
                False  # чужой `.git/config` исполняет fsmonitor/pager/diff.external (ревью T-68.2)
            )
        i += 2
    if i >= len(tokens):
        return False
    sub, args = tokens[i], tokens[i + 1 :]
    if any(a.startswith(("--output", "--ext-diff", "--textconv")) for a in args):
        return False
    if any(_expands(a) for a in _non_message(args)):
        return False  # `--{output=…,}`, `~`, `$VAR` bash раскроет после проверки (ревью §51)
    if sub in _READ_ONLY:
        return True
    if sub == "add":
        return all(a in _ADD_FLAGS or not a.startswith("-") for a in args)
    if sub == "commit":
        j = 0
        while j < len(args):
            a = args[j]
            if a in _COMMIT_VALUE:
                if j + 1 >= len(args) or (a in ("-F", "--file") and args[j + 1] != "-"):
                    return False
                j += 2
                continue
            if a.startswith("--message=") or a in ("--file=-",) or a in _COMMIT_FLAGS:
                j += 1
                continue
            return False
        return True
    if sub == "push":
        rest = [a for a in args if a not in _PUSH_FLAGS]
        return len(rest) == 2 and rest[0] == "origin" and bool(_BRANCH.match(rest[1]))
    return False


def git_only(command: str) -> bool:
    """Только git (сохранить и посмотреть состояние) и безвредные фильтры его вывода; запись файла,
    `git -c` и `--output` — нет (иначе потолок обходится `cat > файл`, ревью T-68 HIGH).
    T-68.1: обычные формы коммита (`cd … && git add … && git commit -F - <<'EOF'`,
    `git commit -m "$(cat <<'EOF' … EOF)"`) — проходят: сессия 25-B не смогла закоммитить передачу.
    T-68.2: белый список подкоманд и флагов (`_git_allowed`); присваивание перед командой — отказ.
    Фильтры (`_FILTERS`) идут с любыми аргументами: допущение — у них нет опций записи/исполнения."""
    if "$'" in command or '$"' in command:
        return False  # `$'…'` разбор кавычек не знает — рассинхрон с bash (ревью §51 CRITICAL-1)
    command = _msg_subst(command)
    if _quoted_heredoc(command):
        return False
    command, ok = _commit_heredoc(command)
    if not ok or _writes(command):
        return False
    for tokens in _segments(command, env=True):
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
            return False  # T-68.2 HIGH-2: `GIT_PAGER=… git log`, `GIT_CONFIG_*`, `GIT_SSH_COMMAND`
        if tokens[0] == "git":
            if not _git_allowed(tokens):
                return False
        elif tokens[0] == "cd":  # чужой `.git/config` после `cd` (повтор ревью T-68.2 HIGH-2)
            if len(tokens) != 2 or not os.path.isabs(tokens[1]) or not _inside_project(tokens[1]):
                return False
        elif tokens[0] not in _FILTERS:
            return False
    return True


def _deny(reason: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def _journal_path(transcript: str) -> pathlib.Path:
    return pathlib.Path(transcript).with_suffix("") / "agent-guard.jsonl"


def _note(payload: dict, kind: str, command: str) -> None:
    transcript = str(payload.get("transcript_path") or "")
    if not transcript:
        return
    try:
        path = _journal_path(transcript)
        # T-51: папку `<сессия>/` создаёт первый субагент или большой вывод; у сессии без них её нет —
        # событие терялось молча. Создаём сами, но только рядом с настоящим файлом сессии.
        if not path.parent.is_dir():
            if not pathlib.Path(transcript).is_file():
                return
            path.parent.mkdir(exist_ok=True)
        row = {
            "at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
            "kind": kind,
            "agent_id": payload.get("agent_id") or "",
            "agent_type": payload.get("agent_type") or "",
            "command": command[:300],
        }
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except (OSError, ValueError):
        pass


def journal(transcript: str) -> list[dict]:
    if not transcript:  # T-46.3: `--report` без журналов падал на пустом пути
        return []
    path = _journal_path(transcript)
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


_KINDS = (
    ("no_verify", "`--no-verify`"),
    ("wide", "Широкий прогон"),
    ("over", f"Потолок {STOP_AT // 1000} тыс."),
    ("near", f"Предупреждение {WARN_AT // 1000} тыс."),
    ("coord_near", f"Координатор: напоминание с {WARN_AT // 1000} тыс."),
    ("coord_over", "Координатор: отказ на запуск агентов"),
    ("junior", "Ревьюер на младшей модели"),
    ("worker_over", f"Рабочая сессия: потолок {EXEC_SESSION_STOP // 1000} тыс."),
)


def _role(row: dict) -> str:
    if not row.get("agent_id"):
        return "координатор"
    return "ревьюеры" if is_reviewer(row) else "исполнители"


def report(transcript: str) -> str:
    """Счёт отказов и предупреждений по видам и ролям — абзац для передачи (T-44)."""
    rows = journal(transcript)
    if not transcript:
        where = "журнал сессии не найден"
    elif _journal_path(transcript).is_file():
        where = f"журнал `{_journal_path(transcript)}`"
    else:  # T-51: файл журнала появляется с первым событием — его отсутствие не сбой
        where = f"сессия `{transcript}`: файла журнала нет — событий не было"
    out = [f"Перехватчик `agent-guard`: событий {len(rows)} ({where})."]
    for kind, label in _KINDS:
        mine = [r for r in rows if r.get("kind") == kind]
        parts = [
            f"{role} {sum(1 for r in mine if _role(r) == role)}"
            for role in ("исполнители", "ревьюеры", "координатор")
        ]
        out.append(f"- {label} — {len(mine)}: " + ", ".join(parts) + ".")
    for r in rows:
        if r.get("kind") in ("no_verify", "wide"):
            who = r.get("agent_type") or "координатор"
            out.append(f"  · {r.get('at')} {who}: `{r.get('command')}`")
    return "\n".join(out)


def decision(payload: dict):
    found = _decide(payload)
    if not found:
        return None
    if found[0]:  # напоминание к заданию агента в журнал не пишем — это не событие
        args = payload.get("tool_input") or {}
        what = (
            args.get("command")
            or args.get("file_path")
            or args.get("notebook_path")
            or f"Agent {args.get('subagent_type')} {args.get('model') or ''}"
        )
        _note(payload, found[0], str(what))
    return found[1]


def _decide(payload: dict):
    held = _worker_over(payload)
    if held:
        return held
    if payload.get("tool_name") in _EDIT_TOOLS:
        return None
    if payload.get("tool_name") in ("Agent", "Task"):
        return None if payload.get("agent_id") else _launch(payload)
    command = str((payload.get("tool_input") or {}).get("command") or "")
    if skips_hooks(command):
        return "no_verify", _deny(NO_VERIFY)
    if not payload.get("agent_id"):
        sizes = main_contexts(payload)
        if sizes and _crossed(sizes):
            text = COORD_NEAR.format(now=sizes[-1] // 1000, stop=STOP_AT // 1000)
            return "coord_near", _hint(text)
        return None
    reviewer = is_reviewer(payload)
    if wide_run(command, dirs_ok=reviewer, preflight_ok=not reviewer):
        return "wide", _deny(WIDE_REVIEWER if reviewer else WIDE)
    sizes = contexts(payload)
    if not sizes:
        return None
    now, before = sizes[-1], (sizes[-2] if len(sizes) > 1 else 0)
    if now >= STOP_AT:
        return None if git_only(command) else ("over", _deny(OVER))
    if now >= WARN_AT and (before < WARN_AT or before // BAND != now // BAND):
        return "near", {
            "hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": NEAR}
        }
    return None


def _latest_session() -> str:
    """Файл текущей сессии — для `--report` без аргумента.

    T-51: раньше искался самый свежий ФАЙЛ ЖУРНАЛА; его нет, пока не случилось первое событие, — отчёт
    отвечал «журнал не найден» (сессии 23-3 и 23-5 стопки 23), а при чужом журнале в том же доме показал
    бы чужой счёт. Теперь: сессия из `CLAUDE_CODE_SESSION_ID`, иначе самый свежий файл сессии.
    """
    projects = pathlib.Path.home() / ".claude" / "projects"
    current = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if current and "/" not in current:
        named = sorted(projects.glob(f"*/{current}.jsonl"))
        if named:
            return str(named[0])
    found = sorted(projects.glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime)
    return str(found[-1]) if found else ""


def main() -> int:
    if "--report" in sys.argv[1:]:
        rest = [a for a in sys.argv[1:] if a != "--report"]
        print(report(rest[0] if rest else _latest_session()))
        return 0
    try:
        found = decision(json.load(sys.stdin))
    except Exception:  # noqa: BLE001 — сбой перехватчика не должен останавливать работу
        return 0
    if found:
        print(json.dumps(found, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

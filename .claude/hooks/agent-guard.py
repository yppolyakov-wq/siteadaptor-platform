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
   потолок `EXEC_SESSION_STOP` (200 тыс. с FB-33 30a, было 180; волны стопки 24 доходили до 245–276 тыс.
   при строке задания).
   С потолка — отказ на правку кода, запуск агентов и всё, кроме git; разрешены git, правка `docs/`
   (передача) и `send_message` (MCP — сюда не попадает); FB-33 30a — и доводка до пуша (`_finish_allowed`:
   `ruff format|check --fix <пути>`, `npm run build:css`, `preflight --fast`; 31b — только из корня
   проекта: из подпапки `uv`/`npm` взяли бы чужой `pyproject.toml`/`package.json`). Мягкий порог
   `EXEC_SESSION_WARN` (150 тыс.) — одно напоминание запушить при его пересечении, не отказ. Размер — как у
   T-47: журнал главной сессии.
   Диспетчер верхнего уровня переменной не имеет и живёт по T-47. T-68.5: дочерняя сессия-диспетчер
   (вызвала `create_session` до первых 200 тыс. — `dispatcher_session`) тоже живёт по T-47: напоминание
   с 200 тыс., с 250 тыс. отказ на запуск агентов; её сбой перехватчика — пропуск, как у координатора.
   «продолжай» владельца снимает потолок.
   T-71: владелец просил анализ или проверку (любое его сообщение сессии) — потолка нет ни у прогонов, ни у
   агентов; правка файлов проекта вне `docs/` остаётся под потолком (`owner_word.analysis_task`).

8. T-72 (владелец, 2026-12-23: «сними все ограничения для новых сессий, иначе куча пересчёта»): потолки и
   напоминания СЕССИЙ из п. 6–7 выключены (`ceilings_on`); вернуть — `SA_SESSION_CEILINGS=1` в окружении.
   Остаются: `--no-verify`, широкий pytest и потолок субагента (п. 1–4), ревьюер на младшей модели.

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


_SEPARATORS = ";&|\n"


def _split_commands(command: str):
    """Слова команд между `&& || | ; &` и переводом строки ВНЕ кавычек (T-68.3, LOW ревью T-68.2: `;` в
    сообщении коммита дробил сегмент). Незакрытая кавычка — прежний разрез по символам."""
    lex = shlex.shlex(command, posix=True, punctuation_chars=_SEPARATORS)
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    try:
        tokens = list(lex)
    except ValueError:
        return [part.split() for part in _SPLIT.split(command)]
    parts, cur = [], []
    for tok in tokens:
        if tok and not tok.strip(
            _SEPARATORS
        ):  # `';'` в кавычках тоже придёт так — разрез лишний, не опасный
            parts.append(cur)
            cur = []
        else:
            cur.append(tok)
    return [*parts, cur]


def _segments(command: str, subst: bool = False, env: bool = False):
    # тело heredoc — данные, а не команды; перенаправления — не аргументы
    found = _HEREDOC.search(command)
    if found:
        command = command[: found.start()]
    if subst:  # результат подстановки — список путей, разобрать его нельзя: как путь в переменной
        command = _SUBST.sub(" $SUBST ", command)
    command = _REDIRECT.sub(" ", command)
    for tokens in _split_commands(command):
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
EXEC_SESSION_STOP = 200_000  # FB-33 30a (решение владельца 2026-12-18; было 180_000)
#: FB-33 30a (A2): мягкий порог — одно напоминание запушить сделанное при пересечении, не отказ
EXEC_SESSION_WARN = 150_000
WORKER_OVER = (
    "Отказ: контекст рабочей сессии {now} тыс. токенов — выше потолка {stop} тыс. (T-68; волны стопки 24 "
    "доходили до 245–276 тыс., вызов ≈0,05 $). Правки кода, прогоны и агенты закрыты. Осталось: коммит и "
    "пуш сделанного, передача в `docs/` (сделано / осталось / где остановился / что не проверено), "
    "сообщение диспетчеру (`send_message`) — и стоп. Остаток доделает свежая сессия.\n"
    "Проходят (T-68.4): `cd <абсолютный путь проекта> && …`; `git status|diff|log|show|branch "
    "--show-current`; `git add <пути без * и ?>`; `git commit [-a] -m '…'`; `git commit -m \"$(cat <<'EOF'` "
    "/ строки сообщения / `EOF` отдельной строкой / `)\"`; `git commit -F - <<'EOF'` / строки / `EOF`; "
    "`git push -u origin <ветка>`; хвост `2>&1`, `2>/dev/null`, `| tail|head|grep|wc|cut`. Отказ — на всё "
    "прочее в строке: `$`/обратные кавычки вне одинарных кавычек, `<<EOF` без кавычек, `-F <файл>`, "
    "`#`-комментарий, `> файл`, `git -c`, `--no-verify`.\n"
    "Доводка до пуша (FB-33 30a) — из корня проекта (или после `cd <корень> &&`), каждая команда "
    "целиком: `uv run ruff format <пути>`, "
    "`uv run ruff check --fix <пути>`, `npm run build:css`, `uv run python scripts/preflight.py --fast`; "
    "пути — внутри проекта и не `migrations`. Полный preflight, режим среза, pytest и прочие флаги — отказ."
)
WORKER_NEAR = (
    "Контекст рабочей сессии {now} тыс. токенов — пройден мягкий порог {warn} тыс. из {stop} тыс. "
    "(FB-33 30a). Запушь сделанное (`preflight --slice` → коммит → пуш) и оцени остаток; не хватает — "
    "передача в `docs/` и `send_message` диспетчеру. Напоминание одно; с {stop} тыс. — только git, "
    "`docs/` и доводка до пуша."
)
_EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def ceilings_on() -> bool:
    """T-72: действуют ли потолки контекста сессий (T-47, T-68). По слову владельца — нет."""
    return os.environ.get("SA_SESSION_CEILINGS") == "1"


def worker_session() -> bool:
    """Сессия создана другой сессией (`create_session`) — рабочая, у неё потолок T-68."""
    return os.environ.get("CLAUDE_CODE_CHILD_SESSION") == "1"


#: T-68.5: вызов, по которому дочерняя сессия — диспетчер (создаёт сессии), а не рабочая
CREATE_SESSION = "mcp__claude-code-remote__create_session"


def _row_size(row: dict) -> int:
    usage = (row.get("message") or {}).get("usage") or {}
    return sum(
        int(usage.get(k) or 0)
        for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    )


def _creates_session(row: dict) -> bool:
    """Строка главной сессии — ответ модели с `tool_use` `create_session` (не текст и не результат)."""
    if row.get("type") != "assistant":
        return False
    content = (row.get("message") or {}).get("content")
    return isinstance(content, list) and any(
        isinstance(part, dict)
        and part.get("type") == "tool_use"
        and part.get("name") == CREATE_SESSION
        for part in content
    )


def dispatcher_session(payload: dict) -> bool:
    """T-68.5 (решение владельца 2026-12-15, вариант А): дочерняя сессия, вызвавшая `create_session`
    ДО первого достижения `EXEC_SESSION_STOP`, — диспетчер и живёт по правилу координатора T-47.

    Полный потоковый проход журнала (вызов — в начале сессии, хвост `_sizes` его не видит); разбираются
    только строки с именем вызова или с `usage`. Вызов после потолка признаком не считается: иначе рабочая
    сессия над потолком «повысила» бы себя сама.
    """
    if not worker_session() or not payload.get("transcript_path"):
        return False
    log = pathlib.Path(str(payload["transcript_path"]))
    if not log.is_file():
        return False
    # 29-A ревью: сбой чтения или кривая строка — не признак (fail-closed T-70: рабочая сессия держится)
    try:
        with log.open("rb") as fh:
            for raw in fh:
                named = CREATE_SESSION.encode() in raw
                if not named and b'"usage"' not in raw:
                    continue
                try:
                    row = json.loads(raw)
                    if not isinstance(row, dict) or row.get("isSidechain"):
                        continue
                    if _row_size(row) >= EXEC_SESSION_STOP:
                        return False
                    if named and _creates_session(row):
                        return True
                except (ValueError, TypeError, AttributeError):
                    continue
    except OSError:
        return False
    return False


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


def _analysis_allows(payload: dict) -> bool:
    """T-71 (владелец, 2026-12-23): анализ и проверка идут без потолка — повторный запуск дороже. Под
    потолком остаётся правка файлов проекта вне `docs/` (сами `docs/` разрешены раньше)."""
    if payload.get("tool_name") in _EDIT_TOOLS:
        args = payload.get("tool_input") or {}
        path = str(args.get("file_path") or args.get("notebook_path") or "")
        root = _project().resolve()
        try:
            if not path or (root / path).resolve().is_relative_to(root):
                return False
        except (OSError, ValueError):
            return False
    return owner_word.analysis_task(str(payload.get("transcript_path") or ""))


def _worker_over(payload: dict):
    """T-68: отказ рабочей сессии на всё, кроме сохранения и передачи; None — пропустить."""
    if not ceilings_on() or payload.get("agent_id") or not worker_session():
        return None
    sizes = main_contexts(payload)
    if not sizes or sizes[-1] < EXEC_SESSION_STOP:
        return None
    if dispatcher_session(payload):  # T-68.5: диспетчер — правило координатора T-47 (`_decide`)
        return None
    args = payload.get("tool_input") or {}
    tool = payload.get("tool_name")
    if tool in _EDIT_TOOLS:
        path = str(args.get("file_path") or args.get("notebook_path") or "")
        if _docs_path(path):
            return None
    elif tool not in ("Agent", "Task") and git_only(
        str(args.get("command") or ""), payload.get("cwd"), finish=True
    ):
        return None
    if owner_word.said(str(payload.get("transcript_path") or ""), "dalshe"):
        return None
    if _analysis_allows(payload):  # T-71
        return None
    reason = WORKER_OVER.format(now=sizes[-1] // 1000, stop=EXEC_SESSION_STOP // 1000)
    return "worker_over", _deny(reason)


def _worker_near(payload: dict):
    """FB-33 30a (A2): одно напоминание рабочей сессии при пересечении `EXEC_SESSION_WARN`; не отказ.
    Сначала дешёвое пересечение, затем проход журнала `dispatcher_session` (§7.1 п. 18)."""
    if not ceilings_on() or payload.get("agent_id") or not worker_session():
        return None
    sizes = main_contexts(payload)
    if not sizes:
        return None
    now, before = sizes[-1], (sizes[-2] if len(sizes) > 1 else 0)
    if not before < EXEC_SESSION_WARN <= now < EXEC_SESSION_STOP:
        return None
    if dispatcher_session(payload):  # диспетчер — правило координатора T-47
        return None
    text = WORKER_NEAR.format(
        now=now // 1000, warn=EXEC_SESSION_WARN // 1000, stop=EXEC_SESSION_STOP // 1000
    )
    return "worker_near", _hint(text)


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


#: FB-33 31b (AB-L5): хвост журнала — один раз за вызов перехватчика; ключ — (путь, `mtime_ns`, размер)
_SIZES_SEEN: dict[tuple[str, int, int], list[int]] = {}


def _sizes(log: pathlib.Path) -> list[int]:
    """Размеры контекста на последних двух ответах из журнала (хвост файла)."""
    if not log.is_file():
        return []
    try:
        stat = log.stat()
    except OSError:  # без ключа — читаем без кэша
        return _read_sizes(log)
    key = (str(log), stat.st_mtime_ns, stat.st_size)
    if key not in _SIZES_SEEN:
        _SIZES_SEEN[key] = _read_sizes(log)
    return list(_SIZES_SEEN[key])


def _read_sizes(log: pathlib.Path) -> list[int]:
    with log.open("rb") as fh:
        fh.seek(0, 2)
        fh.seek(max(0, fh.tell() - 400_000))
        tail = fh.read().decode("utf-8", "replace").splitlines()
    sizes = []
    for line in tail:
        try:
            row = json.loads(line)
            if not isinstance(row, dict) or row.get("isSidechain"):
                continue
            size = _row_size(row)
        except (ValueError, TypeError, AttributeError):  # 29-A ревью: кривая строка — пропуск
            continue
        # 30-ABR (ревью H1): одно сообщение модели — несколько строк журнала (блок на строку) с
        # одним `usage`; подряд равный размер — то же сообщение, иначе пересечение не видно
        if size and (not sizes or sizes[-1] != size):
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
    sizes = main_contexts(payload) if ceilings_on() else []
    if sizes and sizes[-1] >= STOP_AT:
        log = str(payload.get("transcript_path") or "")
        if not (owner_word.said(log, "dalshe") or owner_word.analysis_task(log)):
            return "coord_over", _deny(
                COORD_OVER.format(now=sizes[-1] // 1000, stop=STOP_AT // 1000)
            )
    prompt = str(args.get("prompt") or "")
    if reviewer:
        ready = "review-checklist" in prompt and "pytest" in prompt
        return None if ready else ("", _hint(REVIEW_HINT))
    return ("", _hint(EXEC_HINT)) if kind in EXECUTORS else None


_FILTERS = {"head", "tail", "grep", "cut", "wc", "cat", "echo"}


class _Refuse(Exception):
    """Разбор встретил то, чего не понимает: `git_only` отказывает (fail-closed)."""


class _Word:
    __slots__ = ("value", "msg")

    def __init__(self, value: str, msg: bool):
        self.value, self.msg = value, msg  # msg — текст из `"$(cat <<'EOF' … EOF)"`


#: вне кавычек — только эти символы, буквы и цифры (`$ \` ( ) { } * ? [ ] ! # \\ ~` раскрывает bash)
_WORD_CHARS = frozenset("_./:@%+,=^-")
_BOUNDARY = frozenset(" \t\n;&|") | {""}
_DELIM = re.compile(r"[ \t]*(['\"])(\w+)\1")
_MSG_HEAD = re.compile(r"\$\(cat[ \t]+<<[ \t]*(['\"])(\w+)\1\n")
_MSG_TAIL = re.compile(r"[ \t\n]*\)\"")
#: номер дескриптора — только ASCII: `\d` ловил `١`/`１`, а для bash `>&١` — имя файла (ревью T-68.3 HIGH-1)
_FD = re.compile(r"[0-9]+")
_DUP = re.compile(r">&[0-9]+|>[ \t]*/dev/null")  # T-68.4: `2>/dev/null` — не запись


class _Lexer:
    """T-68.3: ЕДИНСТВЕННЫЙ разбор команды для `git_only` — три круга ревью находили обходы на рассинхроне
    четырёх разборов с bash (`$'…'`, раскрытие пути `-C`/`cd`, `$'--output=…'`). Один проход по символам с
    состоянием кавычек; всё, что bash раскрыл бы или исполнил, — `_Refuse`. Допущено: слова из
    `_WORD_CHARS`, `'…'`, `"…"` без `$`/обратных кавычек (кроме ровно `"$(cat <<'EOF'\\n…\\nEOF\\n)"`),
    `~` после буквы/цифры (`HEAD~1`), разделители `&& || | ;` и перевод строки, `N>&M`, `N>/dev/null`, `<<'EOF'`.
    Результат — [(слова, тело heredoc | None)] по командам."""

    def __init__(self, text: str):
        self.text, self.i = text, 0
        self.cmds: list[list[_Word]] = [[]]
        self.bodies: dict[int, str] = {}
        self.pending: list[tuple[int, str]] = []
        self.chars: list[str] | None = None  # текущее слово (None — между словами)
        self.msg = self.quoted = False

    def peek(self, k: int = 0) -> str:
        return self.text[self.i + k : self.i + k + 1]

    def start(self) -> None:
        if self.chars is None:
            self.chars, self.msg, self.quoted = [], False, False

    def end_word(self) -> None:
        if self.chars is not None:
            self.cmds[-1].append(_Word("".join(self.chars), self.msg))
        self.chars = None

    def next_command(self) -> None:
        self.end_word()
        self.cmds.append([])

    def run(self) -> list[tuple[list[_Word], str | None]]:
        text = self.text
        while self.i < len(text):
            ch = text[self.i]
            if ch in " \t":
                self.end_word()
            elif ch == "\n":
                self.next_command()
                self.i += 1
                self.read_bodies()
                continue
            elif ch == "'":
                self.single()
                continue
            elif ch == '"':
                self.double()
                continue
            elif ch in ";|&":
                self.operator(ch)
                continue
            elif ch == ">":
                self.dup_redirect()
                continue
            elif ch == "<":
                self.heredoc()
                continue
            elif ch == "~":
                if not self.chars or not self.chars[-1].isalnum():
                    raise _Refuse  # `~`, `a=~`, `x:~` — раскрытие тильды
                self.chars.append(ch)
            elif ch.isalnum() or ch in _WORD_CHARS:
                self.start()
                self.chars.append(ch)
            else:
                raise _Refuse
            self.i += 1
        self.end_word()
        if self.pending:
            raise _Refuse  # heredoc без тела
        return [
            (words, self.bodies.get(k))
            for k, words in enumerate(self.cmds)
            if words or k in self.bodies
        ]

    def operator(self, ch: str) -> None:
        two = self.text[self.i : self.i + 2]
        if two in ("&&", "||"):
            self.i += 2
        elif ch in ";|" and two != "|&":
            self.i += 1
        else:
            raise _Refuse  # `&` (фон), `&>`, `|&`
        self.next_command()

    def single(self) -> None:
        end = self.text.find("'", self.i + 1)
        if end < 0:
            raise _Refuse
        self.start()
        self.quoted = True
        self.chars.extend(self.text[self.i + 1 : end])
        self.i = end + 1

    def double(self) -> None:
        self.start()
        self.quoted = True
        self.i += 1
        if self.message():
            return
        text = self.text
        while self.i < len(text):
            ch = text[self.i]
            if ch == '"':
                self.i += 1
                return
            if ch in "$`":
                raise _Refuse
            if ch == "\\":
                nxt = text[self.i + 1 : self.i + 2]
                if nxt in ('"', "\\", "$", "`"):
                    self.chars.append(nxt)
                elif nxt != "\n":
                    self.chars.append(ch)
                    self.i += 1
                    continue
                self.i += 2
                continue
            self.chars.append(ch)
            self.i += 1
        raise _Refuse

    def message(self) -> bool:
        """`"$(cat <<'EOF'\\n…\\nEOF\\n)"` целиком, сразу после открывающей `"` (T-68.1)."""
        head = _MSG_HEAD.match(self.text, self.i)
        if not head:
            return False
        delim = head.group(2)
        body, pos = self.body(head.end(), delim)
        tail = _MSG_TAIL.match(self.text, pos)
        if not tail:
            raise _Refuse
        self.chars.extend(body)
        self.msg = True
        self.i = tail.end()
        return True

    def body(self, pos: int, delim: str) -> tuple[str, int]:
        """Тело heredoc до строки, равной разделителю; строка, которая только начинается с него
        (`EOF)`, ` EOF`, `EOF x`), — отказ: разные bash читают её по-разному (ревью 25-B2 MEDIUM)."""
        lines = []
        while pos < len(self.text):
            end = self.text.find("\n", pos)
            end = len(self.text) if end < 0 else end
            line = self.text[pos:end]
            pos = end + 1
            if line == delim:
                return "\n".join(lines), min(pos, len(self.text))
            if line.lstrip(" \t").startswith(delim):
                raise _Refuse
            lines.append(line)
        raise _Refuse  # нет строки-разделителя

    def read_bodies(self) -> None:
        for k, delim in self.pending:
            self.bodies[k], self.i = self.body(self.i, delim)
        self.pending = []

    def dup_redirect(self) -> None:
        """Только `N>&M` (`2>&1`) и `N>/dev/null`: вывод в файл — запись (ревью T-68 HIGH)."""
        if self.chars is not None:
            if self.quoted or not _FD.fullmatch("".join(self.chars)):
                raise _Refuse
            self.chars = None  # номер дескриптора — не аргумент
        found = _DUP.match(self.text, self.i)
        if not found or self.text[found.end() : found.end() + 1] not in _BOUNDARY:
            raise _Refuse
        self.i = found.end()

    def heredoc(self) -> None:
        """Только `<<'EOF'`/`<<"EOF"`: без кавычек тело раскрывает `$(…)`; `<`, `<<<`, `<<-`, `<>` — нет."""
        if self.text[self.i : self.i + 2] != "<<" or self.peek(2) in ("<", "-"):
            raise _Refuse
        self.end_word()
        found = _DELIM.match(self.text, self.i + 2)
        k = len(self.cmds) - 1
        if not found or k in self.bodies or any(p == k for p, _ in self.pending):
            raise _Refuse
        if self.text[found.end() : found.end() + 1] not in _BOUNDARY:
            raise _Refuse
        self.bodies[k] = ""
        self.pending.append((k, found.group(2)))
        self.i = found.end()


def _lex(command: str):
    """Команды `git_only` (см. `_Lexer`) или None — отказ."""
    try:
        return _Lexer(command).run()
    except _Refuse:
        return None


#: T-68.2: белый список над потолком (повторное ревью 25-B2: чёрный список обходили переменные окружения,
#: подстановка процесса и `push --receive-pack`). Флаги подкоманд записи — только перечисленные.
_READ_ONLY = {"status", "diff", "log", "show", "rev-parse", "merge-base"}
_ADD_FLAGS = {"-A", "--all", "-u", "--update", "-q", "--quiet", "--"}
_COMMIT_FLAGS = {"-q", "--quiet", "-a", "--all"}  # `-a` — то же, что `add -u` (T-68.4)
_PUSH_FLAGS = {"-u", "--set-upstream", "-q", "--quiet"}
_BRANCH = re.compile(
    r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$"
)  # без `:` и ведущего `-`; свод в main держит owner_word
#: исполняют программу или пишут файл; длинные опции git понимает и сокращёнными (`--rec=`) — сверка по префиксу
_DANGER = (
    "--output",
    "--ext-diff",
    "--textconv",
    "--exec",
    "--receive-pack",
    "--upload-pack",
    "--open-files-in-pager",
    "--no-index",  # `diff --no-index /etc/passwd …` читает любой файл (ревью T-68.3 LOW-1, T-70)
)


# путь `-C`/`cd` — только простые символы и без `..` (ревью §51 CRITICAL-2; раскрытия режет `_Lexer`)
_PLAIN_PATH = re.compile(r"^[A-Za-z0-9_./-]+$")


def _inside_project(path: str) -> bool:
    if not path or not _PLAIN_PATH.match(path) or ".." in path.split("/"):
        return False
    root = _project().resolve()
    target = pathlib.Path(path)
    target = (target if target.is_absolute() else pathlib.Path.cwd() / target).resolve()
    return target == root or root in target.parents


def _is_root(path: str | None) -> bool:
    """FB-33 31b: папка — ровно корень проекта (симлинк на него — тоже); неизвестная — нет."""
    return (
        bool(path) and os.path.isabs(path) and pathlib.Path(path).resolve() == _project().resolve()
    )


def _dangerous(arg: str) -> bool:
    name = arg.split("=", 1)[0]
    if not name.startswith("--") or name == "--":
        return False
    return any(name.startswith(d) or (len(name) > 3 and d.startswith(name)) for d in _DANGER)


def _commit_allowed(args: list[_Word], body) -> bool:
    """`commit [-q] [-a|--all] -m|-am <текст> | --message=<текст> | -F - | --file=-`; текст из `$(cat <<'EOF' …)` —
    только на месте сообщения; тело heredoc — только у `-F -`."""
    j, stdin = 0, False
    while j < len(args):
        a = args[j].value
        if args[j].msg and not a.startswith("--message="):
            return False
        if a in ("-m", "-am", "--message", "-F", "--file"):
            if j + 1 >= len(args):
                return False
            if a in ("-F", "--file"):
                if args[j + 1].value != "-" or args[j + 1].msg:
                    return False
                stdin = True
            j += 2
            continue
        if a == "--file=-":
            stdin = True
        elif not (a.startswith("--message=") or a in _COMMIT_FLAGS):
            return False
        j += 1
    return body is None or stdin


def _git_allowed(words: list[_Word], body=None) -> bool:
    """`git [-C путь] <подкоманда> …` из белого списка: чтение состояния, `add <пути>`, `commit -m/-F -`,
    `push [-u] origin <ветка>`, `branch --show-current`. Прочие глобальные опции (`-c`, `--git-dir`, `--exec-path`) — нет."""
    i = 1
    while i < len(words) and words[i].value == "-C" and not words[i].msg:
        path = words[i + 1] if i + 1 < len(words) else None
        if path is None or path.msg or not os.path.isabs(path.value):
            return (
                False  # относительный — от папки оболочки, не перехватчика (ревью T-68.3 MEDIUM-1)
            )
        if not _inside_project(path.value):
            return (
                False  # чужой `.git/config` исполняет fsmonitor/pager/diff.external (ревью T-68.2)
            )
        i += 2
    if i >= len(words) or words[i].msg:
        return False
    sub, args = words[i].value, words[i + 1 :]
    if sub == "commit":
        return _commit_allowed(args, body)
    values = [a.value for a in args]
    if body is not None or any(a.msg for a in args) or any(_dangerous(v) for v in values):
        return False
    if sub in _READ_ONLY:
        return True
    if sub == "branch":  # только имя текущей ветки (T-68.4)
        return values == ["--show-current"]
    if sub == "add":
        return all(v in _ADD_FLAGS or not v.startswith("-") for v in values)
    if sub == "push":
        rest = [v for v in values if v not in _PUSH_FLAGS]
        return len(rest) == 2 and rest[0] == "origin" and bool(_BRANCH.match(rest[1]))
    return False


def git_only(command: str, cwd: str | None = None, finish: bool = False) -> bool:
    """Только git (сохранить и посмотреть состояние) и безвредные фильтры его вывода; запись файла,
    `git -c` и `--output` — нет (иначе потолок обходится `cat > файл`, ревью T-68 HIGH).
    T-68.1: обычные формы коммита (`cd … && git add … && git commit -F - <<'EOF'`,
    `git commit -m "$(cat <<'EOF' … EOF)"`) — проходят. T-68.2: белый список подкоманд и флагов
    (`_git_allowed`); присваивание перед командой — не команда из списка, отказ. T-68.3: команду разбирает
    один `_Lexer`, проверка — по значениям его слов. Фильтры (`_FILTERS`) идут с любыми аргументами:
    допущение — у них нет опций записи/исполнения. FB-33 30a: `finish` — ещё и доводка до пуша рабочей
    сессии (`_finish_allowed`); агентам над их потолком — нет."""
    commands = _lex(command)
    if not commands:
        return False
    # папка оболочки (`cwd` из payload) вне проекта — `git` без `-C` читал бы чужой `.git/config`, пока
    # команда сама не сделала `cd` в проект (ревью T-68.3 MEDIUM-1)
    here = cwd is None or (os.path.isabs(cwd) and _inside_project(cwd))
    at_root = finish and _is_root(cwd)  # доводка — только из корня (31b, AB-M5)
    for words, body in commands:
        if not words:
            return False
        head = words[0].value
        if words[0].msg:
            return False
        if head == "git":
            pinned = len(words) > 1 and words[1].value == "-C"
            if not _git_allowed(words, body) or not (here or pinned):
                return False
            continue
        if body is not None or any(w.msg for w in words):
            return False
        if at_root and _finish_allowed([w.value for w in words]):
            continue
        if head == "cd":  # чужой `.git/config` после `cd` (повтор ревью T-68.2 HIGH-2)
            if len(words) != 2 or not os.path.isabs(words[1].value):
                return False
            if not _inside_project(words[1].value):
                return False
            here = True
            at_root = finish and _is_root(words[1].value)
        elif head not in _FILTERS:
            return False
        elif head != "echo" and not _filter_reads_project([w.value for w in words[1:]], here):
            return False
    return True


#: FB-33 30a (A1): доводка до пуша над потолком рабочей сессии — команды целиком, без прочих флагов
_FINISH_EXACT = {
    ("npm", "run", "build:css"),
    ("uv", "run", "python", "scripts/preflight.py", "--fast"),
}
#: `uv run ruff <подкоманда>` → разрешённые флаги; остальное — пути
_FINISH_RUFF = {"format": frozenset(), "check": frozenset({"--fix"})}


def _finish_path(path: str) -> bool:
    """Путь `ruff`: простые символы, без `..`, не миграции (грабля «ruff format по явному пути миграций»);
    абсолютный — внутри проекта, относительный — от корня проекта (папку проверил `git_only`)."""
    if path.startswith("-") or not _PLAIN_PATH.match(path):
        return False
    parts = path.split("/")
    if ".." in parts or "migrations" in parts:
        return False
    return _inside_project(path) if os.path.isabs(path) else True


def _finish_allowed(values: list[str]) -> bool:
    """Одна команда доводки (слова уже разобраны `_Lexer`): `npm run build:css`,
    `uv run python scripts/preflight.py --fast`, `uv run ruff format|check [--fix] <пути>`. Зовётся только
    при папке оболочки в корне проекта: `uv run` и `npm` исполняют `pyproject.toml`/`package.json` из неё."""
    if tuple(values) in _FINISH_EXACT:
        return True
    if len(values) < 5 or values[:3] != ["uv", "run", "ruff"] or values[3] not in _FINISH_RUFF:
        return False
    flags = _FINISH_RUFF[values[3]]
    paths = [v for v in values[4:] if v not in flags]
    return bool(paths) and all(_finish_path(v) for v in paths)


#: путь в аргументе фильтра: целиком, после `--опция=` или после склеенной короткой опции (`-f/…`)
_ARG_PATH = re.compile(
    r"^(?:--[A-Za-z-]+=|-[A-Za-z]+(?=/))?(.*)$", re.DOTALL
)  # `\n` в аргументе (T-68.4)


def _filter_reads_project(args: list[str], here: bool) -> bool:
    """T-70 (ревью T-68.3 LOW-1): фильтр читает только файлы проекта — существующий абсолютный путь вне
    проекта и `..` — отказ; папка оболочки вне проекта — без аргументов-не-опций (относительный путь — от неё)."""
    for arg in args:
        path = _ARG_PATH.match(arg).group(1)
        if ".." in re.split(r"[/=]", arg):
            return False
        # существующий путь вне проекта; `/api/` у grep и `-d/` у cut — шаблон, а не путь (ревью T-70 MEDIUM)
        if path.startswith("/") and path != "/" and os.path.lexists(path):
            if not _inside_project(path):
                return False
        if not here and not arg.startswith("-"):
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
    except (OSError, ValueError) as exc:  # T-68.3 (LOW): событие не терять молча
        print(f"agent-guard: журнал не записан: {exc}", file=sys.stderr)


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
    ("worker_over", f"Рабочая сессия (кроме диспетчера): потолок {EXEC_SESSION_STOP // 1000} тыс."),
    ("worker_near", f"Рабочая сессия: мягкий порог {EXEC_SESSION_WARN // 1000} тыс."),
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
    found = _decide_rest(payload)
    try:
        near = _worker_near(payload)
    except Exception as exc:  # noqa: BLE001 — напоминание упало: вынесенный отказ не терять (31b, AB-M4)
        print(f"agent-guard: мягкий порог не проверен: {exc!r}", file=sys.stderr)
        near = None
    if not near:
        return found
    if not found:
        return near
    out = found[1]["hookSpecificOutput"]
    text = near[1]["hookSpecificOutput"]["additionalContext"]
    if (
        "permissionDecision" in out
    ):  # напоминание одно на сессию — отказ его не съедает (31b, AB-L2)
        out["permissionDecisionReason"] += "\n\n" + text
    else:  # напоминание к заданию агента — вместе с порогом 30a
        out["additionalContext"] = text + "\n\n" + str(out.get("additionalContext") or "")
    return found


def _decide_rest(payload: dict):
    if payload.get("tool_name") in _EDIT_TOOLS:
        return None
    if payload.get("tool_name") in ("Agent", "Task"):
        return None if payload.get("agent_id") else _launch(payload)
    command = str((payload.get("tool_input") or {}).get("command") or "")
    if skips_hooks(command):
        return "no_verify", _deny(NO_VERIFY)
    if not payload.get("agent_id"):
        sizes = main_contexts(payload) if ceilings_on() else []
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
        return None if git_only(command, payload.get("cwd")) else ("over", _deny(OVER))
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


CRASH_OVER = (
    "Отказ: перехватчик agent-guard упал ({error}) выше потолка контекста — команду проверить не смог "
    "(T-70, fail-closed). Ниже потолка сбой пропускает. Осталось: коммит и пуш сделанного простой формой "
    "(`git add …`, `git commit -m …`, `git push -u origin <ветка>`), передача в `docs/`, сообщение "
    "диспетчеру — и стоп; повторяется — «продолжай» владельца снимает потолок."
)


def _over_ceiling(payload: dict) -> bool:
    """Над потолком: рабочая сессия — `EXEC_SESSION_STOP`, агент — `STOP_AT`; «продолжай» снимает.
    Диспетчер (T-68.5) и координатор — не над потолком: их сбой пропускается."""
    if payload.get("agent_id"):
        sizes = contexts(payload)
        over = bool(sizes) and sizes[-1] >= STOP_AT
    else:
        sizes = main_contexts(payload) if ceilings_on() and worker_session() else []
        over = bool(sizes) and sizes[-1] >= EXEC_SESSION_STOP
        if over and dispatcher_session(payload):  # T-68.5: диспетчер — как координатор, пропуск
            return False
        if over and owner_word.said(str(payload.get("transcript_path") or ""), "dalshe"):
            return False
    return over


def _crash_over_ceiling(payload, exc: Exception):
    """T-70 (ревью T-68.3 LOW-2): сбой `decision` над потолком — отказ; ниже, без payload или при сбое
    самой проверки потолка — пропуск, как раньше (поведение ниже потолка не меняется)."""
    try:
        if not isinstance(payload, dict) or not _over_ceiling(payload):
            return None
    except Exception:  # noqa: BLE001 — потолок не определить: прежнее поведение (пропуск)
        return None
    print(f"agent-guard: сбой над потолком — отказ: {exc!r}", file=sys.stderr)
    return _deny(CRASH_OVER.format(error=type(exc).__name__))


def main() -> int:
    if "--report" in sys.argv[1:]:
        rest = [a for a in sys.argv[1:] if a != "--report"]
        print(report(rest[0] if rest else _latest_session()))
        return 0
    payload = None
    try:
        payload = json.load(sys.stdin)
        found = decision(payload)
    except Exception as exc:  # noqa: BLE001 — ниже потолка сбой перехватчика работу не останавливает
        found = _crash_over_ceiling(payload, exc)  # над потолком — отказ (T-70, fail-closed)
    if found:
        print(json.dumps(found, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

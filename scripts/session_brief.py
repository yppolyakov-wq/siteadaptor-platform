#!/usr/bin/env python
"""Текст запуска сессии по срезу — из таблицы плана, а не по памяти (T-22.1).

    uv run python scripts/session_brief.py <план> <срез> --stack 18 --branch <ветка стопки>
    uv run python scripts/session_brief.py <план> <срез> --stack 22 --branch <ветка> --mode simple

Сессия 18a: 52 % счёта — повторное чтение накопленного контекста координатора (509 тыс. токенов);
отступления от правил пришлись на вторую половину сессии. Последовательный срез ведёт своя короткая
сессия: вход в неё стоит меньше доллара, правила она читает заново. Параллельную волну ведёт одна
сессия — иначе своды и стыки срезов достаются владельцу.
"""

from __future__ import annotations

import argparse
import importlib.util
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
CHECKLIST = ROOT / "docs" / "review-checklist.md"

# Кого звать на дифф — по файлам среза (таблица `docs/pitfalls.md` §0, в сжатом виде).
_REVIEWERS = (
    ("database-reviewer", ("/migrations/", "models.py", "/management/commands/")),
    ("security-reviewer", ("perm", "views", "object_structure", "forms.py", "ssrf", "auth")),
    ("silent-failure-hunter", ("/management/commands/", "tasks.py", "webhook", "services.py")),
    ("a11y-architect", ("templates/", "static/js/", ".html")),
)
_UI_MARKS = ("templates/", "static/js/", ".html")
_SKILLS = (
    ("sa-block-editor", ("aufbau", "site_schema", "_bw_", "block_", "object_structure", "studio")),
    ("sa-storefront", ("templates/storefront/", "siteui", "public_views", "siteconfig", "seo")),
    ("sa-i18n", ("locale/", "i18n", ".po")),
    ("sa-stand", ("static/js/", "_stand.py", "templates/")),
    ("sa-deals-money", ("fsm.py", "finance", "orders", "billing", "refunds", "vat.py")),
    ("sa-cabinet-screen", ("nav_registry", "permissions", "view_perms", "drawer", "cabinet")),
)


HANDOFF = "docs/fb33-handoff-2026-11-24.md"
_SECTION = re.compile(r"^## (\d+)\. ")


def handoff_pointer(root: pathlib.Path = ROOT) -> str:
    """Последний раздел передачи с номерами строк (T-58).

    Ссылка «§1» вела в раздел на 72 тыс. знаков (≈ 25 тыс. токенов) состояния на 2026-12-02 — сессии
    читали его кусками `sed`. Передача прошлой сессии — последний раздел файла, он короче в десятки раз.
    """
    path = root / HANDOFF
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return f"`{HANDOFF}` — последний раздел"
    starts = [(i + 1, m.group(1)) for i, line in enumerate(lines) if (m := _SECTION.match(line))]
    if not starts:
        return f"`{HANDOFF}` — последний раздел"
    first, number = starts[-1]
    return (
        f"`{HANDOFF}` §{number} — только он, строки {first}–{len(lines)} "
        f"(`sed -n {first},{len(lines)}p`); прошлые передачи — в архиве `docs/fb33-handoff-archive-2026-12-13.md`, не читать"
    )


READING = (
    "Чтение (T-58: sed и grep — треть прироста контекста). Кто зовёт функцию, что заденет правка и какие "
    "тесты с эталонами — `uv run python scripts/impact.py <файл>::<имя>`; связи файла — `codemap.py <файл>`; "
    "где что в области — её карта (`docs/reading-map.md` §2), раздел «Ловушки». Файл длиннее 300 строк "
    "целиком и подряд кусками `sed` не читать: раздел — по `grep -n '^## '`, функцию — по строке из "
    "`impact.py`; длинный вывод команды — `| tail -20`."
)


def _plan_check():
    spec = importlib.util.spec_from_file_location("plan_check", ROOT / "scripts" / "plan_check.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("plan_check", mod)
    spec.loader.exec_module(mod)
    return mod


def _executor_runs() -> str:
    """T-66: правило прогонов исполнителя — из перехватчика `agent-guard`, одно место правды."""
    path = ROOT / ".claude" / "hooks" / "agent-guard.py"
    spec = importlib.util.spec_from_file_location("agent_guard", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.EXECUTOR_RUNS


EXECUTOR_RUNS = _executor_runs()


def _pick(table, files: list[str]) -> list[str]:
    return [name for name, marks in table if any(m in f for f in files for m in marks)]


def reviewers(files: list[str]) -> list[str]:
    return ["django-reviewer", *_pick(_REVIEWERS, files)]


def skills(files: list[str]) -> list[str]:
    return ["sa-increment", *_pick(_SKILLS, files)]


# Ревью по частям (T-25.3): каждый ревьюер шёл по всем вопросам и всему диффу — в M6c2b до 284 тыс.
# токенов контекста. Разделы закреплены; находку на стыке областей ловит `django-reviewer` — у него все.
_REVIEW_SECTIONS = {
    "database-reviewer": "В, З, К, Л",
    "security-reviewer": "А, Б, Ж, К, Л",
    "silent-failure-hunter": "Б, Г, К, Л",
    "a11y-architect": "Д, Е, И",
}


def review_sections(reviewer: str) -> str:
    return _REVIEW_SECTIONS.get(reviewer, "все разделы")


def checklist_letters() -> list[str]:
    return re.findall(r"^## (\S)\. ", CHECKLIST.read_text(encoding="utf-8"), re.M)


def checklist_size() -> int:
    numbers = re.findall(r"^(\d+)\. ", CHECKLIST.read_text(encoding="utf-8"), re.M)
    return max(int(n) for n in numbers)


def area_maps(root: pathlib.Path = ROOT) -> list[str]:
    """Карты областей (T-24): `docs/codemap-<область>.md`, без оглавления ядра."""
    docs = sorted((root / "docs").glob("codemap-*.md"))
    return [f"docs/{p.name}" for p in docs if p.name != "codemap-core.md"]


def maps_for(files: list[str], root: pathlib.Path = ROOT) -> list[str]:
    """Карты областей для файлов среза (T-30): на файл — одна карта, где он назван чаще всего.

    Исполнителю — свои карты, не все восемь: карта — 12–15 тыс. токенов, оплачиваемых на каждом шаге.
    Общий файл (`middleware.py`) назван во многих картах — берётся та, что о нём больше всего.
    """
    texts = {rel: (root / rel).read_text(encoding="utf-8") for rel in area_maps(root)}
    out: list[str] = []
    for f in files:
        counts = {rel: text.count(f"`{f}") for rel, text in texts.items()}
        best = max(counts, key=counts.get, default=None)
        if best and counts[best] and best not in out:
            out.append(best)
    return out


_HEAVY = (
    ("перенос данных", ("/migrations/", "/management/commands/", "_migration.py")),
    (
        "деньги",
        (
            "/fsm.py",
            "/transactions.py",
            "/status_effects.py",
            "/money_contract.py",
            "/folio.py",
            "/refunds.py",
            "/money.py",
            "/payment_methods.py",
            "/vat.py",
            "apps/finance/",
            "apps/billing/",
            "apps/inventory/services.py",
        ),
    ),
    ("права", ("/permissions.py", "/view_perms.py", "/perm_grants.py")),
)


#: T-39: исполнитель среза с деньгами, данными или правами и исполнитель среза «по образцу».
SENIOR, JUNIOR = "fable", "sonnet"


def heavy(files: list[str]) -> list[str]:
    """Виды риска среза (T-35): перенос данных, деньги, права — такой срез младшей модели не отдаётся.

    Замеры `docs/audit/ab-skills-models-2026-12-04.md`: на срезе «по образцу» младшая модель втрое дешевле
    при том же качестве; на переносе данных у неё HIGH в двух прогонах из четырёх, у старшей — ни одной.
    """
    return [
        kind
        for kind, marks in _HEAVY
        if any(m in f for f in files for m in marks if "/tests/" not in f)
    ]


_A11Y = (
    "Доступность — до кода (T-42: в сессии 21-1 четыре из пяти HIGH были про неё). {who} "
    "и закрой замками то, что применимо: контраст текста и подписей на цветном фоне ≥ 4,5:1 "
    "(белый текст — на тоне не светлее `-700`); цель нажатия ≥ 44 px на ширине 390; у текущего пункта "
    "набора ссылок или вкладок — `aria-current`; у кнопки-иконки и плитки-ссылки — подпись с именем "
    "объекта (`aria-label`), без дублей `title`; состояние («распродано», «выбрано») — не только цветом; "
    "фокус виден и не теряется после действия; без JS страница работает."
)


def _review_line(files: list[str]) -> str:
    return "; ".join(
        f"`{r}` — "
        + (
            "все разделы"
            if review_sections(r) == "все разделы"
            else f"разделы {review_sections(r)}"
        )
        for r in reviewers(files)
    )


def _label(stack: str) -> str:
    """«FB-33 стопка N» у стопки с номером, сам ID — у задачи (`SE-5a.1`, T-46.2)."""
    return f"FB-33 стопка {stack}" if stack.isdigit() else stack


def simple_brief(me, files, stack, plan_path, start, note) -> str:
    """T-45: одна сессия на `opus` сама ведёт срез — без исполнителей, один круг ревью.

    Сессия 21-3: 73 из 105 $ — координатор; правила словами (`--no-verify`, широкий pytest, потолок
    контекста) не срабатывали по 2–3 сессии — держат перехватчики, замки и CI. Здесь остаётся только то,
    что не проверяется кодом.
    """
    lines = [
        f"{_label(stack)}, срез {me.name}. Простой режим (T-45): эта сессия на `opus` сама пишет код — "
        "исполнителей не зовёт, агенты только на ревью. Сессия ведёт 2–3 среза подряд, затем передача и "
        "новая сессия; свой контекст дошёл до 200 тыс. — доведи шаг, передача, стоп.",
        "",
        f"Старт — с ветки стопки, не с `main`: `git fetch origin {start} && git merge --ff-only "
        f"FETCH_HEAD`.{note} Проверь: `uv run python scripts/plan_check.py {plan_path}` — «план в порядке». "
        "Не сходится — остановись и скажи мне.",
        "",
        f"Что читать. План `{plan_path}` — строку среза {me.name}, его замки первого коммита и разделы, на "
        "которые строка ссылается. Передача прошлой сессии — " + handoff_pointer() + ". Решения "
        "владельца сильнее текста плана.",
        "",
        READING,
        "",
        "Скиллы в начале: " + ", ".join(f"`{s}`" for s in skills(files)) + ".",
        "",
        "Файлы среза: " + ", ".join(f"`{f}`" for f in files) + ".",
        f"Прогноз эталонов: {me.goldens if me.goldens is not None else 'не задан — выясни `impact.py <файл>`'}"
        " (верхняя граница).",
        "",
        "Порядок. Вопросы владельцу — до кода, одной пачкой. Красные замки первым коммитом (strict xfail, где "
        "поведения нет) → код → `preflight.py --slice` до конца → пуш ветки среза → один круг ревью → правки "
        "одной пачкой (замок красным до правки) → CI ветки зелёный → свод в ветку стопки.",
        "",
        "Ревью — один круг ревью по диффу, чеклист `docs/review-checklist.md` по частям: "
        + _review_line(files)
        + '. Всех зови с `model: "opus"`; в задании ревьюеру — прогнать эталоны и тесты тронутого '
        "(`pytest apps/<приложение>/tests -k golden -n 0 --reuse-db -q`) и на каждый вопрос ответить «чисто» "
        "или находкой с file:line. HIGH и CRITICAL чинишь сама и перепроверяешь одним ревьюером; MEDIUM — "
        "чинишь; LOW — строкой в roadmap. Объявить находку ложной можно только после запуска.",
        "",
        "Держит код, а не текст: `--no-verify`, широкий pytest и потолок контекста агентов — перехватчик "
        "`agent-guard`; свод в `main` — перехватчик. Помни только:",
        f"- `PREFLIGHT_BASE=origin/{start}`; красный или недоигравший `--slice` — не пушить;",
        "- ID среза — в тему каждого коммита;",
        "- сторож красный — стоп и вопрос мне; `GUARD_DIGEST` пересчитываешь один раз при своде среза "
        "(`COORDINATOR_GUARD_OK=1`) после моего ответа;",
        "- идущий прогон CI не отменять (кроме ветки среза с более новым коммитом); документы — вместе с кодом.",
        "",
        f"Журнал. Строка на находку в `docs/skill-feedback.md`, шаг «{_label(stack)}».",
        "",
        "Конец сессии. Срез влит в ветку стопки, CI на её верхушке зелёный; в плане — колонка «Ветка»; в "
        "handoff — передача: ветка и верхний коммит, сделано, отложено, открытые находки, отступления и строка "
        "сравнения режимов на каждый срез — «режим · срез · $ · красных CI · HIGH / MEDIUM ревью · кругов "
        "правок»; закрытие стопки — заготовка `uv run python scripts/stack_report.py --stack "
        f"{stack} --branch {start}` (внутри — отчёт `agent-guard.py --report`), состав держит замок. В передачу — "
        "вывод `uv run python scripts/context_spend.py` целиком: на что ушёл контекст сессии (T-56). Напиши "
        "мне имя ветки. В `main` — только по моему «своди», охраняемые эталоны — только по моему «эталоны "
        "меняй»: перехватчики читают ленту (T-46).",
    ]
    if any(mark in f for f in files for mark in _UI_MARKS):
        lines[2:2] = [_A11Y.format(who="Выпиши"), ""]
    return "\n".join(lines)


def brief(
    plan_text: str, name: str, stack: str, plan_path: str, stack_branch: str, mode: str = "full"
) -> str:
    pc = _plan_check()
    slices = pc.parse(plan_text)
    by_name = {s.name: s for s in slices}
    if name not in by_name:
        return f"✗ среза «{name}» нет в таблице плана {plan_path}: " + ", ".join(by_name)
    me = by_name[name]
    files = [f.path for f in me.own]
    # Новая сессия стартует с ветки СТОПКИ: прошлая сессия влила в неё все свои срезы и правки ревью.
    # Ветка одного среза-предшественника не годится — в ней нет второго предшественника и передачи
    # (ошибка первой редакции этого скрипта на срезе M6b1b: он зависит от M6b1a и M6b2).
    start = stack_branch
    deps = [d for d in me.deps if d in by_name]
    note = (
        f" Срез зависит от {', '.join(deps)} — по передаче проверь, что они влиты в эту ветку."
        if deps
        else ""
    )
    if mode == "simple":
        # деньги, перенос данных, права и срез, который план отдал старшей модели, — полным режимом
        if not heavy(files) and not (me.model and me.model != JUNIOR):
            return simple_brief(me, files, stack, plan_path, start, note)
        return (
            f"Срез {name} — не для простого режима (T-45): деньги, перенос данных, права или модель старше "
            f"`{JUNIOR}` в плане. Веди его полным режимом — задание ниже.\n\n"
            + brief(plan_text, name, stack, plan_path, stack_branch)
        )
    wave = next((w for w in pc.waves(slices) if name in w), [name])
    together = [w for w in wave if w != name]
    n = checklist_size()
    lines = [
        f"{_label(stack)}, срез {name}. Одна сессия — один срез: сделай его и остановись.",
        "",
        f"Старт — с ветки стопки, не с `main`: `git fetch origin {start} && git merge --ff-only "
        f"FETCH_HEAD`.{note} Проверь: `uv run python scripts/plan_check.py {plan_path}` — «план в порядке». "
        "Не сходится — остановись и скажи мне.",
        "",
        f"Что читать. План `{plan_path}` — только строку среза {name} в таблице срезов, его замки "
        "первого коммита и разделы, на которые строка ссылается; целиком не читать. Передача прошлой "
        "сессии — " + handoff_pointer() + ". Решения владельца сильнее текста плана.",
        "",
        "Скиллы в начале: " + ", ".join(f"`{s}`" for s in skills(files)) + ".",
        "",
        "Файлы среза: " + ", ".join(f"`{f}`" for f in files) + ".",
        f"Прогноз эталонов: {me.goldens if me.goldens is not None else 'не задан — выясни grep-ом'}"
        " (перепроверь grep-ом во всех `golden_*`).",
        "",
        "Порядок. Красные замки первым коммитом (strict xfail, где поведения нет) → код → "
        "`preflight.py --slice` до конца → пуш ветки среза → ревью по диффу → правки одной пачкой.",
        "",
        "Ревью по диффу, чеклист `docs/review-checklist.md` — по частям: "
        + _review_line(files)
        + f" (всего вопросов {n}). Каждому в промпт: «пройди свои разделы по каждому вопросу, на каждый — "
        '"чисто" или находка с file:line». Отчёт с выборочным проходом не принимать. Большой дифф делить '
        "между ревьюерами по группам файлов. `database-reviewer` — до свода среза. Всех ревьюеров зови с "
        'явной старшей моделью — `model: "opus"` (или модель координатора, если она старше): младшая модель '
        "ревью не делает (T-31; в стопках до 19 ревью шли на младшей из-за frontmatter агентов).",
        "",
        "Напоминания (нарушались в прошлых сессиях):",
        f"- `PREFLIGHT_BASE=origin/{start}`; красный или недоигравший `--slice` — не пушить;",
        "- ID среза — в тему каждого коммита (иначе сверка плана его не засчитает);",
        "- сторож красный — стоп и вопрос мне, а не обход правила; отпечаток сторожа эталонов (`GUARD_DIGEST`) "
        "исполнитель не пересчитывает — коммит с ним отклоняет перехватчик, отметку `COORDINATOR_GUARD_OK=1` "
        "ставит только координатор после ответа владельца (T-40);",
        "- вопросы владельцу — до кода: исполнитель первым сообщением отдаёт список «не понял» по пунктам "
        "среза, координатор задаёт их владельцу одной пачкой, а не в конце сессии (T-40: в 20c — восемь "
        "вопросов в конце, два пункта не сделаны);",
        "- карта области (T-24, T-30): "
        + (
            "твои — " + ", ".join(f"`{m}`" for m in maps_for(files)) + "; "
            if maps_for(files)
            else "твоих файлов нет ни в одной; "
        )
        + "карта — справка, а не обязательное чтение (T-35: обязательное чтение стоило 13–50 % расхода и "
        "качества не подняло): сначала `impact.py` по своей функции — он сам выписывает ловушки карт про это "
        "имя; в карту (какая чья — `docs/reading-map.md` §2) — за разделом «Ловушки» и строками своих файлов "
        "(`grep -n '<файл>' <карта>`), «За минуту» — если область незнакомая; целиком не читать; переименовал "
        "названное в карте — правь карту в том же коммите (замок `test_area_maps.py`);",
        "- потолок контекста исполнителя держит перехватчик `agent-guard` (T-43): с 200 тыс. — предупреждение, "
        "с 250 тыс. агенту остаётся только git; скажи исполнителю заранее: к 200 тыс. — коммит, пуш и записка "
        "«сделано / осталось / где остановился»;",
        "- идущий прогон CI не отменять; исключение (владелец, 2026-12-07) — прогон ветки СРЕЗА, когда в ней "
        "уже лежит более новый коммит: его координатор может отменить; на ветке стопки и в `main` — нельзя; "
        "пуш одних документов отдельным прогоном не гонять — класть вместе с кодом;",
        "- прогноз эталонов в плане — верхняя граница (T-43): сверка краснеет только на «больше прогноза»;",
        "- обход перехватчиков (`--no-verify`) отклоняет перехватчик `agent-guard` (T-42); прогоны: "
        + EXECUTOR_RUNS
        + "; перехватчик упал — чинить причину или стоп и вопрос;",
        "- ревьюеру перехватчик разрешает pytest по каталогу (T-44): в задании ревьюеру напиши прогнать эталоны и "
        "тесты тронутого срезом (`pytest apps/<приложение>/tests -k golden -n 0 --reuse-db -q`) — в 21g HIGH в "
        "167 эталонах показал только CI; исполнителю правки: замок красным ДО правки, а объявить находку ревью "
        "ложной можно только после запуска (стенд или тест), не по чтению кода;",
        "- `.mo` собирает сам `preflight` (T-28); стенд после сохранения, отказа, подмены панели зовёт "
        "`standlib.focus_kept`;",
        "- потолок исполнителя — 150 шагов или 250 тыс. токенов контекста: дальше свежий исполнитель по "
        "короткой записке прежнего (сделано, осталось, где остановился); чтение растёт как квадрат шагов; "
        f"координатор — 200 шагов; исполнитель `{JUNIOR}` — только по контексту (T-40);",
        "- правка после паузы дольше 5 минут — свежим исполнителем с находкой, файлом и красным тестом;",
        "- файл вне строки среза — сначала `plan_check.py <план> --add <срез> <файл…>`;",
        "- кто пишет и кто читает поле или ключ — `scripts/codemap.py --field <поле>` (`--key <ключ>`), "
        "а не серия поисков;",
        "- перед правкой функции — `uv run python scripts/impact.py <файл>::<имя>` (T-33): кто зовёт, адреса, "
        "шаблоны, тесты с эталонами, ловушки карт про это имя; по шаблону — `impact.py <путь.html>`;",
        "- каждый шаг оплачивает весь контекст заново: независимые вызовы (чтения, поиски) — одним шагом;",
        '- статус CI — одной строкой: `gh api "repos/{owner}/{repo}/actions/workflows/ci.yml/runs?branch=<ветка>&per_page=1" '
        "--jq '.workflow_runs[]|\"\\(.head_sha[0:9]) \\(.status) \\(.conclusion)\"'`, или агент одной строкой;",
        "- источники (логи, эталоны, разделы плана, отчёты агентов) читает агент на младшей модели и "
        "возвращает выписку с file:line или число; суждения и ревью младшей модели не отдавать;",
        "- пуш — на границе среза, документы — со срезом.",
        "",
        "Журнал. Строка на находку в `docs/skill-feedback.md`, шаг «"
        f"{_label(stack)}»; «было, не сработало» — сразу замком, имя замка в строке.",
        "",
        "Конец сессии. Срез влит в ветку стопки, CI на её верхушке зелёный; в плане — колонка «Ветка»; "
        "в handoff — передача: ветка и верхний коммит, сделано, отложено, открытые находки, отступления, "
        "расход, красные и замещённые прогоны CI, таблица «агент · шагов · контекст в конце» (и у координатора). "
        "Закрытие стопки — не по памяти (T-46): `uv run python scripts/stack_report.py --stack "
        f"{stack} --branch {start}` печатает заготовку (красные прогоны CI, правки ревью по срезам против журнала, "
        "отчёт `agent-guard.py --report` по ролям — T-44); допиши расход и причины, вставь в передачу; состав "
        "держит замок `test_stack_report.py`. Свод в `main` и пересчёт `GUARD_DIGEST` перехватчики пропускают "
        "только после моего сообщения в ленте — «своди» и «эталоны меняй»; отметка в команде без него — отказ. "
        "Прогони `uv run python scripts/agent_steps.py docs/fb33-handoff-2026-11-24.md` и впиши в передачу, "
        "кто был выше потолка; таблицу `uv run python scripts/agent_reads.py` (чтений до первой правки, карта, "
        "модель — замер T-30) — туда же; `uv run python scripts/map_drift.py --base origin/main` — новые имена, которых "
        "нет в картах: допиши карту области в том же коммите (T-32). Напиши мне имя ветки. В `main` — только по моему «своди».",
    ]
    if any(mark in f for f in files for mark in _UI_MARKS):
        lines[2:2] = [_A11Y.format(who="В задании исполнителю перечисли"), ""]
    risk = heavy(files)
    # T-41: модель старше младшей в колонке «Модель» — решение плана, что срез не «по образцу»
    declared = bool(me.model) and me.model != JUNIOR
    full_review = (
        "Этому срезу — полное ревью: все ревьюеры из списка ниже, круги до чистого. В задании исполнителю перечисли краевые "
        "случаи (повторный запуск, отмена, сброс владельцем, переименование, переводы, битые данные одной "
        "записи, неопубликованное) — в замере это дало больше, чем карты и скиллы."
    )
    if risk:
        lines[2:2] = [
            f"Срез задевает: {', '.join(risk)} (T-35, замеры 2026-12-04). Исполнителя младшей модели не отдавать"
            + (
                f" — колонка «Модель» плана (`{me.model}`) здесь не действует"
                if me.model and me.model != SENIOR
                else ""
            )
            + f': агента-исполнителя зови с `model: "{SENIOR}"` (T-39: и когда координатор на `opus`). '
            + full_review,
            "",
        ]
    elif declared:
        lines[2:2] = [
            f"План отдал срез модели `{me.model}` (колонка «Модель», T-41): по файлам он не узнаётся как деньги, "
            "перенос данных или права, но план счёл его требующим суждения (ввод, данные, поведение сделки). "
            f'Исполнителя младшей модели не отдавать: агента-исполнителя зови с `model: "{me.model}"`. '
            + full_review,
            "",
        ]
    else:
        # T-39: срез без денег, данных и прав — младшей модели и при пустой колонке «Модель»
        model = me.model or JUNIOR
        lines[2:2] = [
            f"Исполнитель среза — `{model}` (T-29, T-39): срез механический, по образцу, "
            f'агента-исполнителя зови с `model: "{model}"`. План, ревью и суждения — на модели '
            "координатора. Правка требует выбора поведения или не сходится с образцом — стоп и вопрос "
            "координатору, а не догадка; в передаче — сколько правок ревью пришлось на этот срез. "
            "Этому срезу — один круг ревью (ревьюеры из списка ниже, старшая модель); повторный — только "
            "проверка правок HIGH и CRITICAL одним ревьюером. Правки HIGH и CRITICAL — старшей моделью; "
            f'правки MEDIUM и LOW — исполнителем `model: "{JUNIOR}"` с красным замком, LOW можно в отложенное '
            "(строка roadmap) — T-40. Потолок такого исполнителя — только по контексту (250 тыс.): шаги "
            f"`{JUNIOR}` дёшевы, счёт шагов ему не предел.",
            "",
        ]
    if together:
        lines.insert(
            2,
            f"Срез идёт в волне с {', '.join(together)} — волну ведёт одной сессией координатор: "
            "исполнитель на срез, своды и стыки — его.",
        )
        lines.insert(3, "")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="Текст запуска сессии по срезу (T-22.1)")
    ap.add_argument("plan")
    ap.add_argument("slice")
    ap.add_argument("--stack", required=True)
    ap.add_argument("--branch", required=True, help="ветка стопки")
    ap.add_argument(
        "--mode",
        choices=("full", "simple"),
        default="full",
        help="simple — одна сессия на opus сама пишет код, один круг ревью (T-45)",
    )
    args = ap.parse_args()
    text = pathlib.Path(args.plan).read_text(encoding="utf-8")
    out = brief(text, args.slice, args.stack, args.plan, args.branch, args.mode)
    print(out)
    return 1 if out.startswith("✗") else 0


if __name__ == "__main__":
    sys.exit(main())

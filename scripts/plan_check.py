"""Проверяемый план стопки (T-14.2 / T-14.3): таблицу срезов читает программа, а не только люди.

    uv run python scripts/plan_check.py docs/<план>.md              # ДО кода
    uv run python scripts/plan_check.py docs/<план>.md --verify --base <коммит P0>   # ПОСЛЕ кода

В плане — одна таблица (образец `docs/stack-plan-template.md`):

    | Срез | Зависит от | Свои файлы | Общие файлы | Эталоны | Ветка |

- «Свои файлы» — в бэктиках через запятую: `путь`, `путь:10-20,40-55` (строки — ориентир, что
  именно правится), `шаблон/_bw_*.html`, `+новый/файл.py` (файла ещё нет),
  `-старый/файл.py` (срез файл удаляет, T-37).
- «Общие файлы» — правит только координатор на верхушке (`static/css/app.css`, общие эталоны, `.po`).
- «Эталоны» — прогноз, верхняя граница (T-43): сколько файлов эталонов изменит срез (число; «?» — прогноза нет, это находка).
- «Ветка» — ветка или коммит среза (можно в бэктиках), нужна для `--verify`; база среза — ветки
  срезов из «Зависит от», без них — `--base` (T-14.3.1); явный диапазон `откуда..куда` тоже читается.

До кода (`check`): зависимости существуют и без циклов; срезы, которые могут идти параллельно, не
делят файл — даже разными строками (T-17: файл повторяется в срезах → срезы идут по очереди);
в одной волне не больше `MAX_PARALLEL` срезов; файл координатора не записан срезу; каждый названный файл существует —
иначе это «предпосылка без проверки по коду». После кода (`verify`): что срез тронул сверх заявленного
и сколько эталонов изменилось против прогноза. Свои тесты (`*/tests/test_*.py`) срез пишет без записи.
Замок — `apps/core/tests/test_plan_check.py`.

T-68: стопка одной веткой — `--verify --branch <ветка стопки>`: срез сверяется по коммитам `<ID>: …` в
диапазоне merge-base(`--base`, ветка)..верх, колонка «Ветка» не читается. Срез, сделанный в другой
стопке, помечается в колонке «Ветка» словами «сделан в <ID>» (`(сделан в 22g)`) — заметка, не находка.
Замок — `apps/core/tests/test_t68_context_ceiling.py`.
T-70: план, где срез правит `.po`, называет якорь своей стопки `fb33-stack-anchor-sNN` и замок
`test_fb33_sNN_p0` (пункт P0) — иначе находка. Замок — `apps/core/tests/test_plan_check.py`.
"""

import argparse
import dataclasses
import difflib
import fnmatch
import glob
import os
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
_EMPTY = ("", "—", "-")


@dataclasses.dataclass
class File:
    path: str
    ranges: list[tuple[int, int]]
    new: bool = False
    gone: bool = False  # T-37: `-путь` — срез файл удаляет

    def matches(self, path: str) -> bool:
        return fnmatch.fnmatch(path, self.path)


@dataclasses.dataclass
class Slice:
    name: str
    deps: list[str]
    own: list[File]
    shared: list[File]
    goldens: int | None
    branch: str
    own_text: str = ""  # ячейка как написана: текст без бэктиков — не «нет файлов», а ошибка записи
    model: str = ""  # T-29: исполнитель среза; пусто — модель координатора
    elsewhere: str = ""  # T-68: «сделан в 22g» в колонке «Ветка» — срез сделан в другой стопке


#: T-29: необязательная 7-я колонка «Модель» — механические срезы на младшей модели.
MODELS = ("sonnet", "haiku", "opus", "fable")
_HEAD = ["Срез", "Зависит от", "Свои файлы"]


_ELSEWHERE = re.compile(r"\(\s*сделан[оа]?\s+в\s+([A-Za-z]*\d+[\w.-]*)", re.IGNORECASE)


def done_elsewhere(cell: str) -> str:
    """T-68: ID среза другой стопки из пометки «(сделан в <ID>)» (в скобках) в колонке «Ветка», иначе пусто."""
    found = _ELSEWHERE.search(cell)
    return found.group(1) if found else ""


def elsewhere_note(s: "Slice") -> str:
    return f"{s.name}: сделан в {s.elsewhere} (другая стопка) — сверять нечего"


def _files(cell: str) -> list[File]:
    out = []
    for token in re.findall(r"`([^`]+)`", cell):
        new, gone = token.startswith("+"), token.startswith("-")
        path, _, tail = token.lstrip("+-").partition(":")
        ranges = [(int(a), int(b or a)) for a, b in re.findall(r"(\d+)(?:-(\d+))?", tail)]
        out.append(File(path.strip(), ranges, new, gone))
    return out


def parse(text: str) -> list[Slice]:
    """Первая таблица с шапкой «| Срез | Зависит от | Свои файлы | …» → срезы."""
    slices, width = [], 0
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not line.lstrip().startswith("|"):
            if width:
                break
            continue
        if cells[:3] == _HEAD:
            width = len(cells) if len(cells) in (6, 7) else 6
            continue
        if not width or len(cells) != width or set(cells[0]) <= {"-", ":"}:
            continue
        deps = [d.strip() for d in cells[1].split(",") if d.strip() not in _EMPTY]
        goldens = int(cells[4]) if cells[4].isdigit() else None
        model = cells[6].lower() if width == 7 and cells[6] not in _EMPTY else ""
        slices.append(
            Slice(
                cells[0],
                deps,
                _files(cells[2]),
                _files(cells[3]),
                goldens,
                cells[5],
                cells[2],
                model,
                done_elsewhere(cells[5]),
            )
        )
    return slices


def table_errors(text: str) -> list[str]:
    """Строки таблицы срезов, которые `parse` не смог прочитать: молча терять срез нельзя."""
    out, state, width = [], "before", 6  # before → inside → after
    for n, line in enumerate(text.splitlines(), 1):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        is_row = line.lstrip().startswith("|")
        if state == "before":
            if is_row and cells[:3] == _HEAD:
                state, width = "inside", len(cells)
                if width not in (6, 7):
                    out.append(
                        f"строка {n}: в шапке таблицы срезов {width} колонок — нужно 6 или 7 (+«Модель»)"
                    )
                    width = 6
            continue
        if state == "inside":
            if not is_row:
                state = "after"
            elif len(cells) != width and not set(cells[0]) <= {"-", ":"}:
                out.append(
                    f"строка {n} (срез «{cells[0]}»): {len(cells)} колонок вместо {width} — лишняя «|» в ячейке или пропущена колонка"
                )
            elif (
                width == 7
                and not set(cells[0]) <= {"-", ":"}
                and cells[6] not in _EMPTY
                and cells[6].lower() not in MODELS
            ):
                out.append(
                    f"строка {n} (срез «{cells[0]}»): модель «{cells[6]}» неизвестна — {', '.join(MODELS)} или пусто"
                )
            continue
        # после таблицы: строка, похожая на срез (6 колонок, в 3-й бэктики или прочерк), — разрыв
        if (
            is_row
            and len(cells) == width
            and cells[0] not in ("Срез",)
            and not set(cells[0]) <= {"-", ":"}
        ):
            if "`" in cells[2] or cells[1] in _EMPTY:
                out.append(
                    f"строка {n}: срез «{cells[0]}» после разрыва таблицы — пустая строка внутри таблицы теряет срезы"
                )
    return out


def _ancestors(slices: list[Slice]) -> dict[str, set[str]]:
    deps = {s.name: s.deps for s in slices}
    out: dict[str, set[str]] = {}

    def walk(name: str, seen: frozenset) -> set[str]:
        if name in out:
            return out[name]
        acc: set[str] = set()
        for d in deps.get(name, []):
            if d in seen:  # цикл — сообщит check()
                continue
            acc |= {d} | walk(d, seen | {name})
        out[name] = acc
        return acc

    for s in slices:
        walk(s.name, frozenset())
    return out


def _cycle(slices: list[Slice]) -> list[str]:
    deps = {s.name: s.deps for s in slices}
    state: dict[str, int] = {}

    def visit(node: str, path: list[str]) -> list[str]:
        if state.get(node) == 1:
            return path[path.index(node) :] + [node]
        if state.get(node) == 2 or node not in deps:
            return []
        state[node] = 1
        for nxt in deps[node]:
            found = visit(nxt, path + [node])
            if found:
                return found
        state[node] = 2
        return []

    for s in slices:
        found = visit(s.name, [])
        if found:
            return found
    return []


def _inside(directory: str, path: str) -> bool:
    return directory.endswith("/") and path.startswith(directory)


def _overlap(a: File, b: File) -> bool:
    if _inside(a.path, b.path) or _inside(b.path, a.path):
        return True  # каталог целиком и файл внутри него
    if not (a.matches(b.path) or b.matches(a.path)):
        return False
    # T-17: один файл — пересечение и при разных строках. Первый срез сдвигает строки, и
    # разделение «по номерам» перестаёт быть точным; номера строк в плане остаются как ориентир.
    return True


# Сколько срезов можно вести одновременно: исполнители — главная строка расхода (стопка 13 — ≈ 80 %).
MAX_PARALLEL = 3
# Срез шире — предупреждение, не расхождение (T-25.2): M6c2b был заявлен на 13 файлов, вырос до 41 и
# 4600 строк, исполнитель прошёл 401 шаг. Идущую стопку проверка ломать не должна.
MAX_SLICE_FILES = 8


def width_notes(slices: list[Slice]) -> list[str]:
    """Ещё не отданные срезы шире `MAX_SLICE_FILES` файлов: делить или вести по коммитам."""
    return [
        f"{s.name}: {len(s.own)} файлов в срезе — шире {MAX_SLICE_FILES}: раздели на последовательные срезы "
        "или распиши исполнителей по коммитам (потолок исполнителя — 150 шагов)"
        for s in slices
        if not s.branch and len(s.own) > MAX_SLICE_FILES
    ]


def on_disk(path: str) -> bool:
    return bool(glob.glob(str(ROOT / path)))


def check(slices: list[Slice], exists=on_disk) -> list[str]:
    """Что в плане не сходится ДО кода. Пустой список — срезы можно раздавать."""
    out = []
    names = [s.name for s in slices]
    if len(set(names)) != len(names):
        out.append("срез записан дважды")
    for s in slices:
        out += [
            f"{s.name}: зависит от «{d}», такого среза в плане нет"
            for d in s.deps
            if d not in names
        ]
    loop = _cycle(slices)
    if loop:
        out.append("цикл зависимостей: " + " → ".join(loop))
    up = _ancestors(slices)
    for i, a in enumerate(slices):
        for b in slices[i + 1 :]:
            if a.name in up.get(b.name, ()) or b.name in up.get(a.name, ()):
                continue  # идут по очереди — тот же файл не конфликт
            hits = sorted({fa.path for fa in a.own for fb in b.own if _overlap(fa, fb)})
            if hits:
                out.append(
                    f"{a.name} и {b.name} могут идти параллельно и делят {', '.join(hits)} — "
                    "вести по очереди (зависимость в «Зависит от») или отдать файл координатору"
                )
    reserved = [(f, s.name) for s in slices for f in s.shared]
    for s in slices:
        if not s.own:
            if s.own_text.strip() in _EMPTY:
                out.append(
                    f"{s.name}: не названо ни одного файла — пересечения и сверку проверить нечем"
                )
            else:
                out.append(
                    f"{s.name}: файлы записаны без бэктиков («{s.own_text[:40]}») — программа их не видит"
                )
        for f in {f.path: f for f in s.own}.values():  # файл с двумя диапазонами — одна строка
            if any(r.matches(f.path) or f.matches(r.path) for r, _ in reserved):
                out.append(
                    f"{s.name}: {f.path} — общий файл, его правит только координатор на верхушке"
                )
            # T-37: удаляемый файл (`-путь`) до кода обязан быть; срез сделан (ветка названа) — его уже нет
            if not f.new and not (f.gone and s.branch) and not exists(f.path):
                out.append(
                    f"{s.name}: {f.path} — такого файла нет (предпосылка без проверки по коду; новый файл — с «+»)"
                )
        if s.goldens is None:
            out.append(
                f"{s.name}: нет прогноза эталонов — число изменяемых файлов эталонов (0, если не задевает)"
            )
    if not loop:
        for n, wave in enumerate(waves(slices), 1):
            if len(wave) > MAX_PARALLEL:
                out.append(
                    f"волна {n}: {len(wave)} срезов одновременно ({', '.join(wave)}) — не больше "
                    f"{MAX_PARALLEL}: выстроить цепочкой через «Зависит от»"
                )
    return out


def _typo(path: str, root: pathlib.Path) -> str:
    """T-66: файла `path` нет — новый он или опечатка. Пусто — новый; иначе — текст находки.

    «+путь» — новый, как в строке плана. Без «+» новый — если каталог есть и похожего имени в нём нет
    (или имя продолжает соседа: `s23b` при `s23`); каталога нет, рядом почти то же имя, шаблон —
    опечатка (проверка существующих не слабеет).
    """
    if path.startswith("+"):
        return ""
    rel = path
    if any(c in rel for c in "*?["):
        return f"{rel} — такого файла нет: шаблон не совпал ни с одним (новый файл — с «+», без шаблона)"
    folder = (root / rel).parent
    if not folder.is_dir():
        return f"{rel} — такого файла нет (и каталога `{os.path.relpath(folder, root)}` нет)"
    name = pathlib.Path(rel).name
    close = difflib.get_close_matches(name, [c.name for c in folder.iterdir()], 1, 0.8)
    if close and not _grown_from(name, close[0]):
        return f"{rel} — такого файла нет; может, `{close[0]}`? (новый файл — с «+»)"
    return ""


def _grown_from(name: str, near: str) -> bool:
    """Новое имя рядом с похожим: `test_s23b.py` при `test_s23.py` — да; `fsmm.py` при `fsm.py` — нет.

    Новое — то, что продолжает основу соседа не повтором её последней буквы.
    """
    stem, base = pathlib.Path(name).stem, pathlib.Path(near).stem
    if not stem.startswith(base) or len(stem) == len(base):
        return False
    return stem[len(base)] != base[-1:]


def add_notes(paths: list[str], exists=on_disk, root: pathlib.Path = ROOT) -> list[str]:
    """T-66: предупреждения `--add` — новые файлы, которых пока нет (не находки)."""
    return [
        f"{p.lstrip('+')} — файла пока нет: впиши его в строку среза с «+»"
        for p in paths
        if not exists(p.lstrip("+")) and not _typo(p, root)
    ]


def would_add(
    slices: list[Slice], name: str, paths: list[str], exists=on_disk, root: pathlib.Path = ROOT
) -> list[str]:
    """Что сломает в плане пачка правок, если срез `name` получит ещё и `paths` (T-19).

    Стопка 15: ревью добавило срезу файл, который правил параллельный срез; таблицу не трогали,
    `check` заново не гоняли — правило T-17 обойдено молча. Пустой список — файлы можно отдавать
    (и вписать в строку среза); иначе — отдать правку срезу-владельцу файла или вести по очереди.
    """
    if name not in [s.name for s in slices]:
        return [f"{name}: такого среза в плане нет"]
    # T-66: «+путь» и путь, которого нет в существующем каталоге без похожего имени, — новый файл;
    # путь с опечаткой — находка с подсказкой
    typos = {p: why for p in paths if not exists(p.lstrip("+")) and (why := _typo(p, root))}
    plain = [p.lstrip("+") for p in paths]
    own = [f.path for s in slices if s.name == name for f in s.own]
    added = [File(p, [], new=not exists(p)) for p in dict.fromkeys(plain) if p not in own]
    added = [f for f in added if f.path not in [t.lstrip("+") for t in typos]]
    before = set(check(slices, exists))
    grown = [dataclasses.replace(s, own=s.own + added) if s.name == name else s for s in slices]
    # Расхождение, которое в плане уже записано, для этих файлов — всё равно расхождение.
    return [f"{name}: {why}" for why in typos.values()] + [
        found
        for found in check(grown, exists)
        if found not in before or (name in found and any(p in found for p in plain))
    ]


# Инвентарь до плана (T-21): ловушка — строка «| Л<N> | что | file:line | проверено/вывод |».
_TRAP = re.compile(r"^\|\s*(Л\d+)\s*\|([^|\n]*)\|([^|\n]*)\|", re.M)
_CODE_REF = re.compile(r"[\w./-]+\.\w+:\d+")


def recon_traps(text: str) -> list[str]:
    return [m.group(1) for m in _TRAP.finditer(text)]


def recon_errors(text: str) -> list[str]:
    """Инвентарь, по которому нечего сверять, — находка, а не «ловушек нет»."""
    rows = list(_TRAP.finditer(text))
    if not rows:
        return [
            "в инвентаре ни одной ловушки («| Л<N> | что | file:line | проверено |») — сверять нечего"
        ]
    return [
        f"{m.group(1)}: нет file:line — ловушка без места в коде (предпосылка без проверки)"
        for m in rows
        if not _CODE_REF.search(m.group(3))
    ]


def traps_unanswered(recon: str, plan: str) -> list[str]:
    """Ловушки инвентаря, на которые в плане нет ответа (номер ловушки в плане не назван).

    Стопка 17: план без инвентаря прошёл ревью четырёх агентов и пропустил то, что второй прогон
    нашёл разведкой, — полное `save()` поверх нового поля, оживающий сброс, шторм задач при переносе.
    """
    return [
        f"{m.group(1)} «{m.group(2).strip()[:70]}» — в плане нет ответа на ловушку инвентаря"
        for m in _TRAP.finditer(recon)
        if not re.search(rf"(?<![\wЛ]){m.group(1)}(?!\d)", plan)
    ]


def waves(slices: list[Slice]) -> list[list[str]]:
    """Волны: срезы одной волны можно вести параллельно, следующая ждёт предыдущую."""
    done: set[str] = set()
    left = list(slices)
    out = []
    while left:
        wave = [s for s in left if all(d in done for d in s.deps)]
        if (
            not wave
        ):  # цикл или неизвестная зависимость — остаток одной волной, причину даёт check()
            wave = left
        out.append([s.name for s in wave])
        done |= {s.name for s in wave}
        left = [s for s in left if s.name not in done]
    return out


def _own_test(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return "/tests/" in path and name.startswith("test_") and name.endswith(".py")


def _catalog(path: str) -> bool:
    """Каталог переводов: `.po` и `.mo` в worktree среза коммитит координатор — срезу не в счёт (T-37)."""
    return fnmatch.fnmatch(path, "locale/*/LC_MESSAGES/django.[pm]o")


#: T-40: ✅ у своих пунктов срез ставит по правилу владельца («не краснеет — ✅ в roadmap») — не «вне плана».
LEDGER = "docs/roadmap-next-sprints.md"
#: журнал находок: строку на находку срез кладёт в коммит правки (правило цикла) — не «общий файл» (T-46.4)
JOURNAL = "docs/skill-feedback.md"
#: документы закрытия сессии (передача, хронология, каталог, строка «Сейчас») обязательны по циклу и
#: уходят в коммит с ID последнего среза в теме — срезу не в счёт (T-46.5, стопка 23, сессия 23-1)
CLOSING = ("CLAUDE.md", "docs/build-log.md", "docs/task-catalog.md")


def _closing(path: str) -> bool:
    return path in CLOSING or fnmatch.fnmatch(path, "docs/*handoff*.md")


def _is_golden(path: str) -> bool:
    return "golden" in path.split("/")[-2:][0] or "/golden" in path


def plan_path(plan: str) -> str:
    """Путь плана от корня репозитория, как его пишет git (для `verify`)."""
    path = pathlib.Path(plan).resolve()
    return str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else ""


def verify(
    slices: list[Slice],
    touched: dict[str, list[str]],
    plan: str = "",
    notes: list[str] | None = None,
    one_branch: bool = False,
) -> list[str]:
    """Что срез тронул сверх заявленного и где прогноз эталонов не сошёлся (ПОСЛЕ кода).

    Сам план (`plan`) срез правит по `--add` — дописывает файлы в свою строку (T-19.2); вписать план
    в строки параллельных срезов нельзя — это «делят файл» у `check`. Поэтому файл плана не в счёт."""
    out = []
    notes = [] if notes is None else notes
    reserved = [f for s in slices for f in s.shared]

    def prepared_for(s: Slice, f: str) -> str:
        """Срез той же ветки, который этот файл СОЗДАЁТ (`+файл` в его строке), или пусто (T-50).

        Срезы одной ветки идут друг за другом, и заготовка следующего (стенд, замок) попадает в коммит
        с темой предыдущего. Файл уже чей-то: дописать его в план нельзя (`--add` — «делят файл»),
        вернуть — тоже. Правка СУЩЕСТВУЮЩЕГО чужого файла и файл среза другой ветки — по-прежнему находка.
        """
        ref = branch_ref(s.branch)
        for o in slices:
            same = one_branch or (ref and branch_ref(o.branch) == ref)
            if o is s or not same:
                continue
            if any(x.new and x.matches(f) for x in o.own):
                return o.name
        return ""

    for s in slices:
        files = touched.get(s.name)
        if files is None:
            continue
        if not files:
            # Пустая разница — не «всё по плану»: ветка равна базе или уже влита, сверять нечего.
            out.append(f"{s.name}: ветка не отличается от базы — сверка не выполнена")
            continue
        if s.goldens is None:
            out.append(f"{s.name}: нет прогноза эталонов — сверить число изменённых не с чем")
        goldens = [f for f in files if _is_golden(f)]
        for f in files:
            if (
                f in goldens
                or _own_test(f)
                or _catalog(f)
                or _closing(f)
                or f in (plan, LEDGER, JOURNAL)
            ):
                continue
            if any(r.matches(f) for r in reserved) and not any(o.matches(f) for o in s.shared):
                out.append(f"{s.name}: тронул общий файл {f} — его правит только координатор")
            elif not any(o.matches(f) for o in s.own + s.shared):
                owner = prepared_for(s, f)
                if owner:
                    notes.append(
                        f"{s.name}: тронул {f} — новый файл среза {owner} той же ветки "
                        "(заготовка, не находка)"
                    )
                    continue
                out.append(f"{s.name}: тронул {f} вне плана — дописать в план или вернуть")
        # T-43: прогноз — верхняя граница (его считают grep-ом с запасом); находка — только «больше»
        if s.goldens is not None and len(goldens) > s.goldens:
            out.append(
                f"{s.name}: изменено файлов эталонов {len(goldens)}, прогноз {s.goldens} — "
                "больше прогноза: сверить список изменившихся случаев с ожидаемым"
            )
    return out


def _ref_exists(ref: str, root: pathlib.Path = ROOT) -> bool:
    cmd = ["git", "rev-parse", "--verify", "--quiet", ref + "^{commit}"]
    return subprocess.run(cmd, cwd=root, capture_output=True).returncode == 0


def _resolve(ref: str, exists) -> str:
    """Имя ветки как в плане; локальной нет, а `origin/<имя>` есть — берём её (T-19: в плане ветки
    пишут без `origin/`, из чужого клона сверка и закрытие стопки их не читали)."""
    if exists(ref) or not exists("origin/" + ref):
        return ref
    return "origin/" + ref


#: FB-33 30b (§7.1 п. 13): объявление ветки стопки в §0 плана — «Одна ветка стопки `claude/…`» (26–29)
#: и «**Одна ветка стопки** `claude/…`» (30); только пункт списка в начале строки, не упоминание в тексте
_STACK_BRANCH = re.compile(
    r"^[ \t]*[-*][ \t]+\**Одна ветка стопки\**[ \t]+`([A-Za-z0-9_][A-Za-z0-9_./-]*)`", re.M
)


def stack_branch(text: str) -> str | None:
    """Ветка стопки, объявленная планом (одна ветка на стопку, T-68); нет объявления — None."""
    found = _STACK_BRANCH.search(text)
    return found.group(1) if found else None


def branch_ref(cell: str) -> str:
    """Колонка «Ветка»: имя ветки или коммит; обратные кавычки снимаем (T-14.3.1)."""
    # T-37: «ветка → ветка стопки» — ветка среза слева от стрелки (стопка 18 так писала, сверка не читала)
    own = re.split(r"\s*(?:→|->)\s*", cell.strip(), maxsplit=1)[0].strip()
    # T-54: пояснение после значения («`a..b` (ветка среза `…`)», «claude/x (влит)») — не часть ссылки:
    # берём первое значение в обратных кавычках, без них — первое слово.
    quoted = re.search(r"`([^`]+)`", own)
    if quoted:
        return quoted.group(1).strip()
    return own.split()[0].rstrip(",;") if own else ""


def log_args(base: str, ref: str, dep_refs: list[str], exists=_ref_exists) -> list[str]:
    """Что сверять (T-14.3.1): коммиты ветки среза, которых нет ни в `--base`, ни в ветках срезов,
    от которых он зависит. Стопка 18 шла цепочкой (M6a1 → M6a2 → волна): сверка с одним P0
    приписывала поздним срезам файлы ранних. Явный диапазон `откуда..куда` — как раньше."""
    if ".." in ref:
        start, _, end = ref.partition("..")
        return [_resolve(end.lstrip("."), exists), "--not", _resolve(start, exists)]
    return [_resolve(ref, exists), "--not", base, *(_resolve(d, exists) for d in dep_refs)]


def names_slice(subject: str, name: str) -> bool:
    """Тема коммита называет срез словом: `M6b1` не засчитывается срезу `M6b1a` и наоборот."""
    return re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", subject) is not None


def credited(subject: str, names: list[str]) -> list[str]:
    """Каким срезам засчитать коммит. Срез, названный в теме ДО первого двоеточия, — владелец; ID
    после двоеточия — пояснение («23v: … в замке P0», «23r2: … снята сверка 23y»), не приписка
    (T-59: стопка 23 так получила «вне плана» у P0 и 23y). До двоеточия срезов нет — вся тема."""
    head = subject.partition(":")[0]
    owners = [n for n in names if names_slice(head, n)]
    return owners or [n for n in names if names_slice(subject, n)]


def owners(subject: str, names: list[str]) -> list[str]:
    """T-68: срезы, названные в теме ДО первого двоеточия. На одной ветке стопки коммиты координатора
    («24-B: правки ревью … 24e …») идут вперемешку со срезами — упоминание после двоеточия не приписка."""
    head = subject.partition(":")[0]
    return [n for n in names if names_slice(head, n)]


def _commits(args: list[str], root: pathlib.Path = ROOT) -> list[tuple[str, str, list[str]]]:
    """(sha7, тема, файлы) коммитов ветки среза. `--first-parent`: коммиты, пришедшие слиянием
    (зависимость вторым родителем), — не срезу."""
    cmd = [
        "git",
        "log",
        "--no-merges",
        "--first-parent",
        "--name-only",
        "--format=%x00%h %s",
        *args,
    ]
    out = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=True).stdout
    commits = []
    for chunk in out.split("\0")[1:]:
        head, *files = chunk.splitlines()
        sha, _, subject = head.partition(" ")
        commits.append((sha, subject, [f for f in files if f]))
    return commits


def _same_commit(a: str, b: str, root: pathlib.Path) -> bool:
    cmd = ["git", "rev-parse", a + "^{commit}", b + "^{commit}"]
    out = subprocess.run(cmd, cwd=root, capture_output=True, text=True)
    revs = out.stdout.split()
    return out.returncode == 0 and len(revs) == 2 and revs[0] == revs[1]


def _in_base(ref: str, base: str, root: pathlib.Path) -> bool:
    done = subprocess.run(
        ["git", "merge-base", "--is-ancestor", ref, base], cwd=root, capture_output=True
    )
    return done.returncode == 0


def _restored(goldens: set[str], first: str, end: str, root: pathlib.Path) -> set[str]:
    """Эталоны, которые срез менял и вернул обратно (T-40: A1b стопки 20 — 25 «изменённых» при итоге 0).

    Сравниваем состояние до первого коммита среза с верхом его ветки; сбой git — ничего не снимаем."""
    if not goldens:
        return set()
    done = subprocess.run(
        ["git", "diff", "--name-only", first + "^", end, "--", *sorted(goldens)],
        cwd=root,
        capture_output=True,
        text=True,
    )
    return set() if done.returncode else goldens - set(done.stdout.split("\n"))


# T-52: у стопки в одной ветке «не засчитано» — почти все её коммиты (40–50 на срез, около 6 КБ на запуск).
UNCOUNTED_SHOWN = 5


def uncounted_note(name: str, shas: list[str]) -> str:
    """Строка «не засчитано срезу»: счёт и первые коммиты; остаток — числом (весь список — `git log`)."""
    n = len(shas)
    word = "коммит" if n % 10 == 1 and n % 100 != 11 else "коммита"
    word = "коммитов" if not 1 <= n % 10 <= 4 or 11 <= n % 100 <= 14 else word
    shown = ", ".join(shas[:UNCOUNTED_SHOWN])
    rest = f", … ещё {n - UNCOUNTED_SHOWN}" if n > UNCOUNTED_SHOWN else ""
    return f"{name}: не засчитано срезу: {n} {word} ({shown}{rest}) — в теме нет ID среза"


def touched_by_slice(
    slices: list[Slice], base: str, root: pathlib.Path = ROOT, notes: list[str] | None = None
) -> tuple[dict[str, list[str]], list[str]]:
    """(срез → тронутые файлы, расхождения). База среза — ветки срезов из «Зависит от» (все) и
    `base`. Срезу засчитываются только коммиты, чья тема называет его ID словом: ветку стопки
    перематывают в ветку среза (стопка 18, M6c1), и коммиты координатора — не срезу; они уходят в
    `notes` строкой «не засчитано срезу». Ветка, которую git не читает, — находка «не проверено»."""
    branches = {s.name: branch_ref(s.branch) for s in slices}
    exists = lambda ref: _ref_exists(ref, root)  # noqa: E731
    notes = [] if notes is None else notes
    touched: dict[str, list[str]] = {}
    problems: list[str] = []
    for s in slices:
        ref = branches[s.name]
        if s.elsewhere:
            notes.append(elsewhere_note(s))
            continue
        if not ref:
            continue
        if ".." not in ref and _same_commit(_resolve(ref, exists), base, root):
            notes.append(f"{s.name}: совпадает с базой — сверять нечего")
            continue
        # T-46.4: зависимость на ТОЙ ЖЕ ветке (срезы задачи идут друг за другом в одной ветке) не
        # вычитается — иначе у среза не остаётся коммитов; срезы различает ID в теме коммита.
        deps = [branches[d] for d in s.deps if branches.get(d) and branches[d] != ref]
        if not s.deps and ".." not in ref and _in_base(_resolve(ref, exists), base, root):
            # срез без зависимостей (план, P0), сведённый в базу до кода: сверять нечего
            notes.append(f"{s.name}: уже в базе — сверять нечего")
            continue
        try:
            commits = _commits(log_args(base, ref, deps, exists), root)
        except subprocess.CalledProcessError as err:
            why = (err.stderr or "").strip().splitlines()[-1:] or ["git log не выполнился"]
            problems.append(
                f"{s.name}: ветка «{ref}» не читается ({why[0][:90]}) — сверка не выполнена; "
                "подтянуть: git fetch origin 'refs/heads/claude/*:refs/remotes/origin/claude/*'"
            )
            continue
        names = [x.name for x in slices]
        own = [c for c in commits if s.name in credited(c[1], names)]
        other = [c[0] for c in commits if s.name not in credited(c[1], names)]
        files = {f for c in own for f in c[2]}
        if own:  # `git log` отдаёт новые первыми: последний в списке — первый коммит среза
            end = log_args(base, ref, deps, exists)[0]
            files -= _restored({f for f in files if _is_golden(f)}, own[-1][0], end, root)
        touched[s.name] = sorted(files)
        if other:
            notes.append(uncounted_note(s.name, list(reversed(other))))
    return touched, problems


def touched_by_stack(
    slices: list[Slice],
    branch: str,
    base: str,
    root: pathlib.Path = ROOT,
    notes: list[str] | None = None,
) -> tuple[dict[str, list[str]], list[str]]:
    """T-68: одна ветка на стопку. Коммиты merge-base(`base`, ветка)..ветка; срезу — коммиты, чья тема
    называет его ID до двоеточия (`owners`; правки ревью «24-B: … 24e» срезу не засчитываются и сверку
    «сверх плана» не проходят); колонка «Ветка» не читается. Эталоны, возвращённые срезом, — по
    последнему коммиту среза, а не по верху стопки. Срез без своих коммитов — находка
    (не «ветка не отличается от базы», как у сверки по веткам срезов: стопка 24, 24e и 24h)."""
    notes = [] if notes is None else notes
    exists = lambda ref: _ref_exists(ref, root)  # noqa: E731
    end = _resolve(branch, exists)
    fork = subprocess.run(
        ["git", "merge-base", base, end], cwd=root, capture_output=True, text=True
    )
    if fork.returncode:
        why = (fork.stderr or "").strip().splitlines()[-1:] or ["merge-base не выполнился"]
        return {}, [f"ветка стопки «{branch}» не читается ({why[0][:90]}) — сверка не выполнена"]
    tip = subprocess.run(
        ["git", "rev-parse", end + "^{commit}"], cwd=root, capture_output=True, text=True
    )
    if tip.stdout.strip() == fork.stdout.strip():
        return {}, [
            f"ветка стопки «{branch}» уже в базе «{base}» — сверять нечего; "
            "укажи `--base <P0>` (коммит до первого коммита стопки)"
        ]
    try:
        commits = _commits([end, "--not", fork.stdout.strip()], root)
    except subprocess.CalledProcessError as err:
        why = (err.stderr or "").strip().splitlines()[-1:] or ["git log не выполнился"]
        return {}, [f"ветка стопки «{branch}» не читается ({why[0][:90]}) — сверка не выполнена"]
    names = [s.name for s in slices]
    touched: dict[str, list[str]] = {}
    problems: list[str] = []
    for s in slices:
        if s.elsewhere:
            notes.append(elsewhere_note(s))
            continue
        own = [c for c in commits if s.name in owners(c[1], names)]
        if not own:
            problems.append(
                f"{s.name}: на ветке стопки нет коммитов «{s.name}: …» — сверка не выполнена; "
                "сделан в другой стопке — пометить в колонке «Ветка»: (сделан в <ID>)"
            )
            continue
        files = {f for c in own for f in c[2]}
        files -= _restored({f for f in files if _is_golden(f)}, own[-1][0], own[0][0], root)
        touched[s.name] = sorted(files)
    other = [c[0] for c in commits if not owners(c[1], names)]
    if other:
        notes.append(uncounted_note("ветка стопки", list(reversed(other))))
    return touched, problems


#: T-70: якорь `.po` своей стопки и его замок (`sa-i18n`; 3 красных CI стопки 25 — правка `.po` красила чужой замок).
#: Номер — цифрами: `sNN` из шаблона не якорь (ревью T-70 MEDIUM-1)
_PO_ANCHOR = re.compile(r"fb33-stack-anchor-s(\d+)")
_PO_LOCK = re.compile(r"test_fb33_s(\d+)_p0")
#: FB-33 32f: JSON прямо в `locale/` (база долга переводов) — не каталог `.po`; прочее под `locale/` — строго
_LOCALE_JSON = re.compile(r"locale/[^/]+\.json")
_STACK_IN_NAME = re.compile(r"stack(\d+)-plan")


def stack_number(plan: str) -> int | None:
    """Номер стопки из имени плана (`fb33-stack26-plan-….md`); нет — None."""
    m = _STACK_IN_NAME.search(pathlib.Path(plan).name)
    return int(m.group(1)) if m else None


def po_anchor_errors(text: str, slices: list[Slice], stack: int | None = None) -> list[str]:
    """План, где срез правит `.po` или `locale/` (свои или общие файлы; кроме `_LOCALE_JSON`), называет якорь
    `fb33-stack-anchor-sNN` и замок `test_fb33_sNN_p0` ОДНОЙ стопки — своей, если номер известен из имени
    плана (ревью T-70 MEDIUM-2: якорь соседа «не трогать» — не пункт P0). Ставятся первым коммитом P0."""
    po = any(
        f.path.endswith(".po")
        or (f.path.startswith("locale/") and not _LOCALE_JSON.fullmatch(f.path))
        for s in slices
        for f in s.own + s.shared
    )
    if not po:
        return []
    both = {int(n) for n in _PO_ANCHOR.findall(text)} & {int(n) for n in _PO_LOCK.findall(text)}
    if both if stack is None else stack in both:
        return []
    own = f"s{stack}" if stack is not None else "sNN"
    return [
        f"план правит `.po`, но не называет якорь своей стопки: пункт P0 — `fb33-stack-anchor-{own}` в конце "
        f"пяти `.po` и замок `test_fb33_{own}_p0` первым коммитом (T-70; иначе строки ложатся в чужой блок)"
    ]


def main() -> int:
    ap = argparse.ArgumentParser(description="Проверяемый план стопки (T-14.2 / T-14.3)")
    ap.add_argument("plan")
    ap.add_argument("--verify", action="store_true", help="сверить факт с планом (после кода)")
    ap.add_argument("--base", default="origin/main", help="коммит P0 или база стопки для --verify")
    ap.add_argument(
        "--branch",
        default="",
        help="T-68: ветка стопки — сверять срезы по коммитам `<ID>: …` на ней (одна ветка на стопку)",
    )
    ap.add_argument(
        "--recon", metavar="ИНВЕНТАРЬ", help="план отвечает на каждую ловушку инвентаря"
    )
    ap.add_argument(
        "--add",
        nargs="+",
        metavar="СРЕЗ_ФАЙЛ",
        help="срез и файлы пачки правок: можно ли отдать их этому срезу, не ломая план",
    )
    args = ap.parse_args()
    text = pathlib.Path(args.plan).read_text(encoding="utf-8")
    slices = parse(text)
    broken = table_errors(text)
    if not slices:
        print(
            "✗ в плане нет таблицы «| Срез | Зависит от | Свои файлы | Общие файлы | Эталоны | Ветка |»"
        )
        return 1
    if args.add:
        name, paths = args.add[0], args.add[1:]
        clash = would_add(slices, name, paths)
        for note in add_notes(paths):
            print("⚠ " + note)
        for p in clash:
            print("✗ " + p)
        print(
            "правку отдать срезу-владельцу файла или вести после него"
            if clash
            else f"{name}: {', '.join(paths)} — можно отдавать; впиши файлы в строку среза в плане"
        )
        return 1 if clash else 0
    found = broken + check(slices) + po_anchor_errors(text, slices, stack_number(args.plan))
    if args.recon:
        recon = pathlib.Path(args.recon).read_text(encoding="utf-8")
        found += recon_errors(recon) + traps_unanswered(recon, text)
    for n, wave in enumerate(waves(slices), 1):
        print(f"волна {n}: " + ", ".join(wave))
    if args.verify:
        notes: list[str] = []
        if args.branch:
            skipped = []
            touched, unreadable = touched_by_stack(slices, args.branch, args.base, notes=notes)
        else:
            skipped = [s.name for s in slices if not s.branch and not s.elsewhere]
            touched, unreadable = touched_by_slice(slices, args.base, notes=notes)
        found += unreadable + verify(
            slices, touched, plan_path(args.plan), notes=notes, one_branch=bool(args.branch)
        )
        for note in dict.fromkeys(notes):
            print("· " + note)
        if skipped:
            # Срез без ветки сверить нечем — это не «чисто», а «не проверено».
            found.append("нет ветки для сверки (не проверено): " + ", ".join(skipped))
    found = list(dict.fromkeys(found))  # T-59: одна находка — одной строкой
    for note in width_notes(slices):
        print("⚠ " + note)
    for p in found:
        print("✗ " + p)
    if not found:
        print(f"план в порядке: {len(slices)} срезов")
    else:
        print(
            "каждое расхождение после кода — строка в docs/skill-feedback.md (класс «предпосылка-без-grep»)"
        )
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())

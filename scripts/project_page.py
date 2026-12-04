#!/usr/bin/env python
"""Данные страницы-карты проекта для владельца (T-34): области, связи, где работа, находки, расход.

    uv run python scripts/project_page.py                 # JSON в stdout
    uv run python scripts/project_page.py --html <файл>   # страница: шаблон + данные

Всё считается из репозитория в момент запуска: области — из карт `docs/codemap-<область>.md` (файл
принадлежит карте, где назван чаще всего), связи — из импортов (`codemap.build_index`), работа — из
git за последние 30 дней, находки — строки `docs/skill-feedback.md`, называющие файл области, расход и
доля переделок — таблица `docs/dev-stats-history.md`, очередь стопок — `docs/fb33-map.md`.
Страница не хранит выводов — перезапуск даёт свежую. Замок — `apps/core/tests/test_project_page.py`.
"""

from __future__ import annotations

import argparse
import collections
import datetime
import json
import pathlib
import re
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import codemap  # noqa: E402

ROOT = codemap.ROOT
TEMPLATE = pathlib.Path(__file__).with_name("project_page_template.html")
DAYS = 30
_FILE = re.compile(r"`([\w./-]+\.(?:py|html|js))")
_TITLES = {
    "cabinet": "Кабинет",
    "deals-money": "Сделки и деньги",
    "i18n": "Переводы",
    "inventory": "Склад",
    "object-structure": "Структура объекта",
    "page-editor": "Редактор страниц",
    "portal": "Портал",
    "storefront": "Витрина",
}


def owners(maps: dict[str, str]) -> dict[str, str]:
    """файл → область: карта, где файл назван чаще всего (при равенстве — первая по имени)."""
    counts: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for area, text in maps.items():
        for path in _FILE.findall(text):
            counts[path][area] += 1
    return {
        path: min(c, key=lambda a: (-c[a], a))
        for path, c in counts.items()
        if not codemap._is_test(path)
    }


def links(index: dict, owner: dict[str, str]) -> dict[tuple[str, str], int]:
    """(область, область) → число импортов между их файлами, без направления."""
    out: collections.Counter = collections.Counter()
    for src, deps in index.items():
        a = owner.get(src)
        if src in codemap._META or not a:
            continue
        for dep in deps:
            b = owner.get(dep)
            if b and b != a:
                out[tuple(sorted((a, b)))] += 1
    return dict(out)


def stats_rows(text: str) -> list[dict]:
    """Строки таблицы статистики стопок FB-33: коммиты, доля ревью, расход."""
    out = []
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        match = re.search(r"стопк\w* (\d+(?:–\d+)?)", cells[1]) if len(cells) > 10 else None
        if not match or not cells[2].isdigit():
            continue
        cost = re.match(r"[\d.]+", cells[10].replace(",", "."))
        out.append(
            {
                "stack": match.group(1),
                "date": cells[0],
                "commits": int(cells[2]),
                "review": int(cells[3]) if cells[3].isdigit() else None,
                "after_merge": int(cells[8]) if cells[8].isdigit() else None,
                "red_ci": int(cells[9]) if cells[9].isdigit() else None,
                "cost": float(cost.group()) if cost else None,
            }
        )
    return out


def queue(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 5 and cells[0].isdigit() and cells[1] in ("в main", "дальше", "идёт"):
            out.append({"stack": cells[0], "status": cells[1], "what": cells[4][:160]})
    return out


def _git(root: pathlib.Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True).stdout


def _loc(root: pathlib.Path, path: str) -> int:
    try:
        return sum(1 for _ in (root / path).open(encoding="utf-8", errors="ignore"))
    except OSError:
        return 0


def _traps(text: str) -> int:
    inside, n = False, 0
    for line in text.splitlines():
        if line.startswith("## "):
            inside = "Ловушки" in line
        elif inside and re.match(r"\s*(?:\d+\.|-)\s", line):
            n += 1
    return n


def collect(root: pathlib.Path = ROOT) -> dict:
    maps = {
        p.name[len("codemap-") : -3]: p.read_text(encoding="utf-8")
        for p in sorted((root / "docs").glob("codemap-*.md"))
        if p.name != "codemap-core.md"
    }
    owner = {p: a for p, a in owners(maps).items() if (root / p).is_file()}
    index = codemap.build_index(root)

    changed: collections.Counter = collections.Counter()
    log = _git(root, "log", f"--since={DAYS} days ago", "--name-only", "--pretty=format:@")
    for block in log.split("@"):
        for path in {ln for ln in block.splitlines() if ln}:
            changed[path] += 1

    journal = [
        ln
        for ln in (root / "docs" / "skill-feedback.md").read_text(encoding="utf-8").splitlines()
        if re.match(r"\| 20\d\d-", ln)
    ]
    areas = []
    for area, text in maps.items():
        files = sorted(p for p, a in owner.items() if a == area)
        stems = {f"`{p.rsplit('/', 1)[-1]}" for p in files}
        hits = [ln for ln in journal if any(s in ln for s in stems)]
        when = collections.Counter(ln.split("|")[3].strip() for ln in hits)
        top = sorted(files, key=lambda p: -changed[p])[:5]
        areas.append(
            {
                "id": area,
                "title": _TITLES.get(area, area),
                "map": f"docs/codemap-{area}.md",
                "files": len(files),
                "loc": sum(_loc(root, p) for p in files),
                "commits": sum(changed[p] for p in files),
                "findings": len(hits),
                "after_merge": when.get("после мержа", 0),
                "traps": _traps(text),
                "top": [{"path": p, "commits": changed[p]} for p in top if changed[p]],
            }
        )

    apps: dict[str, dict] = {}
    for path in index:
        if path in codemap._META or not path.startswith("apps/") or codemap._is_test(path):
            continue
        app = path.split("/")[1]
        row = apps.setdefault(
            app, {"app": app, "files": 0, "mapped": 0, "untested": 0, "loc": 0, "commits": 0}
        )
        row["files"] += 1
        row["mapped"] += path in owner
        # файл, который не импортирует ни один тест (T-36); пустые `__init__` и миграции не считаем
        plain = "/migrations/" not in path and not path.endswith("__init__.py")
        row["untested"] += plain and not codemap.importers(index, path, tests=True)
        row["loc"] += _loc(root, path)
        row["commits"] += changed[path]

    stats = (root / "docs" / "dev-stats-history.md").read_text(encoding="utf-8")
    return {
        "generated": datetime.date.today().isoformat(),
        "commit": _git(root, "rev-parse", "--short=9", "HEAD").strip(),
        "days": DAYS,
        "areas": areas,
        "links": [{"a": a, "b": b, "n": n} for (a, b), n in sorted(links(index, owner).items())],
        "apps": sorted(apps.values(), key=lambda r: -r["commits"]),
        "stacks": stats_rows(stats),
        "queue": queue((root / "docs" / "fb33-map.md").read_text(encoding="utf-8")),
        "journal": len(journal),
    }


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Данные страницы-карты проекта (T-34)")
    ap.add_argument("--html", help="куда записать страницу (шаблон + данные)")
    args = ap.parse_args(argv)
    data = json.dumps(collect(), ensure_ascii=False)
    if not args.html:
        print(data)
        return 0
    page = TEMPLATE.read_text(encoding="utf-8").replace("/*DATA*/null", data.replace("</", "<\\/"))
    pathlib.Path(args.html).write_text(page, encoding="utf-8")
    print(f"страница: {args.html}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

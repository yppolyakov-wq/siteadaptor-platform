#!/usr/bin/env python
"""Оглавление приложения из кода (T-36): файлы, публичные имена и кто их зовёт, адреса, тесты.

    uv run python scripts/app_index.py <приложение>      # например: promotions

Строится в момент запроса и покрывает любой файл приложения — в отличие от рукописных карт областей
(`docs/codemap-<область>.md`), которые говорят о ловушках и решениях, а не о составе. По имени дальше —
`scripts/impact.py <файл>::<имя>`. Замок — `apps/core/tests/test_app_index.py`.
"""

from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import codemap  # noqa: E402
import impact  # noqa: E402

ROOT = codemap.ROOT
_NAMES = 6


def _mine(app: str, path: str) -> bool:
    return (
        path.startswith(f"apps/{app}/")
        and not codemap._is_test(path)
        and "/migrations/" not in path
        and not path.endswith("__init__.py")
    )


def rows(app: str, sources: dict[str, str], tests: dict[str, list[str]]) -> list[dict]:
    """Строка на файл приложения: публичные имена (имя, файлов снаружи, обращений), адреса, число тестов."""
    out = []
    urls = {p: s for p, s in sources.items() if p.endswith("urls.py") or "/urls_" in p}
    for path in sorted(p for p in sources if _mine(app, p)):
        names = impact.hot(path, sources)
        routes = sorted(
            {
                r
                for src in urls.values()
                for name, _, _ in names
                for r, _ in impact.routes(src, name)
            }
        )
        out.append(
            {
                "path": path,
                "loc": sources[path].count("\n") + 1,
                "names": names,
                "routes": routes,
                "tests": len(tests.get(path, ())),
            }
        )
    return out


def report(root: pathlib.Path, app: str) -> str:
    index = codemap.build_index(root)
    sources = impact._all_python(root, index)
    if not any(_mine(app, p) for p in sources):
        apps = sorted({p.split("/")[1] for p in sources if p.startswith("apps/")})
        return f"✗ приложения «{app}» нет: " + ", ".join(apps) + "\n"
    tests = {p: sorted(codemap._tests_of(root, index, p)[0]) for p in sources if _mine(app, p)}
    table = rows(app, sources, tests)
    bare = [r["path"] for r in table if not r["tests"] and r["names"]]
    lines = [
        f"# apps/{app} — оглавление из кода",
        "",
        f"Файлов {len(table)}, строк {sum(r['loc'] for r in table)}, без тестов {len(bare)}. "
        "Имя: файлов снаружи / обращений снаружи. Дальше — `scripts/impact.py <файл>::<имя>`.",
        "",
    ]
    for r in table:
        head = f"- `{r['path']}` — {r['loc']} стр., тестов {r['tests']}"
        if not r["tests"] and r["names"]:
            head += " ⚠ без тестов"
        lines.append(head)
        shown = [f"`{n}` {f}/{u}" for n, f, u in r["names"][:_NAMES]]
        if shown:
            extra = f", … ещё {len(r['names']) - _NAMES}" if len(r["names"]) > _NAMES else ""
            lines.append("  - имена: " + ", ".join(shown) + extra)
        if r["routes"]:
            lines.append("  - адреса: " + ", ".join(f"`{x}`" for x in r["routes"][:_NAMES]))
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    out = report(ROOT, argv[0])
    print(out, end="")
    return 1 if out.startswith("✗") else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

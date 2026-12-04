#!/usr/bin/env python
"""Что заденет правка (T-33): по функции, классу или файлу — кого она касается.

    uv run python scripts/impact.py apps/core/object_structure.py::page   # имя в файле
    uv run python scripts/impact.py apps/core/object_structure.py         # файл: какие имена востребованы
    uv run python scripts/impact.py templates/storefront/product.html     # шаблон: кто рисует и включает

Справка `codemap.py` (T-15) отвечает на уровне файла — кто импортирует. Правят функцию, и вопрос
исполнителя — «кого я сломаю». Ответ по имени: кто зовёт (файл, строка, функция вокруг), какой адрес
ведёт на вьюху и где этот адрес называют, какие шаблоны она рисует, какие тесты называют имя и у каких
есть эталоны, что про имя записано в «Ловушках» карт областей и в журнале находок. Всё считается из
кода в момент запроса — не хранится и не устаревает.

Чего не видит: совпадение идёт по имени, не по типу — одноимённый метод другого класса попадёт в
список; `getattr`, сигналы, задачи Celery по имени, `reverse()` с собранным именем — не видны.
Замок — `apps/core/tests/test_impact.py`.
"""

from __future__ import annotations

import ast
import functools
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import codemap  # noqa: E402

ROOT = codemap.ROOT
_URL_CALLS = ("path", "re_path", "url")
_LONG_NAME = 8  # короче — слово слишком общее, чтобы искать его по всем тестам
_LIMIT = 40


def _dotted(path: str) -> str:
    dotted = path[:-3].replace("/", ".")
    return dotted[: -len(".__init__")] if dotted.endswith(".__init__") else dotted


def _bindings(tree: ast.AST, path: str, home: str, name: str) -> tuple[set[str], set[str]]:
    """Под какими локальными именами файл видит `name` из модуля `home` и сам модуль."""
    target = _dotted(home)
    names: set[str] = set()
    modules: set[str] = {target}
    package = _dotted(path).split(".")
    package = package if path.endswith("__init__.py") else package[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.asname for a in node.names if a.name == target and a.asname}
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join([*base, *([node.module] if node.module else [])])
            for a in node.names:
                if module == target and a.name == name:
                    names.add(a.asname or a.name)
                elif f"{module}.{a.name}" == target:
                    modules.add(a.asname or a.name)
    return names, modules


class _Uses(ast.NodeVisitor):
    def __init__(self, name: str, names: set[str], modules: set[str], any_attr: bool):
        self.name, self.names, self.modules, self.any_attr = name, names, modules, any_attr
        self.stack: list[str] = []
        self.found: set[tuple[int, str]] = set()

    def _scope(self, node):
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scope

    def _hit(self, node):
        self.found.add((node.lineno, ".".join(self.stack)))

    def visit_Name(self, node):
        if node.id in self.names and isinstance(node.ctx, ast.Load):
            self._hit(node)

    def visit_Attribute(self, node):
        if node.attr == self.name and (self.any_attr or ast.unparse(node.value) in self.modules):
            self._hit(node)
        self.generic_visit(node)


@functools.cache
def _parse(src: str) -> ast.AST | None:
    try:
        return ast.parse(src)
    except SyntaxError:
        return None


def _top_level(tree: ast.AST | None, name: str) -> bool:
    for node in tree.body if tree else ():
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name == name:
                return True
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == name for t in targets):
                return True
    return False


def callers(name: str, home: str, sources: dict[str, str]) -> list[tuple[str, int, str]]:
    """(файл, строка, функция вокруг) каждого обращения к имени `name` из файла `home`.

    Считается только имя, привязанное к этому модулю: `from home import name`, `home.name`, в самом
    файле — чтение имени. Одноимённая локальная переменная в чужом файле — не обращение. Имя не
    верхнего уровня (метод) ищется как атрибут у любого объекта: точнее без типов не узнать.
    """
    method = not _top_level(_parse(sources.get(home, "")), name)
    stem = home.rsplit("/", 2)[-2] if home.endswith("__init__.py") else home.rsplit("/", 1)[-1][:-3]
    out = []
    for path, src in sorted(sources.items()):
        # имени в тексте нет, или (для имени верхнего уровня) чужой файл не называет наш модуль —
        # привязки быть не может, разбирать файл незачем (T-36: оглавление приложения)
        if name not in src or (path != home and not method and stem not in src):
            continue
        tree = _parse(src)
        if tree is None:
            continue
        names, modules = _bindings(tree, path, home, name)
        if path == home and not method:
            names.add(name)
        visitor = _Uses(name, names, modules, any_attr=method)
        visitor.visit(tree)
        out += [(path, line, scope) for line, scope in sorted(visitor.found)]
    return out


def _node(tree: ast.AST, name: str):
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    return next((n for n in ast.walk(tree) if isinstance(n, kinds) and n.name == name), None)


def renders(src: str, name: str) -> list[str]:
    """Шаблоны, названные строкой внутри функции или класса `name`."""
    tree = _parse(src)
    node = _node(tree, name) if tree else None
    if node is None:
        return []
    return sorted(
        {
            n.value
            for n in ast.walk(node)
            if isinstance(n, ast.Constant)
            and isinstance(n.value, str)
            and n.value.endswith(".html")
        }
    )


def _view_name(node: ast.AST) -> str:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr == "as_view":
            return _view_name(node.func.value)
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def routes(src: str, name: str) -> list[tuple[str, str]]:
    """(адрес, имя маршрута) строк `path(...)`, ведущих на вьюху `name`."""
    tree = _parse(src)
    out = []
    for call in ast.walk(tree) if tree else ():
        if not (isinstance(call, ast.Call) and _view_name(call.func) in _URL_CALLS):
            continue
        if len(call.args) < 2 or _view_name(call.args[1]) != name:
            continue
        route = call.args[0].value if isinstance(call.args[0], ast.Constant) else "?"
        url_name = next(
            (
                k.value.value
                for k in call.keywords
                if k.arg == "name" and isinstance(k.value, ast.Constant)
            ),
            "",
        )
        out.append((str(route), str(url_name)))
    return out


def traps(map_text: str, needles: tuple[str, ...]) -> list[str]:
    """Строки раздела «Ловушки» карты области, где названо одно из слов."""
    words = [re.compile(rf"(?<![\w.]){re.escape(n)}(?!\w)") for n in needles if n]
    out, inside = [], False
    for line in map_text.splitlines():
        if line.startswith("## "):
            inside = "Ловушки" in line
        elif inside and any(w.search(line) for w in words):
            out.append(line.strip())
    return out


def template_users(tpl: str, templates: dict[str, str], sources: dict[str, str]) -> list[str]:
    """Кто рисует шаблон (Python называет его строкой) и кто включает или расширяет (шаблоны)."""
    tag = re.compile(r"\{%\s*(?:include|extends)\s+[\"']" + re.escape(tpl) + r"[\"']")
    quoted = (f"'{tpl}'", f'"{tpl}"')
    users = [p for p, text in templates.items() if tag.search(text)]
    users += [p for p, src in sources.items() if any(q in src for q in quoted)]
    return sorted(users)


def hot(path: str, sources: dict[str, str]) -> list[tuple[str, int, int]]:
    """(имя, файлов снаружи, обращений снаружи) публичных имён файла — самые востребованные первыми."""
    tree = _parse(sources.get(path, ""))
    names = []
    for node in tree.body if tree else ():
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(node.name)
        elif isinstance(node, ast.Assign):
            names += [t.id for t in node.targets if isinstance(t, ast.Name)]
    outside = {p: s for p, s in sources.items() if p != path}
    rows = []
    for name in names:
        if name.startswith("_"):
            continue
        uses = callers(name, path, {**outside, path: sources.get(path, "")})
        uses = [u for u in uses if u[0] != path]
        rows.append((name, len({p for p, _, _ in uses}), len(uses)))
    return sorted(rows, key=lambda r: (-r[1], -r[2], names.index(r[0])))


def _read(root: pathlib.Path, paths) -> dict[str, str]:
    out = {}
    for p in paths:
        try:
            out[p] = (root / p).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return out


def _cut(rows: list[str]) -> list[str]:
    extra = [f"- … ещё {len(rows) - _LIMIT}"] if len(rows) > _LIMIT else []
    return rows[:_LIMIT] + extra


def _all_templates(root: pathlib.Path) -> dict[str, str]:
    files = [p.relative_to(root).as_posix() for p in (root / "templates").rglob("*.html")]
    files += [p.relative_to(root).as_posix() for p in root.glob("apps/*/templates/**/*.html")]
    return _read(root, sorted(files))


def _all_python(root: pathlib.Path, index: dict) -> dict[str, str]:
    return _read(root, sorted(p for p in index if p not in codemap._META))


def _map_notes(root: pathlib.Path, needles: tuple[str, ...]) -> list[str]:
    out = []
    for doc in sorted((root / "docs").glob("codemap-*.md")):
        for line in traps(doc.read_text(encoding="utf-8"), needles):
            out.append(f"- {doc.name}: {line[:260]}")
    return out


def _template_report(root: pathlib.Path, path: str, index: dict) -> str:
    tpl = path.split("templates/", 1)[-1]
    sources = _all_python(root, index)
    users = template_users(tpl, _all_templates(root), sources)
    lines = [f"# {path}", f"\n## Кто рисует, включает или расширяет `{tpl}` — {len(users)}"]
    lines += _cut([f"- {u}" for u in users]) or ["- никто не называет шаблон целой строкой"]
    views = [u for u in users if u.endswith(".py") and not codemap._is_test(u)]
    for view in views[:6]:
        tree = _parse(sources[view])
        owners = sorted(
            {
                n.name
                for n in (tree.body if tree else ())
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and tpl in renders(sources[view], n.name)
            }
        )
        if owners:
            lines.append(f"  {view}: " + ", ".join(owners) + " — дальше `impact.py <файл>::<имя>`")
    notes = _map_notes(root, (tpl, tpl.rsplit("/", 1)[-1]))
    lines.append(f"\n## Ловушки карт про этот шаблон — {len(notes)}")
    lines += notes
    lines.append(
        "\nНе видно: шаблон, имя которого собирается в коде (f-строка, словарь «вид → шаблон»)."
    )
    return "\n".join(lines) + "\n"


def report(root: pathlib.Path, target: str, index: dict | None = None) -> str:
    if target.endswith(".html") and (root / target).is_file():
        return _template_report(root, target, index or codemap.build_index(root))
    found = codemap.resolve(root, target)
    if not found:
        return (
            f"«{target}» не найден: нужен путь (apps/core/fsm.py), путь::имя или шаблон (.html)\n"
        )
    path, name = found
    index = index or codemap.build_index(root)
    who = codemap.importers(index, path)
    sources = _read(root, [path, *who])
    if not name:
        rows = hot(path, sources)
        lines = [
            f"# {path}",
            f"\n## Публичные имена по востребованности — {len(rows)} (файлов снаружи / обращений)",
        ]
        lines += _cut([f"- `{n}` — {files} / {uses}" for n, files, uses in rows])
        lines.append(f"\nПо имени: `uv run python scripts/impact.py {path}::<имя>`")
        return "\n".join(lines) + "\n"

    uses = callers(name, path, sources)
    method = not _top_level(_parse(sources.get(path, "")), name)
    files = sorted({p for p, _, _ in uses})
    lines = [f"# {path} :: {name}"]
    if _node(_parse(sources.get(path, "")) or ast.Module(body=[], type_ignores=[]), name) is None:
        if not re.search(rf"^{re.escape(name)}\b", sources.get(path, ""), re.M):
            lines.append(f"⚠️ `{name}` не определён в {path} — совпадения ниже могут быть чужими")
    lines.append(f"\n## Кто зовёт — {len(uses)} обращений в {len(files)} файлах")
    if method:
        lines.append(
            "Имя не верхнего уровня (метод): совпадение по имени атрибута, возможны чужие."
        )
    lines += _cut(
        [f"- {p}:{line}" + (f" — в `{scope}`" if scope else "") for p, line, scope in uses]
    )

    url_files = sorted(p for p in index if p not in codemap._META and "/urls" in f"/{p}")
    found_routes = [
        (f, route, url_name)
        for f, src in _read(root, url_files).items()
        for route, url_name in routes(src, name)
    ]
    if found_routes:
        lines.append(f"\n## Адреса — {len(found_routes)}")
        for f, route, url_name in found_routes:
            # закрывающая кавычка после имени ловит и `'catalog:product-list'` (с пространством имён)
            where = [
                hit
                for quote in ("'", '"')
                for hit in codemap._grep(root, f"{url_name}{quote}", "templates", "apps", "static")
                if url_name and hit != f
            ]
            named = f", имя `{url_name}` называют {len(set(where))} файлов" if url_name else ""
            lines.append(f"- `{route}` ({f}){named}")

    drawn = renders(sources.get(path, ""), name)
    if drawn:
        lines.append(f"\n## Рисует шаблоны — {len(drawn)}")
        lines += [f"- {t}" for t in drawn]
    if "/templatetags/" in path:
        tag = re.compile(r"(?:\{%\s*|\|)" + re.escape(name) + r"\b")
        users = sorted(p for p, text in _all_templates(root).items() if tag.search(text))
        lines.append(f"\n## Шаблоны с тегом или фильтром `{name}` — {len(users)}")
        lines += _cut([f"- {u}" for u in users])

    word = re.compile(rf"\b{re.escape(name)}\b")
    tests = set(codemap.importers(index, path, tests=True))
    if len(name) >= _LONG_NAME:
        tests |= set(codemap._grep(root, name, "apps/*/tests/*.py", word=True))
    tests = sorted(t for t, src in _read(root, sorted(tests)).items() if word.search(src))
    goldens = [t for t in tests if codemap._has_goldens(root, t)]
    lines.append(f"\n## Тесты — {len(tests)} называют имя, из них с эталонами {len(goldens)}")
    lines += _cut([f"- {t}" + (" (эталоны)" if t in goldens else "") for t in tests])

    notes = _map_notes(root, (name,))
    lines.append(f"\n## Ловушки карт про `{name}` — {len(notes)}")
    lines += notes
    journal = (root / "docs" / "skill-feedback.md").read_text(encoding="utf-8").splitlines()
    found = [ln.strip()[:230] for ln in journal if f"`{name}`" in ln or f"`{name}(" in ln]
    lines.append(f"\n## Находки журнала, где имя названо в кавычках кода — {len(found)}")
    lines += [f"- {s}" for s in found[-4:]]
    lines.append(
        "\nНе видно: совпадение по имени, не по типу (одноимённый метод другого класса попадёт в список); "
        "getattr; сигналы и задачи Celery по имени; reverse() с собранным именем."
    )
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0].startswith("-"):
        print(__doc__)
        return 1
    print(report(ROOT, argv[0]), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""FB-30.16 / FB-31: шаблон страницы каталога → блоки страницы.

Решение владельца (2026-11-15): настройки привязаны к ТИПАМ блоков (баннер, категории, товары,
сеты), а не к шаблону страницы. Прежний код шаблона (`catalog_page_style`,
`category_page_style`) — это готовый набор блоков. Модуль чистый (без БД и запросов):

* `from_code(code)` — набор частей прежнего шаблона;
* `legacy_code(parts)` — обратно в код (витрина и CSS ключуются кодом `data-cat-layout`, поэтому
  разметка остаётся байт-в-байт);
* `rows_for(parts)` / `from_rows(rows)` — те же части строками схемы страницы (как блоки
  главной: `categories`, `combos`, маркер ★ `main` с полями вида);
* `effective(cfg, host, code=…)` — сохранённые строки страницы сильнее кода; нет строк — вывод
  из кода (старые конфиги читаются на лету, миграции нет).

Карта кодов — `docs/fb30-16-catalog-parts-plan-2026-11-15.md` §1.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from apps.tenants.siteconfig import CATALOG_CATEGORY_AUTO as CATEGORY_AUTO
from apps.tenants.siteconfig import CATALOG_CATEGORY_VIEWS as CATEGORY_VIEWS

#: «Darstellung» блока товаров (★), которую раньше задавал шаблон.
PRODUCT_VIEWS = ("schaufenster", "magazin", "mosaik", "preisliste")
HEAD_VIEWS = ("titelbild",)
HEAD_OFF = "aus"
SETS_PLACES = ("below", "above")
#: R5b: строки шапки и сетов (как «Kategorien» — без id, с видом в `style`)
HEAD_KEY = "page_head"
SETS_KEY = "combos"


@dataclass(frozen=True)
class Parts:
    head: str = ""  # "" — без шапки страницы, "titelbild" — фото и описание
    categories: str = ""  # "" — как обычно (плитки/чипы), иначе CATEGORY_VIEWS
    sets: str = "below"  # сеты под товарами или над ними
    products: str = ""  # "" — сетка, иначе PRODUCT_VIEWS
    grid: str = ""  # подсказка плотности LAY-5 (действует, только если сетку не трогали)
    focus: bool = False  # полка «Im Fokus» (Wegweiser)


STANDARD = Parts()

#: Прежний код → части. Шапку «фото и описание» несли четыре кода (kopfbild, sets,
#: schaufenster, magazin — общий флаг шапки, план §1).
_FROM_CODE: dict[str, Parts] = {
    "": STANDARD,
    "kopfbild": Parts(head="titelbild"),
    "sets": Parts(head="titelbild", sets="above"),
    "schaufenster": Parts(head="titelbild", products="schaufenster"),
    "magazin": Parts(head="titelbild", products="magazin", grid="cols2"),
    "regale": Parts(categories="regale"),
    "tabs": Parts(categories="tabs"),
    "navigator": Parts(categories="side"),
    "kompakt": Parts(categories="index", grid="cols6"),
    "wegweiser": Parts(categories="wegweiser", focus=True),
    "mosaik": Parts(products="mosaik", grid="cols4"),
    "preisliste": Parts(products="preisliste", grid="preisliste"),
}
_TO_CODE = {parts: code for code, parts in _FROM_CODE.items()}


def from_code(code) -> Parts:
    """Части прежнего шаблона; неизвестный код — обычный вид (как `compositions.resolve`)."""
    return _FROM_CODE.get(code if isinstance(code, str) else "", STANDARD)


def legacy_code(parts: Parts) -> str:
    """Код шаблона для набора частей. Сочетание, которого прежде не было, — ближайший код
    по главной оси (товары → категории → шапка/сеты), чтобы CSS-каскад нашёл правило."""
    if parts in _TO_CODE:
        return _TO_CODE[parts]
    for probe in (
        Parts(products=parts.products, grid=_FROM_CODE.get(parts.products, STANDARD).grid),
        from_code(_code_of_category(parts.categories)),
    ):
        if probe != STANDARD and probe in _TO_CODE:
            return _TO_CODE[probe]
    if parts.sets == "above":
        return "sets"
    return "kopfbild" if parts.head else ""


def _code_of_category(view: str) -> str:
    return {"side": "navigator", "index": "kompakt"}.get(view, view)


def rows_for(parts: Parts) -> list[dict]:
    """Части строками схемы страницы в порядке витрины: шапка → категории → (сеты над) →
    ★ товары → (сеты под). Шапка — строка «Banner · Fotos der Seite» (`page_head`)."""
    rows: list[dict] = [{"key": HEAD_KEY, "style": parts.head or HEAD_OFF}]
    rows.append({"key": "categories", **({"style": parts.categories} if parts.categories else {})})
    if parts.sets == "above":
        rows.append({"key": SETS_KEY, "style": "above"})
    marker = {"key": "main"}
    if parts.products:
        marker["style"] = parts.products
    if parts.focus:
        marker["focus"] = True
    if parts.grid:
        marker["grid"] = parts.grid
    rows.append(marker)
    if parts.sets == "below":
        rows.append({"key": SETS_KEY, "style": "below"})
    return rows


def from_rows(rows) -> Parts:
    """Части из строк схемы страницы (мусор отбрасывается)."""
    from apps.tenants.siteconfig import MAIN_MARKER_GRIDS

    rows = [r for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)]
    parts = STANDARD
    for row in rows:
        if row.get("enabled") is False and row.get("key") != "main":
            continue  # скрытая строка вида не задаёт
        key = row.get("key")
        if key == HEAD_KEY and row.get("style") in (*HEAD_VIEWS, HEAD_OFF):
            parts = replace(parts, head="" if row["style"] == HEAD_OFF else row["style"])
        elif key == "categories" and row.get("style") in CATEGORY_VIEWS:
            parts = replace(parts, categories=row["style"])
        elif key == "categories" and row.get("style") == CATEGORY_AUTO:
            parts = replace(parts, categories="")
        elif key == SETS_KEY and row.get("style") in SETS_PLACES:
            parts = replace(parts, sets=row["style"])
        elif key == "main":
            parts = replace(
                parts,
                products=row.get("style") if row.get("style") in PRODUCT_VIEWS else "",
                grid=row.get("grid") if row.get("grid") in MAIN_MARKER_GRIDS else "",
                focus=row.get("focus") is True,
            )
    return parts


def has_parts(rows) -> bool:
    """Записаны ли части явно: вид «Kategorien» или поля вида у ★. Голая строка «Kategorien»
    вида не задаёт — тогда действует прежний код (ревью P0/R1)."""
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        if row.get("key") == "categories" and row.get("enabled") is not False:
            if row.get("style") in (*CATEGORY_VIEWS, CATEGORY_AUTO):
                return True
        if row.get("key") == "main" and len(row) > 1:
            return True
        if row.get("enabled") is not False and (
            (row.get("key") == HEAD_KEY and row.get("style") in (*HEAD_VIEWS, HEAD_OFF))
            or (row.get("key") == SETS_KEY and row.get("style") in SETS_PLACES)
        ):
            return True
    return False


def effective(cfg, host: str, *, code: str = "") -> Parts:
    """Части страницы: прежний код, поверх — оси, заданные сохранёнными строками хоста
    (вид «Kategorien» — строкой, вид товаров/сетка/«Im Fokus» — полями ★). Остальные оси
    (шапка, сеты) остаются из кода — его по-прежнему пишут Студия и готовые дизайны."""
    base = from_code(code)
    rows = ((cfg or {}).get("page_blocks") or {}).get(host) or []
    if not has_parts(rows):
        return base
    stored = from_rows(rows)
    marker = next(
        (r for r in rows if isinstance(r, dict) and r.get("key") == "main" and len(r) > 1), None
    )
    parts = base
    cat_row = next((r for r in rows if isinstance(r, dict) and r.get("key") == "categories"), None)
    if cat_row and cat_row.get("enabled") is not False:
        if cat_row.get("style") in (*CATEGORY_VIEWS, CATEGORY_AUTO):
            parts = replace(parts, categories=stored.categories)
    for key, axis in ((HEAD_KEY, "head"), (SETS_KEY, "sets")):
        row = next((r for r in rows if isinstance(r, dict) and r.get("key") == key), None)
        if row and row.get("enabled") is not False and row.get("style"):
            parts = replace(parts, **{axis: getattr(stored, axis)})
    if marker is not None:
        if "style" in marker or "grid" in marker:
            parts = replace(parts, products=stored.products, grid=stored.grid)
        if "focus" in marker:
            parts = replace(parts, focus=stored.focus)
    return parts


def category_host(cfg, category, own_page=None) -> str:
    """Хост строк страницы категории (правило витрины R5): своя схема `catalog:<slug>`, если в
    ней записаны оси, иначе «Alle Kategorien» (`category`). FB-33 M6b1b: у категории со своей
    структурой (`own_page.state == "own"`) строки копии лежат под общим хостом вида в конфиге
    страницы (`detail_parts.page_config`); у наследующей старый хост не читается."""
    from apps.core import object_structure
    from apps.tenants import siteconfig

    if own_page is not None and own_page.state == object_structure.STATE_OWN:
        return own_page.shared_host
    if own_page is not None and own_page.state == object_structure.STATE_INHERIT:
        return "category"
    own = siteconfig.category_host(category.slug)
    rows = ((cfg or {}).get("page_blocks") or {}).get(own) or []
    return own if has_parts(rows) else "category"


def category_parts(cfg, category, own_page=None) -> Parts:
    """FB-31.7 B1b-2: части страницы категории, как их видит посетитель — свой код категории
    (или «Alle Kategorien» из `site_defaults`), поверх — строки её хоста. Единый читатель для
    самой страницы и для табов родителя (раньше табы смотрели только код — ревью B1b-2).
    FB-33 M6b1b: `own_page` — эффективная страница категории (§6.1); свой код шаблона —
    только у не тронутой (`object_structure.page_style`, Р3-A11)."""
    from apps.catalog.category_styles import page_style
    from apps.core import object_structure

    default = (((cfg or {}).get("site_defaults") or {}).get("category_page_style")) or ""
    if own_page is not None and own_page.state != object_structure.STATE_LEGACY:
        code = page_style(None, default)
    else:
        code = page_style(category, default)
    return effective(cfg, category_host(cfg, category, own_page), code=code)


# ───────── FB-31.7 B1b: шаблон → строки (писатель на оси) ─────────


def write_rows(rows, parts: Parts, *, root: bool = False) -> list[dict]:
    """Строки хоста каталога, которые БЕЗ кода дают `parts`: каждая ось записана явно (шапка,
    «Kategorien», сеты, поля ★), свои блоки и их порядок не трогаются. Недостающая строка
    встаёт на место витрины: шапка — первой, «Kategorien» и сеты «над» — перед ★, сеты «под»
    — сразу после ★; ★ без маркера — перед первым своим блоком (все блоки остаются под
    списком, как было).

    `root` — корень каталога: у кода `sets` там шапки не было (`public_views`: «у корня
    „Sets“ шапки нет», если шапку не включили строкой), поэтому шапка, пришедшая из кода,
    пишется выключенной — вид тот же. Вид товаров пишется явно и «обычный» (`raster`), чтобы
    строки перекрывали старый ключ, пока он не снят."""
    from apps.tenants.siteconfig import is_main_marker

    out = [dict(r) for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)]
    head = parts.head
    head_row = next(
        (r for r in out if r.get("key") == HEAD_KEY and not r.get("id") and r.get("style")), None
    )
    if root and parts.sets == "above" and parts.head and head_row is None:
        head = ""

    def find(key):
        return next((i for i, r in enumerate(out) if r.get("key") == key and not r.get("id")), None)

    def marker_at():
        return next((i for i, r in enumerate(out) if is_main_marker(r)), None)

    if marker_at() is None:
        first_own = next((i for i, r in enumerate(out) if r.get("id")), len(out))
        out.insert(first_own, {"key": "main"})
    m = out[marker_at()]
    for field in ("style", "grid", "focus"):
        m.pop(field, None)
    m["style"] = parts.products or "raster"
    if parts.grid:
        m["grid"] = parts.grid
    if parts.focus:
        m["focus"] = True
    i = find(HEAD_KEY)
    if i is None:
        out.insert(0, {"key": HEAD_KEY})
        i = 0
    out[i] = {**out[i], "style": head or HEAD_OFF}
    out[i].pop("enabled", None)
    i = find("categories")
    if i is None:
        out.insert(marker_at(), {"key": "categories"})
        i = find("categories")
    out[i] = {**out[i], "style": parts.categories or CATEGORY_AUTO, "enabled": True}
    i = find(SETS_KEY)
    if i is not None:
        out.pop(i)
    at = marker_at()
    out.insert(at if parts.sets == "above" else at + 1, {"key": SETS_KEY, "style": parts.sets})
    return out

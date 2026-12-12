"""Быстрая ЛОКАЛЬНАЯ сверка msgid шаблонов с .po (замена i18n_gap без gettext).

`scripts/i18n_gap.py` гоняет `makemessages`, которому нужен xgettext — в дев-
контейнере его нет, поэтому недостающие msgid ловил только CI (дважды за волну
«Кабинет-X»). Этот скрипт разбирает `{% trans "…" %}` / `{% blocktrans %}…`
регулярками, плюс литералы `_("…")` / `gettext…("…")` в Python. Он НЕ заменяет
гейт CI (не знает plural-форм), но ловит самый частый случай — новую строку без
записи в каталогах. Строка с контекстом (`{% trans "…" context "…" %}`, `pgettext`)
сверяется парой «контекст + msgid» (T-53): запись без контекста её не закрывает.

X4: сканирование .py добавлено после того, как six новых меток реестра
навигации прошли мимо шаблонной проверки (скрипт смотрел только templates/).

Запуск: `uv run python scripts/i18n_quickcheck.py [файлы…]` (по умолчанию —
изменённые в рабочем дереве шаблоны и Python-модули).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ("de", "en", "tr", "ru", "uk")
TRANS = re.compile(r"{%\s*trans(?:late)?\s+([\"'])(.+?)\1([^%]*)%}")
BLOCKTRANS = re.compile(
    r"{%\s*blocktrans(?:late)?([^%]*)%}(.*?){%\s*endblocktrans(?:late)?\s*%}", re.S
)
# T-53: контекст в теге шаблона — `… context "…"` после строки (у blocktrans — в заголовке).
TPL_CONTEXT = re.compile(r"\bcontext\s+([\"'])(.+?)\1")
# Python: _("…") / gettext("…") / gettext_lazy("…") — ТОЛЬКО строковый литерал
# в одинарных кавычках без конкатенации (f-строки xgettext и так не берёт).
PY_TRANS = re.compile(r"\b(?:_|gettext|gettext_lazy|ngettext)\(\s*([\"'])(.+?)\1\s*[,)]")
# Волна SH: длинная подсказка была РАЗБИТА на соседние литералы («…» «…»), и
# проверка её не видела — msgid поймал только CI. Ловим склейку явно.
PY_TRANS_JOINED = re.compile(
    # Литерал = две альтернативы по типу кавычки: тело исключает СВОЮ кавычку,
    # поэтому апостроф внутри двойных кавычек («we'll») склейку не рвёт, а
    # выражение не «перепрыгивает» через код между соседними строками.
    r"\b(?:_|gettext|gettext_lazy|ngettext)\(\s*"
    r"((?:(?:\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*')\s*){2,})\)?",
    re.S,
)
# PH-13h: у pgettext(_lazy) первый литерал — КОНТЕКСТ, msgid — второй. Раньше
# pgettext брался как gettext → контекст («payment») считался msgid (ложная тревога).
PY_PTRANS = re.compile(r"\bpgettext(?:_lazy)?\(\s*([\"'])(.+?)\1\s*,\s*([\"'])(.+?)\3\s*[,)]")
LITERAL = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'")
# STU-15 (повтор класса DL-20): `_("…")` встречается и В ШАБЛОНАХ — в аргументах
# `{% include … title=_("…") %}` и тегов. makemessages их берёт (templatize), а
# этот скрипт смотрел только `{% trans %}` → msgid ловил один CI. Ловим и здесь.
TPL_PY = re.compile(r"_\(\s*([\"'])(.+?)\1\s*\)")


def _unescape(text: str) -> str:
    """`.po` хранит msgid экранированным: `Show \\"View all\\" link`. Без снятия
    экранирования сверка врёт на любой строке с кавычками (ложная тревога
    pre-commit-хука, 2026-08-27)."""
    return text.replace('\\"', '"').replace("\\\\", "\\")


def po_entries(text: str) -> set[tuple[str, str]]:
    """Записи каталога парами (контекст, msgid); без `msgctxt` контекст пустой."""

    def body(line: str) -> str:
        return line.strip().strip('"')

    entries, ctx, cur, field = set(), "", [], ""
    for line in text.splitlines():
        if line.startswith("msgctxt "):
            ctx, field = _unescape(body(line[8:])), "ctx"
        elif line.startswith("msgid "):
            cur, field = [body(line[6:])], "id"
        elif field and line.startswith('"'):
            if field == "id":
                cur.append(body(line))
            else:
                ctx += _unescape(body(line))
        elif field == "id":
            entries.add((ctx, _unescape("".join(cur))))
            ctx, field = "", ""
    if field == "id":
        entries.add((ctx, _unescape("".join(cur))))
    return entries


def po_msgids(locale: str) -> set[tuple[str, str]]:
    text = (ROOT / f"locale/{locale}/LC_MESSAGES/django.po").read_text(encoding="utf-8")
    return po_entries(text)


def changed_sources() -> list[Path]:
    out = subprocess.run(
        ["git", "diff", "--name-only", "HEAD", "--", "templates", "apps", "config"],
        capture_output=True,
        text=True,
        cwd=ROOT,
    ).stdout.split()
    return [
        ROOT / p
        for p in out
        if (p.endswith(".html") or p.endswith(".py"))
        and "/migrations/" not in p
        and "/tests/" not in p
    ]


def _percent(lit: str) -> str:
    """Одиночный «%» попадает в .po как «%%» (так его пишет makemessages, в шаблонах — templatize);
    строки с настоящими плейсхолдерами %(name)s остаются как есть."""
    return lit.replace("%", "%%") if "%" in lit and "%(" not in lit else lit


def _context(tail: str) -> str:
    found = TPL_CONTEXT.search(tail)
    return found.group(2) if found else ""


def wanted_from(src: str, suffix: str) -> set[tuple[str, str]]:
    """Строки исходника, которым нужна запись в каталоге, — парами (контекст, msgid)."""
    wanted: set[tuple[str, str]] = set()
    if suffix == ".py":
        for m in PY_TRANS_JOINED.finditer(src):
            lit = "".join(x.group(0)[1:-1] for x in LITERAL.finditer(m.group(1)))
            if "\\" not in lit:
                wanted.add(("", _percent(lit)))
        for m in PY_PTRANS.finditer(src):
            if "\\" not in m.group(4):
                wanted.add((m.group(2), m.group(4)))
        for m in PY_TRANS.finditer(src):
            if "\\" not in m.group(2):  # экранирование внутри литерала — пропускаем (шум)
                wanted.add(("", _percent(m.group(2))))
        return wanted
    # X6: `{% trans %}` тоже проходит через templatize — одиночный «%»
    # попадает в .po как «%%» (нашлось на units.html: «Preisänderung (%…)»).
    for m in TRANS.finditer(src):
        wanted.add((_context(m.group(3)), _percent(m.group(2))))
    # STU-15: `_("…")` в аргументах тегов/include того же шаблона.
    for m in TPL_PY.finditer(src):
        if "\\" not in m.group(2):
            wanted.add(("", _percent(m.group(2))))
    # blocktrans с плейсхолдерами {{ x }} — сверяем только форму без них
    for m in BLOCKTRANS.finditer(src):
        if "{% plural %}" in m.group(2):
            continue  # plural-формы разбирает только gettext (CI-гейт)
        # Django (templatize) экранирует одиночный «%» в теле как «%%»,
        # а {{ x }} превращает в «%(x)s» — повторяем ту же нормализацию.
        body = m.group(2).replace("%", "%%")
        body = re.sub(r"\{\{\s*(\w+)\s*\}\}", r"%(\1)s", body).strip()
        if body:
            wanted.add((_context(m.group(1)), body))
    return wanted


def missing(wanted: set[tuple[str, str]], entries: set[tuple[str, str]]) -> list[tuple[str, str]]:
    """Чего нет в каталоге. «%» в .po хранится то как «%», то как «%%» — xgettext помечает строку
    python-format только при настоящем плейсхолдере. Считаем найденной ЛЮБУЮ из двух форм, иначе
    проверка врёт на подсказках вида «95 % Baumwolle»."""
    return sorted(
        (ctx, s)
        for ctx, s in wanted
        if (ctx, s) not in entries and (ctx, s.replace("%%", "%")) not in entries
    )


def shown(entry: tuple[str, str]) -> str:
    ctx, s = entry
    return f"{s}  [context «{ctx}»]" if ctx else s


def main(argv: list[str]) -> int:
    files = [Path(a) for a in argv[1:]] or changed_sources()
    if not files:
        print("i18n-quickcheck: изменённых исходников нет")
        return 0
    wanted: set[tuple[str, str]] = set()
    for f in files:
        if f.exists():
            wanted |= wanted_from(f.read_text(encoding="utf-8"), f.suffix)
    gaps = {}
    for loc in LOCALES:
        gap = missing(wanted, po_msgids(loc))
        if gap:
            gaps[loc] = gap
    if not gaps:
        print(f"i18n-quickcheck: ок ({len(wanted)} msgid из {len(files)} файлов)")
        return 0
    for loc, gap in gaps.items():
        print(f"{loc}: нет в .po — {len(gap)}")
        for entry in gap[: (len(gap) if os.environ.get("I18N_ALL") else 20)]:
            print(f"    {shown(entry)}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))

"""FB-33 стопка 21, срез 21a3: стенд «пункт „wie die Website“ вида „Weitere Termine“» (retreat).

Что проверяет (1440×900 и 390×844, de и ru, без JS и с JS):
- окно строки «Weitere Termine» одного события (своя структура), вкладка «Wie anordnen»: в
  «Darstellung» первым идёт пункт с пустым значением и подписью, без ключа он выбран; без гор.
  скролла, `a11y_check` окна; на общей странице событий пункта нет;
- у события выбирают свой вид и сохраняют: окно показывает его, витрина рисует его;
- «wie die Website» → «Abbrechen» окна: свой вид остаётся (в окне и на витрине);
- «wie die Website» → «Speichern»: окно показывает пункт, витрина события — общий вид;
- общий вид меняют: событие идёт за ним, в окне по-прежнему выбран пункт;
- явный выбор, равный общему виду, закрепляется (общий вид меняют — событие остаётся).

Запуск (только стенд-БД, имя кончается на `_stand`; демо-кит `retreat`):

    DB_NAME=platform_21a3_stand uv run python scripts/fb33_s21a3_site_view_stand.py --setup <папка>
    DB_NAME=platform_21a3_stand DB_CONN_MAX_AGE=0 uv run python manage.py runserver \\
        0.0.0.0:8123 --settings=config.settings.stand --noreload
    STAND_URL=http://retreat.siteadaptor.de:8123 \\
        uv run --no-project --with playwright==1.55.0 \\
        python scripts/fb33_s21a3_site_view_stand.py <папка>

Итог «N ✓, 0 ✗».
"""

from __future__ import annotations

import json
import os
import sys

import fb33_s21a2_dates_view_stand as base
import standlib as sl

SITE = ""  # значение пункта «wie die Website»
ROW = base.ROW
SELECT = base.SELECT
REVERT = "[data-window-actions] button[value=revert]"
GERMAN = "wie die Website"


def _options(page) -> list[list[str]]:
    return (
        page.locator(SELECT)
        .locator("option")
        .evaluate_all("els => els.map(o => [o.value, o.textContent.trim()])")
    )


def _window_checks(rep, page, tag, js, out, code, lang) -> None:
    base._open_window(page, js, rep, code)
    select = page.locator(SELECT)
    if not rep.check(select.count() == 1, f"{tag}: у события поле «Darstellung» в окне"):
        return
    options = _options(page)
    values = tuple(v for v, _label in options)
    rep.check(values == (SITE, *base.VIEWS), f"{tag}: пункт «wie die Website» первым {values}")
    label = options[0][1] if options else ""
    rep.check(bool(label), f"{tag}: у пункта есть подпись («{label}»)")
    if lang == "de":
        rep.check(label == GERMAN, f"{tag}: подпись пункта — «{GERMAN}» («{label}»)")
    else:
        rep.check(label != GERMAN, f"{tag}: подпись пункта переведена («{label}»)")
    over = sl.overflow(page)
    rep.check(over <= 0, f"{tag}: окно события без гор. скролла ({over}px)", code="overflow")
    sl.a11y_check(rep, page, f"{tag}: окно события", scope=base.WINDOW, minimum=44)
    sl.shot(page, out, base._name(tag, "fenster_objekt_site"))


def _cancel(rep, page, tag, js) -> None:
    """«Abbrechen» открытого окна (обычный POST и со скриптами — ждать закрытия окна)."""
    page.click(REVERT)
    page.wait_for_url(lambda u: "block=" not in u, timeout=10000)
    sl.settle(page, js, rep)
    sl.focus_kept(rep, page, f"{tag}: после «Abbrechen»")


def walk(rep, page, tag, js, st, out, lang) -> None:
    own, other, code = st["own"], st["other"], st["code"]
    shared = base._current_shared(page, js, rep, other, tag) or ""
    # ── общая страница событий: пункта нет ──
    base._open_window(page, js, rep, "event")
    values = [v for v, _label in _options(page)]
    rep.check(tuple(values) == base.VIEWS, f"{tag}: на общей странице пункта нет {values}")
    # ── событие без ключа: пункт выбран ──
    _window_checks(rep, page, tag, js, out, code, lang)
    # исходное состояние — без ключа (setup / конец прошлого прохода): без «починки» — иначе
    # регрессия «без ключа выбран не пункт» прошла бы зелёной
    base._open_window(page, js, rep, code)
    rep.check(base._current(page) == SITE, f"{tag}: без ключа выбран «wie die Website»")
    rep.check(
        base._shown(page, js, rep, own, tag) == base._current_shared(page, js, rep, other, tag),
        f"{tag}: без ключа витрина события — общий вид",
    )
    # ── свой вид события ──
    mine = base._other(shared or "zeilen")
    base._pick(rep, page, tag, js, code, mine)
    base._save(rep, page, tag, js, code)
    rep.check(base._shown(page, js, rep, own, tag) == mine, f"{tag}: у события свой вид — «{mine}»")
    # ── «wie die Website» → «Abbrechen»: свой вид остаётся ──
    base._pick(rep, page, tag, js, code, SITE)
    _cancel(rep, page, tag, js)
    base._open_window(page, js, rep, code)
    rep.check(base._current(page) == mine, f"{tag}: после «Abbrechen» в окне снова «{mine}»")
    rep.check(page.locator(base.SAVE).count() == 0, f"{tag}: после «Abbrechen» черновика нет")
    rep.check(
        base._shown(page, js, rep, own, tag) == mine, f"{tag}: после «Abbrechen» витрина — «{mine}»"
    )
    # ── «wie die Website» → «Speichern»: объект снова следует сайту ──
    base._pick(rep, page, tag, js, code, SITE)
    rep.check(
        base._shown(page, js, rep, own, tag) == mine, f"{tag}: до «Speichern» витрина прежняя"
    )
    base._save(rep, page, tag, js, code)
    now = base._current_shared(page, js, rep, other, tag)
    rep.check(
        base._shown(page, js, rep, own, tag, out, "storefront_site") == now,
        f"{tag}: после «Speichern» витрина события — общий вид «{now}»",
    )
    base._open_window(page, js, rep, code)
    rep.check(base._current(page) == SITE, f"{tag}: окно показывает «wie die Website»")
    # ── общий вид меняют: событие идёт за ним ──
    again = base._other(now or "zeilen", mine)
    base._pick(rep, page, tag, js, "event", again)
    base._save(rep, page, tag, js, "event")
    rep.check(
        base._shown(page, js, rep, other, tag) == again, f"{tag}: общий вид сменён на «{again}»"
    )
    rep.check(
        base._shown(page, js, rep, own, tag) == again, f"{tag}: событие идёт за общим «{again}»"
    )
    base._open_window(page, js, rep, code)
    rep.check(base._current(page) == SITE, f"{tag}: в окне по-прежнему «wie die Website»")
    # ── явный выбор, равный общему виду, закрепляется (ответ владельца 23) ──
    base._pick(rep, page, tag, js, code, again)
    base._save(rep, page, tag, js, code)
    base._open_window(page, js, rep, code)
    rep.check(base._current(page) == again, f"{tag}: «{again}» (= общему) закреплён в окне")
    moved = base._other(again, mine)
    base._pick(rep, page, tag, js, "event", moved)
    base._save(rep, page, tag, js, "event")
    rep.check(
        base._shown(page, js, rep, own, tag) == again,
        f"{tag}: общий вид сменён на «{moved}», закреплённое событие осталось «{again}»",
    )
    base._pick(rep, page, tag, js, code, SITE)  # назад — только пунктом
    base._save(rep, page, tag, js, code)
    rep.check(
        base._shown(page, js, rep, own, tag) == moved, f"{tag}: «wie die Website» — снова «{moved}»"
    )
    base._open_window(page, js, rep, code)
    rep.check(base._current(page) == SITE, f"{tag}: после закрепления окно — «wie die Website»")
    rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})")


def main(out: str) -> None:
    with open(os.path.join(out, "setup.json")) as fh:
        st = json.load(fh)
    rep = sl.Report()
    with sl.launch() as browser:
        for w, h, lang, js in sl.matrix():
            tag = f"{w} {lang} {'js' if js else 'nojs'}"
            print(f"— {tag}")
            page = sl.open_page(browser, w, h, js=js, lang=lang)
            if rep.check(sl.login(page, sl.BASE_URL, base.EMAIL, base.PASSWORD), f"{tag}: вход"):
                walk(rep, page, tag, js, st, out, lang)
            page.context.close()
    rep.finish("21a3")


if __name__ == "__main__":
    if "--setup" in sys.argv:
        base.setup(sys.argv[-1])
        sys.exit(0)
    main(sys.argv[1])

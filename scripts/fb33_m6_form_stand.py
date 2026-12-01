"""FB-33 M6c4: стенд строки «Seite im Shop» в семи формах объектов (M6c4, M6c4.1).

Сценарии плана `docs/fb33-m6-plan-2026-11-27.md` §12 (M6c4) и §15 замок 103: `forms` — у
существующего объекта строка есть (состояние «Eigene Struktur» / «Wie alle …», ссылка в
«Seitenaufbau» ≥ 44 px, у товара — внизу вкладки «Basics», решение 32), «Speichern» формы не
меняет структуру (строка и экран после сохранения те же); `new` — у нового объекта строки нет;
`leave` — грязная форма + клик по ссылке → вопрос «Ungespeicherte Änderungen gehen verloren.»
(решение 31: у формы текст прежний), чистая — без вопроса.

    uv run python scripts/text_pages_stand.py --setup            # тенант ptx, один раз
    uv run python scripts/fb33_m6_struktur_stand.py --setup      # объекты стенда (идемпотентно)
    DB_CONN_MAX_AGE=0 python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb33_m6_form_stand.py <папка>

Не входит в CI (там нет браузера).
"""

from __future__ import annotations

import os
import sys
import tempfile

import fb33_m6_struktur_stand as st
import standlib as sl

KINDS = ("product", "category", "service", "stay", "event", "tour", "promo")
OWN = {"product", "category", "service", "event"}
ROW = "[data-object-page-row]"
LINK = f"{ROW} a[data-ps-leave]"
LEAVE_FORM = "Ungespeicherte Änderungen gehen verloren."


def row_facts(page) -> dict:
    return page.evaluate(
        """(sel) => {
          const row = document.querySelector(sel);
          if (!row) return {row: false};
          const a = row.querySelector('a[data-ps-leave]');
          const st = row.querySelector('[data-page-row-state]');
          const panel = row.closest('[data-pf-panel]');
          const r = a ? a.getBoundingClientRect() : null;
          return {row: true, n: document.querySelectorAll(sel).length,
                  state: st && st.getAttribute('data-page-row-state'),
                  text: st ? st.textContent.replace(/\\s+/g, ' ').trim() : '',
                  href: a ? a.getAttribute('href') : '', h: r ? r.height : 0,
                  inForm: !!row.closest('form'),
                  panel: panel && panel.getAttribute('data-pf-panel'),
                  last: panel ? [...panel.querySelectorAll('input,select,textarea,fieldset')]
                      .filter(e => !e.closest(sel) && e.type !== 'hidden' && e !== row)
                      .every(e => !(row.compareDocumentPosition(e) & 4)) : null};
        }""",
        ROW,
    )


def forms(rep, browser, d, out) -> None:
    for w, h, lang, js in sl.matrix():
        page = sl.open_page(browser, w, h, js=js, lang=lang)
        tag = f"{w} {lang} {'js' if js else 'nojs'}"
        if not rep.check(sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), f"{tag}: вход"):
            page.context.close()
            continue
        for kind in KINDS:
            t = f"{tag} {kind}"
            resp = page.goto(sl.BASE_URL + d["edit"][kind])
            sl.settle(page, js, rep)
            rep.check(resp.status == 200, f"{t}: ответ {resp.status}", code="status")
            f = row_facts(page)
            if not rep.check(
                f["row"] and f["n"] == 1, f"{t}: строка «Seite im Shop»", code="forms"
            ):
                continue
            want = "own" if kind in OWN else "inherit"
            rep.check(
                f["state"] == want, f"{t}: состояние {f['state']} ({f['text']!r})", code="forms"
            )
            rep.check(
                "/dashboard/site/aufbau/?seite=" in f["href"]
                and d["codes"][kind].split("@")[0] in f["href"],
                f"{t}: ссылка в «Seitenaufbau» ({f['href'][:60]})",
                code="forms",
            )
            if kind == "product":
                rep.check(
                    f["panel"] == "grund" and f["last"],
                    f"{t}: у товара — внизу «Basics» (решение 32: {f['panel']}, {f['last']})",
                    code="forms-basics",
                )
                if js:  # вкладка «Basics» открыта по умолчанию — ссылка видна и мерится
                    rep.check(f["h"] >= 44, f"{t}: ссылка ≥ 44 px ({f['h']})", code="forms-44")
            else:
                rep.check(f["h"] >= 44, f"{t}: ссылка ≥ 44 px ({f['h']})", code="forms-44")
            over = sl.overflow(page)
            rep.check(over <= 0, f"{t}: без гор. скролла ({over}px)", code="overflow")
            rep.check(not page.js_errors, f"{t}: без ошибок JS ({page.js_errors[:2]})", code="js")
            sl.a11y_check(rep, page, t, scope=ROW, minimum=44)
            sl.shot(page, out, f"form_{kind}_{w}_{lang}_{'js' if js else 'nojs'}")
        page.context.close()


def new(rep, browser, d) -> None:
    """`new`: формы создания (у услуги, номера, тура — список с формой нового) — строки нет.
    Негативный контроль: на странице правки того же вида строка есть (сценарий `forms`)."""
    for js in sl.JS_MODES:
        page = sl.open_page(browser, 1440, 900, js=js, lang="de")
        sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD)
        for kind in KINDS:
            t = f"new {kind} {'js' if js else 'nojs'}"
            resp = page.goto(sl.BASE_URL + d["new"][kind])
            rep.check(resp.status == 200, f"{t}: ответ {resp.status}", code="status")
            rep.check(page.locator(ROW).count() == 0, f"{t}: строки нет", code="new")
        page.context.close()


def leave(rep, browser, d) -> None:
    """`leave`: чистая форма — переход без вопроса; грязная — вопрос с прежним текстом формы,
    «Abbrechen» оставляет форму с вводом, «OK» ведёт в «Seitenaufbau»."""
    for kind in ("product", "service", "event"):
        for lang in sl.LANGS:
            page = sl.open_page(browser, 1440, 900, js=True, lang=lang)
            sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD)
            t = f"leave {kind} {lang}"
            asked: list[str] = []
            page.on("dialog", lambda dlg, a=asked: (a.append(dlg.message), dlg.dismiss()))
            page.goto(sl.BASE_URL + d["edit"][kind])
            with page.expect_navigation():
                page.click(LINK)
            rep.check(not asked, f"{t}: чистая форма — без вопроса ({asked})", code="leave")
            rep.check(
                "/dashboard/site/aufbau/" in page.url,
                f"{t}: переход в «Seitenaufbau»",
                code="leave",
            )
            page.goto(sl.BASE_URL + d["edit"][kind])
            field = page.locator(f"{ROW}").locator(
                "xpath=ancestor::form[1]//input[@type='text' or @type='number'][not(@hidden)]"
            )
            field = field.first
            field.fill((field.input_value() or "") + "1")
            page.click(LINK)
            page.wait_for_timeout(500)
            rep.check(len(asked) == 1, f"{t}: грязная форма — вопрос ({asked})", code="leave")
            if lang == "de":
                rep.check(
                    asked[:1] == [LEAVE_FORM], f"{t}: текст прежний ({asked[:1]})", code="leave"
                )
            rep.check(
                d["edit"][kind] in page.url, f"{t}: «Abbrechen» — форма на месте", code="leave"
            )
            page.context.close()
        # «OK» — переход
        page = sl.open_page(browser, 390, 844, js=True, lang="de")
        sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD)
        page.on("dialog", lambda dlg: dlg.accept())
        page.goto(sl.BASE_URL + d["edit"][kind])
        field = (
            page.locator(ROW)
            .locator("xpath=ancestor::form[1]//input[@type='text' or @type='number']")
            .first
        )
        field.fill((field.input_value() or "") + "1")
        with page.expect_navigation():
            page.click(LINK)
        rep.check(
            "/dashboard/site/aufbau/" in page.url, f"leave {kind}: «OK» — переход", code="leave"
        )
        page.context.close()


def save_keeps_structure(rep, browser, d) -> None:
    """`forms`: «Speichern» формы не меняет структуру — состояние строки и плашка экрана после
    сохранения те же, что до (товар и категория: свои блоки «nur hier» на месте)."""
    for kind in ("product", "category"):
        page = sl.open_page(browser, 1440, 900, js=True, lang="de")
        sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD)
        page.goto(sl.BASE_URL + d["edit"][kind])
        before = row_facts(page)
        page.goto(st.screen(d["codes"][kind]))
        plate = st.own_state(page)
        page.goto(sl.BASE_URL + d["edit"][kind])
        with page.expect_navigation():
            page.locator(ROW).locator("xpath=ancestor::form[1]").evaluate("f => f.requestSubmit()")
        errors = page.locator("[data-field-error], .errorlist").count()
        rep.check(errors == 0, f"save {kind}: форма сохранена без ошибок ({errors})", code="forms")
        page.goto(sl.BASE_URL + d["edit"][kind])
        after = row_facts(page)
        rep.check(
            (before["state"], before["text"]) == (after["state"], after["text"]),
            f"save {kind}: строка та же ({before['text']!r} → {after['text']!r})",
            code="forms-save",
        )
        page.goto(st.screen(d["codes"][kind]))
        rep.check(
            st.own_state(page) == plate == "b", f"save {kind}: плашка экрана B", code="forms-save"
        )
        page.context.close()


def main() -> None:
    out = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="m6form-")
    os.makedirs(out, exist_ok=True)
    d = st.data()
    rep = sl.Report()
    with sl.launch() as browser:
        forms(rep, browser, d, out)
        new(rep, browser, d)
        leave(rep, browser, d)
        save_keeps_structure(rep, browser, d)
    print("скриншоты:", out)
    rep.finish("fb33_m6_form_stand")


if __name__ == "__main__":
    main()

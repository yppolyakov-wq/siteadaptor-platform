"""FB-33 стопка 21, срез 21h: стенд «Art der Antwort ändern?» (1440 и 390, de и ru, с JS и без).

Вкладка «Felder» формы заявки: смена типа СВОЕГО вопроса не пишется, пока владелец не
подтвердил. С JS — диалог (`aufbau.js`): фокус в диалог, «Abbrechen» — тип прежний и фокус
обратно на поле, «Trotzdem ändern» — тип сменён и фокус не потерян. Без JS — вторая отправка:
блок `data-form-type-ask` с кнопками `f_type_ok` / `f_type_no`. В каждом состоянии —
`a11y_check` (цели ≥ 44), без горизонтальной прокрутки, без ошибок JS.

Правки ревью 21h: с клавиатуры (стрелки) диалога нет, спрашивает Enter — подтверждается
итоговый тип (H2); диалог вне подменяемой панели — подмена при открытом диалоге не теряет
ответ и не глушит следующую смену (H1); без JS фокус после вопроса — на его блоке (H3) и после ответа — на select типа (M1); Esc во вложенном диалоге окно блока не закрывает (M4);
имя вопроса в заголовке диалога (M2).

    uv run python scripts/text_pages_stand.py --setup        # один раз (тенант ptx)
    uv run python scripts/text_pages_stand.py --jobs         # модуль заявок
    uv run python scripts/fb33_s21h_stand.py --setup         # свой вопрос «Budget» (q1, текст)
    python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb33_s21h_stand.py <папка>
Сервер на другом порту — `STAND_URL=http://ptx.siteadaptor.de:<порт>`. Итог: «N ✓, 0 ✗».
Chromium — /opt/pw-browsers/chromium (playwright install не запускать). Не входит в CI.
"""

import subprocess
import sys

import standlib as sl

MIN_TARGET = 44
URL = "/dashboard/site/aufbau/?seite=anfrage&block=form&tab=felder"
SEL = "#ff-q-q1-type"
ASK = "[data-form-type-ask]"
DLG = "dialog[data-form-type-dialog-open][open]"
BWIN = "dialog.ui-bwin[open]"
TITLE = {"de": "Art der Antwort ändern?"}

SETUP = """
import copy
from apps.tenants.models import Tenant
t = Tenant.objects.get(schema_name="ptx")
cfg = copy.deepcopy(t.site_config or {})
cfg.setdefault("form_fields", {})["anfrage"] = {
    "custom": [{"id": "q1", "type": "text", "label": "Budget"}], "next_id": 2}
t.site_config = cfg
t.save(update_fields=["site_config"])
print("READY")
"""


def _setup() -> int:
    run = subprocess.run(
        [sys.executable, "manage.py", "shell", "-c", SETUP], capture_output=True, text=True
    )
    print(run.stdout[-300:], run.stderr[-300:])
    return 0 if "READY" in run.stdout else 1


def _discard(page):
    """Черновик стенда — прочь: «Verwerfen» на экране схемы, если он есть."""
    page.goto(sl.BASE_URL + "/dashboard/site/aufbau/?seite=anfrage")
    btn = page.locator('[data-schema-draft] button[value="discard"]')
    if btn.count():
        btn.first.click()
        page.wait_for_load_state("domcontentloaded")


def _value(page):
    return page.eval_on_selector(SEL, "s => s.value")


def _on_select(page):
    return page.evaluate(
        "id => document.activeElement && document.activeElement.id === id", SEL[1:]
    )


def _with_js(rep, page, tag, lang, out):
    page.select_option(SEL, "textarea")
    ok = rep.check(page.wait_for_selector(DLG, timeout=3000) is not None, f"{tag}: диалог открыт")
    if not ok:
        return
    in_dialog = page.evaluate(
        "() => document.activeElement && document.activeElement.id === 'ff-type-dlg-title'"
    )
    rep.check(in_dialog, f"{tag}: фокус — в диалоге")
    title = page.eval_on_selector(f"{DLG} #ff-type-dlg-title", "e => e.textContent")
    rep.check("Budget" in title, f"{tag}: в заголовке диалога — имя вопроса ({title!r})")
    if lang in TITLE:
        rep.check(TITLE[lang] in page.inner_text(DLG), f"{tag}: текст предупреждения")
    sl.a11y_check(rep, page, f"{tag} диалог", scope=DLG, minimum=MIN_TARGET)
    sl.shot(page, out, f"s21h_dialog_{tag.replace(' ', '_')}")
    page.click(f"{DLG} [data-type-no]")
    page.wait_for_timeout(300)
    rep.check(_value(page) == "text", f"{tag}: «Abbrechen» — тип прежний")
    rep.check(page.locator(DLG).count() == 0, f"{tag}: диалог закрыт")
    rep.check(_on_select(page), f"{tag}: фокус вернулся на поле")
    sl.focus_kept(rep, page, f"{tag} после «Abbrechen»")
    page.select_option(SEL, "textarea")
    page.wait_for_selector(DLG, timeout=3000)
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    rep.check(
        _value(page) == "text" and _on_select(page), f"{tag}: Esc — тип прежний, фокус на поле"
    )
    rep.check(page.locator(BWIN).count() == 1, f"{tag}: Esc — окно блока осталось открытым")
    page.select_option(SEL, "textarea")
    page.wait_for_selector(DLG, timeout=3000)
    page.click(f"{DLG} [data-type-go]")
    page.wait_for_function(
        "s => { const e = document.querySelector(s); return e && e.value === 'textarea' "
        "&& e.getAttribute('data-type-was') === 'text'; }",
        arg=SEL,
        timeout=5000,
    )
    rep.check(_value(page) == "textarea", f"{tag}: «Trotzdem ändern» — тип сменён")
    rep.check(page.locator(ASK).count() == 0, f"{tag}: блока вопроса нет")
    sl.focus_kept(rep, page, f"{tag} после «Trotzdem ändern»")


def _fresh(page, js):
    _discard(page)
    page.goto(sl.BASE_URL + URL)
    sl.settle(page, js)


def _saved_as(page, value, timeout=6000):
    """Тип записан в черновик: панель пришла с `data-type-was` = выбранному."""
    try:
        page.wait_for_function(
            "([s, v]) => { const e = document.querySelector(s); return e && e.value === v "
            "&& e.getAttribute('data-type-was') === v; }",
            arg=[SEL, value],
            timeout=timeout,
        )
        return True
    except Exception:
        return False


def _keyboard(rep, page, tag):
    """H2 (WCAG 3.2.2): стрелки листают без диалога, спрашивает Enter или уход фокуса — про
    итоговый тип."""
    _fresh(page, True)
    page.focus(SEL)
    # три стрелки (text → textarea → choice → bool): «Auswahl» без вариантов сервер не примет
    for step in (1, 2, 3):
        page.keyboard.press("ArrowDown")
        page.wait_for_timeout(300)
        rep.check(page.locator(DLG).count() == 0, f"{tag}: клавиатура — стрелка {step} без диалога")
    picked = _value(page)
    rep.check(picked == "bool", f"{tag}: клавиатура — дошли до 4-го ({picked})")
    page.keyboard.press("Enter")
    try:
        page.wait_for_selector(DLG, timeout=3000)
        opened = True
    except Exception:
        opened = False
    if not rep.check(opened, f"{tag}: клавиатура — Enter открыл диалог"):
        return
    page.click(f"{DLG} [data-type-go]")
    rep.check(_saved_as(page, picked), f"{tag}: клавиатура — записан итоговый тип {picked}")
    sl.focus_kept(rep, page, f"{tag} клавиатура после «Trotzdem ändern»")
    # уход фокуса (Tab) — тоже применение: спрашивает, «Abbrechen» возвращает тип
    page.focus(SEL)
    page.keyboard.press("ArrowUp")
    page.wait_for_timeout(300)
    rep.check(page.locator(DLG).count() == 0, f"{tag}: клавиатура — стрелка вверх без диалога")
    page.keyboard.press("Tab")
    try:
        page.wait_for_selector(DLG, timeout=3000)
        opened = True
    except Exception:
        opened = False
    if rep.check(opened, f"{tag}: клавиатура — уход фокуса открыл диалог"):
        page.click(f"{DLG} [data-type-no]")
        page.wait_for_timeout(300)
        rep.check(
            _value(page) == picked and _on_select(page),
            f"{tag}: клавиатура — «Abbrechen» вернул {picked}, фокус на поле",
        )


def _esc_after_arrows(rep, page, tag):
    """Проверочный круг M-1: стрелки, затем Esc окна — владелец не теряет выбранный тип:
    открыт диалог, окно блока осталось."""
    _fresh(page, True)
    page.focus(SEL)
    page.keyboard.press("ArrowDown")
    page.wait_for_timeout(300)
    page.keyboard.press("Escape")
    try:
        page.wait_for_selector(DLG, timeout=3000)
        opened = True
    except Exception:
        opened = False
    rep.check(opened, f"{tag}: стрелки + Esc — диалог открыт")
    page.wait_for_timeout(500)
    rep.check(
        page.locator(BWIN).count() == 1 and SEL.lstrip("#") in page.content(),
        f"{tag}: стрелки + Esc — окно блока осталось",
    )
    if opened:
        page.click(f"{DLG} [data-type-no]")
        page.wait_for_timeout(300)


def _swapped(rep, page, tag):
    """H1: панель подменили при открытом диалоге — ответ не теряется, смена не глохнет."""
    _fresh(page, True)
    page.select_option(SEL, "textarea")
    page.wait_for_selector(DLG, timeout=3000)
    page.evaluate(
        "() => { document.querySelector('[data-schema-panel]').setAttribute('data-old', '');"
        " const r = document.querySelector('[data-schema-panel] input[type=radio]"
        "[name^=f_mode_]:not(:checked)'); r.checked = true;"
        " r.dispatchEvent(new Event('change', {bubbles: true})); }"
    )
    try:
        page.wait_for_function(
            "() => { const p = document.querySelector('[data-schema-panel]');"
            " return p && !p.hasAttribute('data-old'); }",
            timeout=6000,
        )
        swapped = True
    except Exception:
        swapped = False
    if not rep.check(swapped, f"{tag}: подмена — панель подменена"):
        return
    alive = page.locator(DLG).count() == 1
    rep.check(alive, f"{tag}: подмена — диалог пережил подмену панели")
    if alive:
        page.click(f"{DLG} [data-type-go]")
        rep.check(_saved_as(page, "textarea"), f"{tag}: подмена — «Trotzdem ändern» записан")
        sl.focus_kept(rep, page, f"{tag} подмена после «Trotzdem ändern»")
    page.select_option(SEL, "bool")
    try:
        page.wait_for_selector(DLG, timeout=3000)
        again = True
    except Exception:
        again = False
    rep.check(again, f"{tag}: подмена — следующая смена типа снова спрашивает")
    rep.check(
        page.locator("#ff-type-dlg-title").count() <= 1, f"{tag}: подмена — без дублей id диалога"
    )
    if again:
        page.click(f"{DLG} [data-type-no]")
        page.wait_for_timeout(300)


def _without_js(rep, page, tag, out):
    apply = "#bw-form-formfields button[data-schema-apply]"
    page.select_option(SEL, "textarea")
    page.click(apply)
    page.wait_for_selector(ASK, timeout=5000)
    rep.check(_value(page) == "textarea", f"{tag}: поле показывает выбранный тип")
    rep.check(
        page.locator(f"{ASK}[role=alert]").count() == 1, f"{tag}: предупреждение (role=alert)"
    )
    sl.a11y_check(rep, page, f"{tag} вопрос", scope=ASK, minimum=MIN_TARGET)
    sl.shot(page, out, f"s21h_ask_{tag.replace(' ', '_')}")
    active = page.evaluate("() => document.activeElement && document.activeElement.id")
    rep.check(active == "ff-q-q1-ask", f"{tag}: фокус — на блоке вопроса ({active!r})")
    page.click("button[name=f_type_no]")
    page.wait_for_load_state("domcontentloaded")
    rep.check(
        page.locator(ASK).count() == 0 and _value(page) == "text",
        f"{tag}: «Abbrechen» — тип прежний",
    )
    sl.focus_kept(rep, page, f"{tag} после «Abbrechen»")
    active = page.evaluate("() => document.activeElement && document.activeElement.id")
    rep.check(
        active == "ff-q-q1-type", f"{tag}: после «Abbrechen» фокус — на select типа ({active!r})"
    )
    page.select_option(SEL, "textarea")
    page.click(apply)
    page.wait_for_selector(ASK, timeout=5000)
    page.click("button[name=f_type_ok]")
    page.wait_for_load_state("domcontentloaded")
    rep.check(
        page.locator(ASK).count() == 0 and _value(page) == "textarea",
        f"{tag}: «Trotzdem ändern» — тип сменён",
    )
    sl.focus_kept(rep, page, f"{tag} после «Trotzdem ändern»")
    active = page.evaluate("() => document.activeElement && document.activeElement.id")
    rep.check(
        active == "ff-q-q1-type",
        f"{tag}: после «Trotzdem ändern» фокус — на select типа ({active!r})",
    )


def main() -> None:
    if "--setup" in sys.argv:
        sys.exit(_setup())
    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/s21h"
    rep = sl.Report()
    with sl.launch() as browser:
        for w, h, lang, js in sl.matrix():
            tag = f"{w} {lang} {'js' if js else 'nojs'}"
            page = sl.open_page(browser, w, h, js=js, lang=lang)
            if rep.check(sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), f"{tag}: вход"):
                _discard(page)
                resp = page.goto(sl.BASE_URL + URL)
                sl.settle(page, js, rep)
                if rep.check(
                    resp.status < 400 and page.locator(SEL).count() == 1,
                    f"{tag}: окно «Felder» с вопросом",
                ):
                    over = sl.overflow(page)
                    rep.check(over <= 0, f"{tag}: без гор. прокрутки ({over}px)", code="overflow")
                    if js:
                        _with_js(rep, page, tag, lang, out)
                        _keyboard(rep, page, tag)
                        _esc_after_arrows(rep, page, tag)
                        _swapped(rep, page, tag)
                    else:
                        _without_js(rep, page, tag, out)
                    rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})")
                _discard(page)
            page.context.close()
    rep.finish()


if __name__ == "__main__":
    main()

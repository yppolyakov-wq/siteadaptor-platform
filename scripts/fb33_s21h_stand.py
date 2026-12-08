"""FB-33 стопка 21, срез 21h: стенд «Art der Antwort ändern?» (1440 и 390, de и ru, с JS и без).

Вкладка «Felder» формы заявки: смена типа СВОЕГО вопроса не пишется, пока владелец не
подтвердил. С JS — диалог (`aufbau.js`): фокус в диалог, «Abbrechen» — тип прежний и фокус
обратно на поле, «Trotzdem ändern» — тип сменён и фокус не потерян. Без JS — вторая отправка:
блок `data-form-type-ask` с кнопками `f_type_ok` / `f_type_no`. В каждом состоянии —
`a11y_check` (цели ≥ 44), без горизонтальной прокрутки, без ошибок JS.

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
    page.click("button[name=f_type_no]")
    page.wait_for_load_state("domcontentloaded")
    rep.check(
        page.locator(ASK).count() == 0 and _value(page) == "text",
        f"{tag}: «Abbrechen» — тип прежний",
    )
    sl.focus_kept(rep, page, f"{tag} после «Abbrechen»")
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
                    else:
                        _without_js(rep, page, tag, out)
                    rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})")
                _discard(page)
            page.context.close()
    rep.finish()


if __name__ == "__main__":
    main()

"""FB-34.80.3: стенд «Foto genügt» — фото с первого экрана → заявка вопросами → «заявка принята».

Данные — демо `handwerker` на стенд-БД (сборка `werk_foto`, три своих вопроса):

    DB_NAME=<…_stand> uv run python scripts/fb34_foto_stand.py --setup
    STAND_URL=http://handwerker.siteadaptor.de:<порт> uv run --no-project --with playwright \\
        python scripts/fb34_foto_stand.py <папка-скриншотов>

`--setup` меняет сайт демо — только на стенд-БД."""

import os
import sys
from pathlib import Path

import standlib as sl

QUESTIONS = [
    {
        "id": "q1",
        "type": "choice",
        "label": "Kommt an der Stelle schon Strom aus der Decke?",
        "options": ["Ja", "Ja, aber daneben", "Nein", "Weiß ich nicht"],
    },
    {
        "id": "q2",
        "type": "choice",
        "label": "Wie hoch ist die Decke?",
        "options": ["Normal, bis 2,60 m", "Altbau, bis 3,20 m", "Höher"],
    },
    {"id": "q3", "type": "bool", "label": "Ist es eine Mietwohnung?"},
]
PHOTOS = Path(__file__).resolve().parent.parent / "static/demo/photos"
TWO = [str(PHOTOS / "apartment-living.webp"), str(PHOTOS / "apartment-kitchen.webp")]
SHOWN = "[...document.querySelectorAll('[data-wk-step]')].filter(s=>!s.hidden).length"
FOCUS = "(document.activeElement||{}).id||(document.activeElement||{}).name||''"


def setup() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.stand")
    import django

    django.setup()
    from django.conf import settings
    from django_tenants.utils import tenant_context

    from apps.tenants import sitetemplates
    from apps.tenants.models import Tenant

    if not settings.DATABASES["default"]["NAME"].endswith("_stand"):
        sys.exit("только на стенд-БД (DB_NAME=…_stand)")
    tenant = Tenant.objects.get(domains__domain="handwerker.siteadaptor.de")
    with tenant_context(tenant):
        sitetemplates.apply_bundle(tenant, "werk_foto")
        tenant.site_config = {
            **tenant.site_config,
            "hero_title": "Ein Foto genügt",
            "hero_image": "/static/demo/photos/electrician-work.webp",
            "form_fields": {"anfrage": {"custom": QUESTIONS, "next_id": 4}},
        }
        tenant.save()
    print("READY")


def check(rep, label, ok, got="") -> None:
    rep.check(ok, label if ok or not got else f"{label} — {got}")


def look(rep, page, out, tag):
    page.evaluate(  # add_style_tag без скриптов не дождётся загрузки
        "css=>document.head.append(Object.assign(document.createElement('style'),{textContent:css}))",
        "[data-reveal]{opacity:1!important;transform:none!important}"
        "[data-demo-notice],[data-chat-fab],#sf-presence{display:none!important}",
    )
    check(rep, f"{tag}: без прокрутки вбок", sl.overflow(page) <= 0, str(sl.overflow(page)))
    sl.a11y_check(rep, page, tag, scope=".wk", minimum=44)
    page.screenshot(path=f"{out}/{tag}.png", full_page=True)


def walk(rep, browser, out, width, height, lang, js):
    tag = f"{width}-{lang}-{'js' if js else 'nojs'}"
    page = sl.open_page(browser, width, height, js=js, lang=lang)
    # у каждого прохода свой адрес: предел заявок с одного адреса — 5 за 10 минут
    page.context.set_extra_http_headers(
        {"X-Forwarded-For": f"10.{width % 250}.{len(lang) + ord(lang[0])}.{int(js) + 1}"}
    )
    page.route("https://**", lambda r: r.abort())
    page.goto(sl.BASE_URL + "/", wait_until="load")
    look(rep, page, out, f"{tag}-start")
    if not js:
        page.click("[data-wk-link]")
        page.wait_for_url("**/anfrage/")
        check(
            rep,
            f"{tag}: без скриптов видны все вопросы",
            page.locator("[data-wk-step]:visible").count() == 6,
        )
        look(rep, page, out, f"{tag}-form")
        page.set_input_files("#id_photos", TWO)
        page.fill("#id_title", "Lampe")
        page.locator("input[name=q1][value='Ja']").check()
    else:
        with page.expect_file_chooser() as chooser:
            page.click("[data-wk-pick]")
        with page.expect_navigation():
            chooser.value.set_files(TWO)
        page.wait_for_selector("[data-wk-thumbs] img")
        check(
            rep,
            f"{tag}: два фото приехали с главной",
            page.evaluate("document.querySelector('#id_photos').files.length") == 2,
        )
        check(
            rep,
            f"{tag}: открыт второй вопрос",
            page.evaluate(SHOWN) == 2,
            str(page.evaluate(SHOWN)),
        )
        check(rep, f"{tag}: фокус на нём", page.evaluate(FOCUS) == "id_title", page.evaluate(FOCUS))
        check(rep, f"{tag}: адрес чистый", "#" not in page.url)
        page.click("[data-wk-next]")
        check(rep, f"{tag}: пустое обязательное не пускает дальше", page.evaluate(SHOWN) == 2)
        page.fill("#id_title", "Lampe über den Esstisch")
        page.press("#id_title", "Enter")
        check(
            rep,
            f"{tag}: Enter — дальше, а не отправка",
            page.evaluate(SHOWN) == 3 and "danke" not in page.url,
        )
        check(
            rep, f"{tag}: фокус в новом вопросе", page.evaluate(FOCUS) == "q1", page.evaluate(FOCUS)
        )
        page.keyboard.press("ArrowDown")
        check(rep, f"{tag}: стрелки выбирают, но не листают", page.evaluate(SHOWN) == 3)
        page.click("label:has(input[name=q1]) >> nth=1")
        check(
            rep,
            f"{tag}: нажатие открывает следующий",
            page.evaluate(SHOWN) == 4,
            str(page.evaluate(SHOWN)),
        )
        page.click("label:has(input[name=q2]) >> nth=1")
        page.click("[data-wk-next]")
        check(
            rep,
            f"{tag}: все вопросы, кнопка отправки",
            page.evaluate(SHOWN) == 6
            and page.locator("form button[type=submit]:visible").count() >= 1,
        )
        check(rep, f"{tag}: «Weiter» больше нет", not page.locator("[data-wk-next]").is_visible())
        said = page.inner_text("[data-wk-said]")
        check(
            rep,
            f"{tag}: справа сказанное",
            "Lampe über den Esstisch" in said and "*" not in said and "2" in said,
            said,
        )
        look(rep, page, out, f"{tag}-form")
    page.fill("#id_name", "Hanna Brandt")
    page.fill("#id_email", f"h{width}{lang}{int(js)}@beispiel.test")
    page.click(".wk-chat button[type=submit]")
    page.wait_for_url("**danke=1")
    check(rep, f"{tag}: заявка принята с двумя фото", page.locator(".wk-photos img").count() == 2)
    check(rep, f"{tag}: ошибок скриптов нет", not page.js_errors, str(page.js_errors))
    if js:
        page.goto(sl.BASE_URL + "/anfrage/#foto", wait_until="load")
        page.wait_for_selector("[data-wk-again]:visible")
        check(
            rep,
            f"{tag}: фото из браузера стёрто, просим снова",
            page.evaluate("document.querySelector('#id_photos').files.length") == 0,
        )
    page.context.close()


#: хранилище браузера: запись бросает исключение; открытие не отвечает никогда
BROKEN = {
    "запись падает": "IDBObjectStore.prototype.put = function () { throw new DOMException('x', 'DataCloneError'); }",
    "открытие молчит": "IDBFactory.prototype.open = function () { return {}; }",
}


def broken_store(rep, browser) -> None:
    for name, script in BROKEN.items():
        page = sl.open_page(browser, 390, 844)
        page.route("https://**", lambda r: r.abort())
        page.add_init_script(script)
        page.goto(sl.BASE_URL + "/", wait_until="load")
        with page.expect_file_chooser() as chooser:
            page.click("[data-wk-pick]")
        with page.expect_navigation(timeout=15000):
            chooser.value.set_files(TWO)
        page.wait_for_selector("[data-wk-again]", state="visible", timeout=15000)
        check(rep, f"{name}: просит фото ещё раз", page.evaluate(FOCUS) == "id_photos")
        page.close()


def extremes(rep, browser, out) -> None:
    """Самый узкий экран, тёмная тема, длинный заголовок, низкий экран; не картинка на входе."""
    long = "Elektroinstallationen, Renovierung und Badsanierung im ganzen Kreis Mettmann"
    for width, height, dark in (
        (320, 720, False),
        (390, 844, True),
        (1440, 900, True),
        (844, 390, False),
    ):
        page = sl.open_page(browser, width, height)
        page.route("https://**", lambda r: r.abort())
        page.goto(sl.BASE_URL + "/", wait_until="load")
        page.evaluate("t => { document.querySelector('.wk-frame h1').textContent = t; }", long)
        if dark:
            page.evaluate("document.documentElement.classList.add('dark')")
        tag = f"{width}-{'dark' if dark else 'light'}"
        look(rep, page, out, f"{tag}-start")
        page.set_input_files("[data-wk-file]", __file__)
        note = page.inner_text("[data-wk-note]")
        check(rep, f"{tag}: не картинка — сказано", bool(note.strip()))
        page.goto(sl.BASE_URL + "/anfrage/", wait_until="load")
        if dark:
            page.evaluate("document.documentElement.classList.add('dark')")
        page.evaluate("document.querySelectorAll('[data-wk-step]').forEach(s => s.hidden = false)")
        look(rep, page, out, f"{tag}-form")
        page.close()


def main() -> None:
    if "--setup" in sys.argv:
        return setup()
    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/foto"
    Path(out).mkdir(parents=True, exist_ok=True)
    rep = sl.Report("fb34_foto")
    with sl.launch() as browser:
        for width, height, lang, js in sl.matrix():
            walk(rep, browser, out, width, height, lang, js)
        broken_store(rep, browser)
        extremes(rep, browser, out)
    rep.finish()


if __name__ == "__main__":
    main()

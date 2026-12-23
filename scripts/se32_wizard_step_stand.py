"""FB-33 32-ER: форма мастера несёт свой шаг (`setup_step`) — проверка в браузере, 1440 и 390, de.

«Weiter»/«Zurück», двойной клик, вторая вкладка на старом шаге, live-сохранение, ошибка ввода из
старой вкладки, проход без JS. Свой тенант `se32` ставит `--setup` (стенд-БД, один раз):

    export DB_NAME=platform_se32_stand  # migrate_schemas --shared
    uv run python scripts/se32_wizard_step_stand.py --setup
    uv run python manage.py runserver 0.0.0.0:8032 --settings=config.settings.stand --noreload
    STAND_URL=http://se32.siteadaptor.de:8032 \\
      uv run --no-project --with playwright python scripts/se32_wizard_step_stand.py <папка>
"""

import subprocess
import sys

import standlib as sl

SLUG = "se32"
EMAIL = "owner@se32.test"
SETUP = f"""
from django.utils import timezone
from apps.tenants.models import Domain, Tenant
from apps.tenants.services import create_business
tenant, _ = create_business(business_name="Stand Meisterschritt", slug={SLUG!r},
    business_type="bakery", city="Haan", email={EMAIL!r}, password={sl.PASSWORD!r})
tenant.published_at = timezone.now()
tenant.enabled_locales = ["de", "ru"]
state = {{"v": 2, "step": "category", "done": [], "skipped": [], "completed": False}}
tenant.site_config = {{**(tenant.site_config or {{}}), "onboarding": state}}
tenant.save()
Domain.objects.update_or_create(
    domain="{SLUG}.{sl.BASE_DOMAIN}", defaults={{"tenant": tenant, "is_primary": True}})
print("READY")
"""
URL = sl.BASE_URL + "/dashboard/setup/"
FORM = "#setup-slide form:has([name=setup_step])"
NEXT = f"{FORM} button.ui-btn-primary"
BACK = f"{FORM} button[value=back]"


def step(page):
    return page.locator("nav a[aria-current=step]").get_attribute("href").split("step=")[1]


def go(page, key):
    page.goto(f"{URL}?step={key}")


def press(page, selector):
    with page.expect_navigation():
        page.click(selector)
    page.wait_for_load_state()


def hero(browser_page):
    """Что лежит в базе: свежая вкладка на «Startseite» (позицию мастера это двигает)."""
    tab = browser_page.context.new_page()
    go(tab, "home")
    got = [tab.locator(f"#id_{n}").input_value() for n in ("hero_title", "hero_title__ru")]
    tab.close()
    return got


def note_error(errors, msg):
    """Шум стенда — не дефект: http вместо https (COOP) и telegram.org, закрытый сетью контейнера."""
    where = (msg.location or {}).get("url", "")
    if "Cross-Origin-Opener-Policy" not in msg.text and "telegram.org" not in where:
        errors.append(f"{msg.text[:140]} {where[-80:]}")


def walk(rep, browser, w, h, js, out):
    tag = f"{w} {'js' if js else 'nojs'}"
    page = sl.open_page(browser, w, h, js=js)
    if not rep.check(sl.login(page, sl.BASE_URL, EMAIL, sl.PASSWORD), f"{tag}: вход"):
        return
    errors = []
    page.on("console", lambda m: m.type == "error" and note_error(errors, m))
    title = [f"Titel {tag}", f"Заголовок {tag}"]

    # два языка, «Weiter», «Zurück»
    go(page, "home")
    page.fill("#id_hero_title", title[0])
    if js:
        page.select_option("[data-loc-select]", "ru")
        page.fill("#id_hero_title__ru", title[1])
    else:  # без JS панель второго языка скрыта, поле уходит со своим значением
        title[1] = page.locator("#id_hero_title__ru").input_value()
    press(page, NEXT)
    after_home = step(page)
    rep.check(after_home != "home", f"{tag}: «Weiter» → {after_home}")
    press(page, BACK)
    rep.check(step(page) == "home", f"{tag}: «Zurück» → home ({step(page)})")
    rep.check(hero(page) == title, f"{tag}: заголовок и перевод записаны")
    sl.shot(page, out, f"home_{w}_{'js' if js else 'nojs'}")
    over = sl.overflow(page)
    rep.check(over <= 0, f"{tag}: без гор. скролла ({over}px)", code="overflow")

    # двойной клик не перепрыгивает шаг и не пишет в следующий
    go(page, "category")
    page.locator("[name=catalog_preset][value=cols2]").evaluate("e => { e.checked = true }")
    posts = []
    page.on("request", lambda r: r.method == "POST" and posts.append(r.post_data or ""))
    box = page.locator(NEXT).bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.click(x, y)
    page.wait_for_timeout(25)  # первый запрос уже ушёл, ответа ещё нет
    page.mouse.click(x, y)
    page.wait_for_function("!document.querySelector('[name=catalog_preset]')", timeout=15000)
    page.wait_for_timeout(700)
    page.goto(URL)
    rep.check(len(posts) == 2, f"{tag}: ушло оба «Weiter» ({len(posts)})", code="double")
    rep.check(step(page) == "home", f"{tag}: двойной клик ({len(posts)} POST) → {step(page)}")
    rep.check(hero(page) == title, f"{tag}: двойной клик — заголовок и перевод целы")

    # старая вкладка сохраняет СВОЙ шаг
    go(page, "category")
    other = page.context.new_page()
    go(other, "home")
    press(other, NEXT)
    page.locator("[name=catalog_preset][value=cols4]").evaluate("e => { e.checked = true }")
    if js and w >= 1024:  # запоздавшее live-сохранение из старой вкладки
        with page.expect_response(lambda r: r.request.method == "POST") as got:
            page.locator("[name=catalog_preset][value=cols4]").dispatch_event("change")
        rep.check(got.value.status == 204, f"{tag}: live старой вкладки 204")
        rep.check(hero(page) == title, f"{tag}: поздний live — заголовок цел")
    press(page, NEXT)
    rep.check(hero(page) == title, f"{tag}: старая вкладка — заголовок и перевод целы")
    go(page, "category")
    chosen = page.locator("[name=catalog_preset]:checked").get_attribute("value")
    rep.check(chosen == "cols4", f"{tag}: старая вкладка сохранила свой шаг ({chosen})")

    # live-сохранение: пишет, мастер не двигает
    if js:
        go(page, "home")
        title[0] += " live"
        with page.expect_response(lambda r: r.request.method == "POST") as got:
            page.fill("#id_hero_title", title[0])
        body = got.value.request.post_data_buffer or b""
        rep.check(b'name="setup_step"\r\n\r\nhome' in body, f"{tag}: live несёт setup_step")
        page.goto(URL)
        rep.check(step(page) == "home", f"{tag}: live шаг не двигает")
        rep.check(hero(page) == title, f"{tag}: live записал")

    # ошибка ввода из старой вкладки — на своём шаге
    go(page, "payment")
    field = page.locator(f"{FORM} [name=bank_iban]")
    if rep.check(field.count() == 1, f"{tag}: «Zahlung» открыт"):
        go(other, "home")
        page.locator(f"{FORM} [name=vorkasse_enabled]").evaluate("e => { e.checked = true }")
        field.evaluate("e => { e.value = 'DE00KEINIBAN' }")
        press(page, NEXT)
        rep.check(page.locator("[role=alert]").count() >= 1, f"{tag}: ошибка показана")
        rep.check(field.count() == 1, f"{tag}: ошибка — рядом со своей формой ({step(page)})")

    bad = page.js_errors + errors
    rep.check(not bad, f"{tag}: консоль без ошибок ({bad[:2]})")
    page.context.close()


def main():
    if "--setup" in sys.argv:
        cmd = [
            sys.executable,
            "manage.py",
            "shell",
            "--settings=config.settings.stand",
            "-c",
            SETUP,
        ]
        done = subprocess.run(cmd, capture_output=True, text=True)
        print(done.stdout[-300:], done.stderr[-1500:])
        sys.exit(0 if "READY" in done.stdout else 1)
    rep = sl.Report()
    with sl.launch() as browser:
        for w, h, _lang, js in sl.matrix(langs=("de",)):
            walk(rep, browser, w, h, js, sys.argv[1])
    rep.finish("se32_wizard_step")


if __name__ == "__main__":
    main()

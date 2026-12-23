"""FB-34.3: стенд меню сайта (вид шапки «Menü-Knopf»): строка разделов и выезжающая панель.

    uv run python manage.py seed_demo_tenants --kit shop hotel --jobs 2
    # у демо выставить вид: site_config["nav"]["style"] = "panel"
    python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb34_menu_stand.py <папка> [демо …]

Проверяет на 1440, 1024 и 390, de и ru, с JS и без: строка видна и не вылезает, кнопка с фоном ≥ 44 px,
панель открывается, закрывается крестиком, Esc и кликом мимо, фокус возвращается на кнопку; без JS
панель открывает `:target`; доступность — `standlib.a11y_check`.
"""

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import standlib  # noqa: E402

PORT = os.environ.get("STAND_PORT", "8000")
SIZES = ((1440, 900), (1024, 768), (390, 844))
OPEN = "#sf-menu-open"
VISIBLE = "() => { const m = document.getElementById('sf-menu').getBoundingClientRect(); return m.width > 300 && m.height > 300; }"
CLOSES = {
    "Esc": lambda p: p.keyboard.press("Escape"),
    "крестик": lambda p: p.click("[data-sf-menu-close]"),
    "мимо": lambda p: p.mouse.click(p.viewport_size["width"] - 5, 400),
}


def walk(rep, page, tag, js, folder, name):
    """Одна страница в одном режиме: шапка, панель, закрытие."""
    rep.check(standlib.overflow(page) <= 0, f"{tag}: страница не шире экрана", code="overflow")
    box = page.locator(OPEN).bounding_box()
    rep.check(box and min(box["width"], box["height"]) >= 44, f"{tag}: кнопка меню ≥ 44 px")
    row = page.locator("[data-sf-menu-row] li:visible")
    rep.check(row.count() >= 2, f"{tag}: строка разделов видна ({row.count()})")
    tops = {round(row.nth(i).bounding_box()["y"]) for i in range(row.count())}
    rep.check(len(tops) == 1, f"{tag}: разделы в одну строку")
    standlib.a11y_check(rep, page, f"{tag} шапка", scope="header")
    page.click(OPEN)
    standlib.settle(page, js, rep)
    page.wait_for_timeout(200)
    rep.check(page.evaluate(VISIBLE), f"{tag}: панель открыта")
    standlib.a11y_check(rep, page, f"{tag} панель", scope="#sf-menu", minimum=44)
    standlib.shot(page, folder, name)
    if not js:
        page.click("[data-sf-menu-close]")
        rep.check(not page.evaluate(VISIBLE), f"{tag}: без JS крестик закрывает")
        return
    page.keyboard.press("Escape")
    for how, close in CLOSES.items():
        if how == "мимо" and page.viewport_size["width"] <= 1000:
            continue  # панель во весь экран
        back = standlib.focus_returns(page, OPEN, close, opened="#sf-menu[open]")
        rep.check(back, f"{tag}: {how} — фокус на кнопке", code="focus")
        rep.check(not page.evaluate(VISIBLE), f"{tag}: {how} — панель закрыта")


SAFE = """() => {
  const box = document.querySelector('[data-sf-menu-scroll]');
  box.scrollTop = 1e6;
  const a = [...box.querySelectorAll('[data-sf-menu-row-link]')].pop().getBoundingClientRect();
  const b = box.getBoundingClientRect();
  box.scrollTop = 0;
  return { room: b.height, reach: box.scrollHeight >= b.height, last: a.height };
}"""


def special(rep, browser, base, site) -> None:
    """Низкий экран, тёмная тема, касание на планшете, якорь этой же страницы (ревью a11y H1–H5)."""
    for w, h in ((844, 390), (320, 256)):
        page = standlib.open_page(browser, w, h, url=base)
        page.goto(base + "/", wait_until="load")
        page.click(OPEN)
        got = page.evaluate(SAFE)
        rep.check(got["room"] >= 150, f"{site} {w}×{h}: списку панели есть место {got}")
        rep.check(standlib.overflow(page) <= 0, f"{site} {w}×{h}: не шире экрана", code="overflow")
        page.context.close()
    for w, h in ((1440, 900), (390, 844)):
        page = standlib.open_page(browser, w, h, url=base)
        page.goto(base + "/", wait_until="load")
        page.evaluate("document.documentElement.classList.add('dark')")
        page.wait_for_timeout(300)
        standlib.a11y_check(rep, page, f"{site} {w} тёмная шапка", scope="header")
        page.click(OPEN)
        page.wait_for_timeout(300)
        standlib.a11y_check(rep, page, f"{site} {w} тёмная панель", scope="#sf-menu", minimum=44)
        page.context.close()
    ctx = browser.new_context(
        viewport={"width": 1024, "height": 768}, has_touch=True, is_mobile=True, locale="de-DE"
    )
    page = ctx.new_page()
    page.goto(base + "/", wait_until="load")
    page.tap(OPEN)
    link = page.locator("[data-sf-menu-has]").last
    link.tap()
    page.wait_for_timeout(400)
    rep.check(page.evaluate(VISIBLE), f"{site} планшет: касание раздела не уводит со страницы")
    rep.check(link.get_attribute("aria-expanded") == "true", f"{site} планшет: раздел раскрыт")
    ctx.close()
    page = standlib.open_page(browser, 1440, 900, url=base)
    page.goto(base + "/", wait_until="load")
    page.evaluate(
        "() => { document.querySelector('footer').id = 'ziel';"
        " document.querySelector('[data-sf-menu-pane] a').setAttribute('href', '/#ziel'); }"
    )
    page.click(OPEN)
    page.locator("[data-sf-menu-has]").first.hover()
    page.locator("[data-sf-menu-pane] a").first.click()
    page.wait_for_timeout(700)
    rep.check(not page.evaluate(VISIBLE), f"{site}: якорь закрывает панель")
    rep.check(page.evaluate("scrollY") > 200, f"{site}: якорь доводит до места")
    page.context.close()


def main() -> None:
    folder = sys.argv[1]
    sites = sys.argv[2:] or ["shop", "hotel"]
    rep = standlib.Report()
    with standlib.launch() as browser:
        for w, h, lang, js in standlib.matrix(sizes=SIZES):
            for site in sites:
                base = f"http://{site}.{standlib.BASE_DOMAIN}:{PORT}"
                page = standlib.open_page(browser, w, h, js=js, lang=lang, url=base)
                page.route(re.compile(r"^https://"), lambda r: r.abort())
                tag = f"{site} {w} {lang} {'JS' if js else 'без JS'}"
                page.goto(base + "/", wait_until="load")
                got = page.get_attribute("html", "lang")
                rep.check(got == lang, f"{tag}: язык страницы {got}")
                walk(rep, page, tag, js, folder, tag.replace(" ", "-"))
                rep.check(not page.js_errors, f"{tag}: ошибок JS нет {page.js_errors[:1]}")
                page.context.close()
        for site in sites:
            special(rep, browser, f"http://{site}.{standlib.BASE_DOMAIN}:{PORT}", site)
    rep.finish("FB-34.3 меню")


if __name__ == "__main__":
    main()

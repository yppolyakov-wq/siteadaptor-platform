"""FB-34: стенд единой ширины витрины — края страниц против краёв шапки.

    uv run python manage.py seed_demo_tenants --kit online_shop friseur hotel --jobs 3
    python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb34_width_stand.py <папка> [демо …] [--shots]

Проверяет: содержимое не шире шапки и начинается от её левого края, страница не шире экрана.
Баннер главной на весь экран — исключение (`.w-screen`).
"""

import os
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import standlib  # noqa: E402

PORT = os.environ.get("STAND_PORT", "8000")
WIDTHS = ((2560, 1300), (1920, 1080), (1600, 1000), (1440, 900), (390, 844))
SHOTS = (1600, 390)
#: демо → страницы; «>» — первая ссылка этого вида со страницы слева
SITES = {
    "onlineshop": [
        "/",
        "/sortiment/",
        "/sortiment/>/sortiment/[^/?]+/[^/?]+/$",
        "/warenkorb/",
        "/ueber-uns/",
        "/impressum/",
        "/versand/",
        "/nachricht/",
        "/newsletter/",
        "/widerruf/",
    ],
    "friseur": ["/", "/termin/", "/>/leistung/[0-9a-f-]{36}/$", "/team/", "/konto/login/"],
    "hotel": ["/", "/unterkunft/", "/unterkunft/>/unterkunft/[^/?]+/$", "/hausordnung/"],
    "handwerker": ["/", "/anfrage/"],
}
MEASURE = """() => {
  const head = document.querySelector('header [class*="max-w-"][class*="mx-auto"]');
  const main = document.querySelector('main');
  if (!head || !main) return null;
  const pad = 16, h = head.getBoundingClientRect();
  let l = 1e9, r = 0;
  for (const el of main.querySelectorAll('*')) {
    if (el.closest('.w-screen, dialog, [hidden], [class*="overflow-x-auto"], [data-slider]')) continue;
    const b = el.getBoundingClientRect();
    if (b.width < 2 || b.height < 2 || getComputedStyle(el).display === 'contents') continue;
    l = Math.min(l, b.left); r = Math.max(r, b.right);
  }
  return {l: Math.round(l), r: Math.round(r), hl: Math.round(h.left + pad), hr: Math.round(h.right - pad)};
}"""


def main() -> int:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    rep = standlib.Report()
    hosts = dict(p.split("=") for p in os.environ.get("STAND_HOSTS", "").split(",") if p)
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path="/opt/pw-browsers/chromium",
            args=["--host-resolver-rules=MAP *.siteadaptor.de 127.0.0.1"],
        )
        only = [a for a in sys.argv[2:] if a in SITES] or list(SITES)
        for site, pages in ((s, SITES[s]) for s in only):
            base = f"http://{hosts.get(site, site + '.siteadaptor.de')}:{PORT}"
            for width, height in WIDTHS:
                page = browser.new_page(viewport={"width": width, "height": height}, locale="de-DE")
                page.route(re.compile(r"^https://"), lambda r: r.abort())
                for n, spec in enumerate(pages):
                    url, _, want = spec.partition(">")
                    tag = f"{site} {width} {spec}"
                    answer = page.goto(base + url, wait_until="load")
                    if want:
                        links = page.eval_on_selector_all(
                            "main a[href]", "e => e.map(a => a.pathname)"
                        )
                        found = [x for x in links if re.search(want, x)]
                        if not found:
                            rep.check(False, f"{tag}: ссылка есть")
                            continue
                        answer = page.goto(base + found[0], wait_until="load")
                    if answer.status != 200:
                        rep.check(False, f"{tag}: ответ {answer.status}")
                        continue
                    m = page.evaluate(MEASURE)
                    ok = m and abs(m["l"] - m["hl"]) <= 2 and m["r"] <= m["hr"] + 2
                    rep.check(bool(ok), f"{tag}: края по шапке {m}")
                    extra = page.evaluate("document.documentElement.scrollWidth - innerWidth")
                    rep.check(extra <= 0, f"{tag}: без прокрутки вбок ({extra})")
                    if width in SHOTS and "--shots" in sys.argv:
                        page.screenshot(path=str(out / f"{site}-{width}-{n}.png"))
                page.close()
        browser.close()
    return rep.finish()


if __name__ == "__main__":
    sys.exit(main())

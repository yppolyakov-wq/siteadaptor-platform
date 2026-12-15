"""FB-33 стопка 28, срез 28c: стенд блокирующего CSP витрины (`CSP_ENFORCE_STOREFRONT`).

Сервер стенда поднимается С ФЛАГОМ — проверяется настоящий заголовок middleware, а не подмена:

    createdb platform_s28_stand; DB_NAME=platform_s28_stand manage.py migrate_schemas --shared
    DB_NAME=platform_s28_stand manage.py seed_demo_tenants --kit shop restaurant friseur hotel --jobs 3
    DB_NAME=platform_s28_stand CSP_ENFORCE_STOREFRONT=1 DB_CONN_MAX_AGE=0 \\
        python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb33_s28_csp_stand.py <папка> [kit-хост …]

По каждому демо-бизнесу: главная → ссылки витрины того же хоста (до `MAX_PATHS`) + `/konto/`. На каждой
странице: заголовок `Content-Security-Policy` (блокирующий) без `'unsafe-inline'` в `script-src`, ноль событий
`securitypolicyviolation` по `script-src*`, без ошибок JS; кабинетный путь — Report-Only. Обработчик
`form[data-confirm]` (konto, удаление данных) жив под блокирующим CSP: отмена `confirm` — форма не уходит.
1440, de, с JS (без JS скрипты не исполняются — CSP нечего проверять).
"""

from __future__ import annotations

import os
import sys
from urllib.parse import urlsplit

import standlib as sl

HOSTS = sys.argv[2:] or ["shop", "restaurant-demo", "friseur", "hotel"]
PORT = os.environ.get("STAND_PORT", "8000")
MAX_PATHS = 12
SKIP = (
    "/dashboard/",
    "/accounts/",
    "/catalog/",
    "/promotions/",
    "/imports/",
    "/crm/",
    "/start/",
    "/tg/",
    "/media/",
)
LISTEN = """
window.__csp = [];
document.addEventListener('securitypolicyviolation', e => window.__csp.push(
  e.violatedDirective + ' ' + (e.blockedURI || '') + ' ' + (e.sourceFile || '') + ':' + e.lineNumber
  + ' «' + (e.sample || '') + '» ' + location.pathname));
"""
CONFIRM_PROBE = """() => new Promise(done => {
  const f = document.createElement('form');
  f.method = 'post'; f.action = '/__csp_probe__/'; f.setAttribute('data-confirm', 'Sicher?');
  // на window — после делегированного обработчика витрины на document (всплытие)
  const seen = ev => { window.removeEventListener('submit', seen);
    const verdict = ev.defaultPrevented ? 'blocked' : 'sent'; ev.preventDefault(); done(verdict); };
  window.addEventListener('submit', seen);
  document.body.appendChild(f);
  f.requestSubmit();
})"""


def links(page, base) -> list[str]:
    host = urlsplit(base).netloc
    found = page.eval_on_selector_all("a[href]", "els => els.map(a => a.href)")
    out = []
    for href in found:
        parts = urlsplit(href)
        if parts.netloc != host or parts.query or parts.path.startswith(SKIP):
            continue
        if parts.path.endswith((".svg", ".pdf", ".ics", ".xml", ".txt", ".json")):
            continue
        if parts.path not in out:
            out.append(parts.path)
    return out[:MAX_PATHS]


def check_page(rep, page, url, tag, *, enforced=True):
    resp = page.goto(url)
    # не `sl.settle`: его `wait_for_function` со строкой Playwright исполняет через eval в странице —
    # под блокирующим CSP это даёт ложное нарушение `script-src eval` (находка прогона 28c)
    page.wait_for_load_state("load")
    status = resp.status if resp else 0
    rep.check(status < 400, f"{tag}: ответ {status}", code="status")
    headers = resp.headers if resp else {}
    csp = headers.get("content-security-policy", "")
    if enforced:
        script_src = next((p for p in csp.split(";") if p.strip().startswith("script-src")), "")
        rep.check(
            bool(script_src) and "'unsafe-inline'" not in script_src and "'nonce-" in script_src,
            f"{tag}: блокирующий CSP с nonce, без 'unsafe-inline' в script-src",
            code="enforce",
        )
    else:
        rep.check(
            not csp and "content-security-policy-report-only" in headers,
            f"{tag}: Report-Only",
            code="ro",
        )
    page.wait_for_timeout(300)
    bad = [v for v in page.evaluate("window.__csp || []") if v.startswith("script-src")]
    rep.check(
        not bad, f"{tag}: нарушений script-src нет ({bad[:3]})", sigs=bad[:1], code="violation"
    )
    rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})", code="js")
    page.js_errors.clear()


def main():
    out_dir = sys.argv[1] if len(sys.argv) > 1 else "/tmp/s28c"
    rep = sl.Report()
    with sl.launch() as browser:
        for slug in HOSTS:
            base = f"http://{slug}.{sl.BASE_DOMAIN}:{PORT}"
            page = sl.open_page(browser, 1440, 900, js=True, lang="de", url=base)
            page.context.add_init_script(LISTEN)
            check_page(rep, page, base + "/", f"{slug} /")
            sl.shot(page, out_dir, f"s28c_{slug}_home")
            for path in links(page, base):
                if path != "/":
                    check_page(rep, page, base + path, f"{slug} {path}")
            konto = page.goto(
                base + "/konto/"
            )  # не `page.request`: он идёт мимо подмены хостов браузера
            if konto is not None and konto.status == 404:
                rep.note(f"{slug} /konto/: кабинета покупателя у бизнеса нет (404)")
            else:
                check_page(rep, page, base + "/konto/", f"{slug} /konto/")
            page.goto(base + "/")
            page.once("dialog", lambda d: d.dismiss())
            verdict = page.evaluate(CONFIRM_PROBE)
            rep.check(
                verdict == "blocked",
                f"{slug}: data-confirm, отмена — форма не уходит ({verdict})",
                code="confirm",
            )
            resp = page.goto(base + "/dashboard/")
            rep.check(
                resp is not None and "content-security-policy" not in resp.headers,
                f"{slug} /dashboard/: не блокирующий",
                code="cabinet",
            )
            page.context.close()
    rep.finish()


if __name__ == "__main__":
    main()

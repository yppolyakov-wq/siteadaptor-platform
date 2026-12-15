"""FB-33 стопка 28, волна C (28-C): стенд «Menü» без JS (28f) и две вкладки Студии (28g), 1440/390, de.

Что проверяет (план `docs/fb33-stack28-plan-2026-12-14.md` §1.3):
- 28f, без JS: на `/dashboard/site/menu/` сетка редактора (`[data-menu-editor]`) и «Speichern» скрыты,
  подсказка `<noscript>` (`[data-menu-nojs]`) видна; принудительная отправка формы (пустой `menus_json`)
  меню в базе не меняет; с JS — редактор виден (скрипт снял `hidden`);
- 28g: две вкладки Студии (`/dashboard/site/home/`, одна сессия). Вкладка A меняет фото C-блока `image`
  (патч `site-cblock-photo-edit`, как кнопка на канве), вкладка B со старой формой правит заголовок —
  автосохранение черновика (`site-preview-draft`) не откатывает фото в `_draft`; затем «Save» из B —
  опубликованное фото = новое (не старое из формы B); после перезагрузки B поля `cb_<id>_url` и `url0`
  несут новый адрес;
- без горизонтальной прокрутки, без ошибок JS, `a11y_check` (кабинет — 44).

Запуск (своя стенд-БД; тенант `ptx` ставит `scripts/text_pages_stand.py --setup`):
    DB_NAME=<стенд-БД> uv run python scripts/fb33_s28c_stand.py --setup
    DB_NAME=<стенд-БД> DB_CONN_MAX_AGE=0 python manage.py runserver 0.0.0.0:8000 \\
        --settings=config.settings.stand --noreload
    DB_NAME=<стенд-БД> uv run --no-project --with playwright python scripts/fb33_s28c_stand.py <папка>
`--setup` кладёт C-блок `image` с id `s28c-img` (адрес `/static/s28c-old.png`) в опубликованное и меню
шапки с одним пунктом; стенд пишет фото и черновик — перед повтором снова `--setup`.
Итог: «N ✓, M ✗». Не входит в CI (там нет браузера).
"""

from __future__ import annotations

import json
import subprocess
import sys

import standlib as sl

OUT = sys.argv[1] if len(sys.argv) > 1 else "/tmp/fb33_s28c_shots"
BID = "s28c-img"
OLD_URL = "/static/s28c-old.png"
SIZES = ((1440, 900), (390, 844))

SETUP = f"""
from django_tenants.utils import schema_context
from apps.tenants.models import Tenant
from apps.tenants import siteconfig
t = Tenant.objects.get(schema_name="ptx")
cfg = siteconfig.normalize(t.site_config or {{}})
cfg["sections"] = [s for s in cfg.get("sections", []) if s.get("id") != "{BID}"]
cfg["sections"].append({{"key": "image", "id": "{BID}", "enabled": True, "order": 90,
                         "data": {{"url": "{OLD_URL}", "caption": "S28C"}}}})
cfg["menus"] = {{"top": {{"items": [{{"label": "S28C Punkt", "type": "url", "target": "/termin/"}}]}}}}
raw = siteconfig.normalize(cfg)
Tenant.objects.filter(pk=t.pk).update(site_config=raw)
print("READY", [s.get("data", {{}}).get("url") for s in raw["sections"] if s.get("id") == "{BID}"])
"""

STATE = f"""
import json
from apps.tenants.models import Tenant
c = Tenant.objects.get(schema_name="ptx").site_config or {{}}
def url(cfg):
    for s in (cfg or {{}}).get("sections", []):
        if isinstance(s, dict) and s.get("id") == "{BID}":
            return (s.get("data") or {{}}).get("url")
print("STATE" + json.dumps({{"pub": url(c), "draft": url(c.get("_draft")),
                             "menus": json.dumps(c.get("menus"), sort_keys=True)}}))
"""


def _shell(code: str) -> str:
    out = subprocess.run(
        [sys.executable, "manage.py", "shell", "--settings=config.settings.stand", "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    return out.stdout + out.stderr[-800:]


def _state() -> dict:
    out = _shell(STATE)
    line = next((x for x in out.splitlines() if x.startswith("STATE")), "")
    return json.loads(line[5:]) if line else {}


PATCH_JS = """async ([bid]) => {
  const c = document.createElement('canvas'); c.width = 40; c.height = 30;
  c.getContext('2d').fillRect(0, 0, 40, 30);
  const blob = await new Promise(r => c.toBlob(r, 'image/png'));
  const fd = new FormData(); fd.append('pk', bid); fd.append('image', blob, 's28c.png');
  const token = document.querySelector('#home-form [name=csrfmiddlewaretoken]').value;
  const r = await fetch('/dashboard/site/cblock-photo/', {method: 'POST', body: fd,
    headers: {'X-CSRFToken': token, 'X-Requested-With': 'fetch'}});
  return {status: r.status, body: await r.json().catch(() => null)};
}"""


def _page_checks(rep, page, tag, name):
    over = sl.overflow(page)
    rep.check(over <= 0, f"{tag}: без гор. скролла ({over}px)", code="overflow")
    rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})", code="js")
    sl.a11y_check(rep, page, tag, minimum=44)
    sl.shot(page, OUT, name)


def menu_pass(rep, browser, w, h, js):
    tag = f"28f {w} de {'js' if js else 'nojs'}"
    page = sl.open_page(browser, w, h, js=js, lang="de")
    if rep.check(sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), f"{tag}: вход"):
        before = _state().get("menus")
        resp = page.goto(sl.BASE_URL + "/dashboard/site/menu/")
        sl.settle(page, js, rep)
        rep.check(resp.status < 400, f"{tag}: ответ {resp.status}", code="status")
        editor_vis = page.locator("[data-menu-editor]").is_visible()
        save_vis = page.locator("#menu-form button[type=submit]").is_visible()
        if js:
            rep.check(
                editor_vis and save_vis, f"{tag}: редактор и «Save» видны (скрипт снял hidden)"
            )
        else:
            rep.check(not editor_vis, f"{tag}: сетка редактора скрыта")
            rep.check(not save_vis, f"{tag}: «Save» скрыт")
            rep.check(
                page.locator("[data-menu-nojs]").is_visible(), f"{tag}: подсказка <noscript> видна"
            )
            # форма уйдёт и без кнопки (Enter/ассистивные средства) — шлём её же поля из вкладки с JS
            # той же сессии (`page.request` мимо правил хоста Chromium)
            fields = {
                el.get_attribute("name"): el.get_attribute("value") or ""
                for el in page.locator("#menu-form input[type=hidden][name]").all()
            }
            helper = page.context.browser.new_context(java_script_enabled=True)
            helper.add_cookies(page.context.cookies())
            hp = helper.new_page()
            hp.goto(sl.BASE_URL + "/dashboard/site/menu/")
            status = hp.evaluate(
                """async (f) => { const r = await fetch('/dashboard/site/menu/', {method: 'POST',
                  body: new URLSearchParams(f), redirect: 'manual'}); return r.status; }""",
                fields,
            )
            helper.close()
            # `redirect: 'manual'` — переадресация видна как 0 (opaqueredirect)
            rep.check(status in (0, 200, 302), f"{tag}: отправка формы без JS — ответ {status}")
            after = _state().get("menus")
            rep.check(
                bool(before) and "S28C Punkt" in after and after == before,
                f"{tag}: меню не стёрто ({after[:120]})",
            )
        _page_checks(rep, page, tag, f"s28c_menu_{w}_{'js' if js else 'nojs'}")
    page.context.close()


def studio_pass(rep, browser, w, h):
    tag = f"28g {w} de js"
    _shell(SETUP)
    a = sl.open_page(browser, w, h, js=True, lang="de")
    if not rep.check(sl.login(a, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), f"{tag}: вход"):
        a.context.close()
        return
    b = a.context.new_page()
    b.js_errors = []
    b.on("pageerror", lambda e: b.js_errors.append(str(e)[:160]))
    for p in (a, b):
        p.goto(sl.BASE_URL + "/dashboard/site/home/")
        sl.settle(p, True, rep)
    url_sel = f"#home-form [name='cb_{BID}_url']"
    url0_sel = f"#home-form [name='cb_{BID}_url0']"
    rep.check(b.locator(url0_sel).count() == 1, f"{tag}: у C-блока есть скрытое url0")
    rep.check(
        b.locator(url0_sel).get_attribute("value") == OLD_URL, f"{tag}: url0 = исходный адрес"
    )
    res = a.evaluate(PATCH_JS, [BID])
    new_url = (res.get("body") or {}).get("url") or ""
    rep.check(res.get("status") == 200 and new_url, f"{tag}: вкладка A заменила фото ({res})")
    st = _state()
    rep.check(
        st.get("pub") == new_url, f"{tag}: опубликовано новое фото после патча ({st.get('pub')})"
    )
    # вкладка B (форма со старым адресом) правит текст → автосохранение черновика
    title = b.locator(
        f"#home-form [name='cb_{BID}_title'], #home-form [name='cb_{BID}_caption']"
    ).first
    if title.count():
        with b.expect_response(
            lambda r: "/dashboard/site/preview/draft/" in r.url, timeout=10000
        ) as rr:
            # поле в свёрнутой панели строки — правка как от ввода (событие input/change формы)
            title.evaluate(
                "el => { el.value = 'S28C neu'; ['input', 'change'].forEach(t =>"
                " el.dispatchEvent(new Event(t, {bubbles: true}))); }"
            )
        rep.check(rr.value.status < 400, f"{tag}: черновик B сохранён ({rr.value.status})")
        b.wait_for_timeout(500)
        st = _state()
        rep.check(
            st.get("draft") in (None, new_url),
            f"{tag}: черновик B не откатил фото ({st.get('draft')})",
        )
    else:
        rep.note("28g: у блока image нет текстового поля в форме — автосохранение не проверено")
    # «Save» из вкладки B
    with b.expect_navigation():
        # «Save» шапки (на 390 — за краем экрана) — отправка формы как от кнопки (событие submit)
        b.locator("#home-form").evaluate(
            "f => f.requestSubmit(document.querySelector('button[type=submit][form=home-form]'))"
        )
    b.wait_for_load_state()
    st = _state()
    rep.check(
        st.get("pub") == new_url, f"{tag}: Save из B не откатил фото ({st.get('pub')} ≠ {new_url})"
    )
    b.goto(sl.BASE_URL + "/dashboard/site/home/")
    sl.settle(b, True, rep)
    rep.check(
        b.locator(url_sel).get_attribute("value") == new_url,
        f"{tag}: после перезагрузки url = новое",
    )
    rep.check(
        b.locator(url0_sel).get_attribute("value") == new_url,
        f"{tag}: после перезагрузки url0 = новое",
    )
    for p, n in ((a, "a"), (b, "b")):
        _page_checks(rep, p, f"{tag} {n}", f"s28c_studio_{w}_{n}")
    a.context.close()


def main():
    if "--setup" in sys.argv:
        out = _shell(SETUP)
        print(out)
        sys.exit(0 if "READY" in out else 1)
    rep = sl.Report()
    with sl.launch() as browser:
        _shell(SETUP)
        for w, h in SIZES:
            for js in (False, True):
                menu_pass(rep, browser, w, h, js)
        for w, h in SIZES:
            studio_pass(rep, browser, w, h)
    rep.finish("fb33_s28c_stand")


if __name__ == "__main__":
    main()

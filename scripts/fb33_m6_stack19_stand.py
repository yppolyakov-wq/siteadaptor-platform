"""FB-33 стопка 19 (M6g2): стенд экрана «Seitenaufbau» новых видов своей структуры.

Kombi, Blogbeitrag, Lehrer и своя страница (`text@seite:<slug>`) — по образцу
`scripts/fb33_m6_struktur_stand.py` (план `docs/fb33-stack19-plan-2026-12-02.md` §4.1 M6g2, §6):

- `pages` — матрица 1440/390 × de/ru × без JS/с JS: экран каждого вида — ответ 200, плашка
  «wie alle …» (A), «⋯» у строк, без гор. скролла и ошибок JS, `a11y_check`, скриншоты;
- `a2` — первая правка → B и A2 в живой области; «Speichern» → своя (B), `focus_kept`; сброс
  («Zur gemeinsamen Struktur zurück»): отказ сети в окне → сообщение, `focus_kept`; повтор → A,
  `focus_kept`; «Speichern» → снова «наследует», `focus_kept`;
- `save_focus` — цель фокуса после «Speichern» по исходу (ревью M6g2 H2): конфликт (страницу
  сохранили в другой сессии) → текст конфликта; отказ записи (черновик цел, `role="alert"`) →
  «Speichern»; запись — заголовок схемы;
- `readonly` — сотрудник без права на объект (`website.edit` есть, права формы вида нет): плашка
  «Nur ansehen», нет «⋯», «Block hinzufügen», «Speichern»;
- `rows` — строка «Seite im Shop» в четырёх формах ведёт в экран своей страницы объекта.

    uv run python scripts/text_pages_stand.py --setup              # тенант ptx, один раз
    uv run python scripts/fb33_m6_stack19_stand.py --setup         # объекты стенда (идемпотентно)
    DB_CONN_MAX_AGE=0 python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb33_m6_stack19_stand.py <папка>

Установщик структуры объектов не пишет (новые объекты рождаются «наследует»); общим хостам
видов без блоков кладёт по текстовому блоку, чтобы у первой строки был «⋯». Данные — в
`fb33_m6_stack19_stand.json` во временной папке (стенд читает его без Django). Не входит в CI.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from urllib.parse import quote

import standlib as sl

DATA = os.path.join(tempfile.gettempdir(), "fb33_m6_stack19_stand.json")
RO = "ro19@ptx.test"
AUFBAU = "/dashboard/site/aufbau/"
A2 = "Diese Seite hat jetzt eine eigene Struktur."
KINDS = ("combo", "blog_post", "teacher", "text")
#: у учителя и своей страницы в состоянии A строк с «⋯» нет: блоки общего типа — пунктиром
#: «dort bearbeiten» (как у товара), текст своей страницы закреплён; первая правка — «＋ Block»
MORE_KINDS = ("combo", "blog_post")
#: «Speichern» и сброс — фокус не на body и на телефоне (решение владельца, M6g2)
A2_SIZES = ((1440, 900), (390, 844))
ROW = "[data-object-page-row]"

SETUP = f"""
import json
from django.contrib.auth import get_user_model
from django.db import connection
from django.urls import reverse
from django.utils import timezone
from apps.tenants.models import Tenant
from apps.tenants import siteconfig
from apps.core import object_structure as os_
from apps.core.models import ContentPage, Membership

t = Tenant.objects.get(schema_name="ptx")
Tenant.objects.filter(pk=t.pk).update(disabled_modules=[])
t.refresh_from_db()
connection.set_tenant(t)
from apps.catalog.models import Combo
from apps.events.models import BlogPost, Teacher

U = get_user_model()
ro = U.objects.filter(email={RO!r}).first()
if ro is None:
    ro = U.objects.create_user(username="m6-ro19", email={RO!r}, password={sl.PASSWORD!r})
Membership.objects.update_or_create(user=ro, defaults={{
    "role": Membership.ROLE_STAFF,
    "permissions": {{
        "add": ["website.view", "website.edit", "sortiment.view", "marketing.view"],
        "remove": ["sortiment.edit", "marketing.edit", "seiten.edit"],
    }},
}})

combo = Combo.objects.filter(name="Menü M6g2").first() or Combo.objects.create(
    name="Menü M6g2", price="19.00")
post = BlogPost.objects.filter(slug="m6g2-beitrag").first() or BlogPost.objects.create(
    title="Beitrag M6g2", slug="m6g2-beitrag", body="Text", is_published=True,
    published_at=timezone.now())
teacher = Teacher.objects.filter(name="Lehrerin M6g2").first() or Teacher.objects.create(
    name="Lehrerin M6g2")
page = ContentPage.objects.filter(slug="m6g2-seite").first() or ContentPage.objects.create(
    slug="m6g2-seite", title="Seite M6g2", body="<p>Haupttext</p>", is_published=True)
objs = {{"combo": combo, "blog_post": post, "teacher": teacher, "text": page}}

# общим хостам без блоков — по текстовому блоку (у первой строки экрана будет «⋯»)
cfg = dict(t.site_config or {{}})
pb = dict(cfg.get("page_blocks") or {{}})
for kind in objs:
    host = os_.KINDS[kind].shared
    if host and not pb.get(host):
        pb[host] = [{{"key": "text", "id": "pb-m6g2-" + kind, "enabled": True,
                     "data": {{"title": "Für alle " + kind}}}}]
cfg["page_blocks"] = pb
Tenant.objects.filter(pk=t.pk).update(site_config=siteconfig.normalize(cfg))

out = {{"codes": {{}}, "edit": {{}}, "state": {{}}}}
for kind, obj in objs.items():
    obj.refresh_from_db()
    r = os_.ref(kind, obj)
    out["codes"][kind] = os_.code_of(r, obj)
    out["edit"][kind] = reverse(os_.KINDS[kind].edit_route, kwargs={{"pk": obj.pk}})
    out["state"][kind] = os_.state_of(obj)
print("M6DATA " + json.dumps(out))
"""


def setup() -> None:
    """Объекты стенда (идемпотентно); вызывать проектным Python (`uv run python …`)."""
    res = subprocess.run(
        [sys.executable, "manage.py", "shell", "--settings=config.settings.stand", "-c", SETUP],
        capture_output=True,
        text=True,
        check=False,
    )
    line = next((x for x in res.stdout.splitlines() if x.startswith("M6DATA ")), "")
    if not line:
        print(res.stdout[-1500:], res.stderr[-3000:])
        sys.exit(1)
    with open(DATA, "w", encoding="utf-8") as fh:
        fh.write(line[len("M6DATA ") :])
    print("READY", DATA, line[:400])


def data() -> dict:
    with open(DATA, encoding="utf-8") as fh:
        return json.load(fh)


def screen(code: str) -> str:
    return f"{sl.BASE_URL}{AUFBAU}?seite={quote(code)}"


def own_state(page) -> str:
    return page.get_attribute("[data-schema-own]", "data-schema-own") or ""


def live_text(page, wait=1200) -> str:
    page.wait_for_timeout(wait)
    return page.eval_on_selector("[data-schema-live]", "n => n.textContent.trim()")


def discard(page, code) -> None:
    page.goto(screen(code))
    btn = page.locator('[data-schema-draftbar] button[name="op"][value="discard"]')
    if btn.count():
        with page.expect_navigation():
            btn.first.click()


def make_draft(page, code) -> bool:
    """Первая правка: «⋯» первой строки с «Ausblenden»/«Einblenden» → переключить; строк с
    «⋯» нет (учитель, своя страница) — «＋ Block» в конце → «Text» → «Fertig» окна (A2
    повторяется в области схемы)."""
    page.goto(screen(code))
    more = page.locator('[data-schema-lines] [data-schema-more]:has(button[value="toggle"])').first
    if more.count():
        more.locator("summary").click()
        with page.expect_navigation():
            more.locator('button[value="toggle"]').click()
        return True
    add = page.locator('details[data-schema-add="end"]').first
    if not add.count():
        return False
    add.locator("summary").click()
    with page.expect_navigation():
        add.locator('button[name="type"][value="text"]').first.click()
    done = page.locator('button[name="op"][value="window_done"]:visible').first
    if not done.count():
        return False
    with page.expect_navigation():
        done.click()
    return True


def save(page) -> None:
    btn = page.locator('[data-schema-draftbar] button[name="op"][value="save"]').first
    with page.expect_navigation():
        btn.click()
    page.wait_for_load_state()


#: id активного элемента; «Speichern» полосы черновика — `save`; body — ""
FOCUSED = (
    "(() => { const a = document.activeElement; if (!a || a === document.body) return ''; "
    "if (a.matches('[data-schema-draftbar] button[value=\"save\"]')) return 'save'; "
    "return a.id || a.tagName.toLowerCase(); })()"
)
#: отказ записи без конфликта (строку держит другая запись) — сообщение сервера
REFUSED = "Bitte einen Moment warten und erneut versuchen."


def focused(page, timeout=1500) -> str:
    """Цель фокуса после перезагрузки: скрипт ставит её сразу и ещё раз на `load`."""
    page.wait_for_load_state()
    waited, got = 0, page.evaluate(FOCUSED)
    while waited < timeout:
        page.wait_for_timeout(100)
        waited += 100
        got = page.evaluate(FOCUSED)
    return got


def reset_to_shared(page, code) -> None:
    """Страница снова «как у всех» (A): черновик снят, своя копия сброшена и сохранена."""
    discard(page, code)
    if own_state(page) == "a":
        return
    page.click("[data-schema-reset]")
    page.wait_for_selector("dialog[open][data-schema-reset-dialog]", timeout=5000)
    btn = page.locator('dialog[open] [data-schema-reset-confirm] button[name="op"][value="reset"]')
    with page.expect_response(lambda r: r.request.method == "POST"):
        btn.click()
    page.wait_for_function("!document.querySelector('dialog[open]')", timeout=5000)
    if page.locator('[data-schema-draftbar] button[value="save"]').count():
        save(page)


#: отказ на странице после перехода: сообщение сервера `role="alert"` в плашках схемы — до
#: скриптов страницы (наблюдатель срабатывает раньше выполнения внешнего скрипта)
INJECT_REFUSAL = (
    "(() => { let on = null; try { on = sessionStorage.getItem('standRefuse'); "
    "sessionStorage.removeItem('standRefuse'); } catch (e) { return; } if (!on) return; "
    "new MutationObserver((ms, obs) => { const box = document.querySelector("
    "'[data-schema-messages]'); if (!box) return; const m = document.createElement('div'); "
    "m.setAttribute('role', 'alert'); m.textContent = on; box.prepend(m); obs.disconnect(); })"
    ".observe(document, { childList: true, subtree: true }); })()"
)


def refuse_once(page):
    """Отказ записи: POST «Speichern» уходит на сервер как GET экрана (черновик цел), экран —
    с сообщением отказа `role="alert"`, как у «Bitte einen Moment warten» (строку держит
    другая запись). Подменять сам документ (`fulfill`) нельзя: Chromium считает его внешним и
    не грузит скрипты с loopback (Private Network Access). Возвращает снятие перехвата."""
    done: list = []

    def handle(route):
        if route.request.method != "POST" or done:
            route.continue_()
            return
        done.append(True)
        route.continue_(method="GET")

    page.add_init_script(INJECT_REFUSAL)
    page.evaluate("m => sessionStorage.setItem('standRefuse', m)", REFUSED)
    page.route("**/dashboard/site/aufbau/**", handle)
    return lambda: page.unroute("**/dashboard/site/aufbau/**", handle)


def save_focus(rep, browser, d, out) -> None:
    kind = "combo"
    code = d["codes"][kind]
    for (w, h), lang in ((size, lang) for size in A2_SIZES for lang in sl.LANGS):
        tag = f"focus {kind} {w} {lang}"
        page = sl.open_page(browser, w, h, js=True, lang=lang)
        sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD)
        reset_to_shared(page, code)
        if not rep.check(make_draft(page, code), f"{tag}: правка", code="focus"):
            page.context.close()
            continue
        # конфликт: ту же страницу сохранили в другой сессии
        other = sl.open_page(browser, w, h, js=True, lang=lang)
        sl.login(other, sl.BASE_URL, sl.EMAIL, sl.PASSWORD)
        discard(other, code)
        rep.check(make_draft(other, code), f"{tag}: правка в другой сессии", code="focus")
        save(other)
        other.context.close()
        save(page)
        rep.check(
            page.locator("[data-schema-conflict]").count() == 1,
            f"{tag}: конфликт — форма «Trotzdem speichern»",
            code="focus-conflict",
        )
        got = focused(page)
        rep.check(
            got == "schema-conflict-text",
            f"{tag}: конфликт — фокус на тексте конфликта ({got!r})",
            code="focus-conflict",
        )
        rep.check(
            page.get_attribute("[data-schema-conflict]", "aria-describedby")
            == "schema-conflict-text",
            f"{tag}: форма конфликта описана текстом",
            code="focus-conflict",
        )
        sl.shot(page, out, f"s19_focus_conflict_{w}_{lang}")
        # отказ записи без конфликта: черновик цел — фокус на «Speichern»
        reset_to_shared(page, code)
        make_draft(page, code)
        unroute = refuse_once(page)
        save(page)
        unroute()
        said = page.inner_text("[data-schema-messages]").strip()
        bar = page.locator('[data-schema-draftbar] button[value="save"]').count()
        rep.check(
            REFUSED in said and bar == 1,
            f"{tag}: отказ — сообщение и черновик ({said[:60]!r}, «Speichern» ×{bar})",
            code="focus-refuse",
        )
        got = focused(page)
        rep.check(
            got == "save", f"{tag}: отказ — фокус на «Speichern» ({got!r})", code="focus-refuse"
        )
        # запись: фокус на заголовке схемы
        save(page)
        got = focused(page)
        rep.check(
            got == "schema-title",
            f"{tag}: запись — фокус на заголовке ({got!r})",
            code="focus-save",
        )
        reset_to_shared(page, code)
        rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})", code="js")
        page.context.close()


# ───────── сценарии ─────────


def pages(rep, browser, d, out) -> None:
    for w, h, lang, js in sl.matrix():
        page = sl.open_page(browser, w, h, js=js, lang=lang)
        tag = f"{w} {lang} {'js' if js else 'nojs'}"
        if not rep.check(sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), f"{tag}: вход"):
            page.context.close()
            continue
        for kind in KINDS:
            t = f"{tag} {kind}"
            resp = page.goto(screen(d["codes"][kind]))
            sl.settle(page, js, rep)
            rep.check(resp.status == 200, f"{t}: ответ {resp.status}", code="status")
            rep.check(own_state(page) == "a", f"{t}: плашка A ({own_state(page)!r})", code="plate")
            more = page.locator('[data-schema-lines] summary[id^="schema-more-"]').count()
            if kind in MORE_KINDS:
                rep.check(more > 0, f"{t}: «⋯» у строк ({more})", code="more")
            shared = page.locator("[data-schema-lines] [data-schema-shared]").count()
            rep.check(shared > 0, f"{t}: блоки общего типа пунктиром ({shared})", code="shared")
            rep.check(
                page.locator("[data-schema-readonly]").count() == 0,
                f"{t}: владельцу — без «Nur ansehen»",
                code="readonly",
            )
            over = sl.overflow(page)
            rep.check(over <= 0, f"{t}: без гор. скролла ({over}px)", code="overflow")
            rep.check(not page.js_errors, f"{t}: без ошибок JS ({page.js_errors[:2]})", code="js")
            sl.a11y_check(rep, page, t, scope="main", minimum=44)
            sl.shot(page, out, f"s19_{kind}_{w}_{lang}_{'js' if js else 'nojs'}")
        page.context.close()


def a2_flow(rep, browser, d, out) -> None:
    for kind in KINDS:
        code = d["codes"][kind]
        for (w, h), lang in ((size, lang) for size in A2_SIZES for lang in sl.LANGS):
            tag = f"a2 {kind} {w} {lang}"
            page = sl.open_page(browser, w, h, js=True, lang=lang)
            sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD)
            discard(page, code)
            rep.check(own_state(page) == "a", f"{tag}: до правки — A", code="a2")
            if not rep.check(make_draft(page, code), f"{tag}: первая правка", code="a2"):
                page.context.close()
                continue
            said = live_text(page)
            rep.check(own_state(page) == "b", f"{tag}: после правки — B", code="a2")
            if lang == "de":
                rep.check(A2 in said, f"{tag}: A2 в живой области ({said!r})", code="a2-live")
            rep.check(bool(said) and "⚠" not in said, f"{tag}: речь ({said!r})", code="a2-live")
            sl.focus_kept(rep, page, f"{tag}: после правки")
            save(page)
            rep.check(own_state(page) == "b", f"{tag}: «Speichern» → своя (B)", code="save")
            rep.check(
                page.locator("[data-schema-draftbar]").count() == 0,
                f"{tag}: после «Speichern» черновика нет",
                code="save",
            )
            sl.focus_kept(rep, page, f"{tag}: после «Speichern»")
            sl.shot(page, out, f"s19_a2_{kind}_{w}_{lang}")
            # сброс к общей (окно): сначала отказ сети — сообщение в окне, фокус не на body
            page.click("[data-schema-reset]")
            page.wait_for_selector("dialog[open][data-schema-reset-dialog]", timeout=5000)
            btn = page.locator(
                'dialog[open] [data-schema-reset-confirm] button[name="op"][value="reset"]'
            )
            page.route(
                "**/dashboard/site/aufbau/**",
                lambda r: r.abort() if r.request.method == "POST" else r.continue_(),
            )
            btn.click()
            page.wait_for_timeout(1200)
            page.unroute("**/dashboard/site/aufbau/**")
            box = page.locator("dialog[open] [data-bwin-msgs]")
            msg = box.inner_text().strip() if box.count() else ""
            rep.check(bool(msg), f"{tag}: отказ — сообщение в окне ({msg[:50]!r})", code="refuse")
            rep.check(own_state(page) == "b", f"{tag}: отказ — страница своя (B)", code="refuse")
            sl.focus_kept(rep, page, f"{tag}: после отказа сброса")
            # → A → «Speichern»
            with page.expect_response(lambda r: r.request.method == "POST"):
                btn.click()
            page.wait_for_function("!document.querySelector('dialog[open]')", timeout=5000)
            rep.check(own_state(page) == "a", f"{tag}: после сброса — A", code="reset")
            sl.focus_kept(rep, page, f"{tag}: после сброса")
            if page.locator('[data-schema-draftbar] button[value="save"]').count():
                save(page)
            rep.check(own_state(page) == "a", f"{tag}: сброс сохранён — A", code="reset")
            rep.check(
                page.locator("[data-schema-draftbar]").count() == 0,
                f"{tag}: после сохранения сброса черновика нет",
                code="reset",
            )
            sl.focus_kept(rep, page, f"{tag}: после «Speichern» сброса")
            rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})", code="js")
            page.context.close()


def readonly(rep, browser, d, out) -> None:
    for w, h, lang, js in sl.matrix():
        page = sl.open_page(browser, w, h, js=js, lang=lang)
        tag = f"ro {w} {lang} {'js' if js else 'nojs'}"
        if not rep.check(sl.login(page, sl.BASE_URL, RO, sl.PASSWORD), f"{tag}: вход"):
            page.context.close()
            continue
        for kind in KINDS:
            t = f"{tag} {kind}"
            resp = page.goto(screen(d["codes"][kind]))
            sl.settle(page, js, rep)
            rep.check(resp.status == 200, f"{t}: ответ {resp.status}", code="ro")
            rep.check(
                page.locator("[data-schema-readonly] #schema-ro-title").count() == 1,
                f"{t}: плашка «Nur ansehen»",
                code="ro",
            )
            for sel, name in (
                ("details[data-schema-more]", "«⋯»"),
                ("details[data-schema-add]", "«Block hinzufügen»"),
                ('button[name="op"][value="save"]', "«Speichern»"),
            ):
                rep.check(page.locator(sel).count() == 0, f"{t}: нет {name}", code="ro")
            over = sl.overflow(page)
            rep.check(over <= 0, f"{t}: без гор. скролла ({over}px)", code="overflow")
            rep.check(not page.js_errors, f"{t}: без ошибок JS ({page.js_errors[:2]})", code="js")
            sl.a11y_check(rep, page, t, scope="main", minimum=44)
            sl.shot(page, out, f"s19_ro_{kind}_{w}_{lang}_{'js' if js else 'nojs'}")
        page.context.close()


def rows(rep, browser, d, out) -> None:
    for w, h, lang, js in sl.matrix():
        page = sl.open_page(browser, w, h, js=js, lang=lang)
        tag = f"row {w} {lang} {'js' if js else 'nojs'}"
        if not rep.check(sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), f"{tag}: вход"):
            page.context.close()
            continue
        for kind in KINDS:
            t = f"{tag} {kind}"
            resp = page.goto(sl.BASE_URL + d["edit"][kind])
            sl.settle(page, js, rep)
            rep.check(resp.status == 200, f"{t}: ответ формы {resp.status}", code="status")
            link = page.locator(f"{ROW} a[data-ps-leave]")
            if not rep.check(
                page.locator(ROW).count() == 1 and link.count() == 1,
                f"{t}: строка «Seite im Shop» со ссылкой",
                code="row",
            ):
                continue
            state = page.get_attribute(f"{ROW} [data-page-row-state]", "data-page-row-state")
            rep.check(state == "inherit", f"{t}: состояние {state}", code="row")
            sl.a11y_check(rep, page, t, scope=ROW, minimum=44)
            sl.shot(page, out, f"s19_row_{kind}_{w}_{lang}_{'js' if js else 'nojs'}")
            with page.expect_navigation():
                link.click()
            want = f"seite={quote(d['codes'][kind])}"
            rep.check(
                AUFBAU in page.url and want in page.url,
                f"{t}: ведёт в экран своей страницы ({page.url[-60:]})",
                code="row",
            )
            rep.check(own_state(page) == "a", f"{t}: экран — плашка A", code="row")
        page.context.close()


def main() -> None:
    if "--setup" in sys.argv:
        setup()
        return
    out = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="m6s19-")
    os.makedirs(out, exist_ok=True)
    d = data()
    rep = sl.Report()
    with sl.launch() as browser:
        pages(rep, browser, d, out)
        a2_flow(rep, browser, d, out)
        save_focus(rep, browser, d, out)
        readonly(rep, browser, d, out)
        rows(rep, browser, d, out)
    print("скриншоты:", out)
    rep.finish("fb33_m6_stack19_stand")


if __name__ == "__main__":
    main()

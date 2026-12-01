"""FB-33 M6c3: стенд экрана «Seitenaufbau» страницы своей структуры объекта.

Плашка A («wie alle …», подсказка A2) и B («Eigene Struktur», сброс), «⋯» у строк, первая правка
→ объявление A2 в одной живой области, окно сброса (`<dialog class="ui-bwin">`: имя, описание,
фокус, Esc, отказ в окне, липкий подвал при 844 × 390 и 400 % = 360 × 225), страница сброса без
скриптов, вопрос `data-ps-leave` у «Gemeinsame Struktur bearbeiten» (решение 31), честная 403
сотруднику без права на вид. План `docs/fb33-m6-plan-2026-11-27.md` §12, §15 (замки 90–99).

    uv run python scripts/text_pages_stand.py --setup            # тенант ptx, один раз
    uv run python scripts/fb33_m6_struktur_stand.py --setup      # объекты стенда (идемпотентно)
    DB_CONN_MAX_AGE=0 python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb33_m6_struktur_stand.py <папка>

Установщик пишет свою структуру только писателем `apps/core/object_structure.py::write` (права
владельца); коды страниц и адреса форм — в `fb33_m6_stand.json` во временной папке (стенд читает
его без Django). Не входит в CI (там нет браузера).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

import standlib as sl

DATA = os.path.join(tempfile.gettempdir(), "fb33_m6_stand.json")
STAFF = "staff@ptx.test"
AUFBAU = "/dashboard/site/aufbau/"
A2 = "Diese Seite hat jetzt eine eigene Struktur."
LEAVE_31 = (
    "Nicht gespeicherte Änderungen bleiben als Entwurf erhalten und werden noch nicht "
    "veröffentlicht. Weiter?"
)

SETUP = f"""
import json, uuid
from django.contrib.auth import get_user_model
from django.db import connection
from django.urls import reverse
from django.utils import timezone
from apps.tenants.models import Tenant
from apps.core import object_structure as os_
from apps.core.models import Membership

t = Tenant.objects.get(schema_name="ptx")
Tenant.objects.filter(pk=t.pk).update(disabled_modules=[])
t.refresh_from_db()
connection.set_tenant(t)
from apps.catalog.models import Category, Product
from apps.booking.models import Service
from apps.events.models import Event, Tour
from apps.promotions.models import Promotion
from apps.stays.models import StayUnit

def json_field(M, name):
    return M._meta.get_field(name).get_internal_type() == "JSONField"

def named(M, field, value, **extra):
    look = {{field + "__de": value}} if json_field(M, field) else {{field: value}}
    obj = M._base_manager.filter(**look).first()
    if obj is None:
        val = {{"de": value}} if json_field(M, field) else value
        obj = M.objects.create(**{{field: val}}, **extra)
    return obj

U = get_user_model()
owner = U.objects.get(email="owner@ptx.test")
staff = U.objects.filter(email={STAFF!r}).first()
if staff is None:
    staff = U.objects.create_user(username="m6-staff", email={STAFF!r}, password={sl.PASSWORD!r})
Membership.objects.update_or_create(user=staff, defaults={{
    "role": Membership.ROLE_STAFF,
    "permissions": {{"remove": ["sortiment.view", "sortiment.edit", "sortiment.delete"]}},
}})

now = timezone.now()
objs = {{
    "product": named(Product, "name", "Roggenbrot M6", base_price="3.50", sku="m6-own"),
    "product_inherit": named(Product, "name", "Dinkelbrot M6", base_price="2.80", sku="m6-inh"),
    "category": named(Category, "name", "Brot M6", slug="m6-brot"),
    "category_inherit": named(Category, "name", "Kuchen M6", slug="m6-kuchen"),
    "service": named(Service, "name", "Beratung M6"),
    "event": named(Event, "title", "Abend M6", starts_at=now + timezone.timedelta(days=9)),
    "stay": named(StayUnit, "name", "Zimmer M6"),
    "tour": named(Tour, "title", "Stadttour M6", slug="m6-stadttour"),
    "promo": named(Promotion, "title", "Aktion M6", promo_type="reservation", status="active",
                   available_quantity=10, max_per_customer=5, reservation_ttl_hours=24),
}}
OWN = ("product", "category", "service", "event")
out = {{"codes": {{}}, "edit": {{}}, "state": {{}}}}
for key, obj in objs.items():
    kind = key.split("_")[0]
    r = os_.ref(kind, obj)
    obj.refresh_from_db()
    if key in OWN and os_.state_of(obj) != os_.STATE_OWN:
        t.refresh_from_db()
        cand = os_.candidate(t.site_config, r, obj)
        cand = {{k: v for k, v in cand.items() if k in os_.USER_KEYS}}
        rows = list(cand.get("rows") or [])
        rows.append({{"key": "text", "id": "m6-" + kind, "enabled": True,
                     "data": {{"title": "Nur hier " + kind}}}})
        cand["rows"] = rows
        os_.write(r, cand, user=owner, base=os_.fingerprint(obj.structure), tenant=t)
        obj.refresh_from_db()
    out["codes"][key] = os_.code_of(r, obj)
    out["edit"][key] = reverse(os_.KINDS[kind].edit_route, kwargs={{"pk": obj.pk}})
    out["state"][key] = os_.state_of(obj)
out["new"] = {{
    "product": reverse("catalog:product-create"),
    "category": reverse("catalog:category-create"),
    "service": reverse("booking:services"),
    "stay": reverse("stays:units"),
    "event": reverse("events:create"),
    "tour": reverse("events:tour-list"),
    "promo": reverse("promotions:promotion-create"),
}}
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
    from urllib.parse import quote

    return f"{sl.BASE_URL}{AUFBAU}?seite={quote(code)}"


def discard(page, code) -> None:
    """Черновик страницы — «Verwerfen» (без скриптов работает так же: обычный POST)."""
    page.goto(screen(code))
    btn = page.locator('[data-schema-draftbar] button[name="op"][value="discard"]')
    if btn.count():
        with page.expect_navigation():
            btn.first.click()


def make_draft(page, code) -> bool:
    """Правка страницы: «⋯» первой строки → «Ausblenden»/«Einblenden» (`zeile=1`; у товара
    порядок разделов закреплён — 🔒, поэтому не «Nach unten»)."""
    page.goto(screen(code))
    more = page.locator('[data-schema-lines] [data-schema-more]:has(button[value="toggle"])').first
    if not more.count():
        return False
    more.locator("summary").click()
    with page.expect_navigation():
        more.locator('button[value="toggle"]').click()
    return True


def live_text(page, wait=1200) -> str:
    page.wait_for_timeout(wait)
    return page.eval_on_selector("[data-schema-live]", "n => n.textContent.trim()")


def own_state(page) -> str:
    return page.get_attribute("[data-schema-own]", "data-schema-own") or ""


# ───────── сценарии ─────────


def pages(rep, browser, d, out) -> None:
    """Матрица: A, B, категория B, страница сброса — a11y, ширина, скриншоты, «⋯» у строк."""
    for w, h, lang, js in sl.matrix():
        page = sl.open_page(browser, w, h, js=js, lang=lang)
        tag = f"{w} {lang} {'js' if js else 'nojs'}"
        if not rep.check(sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), f"{tag}: вход"):
            page.context.close()
            continue
        views = (
            ("a", screen(d["codes"]["product_inherit"]), "a"),
            ("b", screen(d["codes"]["product"]), "b"),
            ("cat", screen(d["codes"]["category"]), "b"),
            ("reset", screen(d["codes"]["product"]) + "&zuruecksetzen=1", ""),
        )
        for name, url, state in views:
            resp = page.goto(url)
            sl.settle(page, js, rep)
            t = f"{tag} {name}"
            rep.check(resp.status == 200, f"{t}: ответ {resp.status}", code="status")
            if state:
                rep.check(own_state(page) == state, f"{t}: плашка {state}", code="plate")
                movable = page.locator("[data-schema-lines] li:has([data-schema-gear])").count()
                more = page.locator('[data-schema-lines] summary[id^="schema-more-"]').count()
                rep.check(more > 0, f"{t}: «⋯» у строк ({more} из {movable})", code="more")
            else:
                rep.check(
                    page.locator("[data-schema-reset-box] h1#schema-reset-title").count() == 1
                    and page.locator("[data-site-schema]").count() == 0,
                    f"{t}: страница подтверждения сброса",
                    code="nojs",
                )
            over = sl.overflow(page)
            rep.check(over <= 0, f"{t}: без гор. скролла ({over}px)", code="overflow")
            rep.check(not page.js_errors, f"{t}: без ошибок JS ({page.js_errors[:2]})", code="js")
            sl.a11y_check(rep, page, t, scope="main", minimum=44)
            sl.shot(page, out, f"struktur_{name}_{w}_{lang}_{'js' if js else 'nojs'}")
        page.context.close()


def staff_403(rep, browser, d) -> None:
    for lang in sl.LANGS:
        page = sl.open_page(browser, 390, 844, js=True, lang=lang)
        if rep.check(
            sl.login(page, sl.BASE_URL, STAFF, sl.PASSWORD), f"403 {lang}: вход сотрудника"
        ):
            resp = page.goto(screen(d["codes"]["product"]))
            rep.check(resp.status == 403, f"403 {lang}: ответ {resp.status}", code="403")
            body = page.content()
            rep.check(
                page.locator("[data-schema-no-access]").count() == 1 and "Roggenbrot" not in body,
                f"403 {lang}: schema_no_access без имени объекта",
                code="403",
            )
            sl.a11y_check(rep, page, f"403 {lang}", scope="main", minimum=44)
            # негативный контроль: общая страница товара сотруднику без права на вид — тоже закрыта
            resp = page.goto(f"{sl.BASE_URL}/catalog/")
            rep.check(
                resp.status == 403, f"403 {lang}: список товаров закрыт ({resp.status})", code="403"
            )
        page.context.close()


def a2_and_focus(rep, browser, d, out) -> None:
    """`a2`: первая правка → B, A2 звучит в живой области (вместе с «Nummer n» — один текст, A2
    один раз), видимая плашка без `role`; `focus`: «Verwerfen» → фокус на заголовок схемы, текст
    возврата к общей. Негативный контроль — правка уже своей страницы A2 не говорит."""
    code = d["codes"]["product_inherit"]
    for lang in sl.LANGS:
        page = sl.open_page(browser, 1440, 900, js=True, lang=lang)
        sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD)
        discard(page, code)
        tag = f"a2 {lang}"
        rep.check(own_state(page) == "a", f"{tag}: до правки — A", code="a2")
        if not rep.check(make_draft(page, code), f"{tag}: «⋯» → «Ausblenden»", code="a2"):
            page.context.close()
            continue
        said = live_text(page)
        rep.check(own_state(page) == "b", f"{tag}: после правки — B", code="a2")
        if lang == "de":
            rep.check(A2 in said, f"{tag}: A2 в живой области ({said!r})", code="a2-live")
            rep.check(said.count(A2) == 1, f"{tag}: A2 один раз", code="a2-live")
        rep.check(bool(said) and "⚠" not in said, f"{tag}: речь без «⚠» ({said!r})", code="a2-live")
        role = page.eval_on_selector_all(
            "[data-schema-messages] [data-schema-say]", "ns => ns.map(n => n.getAttribute('role'))"
        )
        rep.check(role and not any(role), f"{tag}: плашка A2 без role ({role})", code="a2-live")
        rep.check(
            page.locator("[data-schema-live]").count() == 1, f"{tag}: одна живая область", code="a2"
        )
        sl.shot(page, out, f"struktur_a2_{lang}")
        # негативный контроль: вторая правка уже B — без A2
        make_draft(page, code)
        said2 = live_text(page)
        rep.check(A2 not in said2, f"{tag}: повторная правка без A2 ({said2!r})", code="a2")
        # leave (решение 31) — на этой странице черновик есть
        leave_shared(rep, page, code, tag)
        # focus: «Verwerfen» → заголовок схемы, объявление возврата
        page.goto(screen(code))
        with page.expect_navigation():
            page.locator('[data-schema-draftbar] button[value="discard"]').first.click()
        page.wait_for_timeout(600)
        focused = page.evaluate("document.activeElement && document.activeElement.id")
        rep.check(
            focused == "schema-title", f"{tag}: фокус после «Verwerfen» ({focused})", code="focus"
        )
        said3 = live_text(page)
        rep.check(bool(said3), f"{tag}: «Verwerfen» объявлен ({said3!r})", code="focus")
        rep.check(own_state(page) == "a", f"{tag}: после «Verwerfen» — A", code="focus")
        page.context.close()


def leave_shared(rep, page, code, tag) -> None:
    """`leave`: «Gemeinsame Struktur bearbeiten» при черновике — вопрос решения 31; «Abbrechen»
    оставляет на месте, «OK» ведёт на общую структуру. Без черновика — без вопроса."""
    page.goto(screen(code))
    link = page.locator("[data-schema-own] [data-schema-shared-edit]")
    asked: list[str] = []

    def dismiss(dlg):
        asked.append(dlg.message)
        dlg.dismiss()

    page.once("dialog", dismiss)
    link.click()
    page.wait_for_timeout(500)
    rep.check(
        asked and (asked[0] == LEAVE_31 or not tag.endswith("de")),
        f"{tag}: вопрос «Gemeinsame Struktur» ({asked[:1]})",
        code="leave",
    )
    rep.check(
        "seite=product%40" in page.url or "seite=product@" in page.url,
        f"{tag}: отказ — остались на странице",
        code="leave",
    )
    asked.clear()

    def accept(dlg):
        asked.append(dlg.message)
        dlg.accept()

    page.once("dialog", accept)
    with page.expect_navigation():
        link.click()
    rep.check(
        page.url.endswith("seite=product"), f"{tag}: согласие — общая структура", code="leave"
    )


def leave_without_draft(rep, browser, d) -> None:
    page = sl.open_page(browser, 1440, 900, js=True, lang="de")
    sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD)
    code = d["codes"]["product_inherit"]
    discard(page, code)
    page.goto(screen(code))
    asked: list[str] = []
    page.on("dialog", lambda dlg: (asked.append(dlg.message), dlg.accept()))
    link = page.locator("[data-schema-own] [data-schema-shared-edit]")
    rep.check(
        link.get_attribute("data-ps-leave") is None,
        "leave: без черновика — без вопроса",
        code="leave",
    )
    with page.expect_navigation():
        link.click()
    rep.check(not asked, f"leave: без черновика диалога нет ({asked})", code="leave")
    page.context.close()


def reset_window(rep, browser, d, out) -> None:
    """`reset`: окно сброса со скриптами — тот же текст, что у страницы без скриптов, имя и
    описание, фокус на заголовок, `data-bwin-msgs`, Esc → фокус на ссылку; отказ сети — сообщение
    в окне и кнопка снова доступна; «Eigene Struktur verwerfen» → фокус на заголовок схемы,
    итог в живой области (без «⚠»), плашка A, видимое объявление без `role`."""
    code = d["codes"]["product"]
    page = sl.open_page(browser, 1440, 900, js=True, lang="de")
    sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD)
    discard(page, code)
    nojs = sl.open_page(browser, 1440, 900, js=False, lang="de")
    sl.login(nojs, sl.BASE_URL, sl.EMAIL, sl.PASSWORD)
    nojs.goto(screen(code) + "&zuruecksetzen=1")
    page_text = nojs.inner_text("[data-schema-reset-box]")
    nojs.context.close()

    page.goto(screen(code))
    rep.check(own_state(page) == "b", "reset: до сброса — B", code="reset")
    page.click("[data-schema-reset]")
    dlg = page.wait_for_selector("dialog.ui-bwin[open][data-schema-reset-dialog]", timeout=5000)
    page.wait_for_timeout(400)
    rep.check(
        dlg.get_attribute("aria-labelledby") == "schema-reset-title",
        "reset: имя окна",
        code="reset",
    )
    rep.check(
        dlg.get_attribute("aria-describedby") == "schema-reset-desc"
        and page.locator("dialog #schema-reset-desc").count() == 1,
        "reset: описание — первая фраза (schema-reset-desc)",
        code="reset",
    )
    desc = page.inner_text("dialog #schema-reset-desc").strip()
    rep.check(
        desc.startswith("„Roggenbrot M6“") and desc.count(".") == 1,
        f"reset: описание короткое ({desc!r})",
        code="reset",
    )
    win_text = page.inner_text("dialog[open] [data-schema-reset-box]").strip()
    rep.check(
        " ".join(win_text.split()) == " ".join(page_text.split()),
        "reset: текст окна = текст страницы без скриптов",
        code="reset-same",
    )
    focused = page.evaluate("document.activeElement && document.activeElement.id")
    rep.check(
        focused == "schema-reset-title", f"reset: фокус на заголовок окна ({focused})", code="reset"
    )
    rep.check(
        page.locator("dialog [data-bwin-msgs]").count() == 1,
        "reset: место сообщений окна",
        code="reset",
    )
    sl.a11y_check(rep, page, "reset окно", scope="dialog[open]", minimum=44)
    sl.shot(page, out, "struktur_reset_dialog_1440")
    # Esc → фокус на ссылку плашки
    page.keyboard.press("Escape")
    page.wait_for_timeout(400)
    rep.check(page.locator("dialog[open]").count() == 0, "reset: Esc закрывает окно", code="reset")
    rep.check(
        sl.focus_returns(
            page,
            "[data-schema-reset]",
            lambda p: p.keyboard.press("Escape"),
            opened="dialog[open][data-schema-reset-dialog]",
        ),
        "reset: Esc — фокус на «Zur gemeinsamen Struktur zurück»",
        code="reset",
    )
    # отказ сети: POST оборван — сообщение в окне, кнопка снова доступна, страница на месте
    page.click("[data-schema-reset]")
    page.wait_for_selector("dialog[open][data-schema-reset-dialog]")
    held: list = []
    page.route(
        "**/dashboard/site/aufbau/**",
        lambda r: held.append(r) if r.request.method == "POST" else r.continue_(),
    )
    btn = page.locator('dialog[open] [data-schema-reset-confirm] button[name="op"][value="reset"]')
    btn.click()
    page.wait_for_timeout(500)
    rep.check(
        btn.get_attribute("aria-disabled") == "true",
        "reset: на время запроса кнопка aria-disabled",
        code="reset-error",
    )
    for r in held:
        r.abort()
    page.wait_for_timeout(1200)
    msg = (
        page.inner_text("dialog [data-bwin-msgs]").strip()
        if page.locator("dialog[open] [data-bwin-msgs]").count()
        else ""
    )
    rep.check(bool(msg), f"reset: отказ — сообщение в окне ({msg[:60]!r})", code="reset-error")
    rep.check(
        btn.get_attribute("aria-disabled") is None,
        "reset: кнопка снова доступна",
        code="reset-error",
    )
    page.unroute("**/dashboard/site/aufbau/**")
    # успех
    with page.expect_response(lambda r: r.request.method == "POST"):
        btn.click()
    page.wait_for_function("!document.querySelector('dialog[open]')", timeout=5000)
    said = live_text(page, 900)
    focused = page.evaluate("document.activeElement && document.activeElement.id")
    rep.check(
        focused == "schema-title",
        f"reset: после сброса фокус на заголовок ({focused})",
        code="reset-say",
    )
    rep.check(
        bool(said) and "⚠" not in said, f"reset: итог в живой области ({said!r})", code="reset-say"
    )
    rep.check(own_state(page) == "a", "reset: после сброса — A", code="reset-say")
    role = page.eval_on_selector_all(
        "[data-schema-messages] [data-schema-say]", "ns => ns.map(n => n.getAttribute('role'))"
    )
    rep.check(not any(role), f"reset: видимое объявление без role ({role})", code="reset-say")
    rep.check(
        not page.js_errors or all("Zurücksetzen" in e for e in page.js_errors),
        f"reset: без ошибок JS ({page.js_errors[:2]})",
        code="js",
    )
    discard(page, code)
    rep.check(own_state(page) == "b", "reset: «Verwerfen» вернул свою структуру", code="reset")
    page.context.close()


def reset_nojs(rep, browser, d) -> None:
    """`nojs`: ссылка сброса без скриптов — страница подтверждения, POST, назад на экран."""
    code = d["codes"]["product"]
    page = sl.open_page(browser, 390, 844, js=False, lang="de")
    sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD)
    discard(page, code)
    page.goto(screen(code))
    with page.expect_navigation():
        page.click("[data-schema-reset]")
    rep.check("zuruecksetzen=1" in page.url, "nojs: ссылка ведёт на страницу сброса", code="nojs")
    with page.expect_navigation():
        page.click('[data-schema-reset-confirm] button[name="op"][value="reset"]')
    rep.check(
        page.url.endswith("#schema-title"),
        f"nojs: назад к заголовку ({page.url[-30:]})",
        code="nojs",
    )
    rep.check(own_state(page) == "a", "nojs: после сброса — A", code="nojs")
    discard(page, code)
    rep.check(own_state(page) == "b", "nojs: «Verwerfen» вернул свою структуру", code="nojs")
    page.context.close()


def phone(rep, browser, d, out) -> None:
    """`phone`: окно сброса при 844 × 390 и 400 % (360 × 225) — подвал с кнопками липкий и в
    окне, тело прокручивается; негативный контроль — 1440 × 900 тоже показывает кнопки."""
    code = d["codes"]["product"]
    for w, h in ((844, 390), (360, 225), (1440, 900)):
        page = sl.open_page(browser, w, h, js=True, lang="de")
        sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD)
        discard(page, code)
        page.goto(screen(code))
        page.click("[data-schema-reset]")
        page.wait_for_selector("dialog[open][data-schema-reset-dialog]")
        page.wait_for_timeout(500)
        geo = page.evaluate(
            """() => {
              const d = document.querySelector('dialog[open]');
              const foot = d.querySelector('[data-schema-reset-confirm]');
              const body = d.querySelector('[data-schema-reset-box]') || d.firstElementChild;
              const btn = foot.querySelector('button[value="reset"]');
              const db = d.getBoundingClientRect(), bb = btn.getBoundingClientRect();
              const st = getComputedStyle(foot).position;
              body.scrollTop = body.scrollHeight;
              const after = btn.getBoundingClientRect();
              return {dTop: db.top, dBottom: db.bottom, vh: innerHeight, vw: innerWidth,
                      bTop: bb.top, bBottom: bb.bottom, aBottom: after.bottom, pos: st,
                      scroll: body.scrollHeight > body.clientHeight, ov: d.scrollWidth - d.clientWidth};
            }"""
        )
        tag = f"phone {w}×{h}"
        rep.check(
            geo["bBottom"] <= min(geo["vh"], geo["dBottom"]) + 1 and geo["bTop"] >= geo["dTop"],
            f"{tag}: кнопка сброса видна в окне ({geo})",
            code="phone",
        )
        rep.check(
            geo["aBottom"] <= geo["vh"] + 1,
            f"{tag}: после прокрутки тела кнопка в окне",
            code="phone",
        )
        if w < 1440:
            rep.check(geo["pos"] == "sticky", f"{tag}: подвал липкий ({geo['pos']})", code="phone")
        rep.check(geo["ov"] <= 0, f"{tag}: окно без гор. скролла", code="phone")
        sl.shot(page, out, f"struktur_reset_{w}x{h}")
        page.keyboard.press("Escape")
        page.context.close()


def main() -> None:
    if "--setup" in sys.argv:
        setup()
        return
    out = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="m6struktur-")
    os.makedirs(out, exist_ok=True)
    d = data()
    rep = sl.Report()
    with sl.launch() as browser:
        pages(rep, browser, d, out)
        staff_403(rep, browser, d)
        a2_and_focus(rep, browser, d, out)
        leave_without_draft(rep, browser, d)
        reset_window(rep, browser, d, out)
        reset_nojs(rep, browser, d)
        phone(rep, browser, d, out)
    print("скриншоты:", out)
    rep.finish("fb33_m6_struktur_stand")


if __name__ == "__main__":
    main()

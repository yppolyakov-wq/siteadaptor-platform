"""FB-33 M6c3: стенд экрана «Seitenaufbau» страницы своей структуры объекта.

Плашка A («wie alle …», подсказка A2) и B («Eigene Struktur», сброс), «⋯» у строк, первая правка
→ объявление A2 в одной живой области, окно сброса (`<dialog class="ui-bwin">`: имя, описание,
фокус, Esc, отказ в окне, липкий подвал при 844 × 390 и 400 % = 360 × 225), страница сброса без
скриптов, вопрос `data-ps-leave` у «Gemeinsame Struktur bearbeiten» (решение 31), честная 403
сотруднику без права на вид. План `docs/fb33-m6-plan-2026-11-27.md` §12, §15 (замки 90–99).
Ст.23 23st (18d-4): `gilt` (имена в закрытом списке, без права — без имён), `picker` (свои с
пометкой, осиротевшая группа, выбор без скриптов), `names` («Verwerfen» ≠ «Eigene Struktur
verwerfen»), `caps` (сайт у потолка хостов), `parts` (вопросы FAQ объекта — плашка A, без A2,
«Vorschau» с частью), `newsec` (раздел после копии — в «Ausgeblendet», «Einblenden»).

    uv run python scripts/text_pages_stand.py --setup            # тенант ptx, один раз
    uv run python scripts/fb33_m6_struktur_stand.py --setup      # объекты стенда (идемпотентно)
    uv run python scripts/fb33_m6_struktur_stand.py --cleanup    # снять хосты `caps` после прогона
    DB_CONN_MAX_AGE=0 python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb33_m6_struktur_stand.py <папка>

Установщик пишет свою структуру только писателем `apps/core/object_structure.py::write` (права
владельца); исключения 23st — имитация данных, которых владелец сам не создаёт: «старая» копия
без раздела (`newsec`), хосты у потолка (`caps`), блок FAQ объекта у общей страницы (`parts`),
осиротевшая группа (`picker`); коды страниц и адреса форм — в `fb33_m6_stand.json` во временной папке (стенд читает
его без Django). Не входит в CI (там нет браузера).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from urllib.parse import unquote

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
# 23st (18d-4). Под `--cleanup` — только снять хосты `caps`, остального не трогать.
from apps.tenants import siteconfig
from apps.promotions.models import PromoGroupPage
CLEAN = __M6_CLEAN__
t.refresh_from_db()
cfg = dict(t.site_config or {{}})
pb = dict(cfg.get("page_blocks") or {{}})
CAP_IDS = [uuid.uuid5(uuid.NAMESPACE_URL, f"m6cap-p{{i}}").hex for i in range(120)]
for hx in CAP_IDS:
    pb.pop("product:" + hx, None)
if not CLEAN:
    # `picker`: осиротевшая страница группы акций (группы нет — своя структура есть)
    r = os_.Ref("promo_group", "Verwaist M6")
    row = PromoGroupPage.objects.filter(key="Verwaist M6").first()
    if row is None:
        body = os_.candidate(t.site_config, r, None)
        body = {{k: v for k, v in body.items() if k in os_.USER_KEYS}}
        body["rows"] = [*(body.get("rows") or []), {{"key": "text", "id": "m6-orphan",
                        "enabled": True, "data": {{"title": "Nur hier Gruppe"}}}}]
        row = PromoGroupPage.objects.create(key="Verwaist M6", host=siteconfig.promo_group_host(
            "Verwaist M6"), structure={{"v": 1, **body}})
    out["orphan"] = os_.code_of(r, row)
    # `newsec`: раздел «reviews» появился после копии — копия его «не видела» (имитация старых
    # данных прямым `update`, не путь владельца); повтор ничего больше не снимает
    P = objs["product"]
    value = Product._base_manager.filter(pk=P.pk).values_list("structure", flat=True).get()
    sec = dict(value.get("sections") or {{}})
    if "reviews" in (sec.get("seen") or []):
        sec["seen"] = [k for k in sec["seen"] if k != "reviews"]
        value["sections"] = sec
        Product._base_manager.filter(pk=P.pk).update(structure=value)
    out["newsec"] = "reviews"
    # `parts`: у общей страницы товара — блок FAQ «вопросы объекта» (часть, не копия)
    rows = list(pb.get("product_detail") or siteconfig.normalize(cfg).get("page_blocks", {{}}).get(
        "product_detail") or [])
    faq = next((x for x in rows if x.get("key") == "faq_ref"
                and (x.get("data") or {{}}).get("source") == "object"), None)
    if faq is None:
        faq = {{"key": "faq_ref", "id": "m6-ofaq", "enabled": True, "data": {{"source": "object"}}}}
        rows.append(faq)
    pb["product_detail"] = rows
    out["faq_ref"] = faq["id"]
    # `caps`: хосты объектов — до потолка (добираем «120 − уже есть», чужие хосты не режутся;
    # хосты-призраки: `purge_ghost_hosts` снесёт их при «＋ Block» у полного потолка — сценарий
    # правит строку, поэтому перед прогоном стенда — свежий `--setup`)
    have = sum(1 for k in pb if siteconfig.is_object_host(k))
    for i, hx in enumerate(CAP_IDS[: max(0, 120 - have)]):
        pb["product:" + hx] = [{{"key": "text", "id": f"m6cap-p{{i}}", "enabled": True,
                                 "data": {{"title": f"m6cap-p{{i}}"}}}}]
cfg["page_blocks"] = pb
Tenant.objects.filter(pk=t.pk).update(site_config=cfg)
t.refresh_from_db()
# замер, не флаг: у потолка ли хосты объектов после `normalize`
out["caps"] = siteconfig.object_hosts_full(siteconfig.normalize(t.site_config), "product:new")
print("M6DATA " + json.dumps(out))
"""


def setup(cleanup: bool = False) -> None:
    """Объекты стенда (идемпотентно); вызывать проектным Python (`uv run python …`).
    `cleanup` — снять хосты сценария `caps` (остальные объекты стенда остаются)."""
    code = SETUP.replace("__M6_CLEAN__", repr(cleanup))
    res = subprocess.run(
        [sys.executable, "manage.py", "shell", "--settings=config.settings.stand", "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    line = next((x for x in res.stdout.splitlines() if x.startswith("M6DATA ")), "")
    if not line:
        print(res.stdout[-1500:], res.stderr[-3000:])
        sys.exit(1)
    if cleanup:  # данные стенда прежние, кроме `caps` — сценарий без потолка красный
        try:
            prev = data()
        except (OSError, ValueError):
            prev = {}
        prev["caps"] = False
        line = "M6DATA " + json.dumps(prev)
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


# ───────── 23st (18d-4): gilt, picker, names, caps, parts, newsec ─────────


def _owner(browser, lang="de", js=True, w=1440, h=900):
    page = sl.open_page(browser, w, h, js=js, lang=lang)
    return page if sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD) else None


def _staff(browser):
    page = sl.open_page(browser, 1440, 900, js=True, lang="de")
    return page if sl.login(page, sl.BASE_URL, STAFF, sl.PASSWORD) else None


def gilt(rep, browser, d, out) -> None:
    """`gilt`: общая страница товара — «Gilt für N von M …», имена своих — в закрытом `<details>`
    ссылками на их страницы. Негативный контроль — сотрудник без права на товары: счёт без имён."""
    shared = screen("product")
    for js in (True, False):
        tag = f"gilt {'js' if js else 'nojs'}"
        page = _owner(browser, js=js)
        if not rep.check(page is not None, f"{tag}: вход", code="gilt"):
            continue
        page.goto(shared)
        box = page.locator("[data-schema-gilt]")
        if rep.check(box.count() == 1, f"{tag}: блок «Gilt für»", code="gilt"):
            text = box.inner_text()
            rep.check(
                "Gilt für" in text and " von " in text, f"{tag}: счёт ({text[:80]!r})", code="gilt"
            )
            det = box.locator("details")
            rep.check(
                det.count() == 1 and det.get_attribute("open") is None,
                f"{tag}: имена в закрытом <details>",
                code="gilt",
            )
            link = det.locator("a", has_text="Roggenbrot M6")
            rep.check(link.count() == 1, f"{tag}: имя своего товара ссылкой", code="gilt")
            if link.count():
                href = link.get_attribute("href") or ""
                rep.check(
                    "seite=" in href, f"{tag}: ссылка ведёт на его страницу ({href})", code="gilt"
                )
            listed = det.locator("ul").text_content() if det.count() else ""
            rep.check(
                "Roggenbrot M6" in listed and "Dinkelbrot M6" not in listed,
                f"{tag}: наследующий не в списке своих ({listed[:60]!r})",
                code="gilt",
            )
        # имена — строчные ссылки списка: цель 24 px (WCAG 2.5.8; §9.4 «крошки 24 px», Y-22)
        sl.a11y_check(rep, page, tag, scope="main", minimum=24)
        sl.shot(page, out, f"struktur_gilt_{'js' if js else 'nojs'}")
        page.context.close()
    page = _staff(browser)
    if rep.check(page is not None, "gilt staff: вход", code="gilt"):
        resp = page.goto(shared)
        body = page.content()
        # сотрудник без права на товары видит общую страницу (право сайта) — счёт есть, имён нет
        rep.check(
            resp.status == 200, f"gilt staff: общая страница открыта ({resp.status})", code="gilt"
        )
        rep.check(
            page.locator("[data-schema-gilt]").count() == 1
            and "Roggenbrot M6" not in body
            and page.locator("[data-schema-gilt] details").count() == 0,
            f"gilt staff ({resp.status}): без имён объектов",
            code="gilt",
        )
        page.context.close()


def picker(rep, browser, d) -> None:
    """`picker`: в выборе страницы общий пункт «Produktseite» прежний, свои — группой «… mit eigener
    Struktur» с пометкой в тексте; осиротевшая страница группы акций — тоже в списке.
    Негативный контроль — у сотрудника без права на товары своих имён в выборе нет."""
    page = _owner(browser)
    if not rep.check(page is not None, "picker: вход", code="picker"):
        return
    page.goto(screen("home"))
    sel = page.locator("#schema-seite")
    values = sel.locator("option").evaluate_all(
        "os => os.map(o => [o.value, o.textContent.trim()])"
    )
    by = dict(values)
    rep.check(
        by.get("product") == "Produktseite",
        f"picker: общий пункт ({by.get('product')!r})",
        code="picker",
    )
    own = by.get(d["codes"]["product"], "")
    rep.check(
        own.startswith("Roggenbrot M6") and "eigene Struktur" in own,
        f"picker: свой товар помечен текстом ({own!r})",
        code="picker",
    )
    rep.check(
        d["codes"]["product_inherit"] not in by,
        "picker: наследующий — не отдельным пунктом",
        code="picker",
    )
    rep.check(d["orphan"] in by, f"picker: осиротевшая группа ({d['orphan']})", code="picker")
    labels = sel.locator("optgroup").evaluate_all("gs => gs.map(g => g.label)")
    rep.check(
        any("mit eigener Struktur" in x for x in labels),
        f"picker: группа своих ({labels[-3:]})",
        code="picker",
    )
    # выбор без скриптов — кнопка «Öffnen» ведёт на выбранную страницу
    page.context.close()
    page = _owner(browser, js=False)
    page.goto(screen("home"))
    page.select_option("#schema-seite", d["orphan"])
    with page.expect_navigation():
        page.locator("[data-schema-open]").click()
    rep.check(
        d["orphan"] in unquote(page.url),
        f"picker nojs: открыта ({page.url[-60:]})",
        code="picker",
    )
    rep.check(own_state(page) == "b", "picker nojs: осиротевшая — своя (B)", code="picker")
    page.context.close()
    page = _staff(browser)
    if rep.check(page is not None, "picker staff: вход", code="picker"):
        resp = page.goto(screen("home"))
        rep.check(resp.status == 200, f"picker staff: ответ {resp.status}", code="picker")
        body = page.content()
        rep.check(
            "Roggenbrot M6" not in body and "mit eigener Struktur" not in body,
            "picker staff: без имён своих",
            code="picker",
        )
        page.context.close()


def names(rep, browser, d, out) -> None:
    """`names` (Р1-44, Y-22): «Verwerfen» черновика и «Eigene Struktur verwerfen» сброса — разные
    кнопки с разными текстами; в окне сброса «Abbrechen» раньше «Eigene Struktur verwerfen»."""
    code = d["codes"]["product"]
    page = _owner(browser)
    if not rep.check(page is not None, "names: вход", code="names"):
        return
    discard(page, code)
    make_draft(page, code)
    bar = page.locator('[data-schema-draftbar] button[value="discard"]')
    rep.check(
        bar.count() >= 1 and bar.first.inner_text().strip() == "Verwerfen",
        f"names: черновик — «Verwerfen» ({bar.first.inner_text().strip() if bar.count() else ''!r})",
        code="names",
    )
    bar_all = " ".join(page.locator("[data-schema-draftbar]").all_inner_texts())
    rep.check(
        "Eigene Struktur verwerfen" not in bar_all,
        "names: у черновика нет текста сброса (контроль)",
        code="names",
    )
    discard(page, code)
    page.goto(screen(code))
    page.locator("[data-schema-reset]").click()
    dlg = page.locator("dialog[open]")
    page.wait_for_timeout(400)
    if rep.check(dlg.count() == 1, "names: окно сброса открыто", code="names"):
        # «Abbrechen» — ссылка `<a>` (schema_reset.html), сброс — `<button>`
        btns = [x.strip() for x in dlg.locator("a, button").all_inner_texts() if x.strip()]
        rep.check(
            "Eigene Struktur verwerfen" in btns, f"names: кнопка сброса ({btns})", code="names"
        )
        rep.check("Verwerfen" not in btns, "names: в окне нет голого «Verwerfen»", code="names")
        both = "Abbrechen" in btns and "Eigene Struktur verwerfen" in btns
        if rep.check(both, f"names: «Abbrechen» и сброс в окне ({btns})", code="names"):
            rep.check(
                btns.index("Abbrechen") < btns.index("Eigene Struktur verwerfen"),
                "names: «Abbrechen» первым",
                code="names",
            )
        sl.shot(page, out, "struktur_names_reset")
        page.keyboard.press("Escape")
    page.context.close()


def caps(rep, browser, d) -> None:
    """`caps` (A-1, решение 70): у сайта у потолка хостов первая правка наследующей страницы
    даёт B и «Speichern», страница отвечает 200. Негативный контроль — без установщика `caps`
    сценарий красный (данные `--cleanup`)."""
    if not rep.check(d.get("caps"), "caps: хосты у потолка (запустите --setup)", code="caps"):
        return
    code = d["codes"]["product_inherit"]
    page = _owner(browser)
    if not rep.check(page is not None, "caps: вход", code="caps"):
        return
    discard(page, code)
    rep.check(own_state(page) == "a", "caps: до правки — A", code="caps")
    rep.check(make_draft(page, code), "caps: правка «⋯» → «Ausblenden»", code="caps")
    rep.check(own_state(page) == "b", "caps: после правки — B", code="caps")
    rep.check(
        page.locator('[data-schema-draftbar] button[value="save"]').count() == 1,
        "caps: «Speichern» доступно",
        code="caps",
    )
    rep.check(not page.js_errors, f"caps: без ошибок JS ({page.js_errors[:2]})", code="caps")
    discard(page, code)
    rep.check(own_state(page) == "a", "caps: «Verwerfen» — снова A", code="caps")
    page.context.close()


def parts(rep, browser, d, out) -> None:
    """`parts` (§12.3): правка своих вопросов FAQ наследующей страницы — часть, не копия: плашка
    остаётся A, объявления A2 нет, «Speichern» есть; «Vorschau» показывает новый вопрос.
    Негативный контроль — правка строки (`make_draft`) той же страницы даёт B."""
    code = d["codes"]["product_inherit"]
    page = _owner(browser, js=False)  # окно блока без скриптов — обычная форма, вкладки открыты
    if not rep.check(page is not None, "parts: вход", code="parts"):
        return
    discard(page, code)
    page.goto(screen(code) + f"&block={d['faq_ref']}&tab=texte#schema-panel")
    q = page.locator('input[name="faq_new_q"]')
    if not rep.check(q.count() == 1, "parts: форма вопросов объекта в окне", code="parts"):
        page.context.close()
        return
    closed = page.locator("[data-faq-new]:not([open]) > summary")
    if closed.count():
        closed.first.click()
    q.fill("Frage M6 Teil?")
    page.locator('textarea[name="faq_new_a"], input[name="faq_new_a"]').first.fill("Antwort M6.")
    with page.expect_navigation():
        page.locator('button[name="faq_add"]:not(.sr-only)').first.click()
    said = page.content()  # вся страница после правки: A2 нет ни в плашке, ни в области
    page.goto(screen(code))
    rep.check(own_state(page) == "a", f"parts: плашка осталась A ({own_state(page)})", code="parts")
    rep.check(A2 not in said, "parts: без A2 на странице", code="parts")
    rep.check(
        page.locator('[data-schema-draftbar] button[value="save"]').count() == 1,
        "parts: «Speichern» пишет часть",
        code="parts",
    )
    prev = page.locator('a[target="_blank"]', has_text="Vorschau")
    if rep.check(prev.count() >= 1, "parts: ссылка «Vorschau»", code="parts"):
        href = prev.first.get_attribute("href")
        view = page.context.new_page()
        view.goto(href if href.startswith("http") else sl.BASE_URL + href)
        rep.check(
            "Frage M6 Teil?" in view.content(), "parts: «Vorschau» показывает часть", code="parts"
        )
        view.close()
    sl.shot(page, out, "struktur_parts")
    discard(page, code)
    # негативный контроль: правка строки — копия
    make_draft(page, code)
    rep.check(own_state(page) == "b", "parts: правка строки — B (контроль)", code="parts")
    discard(page, code)
    page.context.close()


def newsec(rep, browser, d, out) -> None:
    """`newsec`: раздел, появившийся после копии, у своей страницы — в «Ausgeblendet» с
    «Einblenden»; «Einblenden» возвращает его в видимые строки (черновик), «Verwerfen» — назад.
    Негативный контроль — у наследующей страницы того же раздела в «Ausgeblendet» нет."""
    gone = d.get("newsec") or ""
    if not rep.check(bool(gone), "newsec: у копии есть «невиданный» раздел", code="newsec"):
        return
    code = d["codes"]["product"]
    sel = f'[data-schema-hidden] [data-schema-block="{gone}"]'
    for js in (True, False):
        tag = f"newsec {'js' if js else 'nojs'}"
        page = _owner(browser, js=js)
        if not rep.check(page is not None, f"{tag}: вход", code="newsec"):
            continue
        discard(page, code)
        page.goto(screen(code))
        rep.check(
            page.locator(sel).count() == 1, f"{tag}: «{gone}» в «Ausgeblendet»", code="newsec"
        )
        btn = page.locator(
            "[data-schema-hidden] li", has=page.locator(f'[data-schema-block="{gone}"]')
        )
        btn = btn.locator('button[value="toggle"]')
        if rep.check(btn.count() >= 1, f"{tag}: кнопка «Einblenden»", code="newsec"):
            closed = page.locator("[data-schema-hidden]:not([open]) > summary")
            if closed.count():
                closed.first.click()
            with page.expect_navigation():
                btn.first.click()
            page.goto(screen(code))
            rep.check(
                page.locator(sel).count() == 0,
                f"{tag}: после «Einblenden» — в видимых",
                code="newsec",
            )
            rep.check(
                page.locator(f'[data-schema-lines] [data-schema-block="{gone}"]').count() >= 1,
                f"{tag}: строка «{gone}» в схеме",
                code="newsec",
            )
        sl.shot(page, out, f"struktur_newsec_{'js' if js else 'nojs'}")
        discard(page, code)
        page.goto(screen(d["codes"]["product_inherit"]))
        rep.check(
            page.locator(sel).count() == 0, f"{tag}: у наследующей раздел не скрыт", code="newsec"
        )
        page.context.close()


def main() -> None:
    if "--setup" in sys.argv or "--cleanup" in sys.argv:
        setup(cleanup="--cleanup" in sys.argv)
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
        gilt(rep, browser, d, out)
        picker(rep, browser, d)
        names(rep, browser, d, out)
        caps(rep, browser, d)
        parts(rep, browser, d, out)
        newsec(rep, browser, d, out)
    print("скриншоты:", out)
    rep.finish("fb33_m6_struktur_stand")


if __name__ == "__main__":
    main()

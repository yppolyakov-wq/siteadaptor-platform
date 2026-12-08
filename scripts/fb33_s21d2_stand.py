"""FB-33 стопка 21, срез 21d2: стенд полос страницы акций (1440 и 390, de и ru, с JS и без).

Полосы «Empfohlen» / «Endet bald» / «Demnächst» — строки схемы страницы акций (хост `promos`,
умолчание `siteconfig.page_rows` — вплотную над ★) и C-блоки «+ Block» других страниц.

Витрина `/aktionen/` — три полосы в порядке строк, чипы Sprungleiste ведут на заголовки полос
(у «Demnächst» — `<h2>`). Кабинет «Seitenaufbau» страницы акций — строки полос; «Nach unten»
переносит полосу под список (и на витрине она под списком), «Ausblenden» прячет полосу; ⚙ у
строки полосы открывает непустое окно. «+ Block» на главной — «Endet bald», полоса на витрине
главной. На каждой открытой странице — `a11y_check` (витрина 24, кабинет и окно 44), после
каждого действия — `focus_kept`, без горизонтальной прокрутки и ошибок JS.

    uv run python scripts/text_pages_stand.py --setup        # один раз (тенант ptx)
    uv run python scripts/fb33_s21d2_stand.py --setup        # акции, «ru» витрины, строки promos
    DB_CONN_MAX_AGE=0 REDIS_CACHE_URL=redis://localhost:6379/<N> \\
      python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb33_s21d2_stand.py <папка>
Сервер на другом порту — `STAND_URL=http://ptx.siteadaptor.de:<порт>`. Стенд сам возвращает
данные к исходным перед каждым сочетанием (`--setup` через `uv run` с тем же `DB_NAME`). Итог:
«N ✓, 0 ✗». Chromium — /opt/pw-browsers/chromium (playwright install не запускать). Не в CI.
"""

import os
import re
import subprocess
import sys

import standlib as sl

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STRIPS = ("promo_featured", "promo_ending", "promo_upcoming")
#: метка полосы на витрине (как у замков `test_fb33_s21d2_strips._strip`)
MARK = {
    "promo_featured": 'data-promo-strip="featured"',
    "promo_ending": "data-ending-soon",
    "promo_upcoming": 'id="aktionen-vorschau"',
}
ANCHOR = {
    "promo_featured": "aktionen-empfohlen",
    "promo_ending": "aktionen-bald",
    "promo_upcoming": "aktionen-vorschau",
}
AUFBAU = "/dashboard/site/aufbau/?seite="
BWIN = "dialog.ui-bwin[open]"
PANEL = "#schema-panel"
#: строки схемы (оболочка кабинета — сайдбар, полоса черновика — вне среза)
ROWS = "[data-schema-blocks]"

SETUP = """
import copy
from datetime import timedelta
from django.utils import timezone
from django_tenants.utils import schema_context
from apps.tenants.models import Tenant
STRIPS = ("promo_featured", "promo_ending", "promo_upcoming")
t = Tenant.objects.get(schema_name="ptx")
t.disabled_modules = [m for m in (t.disabled_modules or []) if m != "promotions"]
if "ru" not in (t.enabled_locales or []):  # витрина говорит только на языках бизнеса
    t.enabled_locales = [*(t.enabled_locales or ["de"]), "ru"]
cfg = copy.deepcopy(t.site_config or {})
# блок «Liste» над списком — режим блоков страницы (Sprungleiste); строк полос нет — умолчание
cfg.setdefault("page_blocks", {})["promos"] = [
    {"key": "list", "id": "s21d2lb", "enabled": True,
     "data": {"source": "promotions", "sort": "rabatt", "title": "Top"}},
    {"key": "main"},
]
if cfg.get("sections"):
    cfg["sections"] = [s for s in cfg["sections"] if s.get("key") not in STRIPS]
t.site_config = cfg
t.save(update_fields=["disabled_modules", "enabled_locales", "site_config"])
with schema_context("ptx"):
    from apps.promotions.models import Promotion
    Promotion.all_objects.filter(title__de__startswith="S21D2").delete()
    now = timezone.now()
    def mk(title, status="active", ends=20, starts=-1, **kw):
        Promotion.objects.create(title={"de": title}, status=status, promo_type="discount",
            discount_percent=kw.pop("pct", 10), starts_at=now + timedelta(days=starts),
            ends_at=now + timedelta(days=ends), **kw)
    mk("S21D2 Empfohlen", empfohlen=True, pct=30)
    mk("S21D2 Bald", ends=2, pct=15)
    mk("S21D2 Lang", ends=30)
    mk("S21D2 Lang Zwei", ends=40, pct=20)
    mk("S21D2 Spaeter", status="scheduled", starts=3, ends=20)
    mk("S21D2 Weit", status="scheduled", starts=30, ends=60)
print("READY")
"""


def _setup() -> int:
    run = subprocess.run(
        [sys.executable, "manage.py", "shell", "-c", SETUP],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    print(run.stdout[-300:], run.stderr[-300:])
    return 0 if "READY" in run.stdout else 1


def _reset(rep, tag) -> bool:
    """Данные стенда — к исходным (стенд под `uv run --no-project` без Django: через `uv run`)."""
    run = subprocess.run(
        ["uv", "run", "python", os.path.abspath(__file__), "--setup"],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    return rep.check(run.returncode == 0, f"{tag}: данные стенда сброшены ({run.stdout[-120:]!r})")


def _order(html, marks):
    """Позиции меток в разметке (−1 — нет)."""
    return [html.find(m) for m in marks]


def _list_at(html):
    """Начало основного списка: сетка остатка или первая секция рубрики."""
    found = [html.find(m) for m in ('data-grid="promo_list"', 'id="aktionen-rest"')]
    found += [m.start() for m in re.finditer(r'id="aktionen-\d+"', html)][:1]
    found = [i for i in found if i >= 0]
    return min(found) if found else -1


def _in_view(page, anchor):
    return page.evaluate(
        "id => { const e = document.getElementById(id); if (!e) return false;"
        " const r = e.getBoundingClientRect(); return r.top >= -2 && r.top < innerHeight; }",
        anchor,
    )


def _storefront(rep, browser, w, h, lang, js, tag, out, *, expect, below=(), path="/aktionen/"):
    """Витрина: полосы `expect` в этом порядке; `below` — под основным списком."""
    page = sl.open_page(browser, w, h, js=js, lang=lang)
    try:
        resp = page.goto(sl.BASE_URL + path)
        sl.settle(page, js, rep)
        if not rep.check(resp.status == 200, f"{tag}: {path} отвечает 200 ({resp.status})"):
            return
        html = page.content()
        lang_ok = page.evaluate("document.documentElement.lang") or ""
        rep.check(lang_ok.startswith(lang), f"{tag}: язык витрины {lang_ok!r}")
        at = _order(html, [MARK[k] for k in expect])
        rep.check(
            all(i >= 0 for i in at) and at == sorted(at),
            f"{tag}: полосы {list(expect)} — в порядке строк ({at})",
        )
        gone = [k for k in STRIPS if k not in expect and MARK[k] in html]
        rep.check(not gone, f"{tag}: скрытых полос нет ({gone})")
        if path == "/aktionen/":
            start = _list_at(html)
            for k in expect:
                pos = html.find(MARK[k])
                side = pos > start if k in below else pos < start
                rep.check(
                    start >= 0 and side,
                    f"{tag}: «{k}» {'под' if k in below else 'над'} списком",
                )
            _chips(rep, page, js, tag, expect)
        over = sl.overflow(page)
        rep.check(over <= 0, f"{tag}: без гор. прокрутки ({over}px)", code="overflow")
        _a11y_strips(rep, page, f"{tag} витрина {path}")
        rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})")
        sl.shot(page, out, f"s21d2_{tag.replace(' ', '_')}")
    finally:
        page.context.close()


#: области среза на витрине: Sprungleiste-чипы и полосы (оболочка витрины — подвал, поле поиска
#: фильтра — вне среза, их дефекты прежние)
SCOPES = (
    "[data-promo-jump-chips]",
    '[data-promo-strip="featured"]',
    "section[data-ending-soon]",
    "#aktionen-vorschau",
)
#: прежний класс: счётчик «· N» в заголовке бакета (text-gray-400, как у секций каталога и групп
#: акций — эталоны golden_fb3016/golden_fb31p3) — наблюдение, не дефект среза
_COUNTER = re.compile(r"«· \d+»")


def _a11y_strips(rep, page, tag):
    for scope in SCOPES:
        if page.locator(scope).count():
            sl.a11y_check(rep, page, f"{tag} {scope}", scope=scope, minimum=sl.TARGET_MIN)
    for key in page.eval_on_selector_all(
        "section[data-upcoming]", "els => els.map(e => e.dataset.upcoming)"
    ):
        scope = f'section[data-upcoming="{key}"]'
        sl.a11y_check(
            rep, page, f"{tag} {scope}", scope=scope, minimum=sl.TARGET_MIN, contrast=False
        )
        low, unmeasured = sl.low_contrast(page, scope)
        for item in [x for x in low if _COUNTER.search(x)] + unmeasured:
            rep.note(f"a11y-contrast прежнее/не измерено — {item}")
        bad = [x for x in low if not _COUNTER.search(x)]
        rep.check(not bad, f"{tag} {scope}: контраст ({bad[:2]})", code="a11y-contrast")


def _chips(rep, page, js, tag, expect):
    chips = page.eval_on_selector_all(
        "[data-promo-jump] a[data-jump]", "els => els.map(e => e.dataset.jump)"
    )
    want = [ANCHOR[k] for k in expect]
    got = [c for c in chips if c in want]
    rep.check(got == want, f"{tag}: чипы полос в порядке строк ({chips})")
    vorschau = page.locator("#aktionen-vorschau")
    if "promo_upcoming" in expect:
        rep.check(
            vorschau.count() == 1 and vorschau.evaluate("e => e.tagName") == "H2",
            f"{tag}: якорь «Demnächst» — h2",
        )
    for anchor in want:
        target = page.locator(f"#{anchor}")
        if not rep.check(target.count() == 1, f"{tag}: цель чипа #{anchor} есть"):
            continue
        heading = target.evaluate(
            "e => e.tagName === 'H2' ? e.textContent : (e.querySelector('h2') || {}).textContent"
        )
        rep.check(bool((heading or "").strip()), f"{tag}: у #{anchor} заголовок h2")
        page.click(f'[data-promo-jump] a[data-jump="{anchor}"]')
        page.wait_for_timeout(900 if js else 300)
        rep.check(_in_view(page, anchor), f"{tag}: чип #{anchor} привёл к полосе")
        if not js:
            rep.check(page.url.endswith("#" + anchor), f"{tag}: без JS — якорная ссылка")
    page.evaluate("window.scrollTo(0, 0)")


def _discard(page, code):
    page.goto(sl.BASE_URL + AUFBAU + code)
    btn = page.locator('[data-schema-draft] button[value="discard"]')
    if btn.count():
        btn.first.click()
        page.wait_for_load_state("domcontentloaded")


def _rows(page):
    return page.eval_on_selector_all(
        "[data-schema-gear]", "els => els.map(e => e.dataset.schemaGear)"
    )


def _row_op(rep, page, js, tag, ref, op):
    """Действие «⋯» строки: ждём, что ответ пришёл (строки или видимость поменялись)."""
    before = page.content()
    page.click(f"#schema-more-{ref}")
    btn = page.locator(f'[data-schema-more]:has(#schema-more-{ref}) button[name=op][value="{op}"]')
    if not rep.check(btn.count() == 1, f"{tag}: у «{ref}» есть «{op}»"):
        page.keyboard.press("Escape")
        return False
    if js:
        btn.click()
        try:
            page.wait_for_function("h => document.body.innerHTML !== h", arg=before, timeout=6000)
            page.wait_for_selector(f"#schema-row-{ref}", timeout=6000)
            page.wait_for_timeout(400)
        except Exception:
            return rep.check(False, f"{tag}: «{op}» у «{ref}» — ответ не пришёл")
    else:
        with page.expect_navigation():
            btn.click()
        page.wait_for_load_state("domcontentloaded")
    sl.focus_kept(rep, page, f"{tag} после «{op}» у «{ref}»")
    return True


def _save(rep, page, tag):
    btn = page.locator('[data-schema-draft] button[value="save"]')
    if not rep.check(btn.count() == 1, f"{tag}: «Speichern» есть (черновик без конфликта)"):
        return False
    with page.expect_navigation():
        btn.click()
    page.wait_for_load_state("domcontentloaded")
    rep.check(
        page.locator('[data-schema-draft] button[value="save"]').count() == 0,
        f"{tag}: сохранено (черновика нет)",
    )
    sl.focus_kept(rep, page, f"{tag} после «Speichern»")
    return True


def _window(rep, page, js, tag, out):
    """⚙ у строки полосы открывает непустое окно (панель блока; с JS и без)."""
    ref = "promo_featured"
    with page.expect_navigation():
        page.click(f"#schema-row-{ref}")
    page.wait_for_load_state("domcontentloaded")
    sl.settle(page, js, rep)
    box = page.locator(BWIN) if page.locator(BWIN).count() else page.locator(PANEL)
    if not rep.check(box.count() >= 1, f"{tag}: ⚙ «{ref}» — окно/панель есть"):
        return
    scope = BWIN if page.locator(BWIN).count() else PANEL
    sl.focus_kept(rep, page, f"{tag} после ⚙")
    # содержание окна: всё, кроме заголовка, «Fertig» и меню «⋯»
    rest = box.first.evaluate(
        "e => { const c = e.cloneNode(true); c.querySelectorAll("
        "'h2, [data-schema-done], [data-schema-more]').forEach(x => x.remove());"
        " return c.innerText.trim(); }"
    )
    rep.check(len(rest) > 0, f"{tag}: окно полосы не пустое ({rest[:60]!r})", code="window-empty")
    sl.a11y_check(rep, page, f"{tag} окно полосы", scope=scope, minimum=sl.WINDOW_TARGET_MIN)
    sl.shot(page, out, f"s21d2_window_{tag.replace(' ', '_')}")


def _cabinet(rep, browser, w, h, lang, js, tag, out):
    page = sl.open_page(browser, w, h, js=js, lang=lang)
    try:
        if not rep.check(sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), f"{tag}: вход"):
            return
        _discard(page, "promos")
        resp = page.goto(sl.BASE_URL + AUFBAU + "promos")
        sl.settle(page, js, rep)
        if not rep.check(resp.status == 200, f"{tag}: Seitenaufbau promos ({resp.status})"):
            return
        rows = _rows(page)
        at = [rows.index(k) if k in rows else -1 for k in (*STRIPS, "main")]
        rep.check(
            all(i >= 0 for i in at) and at == sorted(at) and at[3] - at[0] == 3,
            f"{tag}: строки полос вплотную над ★ ({rows})",
        )
        over = sl.overflow(page)
        rep.check(over <= 0, f"{tag}: кабинет без гор. прокрутки ({over}px)", code="overflow")
        sl.a11y_check(rep, page, f"{tag} Seitenaufbau promos", scope=ROWS, minimum=44)
        sl.shot(page, out, f"s21d2_aufbau_{tag.replace(' ', '_')}")
        _window(rep, page, js, tag, out)
        page.goto(sl.BASE_URL + AUFBAU + "promos")
        sl.settle(page, js, rep)
        # «Demnächst» под список, «Endet bald» скрыть
        if _row_op(rep, page, js, tag, "promo_upcoming", "down"):
            rows = _rows(page)
            rep.check(
                rows.index("promo_upcoming") == rows.index("main") + 1,
                f"{tag}: «Nach unten» — «Demnächst» сразу под ★ ({rows})",
            )
        _row_op(rep, page, js, tag, "promo_ending", "toggle")
        page.goto(sl.BASE_URL + AUFBAU + "promos")
        sl.settle(page, js, rep)
        sl.a11y_check(rep, page, f"{tag} Seitenaufbau черновик", scope=ROWS, minimum=44)
        _save(rep, page, tag)
        # «+ Block» на главной — «Endet bald»
        _discard(page, "home")
        page.goto(sl.BASE_URL + AUFBAU + "home")
        sl.settle(page, js, rep)
        sl.a11y_check(rep, page, f"{tag} Seitenaufbau главной", scope=ROWS, minimum=44)
        before = _rows(page)
        add = page.locator('details[data-schema-add="end"]')
        if rep.check(add.count() == 1, f"{tag}: «+ Block» в конце главной"):
            page.click("#schema-add-end")
            btn = page.locator(
                'details[data-schema-add="end"] button[name=type][value="promo_ending"]'
            )
            if rep.check(btn.count() == 1, f"{tag}: в «+ Block» есть «Endet bald»"):
                with page.expect_navigation():
                    btn.click()
                page.wait_for_load_state("domcontentloaded")
                sl.settle(page, js, rep)
                sl.focus_kept(rep, page, f"{tag} после «+ Block»")
                if js and page.locator(BWIN).count():
                    sl.a11y_check(rep, page, f"{tag} окно нового блока", scope=BWIN, minimum=44)
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(500)
                page.goto(sl.BASE_URL + AUFBAU + "home")
                sl.settle(page, js, rep)
                rep.check(
                    len(_rows(page)) == len(before) + 1,
                    f"{tag}: строка нового блока на главной ({len(before)} → {len(_rows(page))})",
                )
                _save(rep, page, tag + " главная")
        rep.check(not page.js_errors, f"{tag}: кабинет без ошибок JS ({page.js_errors[:2]})")
    finally:
        page.context.close()


def main() -> None:
    if "--setup" in sys.argv:
        sys.exit(_setup())
    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/s21d2"
    rep = sl.Report()
    with sl.launch() as browser:
        for w, h, lang, js in sl.matrix():
            tag = f"{w} {lang} {'js' if js else 'nojs'}"
            if not _reset(rep, tag):
                continue
            _storefront(rep, browser, w, h, lang, js, tag, out, expect=STRIPS)
            _cabinet(rep, browser, w, h, lang, js, tag + " кабинет", out)
            _storefront(
                rep,
                browser,
                w,
                h,
                lang,
                js,
                tag + " после",
                out,
                expect=("promo_featured", "promo_upcoming"),
                below=("promo_upcoming",),
            )
            _storefront(
                rep,
                browser,
                w,
                h,
                lang,
                js,
                tag + " главная",
                out,
                expect=("promo_ending",),
                path="/",
            )
    if rep.fail:
        print("\nвсе ✗:")
        for label in rep.fail:
            print("  " + label[:200])
    rep.finish()


if __name__ == "__main__":
    main()

"""FB-33 стопка 21, срез 21a2: стенд «вид „Weitere Termine“ в окне блока» (retreat).

Что проверяет (1440×900 и 390×844, de и ru, без JS и с JS):
- окно строки «Weitere Termine» общей страницы событий, вкладка «Wie anordnen»: поле
  «Darstellung» — `<select>` с подписью и тремя пунктами, без гор. скролла, `a11y_check`
  окна; у соседней строки «на месте» («Gruppen») поля нет;
- выбор вида: с JS — по `change` (фокус не потерян, `focus_kept`), без JS — «Übernehmen»;
  до «Speichern» витрина прежняя, после — раздел события серии рисуется выбранным видом
  (`data-dates-view`);
- своя структура одного события: окно показывает общий вид, выбор другого — копия события;
  витрина этого события — свой вид, соседнее событие серии — общий;
- общий вид меняют ещё раз: событие со своим видом его не подхватывает.

Запуск (только стенд-БД, имя кончается на `_stand`; демо-кит `retreat`):

    DB_NAME=platform_21a2_stand uv run python scripts/fb33_s21a2_dates_view_stand.py --setup <папка>
    DB_NAME=platform_21a2_stand DB_CONN_MAX_AGE=0 uv run python manage.py runserver \\
        0.0.0.0:8122 --settings=config.settings.stand --noreload
    STAND_URL=http://retreat.siteadaptor.de:8122 \\
        uv run --no-project --with playwright==1.55.0 \\
        python scripts/fb33_s21a2_dates_view_stand.py <папка>

Итог «N ✓, 0 ✗».
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import standlib as sl

SLUG = "retreat"
EMAIL = f"{SLUG}@example.com"
PASSWORD = "demo-12345678"  # seed_demo_tenants.DEMO_PASSWORD
AUFBAU = "/dashboard/site/aufbau/"
ROW = "more_dates"
SELECT = "#schema-f-dates_view"
WINDOW = "[data-schema-panel]"
SAVE = "[data-schema-draft] button[name=op][value=save]"
VIEWS = ("zeilen", "kacheln", "kalender")
#: значение поля → `data-dates-view` раздела на витрине (`events.listing.event_dates`)
SHOWN = {v: v for v in VIEWS}

SETUP = f"""
import json, uuid
from datetime import timedelta
from django.utils import timezone
from django_tenants.utils import schema_context
from apps.tenants.models import Tenant
t = Tenant.objects.get(schema_name={SLUG!r})
if "ru" not in (t.enabled_locales or []):
    t.enabled_locales = [*(t.enabled_locales or ["de"]), "ru"]
config = dict(t.site_config or {{}})
detail = dict(config.get("event_detail") or {{}})
detail.pop("dates_view", None)
config["event_detail"] = detail
t.site_config = config
t.save(update_fields=["enabled_locales", "site_config"])
with schema_context({SLUG!r}):
    from apps.core import object_structure
    from apps.events.models import Event
    now = timezone.now()
    events = list(Event.objects.filter(title__startswith="21a2 Stand Serie").order_by("starts_at"))
    if not events:
        sid = uuid.uuid4()
        events = [
            Event.objects.create(
                title=f"21a2 Stand Serie {{n}}", series_id=sid, status=Event.STATUS_PUBLISHED,
                starts_at=now + timedelta(days=20 + 7 * n), price_cents=1500, capacity=12,
                questions=[], registration_fields=[],
            )
            for n in range(1, 5)
        ]
    Event._base_manager.filter(pk__in=[e.pk for e in events]).update(structure={{"v": 1}})
    own, other = events[0], events[1]
    code = object_structure.code_of(object_structure.ref("event", own), own)
    print("SETUP" + json.dumps({{"own": str(own.pk), "other": str(other.pk), "code": code}}))
"""


def _orm(code: str) -> dict:
    db = os.environ.get("DB_NAME", "")
    if not db.endswith("_stand"):
        sys.exit("--setup — только на стенд-БД (DB_NAME=…_stand)")
    res = subprocess.run(
        [
            "uv",
            "run",
            "python",
            "manage.py",
            "shell",
            "--settings=config.settings.stand",
            "-c",
            code,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    line = next((ln for ln in res.stdout.splitlines() if ln.startswith("SETUP")), None)
    if line is None:
        sys.exit("ORM-шаг не удался:\n" + res.stderr[-1500:])
    return json.loads(line[5:])


def setup(out: str) -> None:
    data = _orm(SETUP)
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "setup.json"), "w") as fh:
        json.dump(data, fh)
    print("setup:", data)


def _name(tag: str, what: str) -> str:
    return f"{what}_{tag.replace(' ', '_')}"


def _open_window(page, js, rep, code, ref=ROW):
    page.goto(f"{sl.BASE_URL}{AUFBAU}?seite={code}&block={ref}&tab=wie")
    sl.settle(page, js, rep)


def _current(page) -> str:
    return page.locator(SELECT).evaluate("el => el.value")


def _shown(page, js, rep, pk, tag, out=None, name=None) -> str | None:
    """`data-dates-view` раздела на витрине события (None — раздела нет).

    Каждый показ витрины мерится: гор. скролл и цели ≥ 24px в разделе; снимок (если задано
    имя) — после прокрутки к разделу."""
    page.goto(f"{sl.BASE_URL}/veranstaltung/{pk}/")
    sl.settle(page, js, rep)
    node = page.locator("[data-dates-view]")
    if not node.count():
        return None
    node.first.scroll_into_view_if_needed()
    over = sl.overflow(page)
    rep.check(over <= 0, f"{tag}: витрина без гор. скролла ({over}px)", code="overflow")
    sl.a11y_check(rep, page, f"{tag}: витрина", scope="[data-dates-view]", minimum=24)
    if out and name:
        sl.shot(page, out, _name(tag, name))
    return node.first.get_attribute("data-dates-view")


def _current_shared(page, js, rep, pk, tag) -> str | None:
    """Общий вид сейчас — по витрине соседнего события (без снимка и замеров)."""
    page.goto(f"{sl.BASE_URL}/veranstaltung/{pk}/")
    sl.settle(page, js, rep)
    node = page.locator("[data-dates-view]")
    return node.first.get_attribute("data-dates-view") if node.count() else None


def _pick(rep, page, tag, js, code, value) -> None:
    """Выбрать вид в окне строки и записать черновик («Speichern» схемы страницы)."""
    _open_window(page, js, rep, code)
    if js:
        # владелец меняет значение у поля с фокусом (`select_option` сам фокус не ставит)
        page.focus(SELECT)
        with page.expect_response(lambda r: AUFBAU in r.url and r.request.method == "POST"):
            page.select_option(SELECT, value)
        sl.settle(page, js, rep)
        page.wait_for_selector(SELECT)
        sl.focus_kept(rep, page, f"{tag}: выбор «{value}»")
        active = page.evaluate("document.activeElement && document.activeElement.id")
        rep.check(
            active == SELECT[1:],
            f"{tag}: после выбора «{value}» фокус на поле вида (сейчас «{active}»)",
        )
    else:
        page.select_option(SELECT, value)
        with page.expect_navigation():
            page.click("#bw-form-fields button[name=op][value=update]:not(.sr-only)")
        sl.focus_kept(rep, page, f"{tag}: «Übernehmen» без JS «{value}»")
        active = page.evaluate("document.activeElement && document.activeElement.id")
        rep.note(f"{tag}: без JS после «Übernehmen» фокус на «{active}»")
    rep.check(_current(page) == value, f"{tag}: окно показывает выбранное «{value}»")
    rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})")


def _save(rep, page, tag, js, code) -> None:
    page.goto(f"{sl.BASE_URL}{AUFBAU}?seite={code}")
    sl.settle(page, js, rep)
    if not rep.check(page.locator(SAVE).count() == 1, f"{tag}: у страницы есть черновик"):
        return
    with page.expect_navigation():
        page.click(SAVE)
    sl.settle(page, js, rep)
    rep.check(page.locator(SAVE).count() == 0, f"{tag}: «Speichern» — черновика нет")
    if js:
        sl.focus_kept(rep, page, f"{tag}: после «Speichern»")


def _window_checks(rep, page, tag, js, out, code, what) -> None:
    _open_window(page, js, rep, code)
    select = page.locator(SELECT)
    if not rep.check(select.count() == 1, f"{tag}: {what} — поле «Darstellung» в окне"):
        return
    rep.check(select.is_visible(), f"{tag}: {what} — поле видно на «Wie anordnen»")
    # 21a3: у события первым идёт «wie die Website» (пустое значение) — его стенд 21a3
    values = select.locator("option").evaluate_all("els => els.map(o => o.value).filter(Boolean)")
    rep.check(tuple(values) == VIEWS, f"{tag}: {what} — три пункта {values}")
    label = page.locator(f"label[for={SELECT[1:]}]")
    rep.check(
        label.count() == 1 and bool(label.inner_text().strip()),
        f"{tag}: {what} — у поля подпись",
    )
    over = sl.overflow(page)
    rep.check(over <= 0, f"{tag}: {what} — без гор. скролла ({over}px)", code="overflow")
    sl.a11y_check(rep, page, f"{tag}: {what}", scope=WINDOW, minimum=44)
    sl.shot(page, out, _name(tag, what))


def _other(value: str, *avoid: str) -> str:
    return next(v for v in VIEWS if v != value and v not in avoid)


def walk(rep, page, tag, js, st, out) -> None:
    own, other, code = st["own"], st["other"], st["code"]
    # ── общая страница событий ──
    _window_checks(rep, page, tag, js, out, "event", "fenster_typ")
    before = _current(page)
    rep.check(
        _shown(page, js, rep, other, tag) == SHOWN[before],
        f"{tag}: витрина рисует сохранённый общий вид «{before}»",
    )
    _open_window(page, js, rep, "event", "groups")
    rep.check(page.locator(SELECT).count() == 0, f"{tag}: у «Gruppen» поля вида нет")
    shared = _other(before)
    _pick(rep, page, tag, js, "event", shared)
    rep.check(
        _shown(page, js, rep, other, tag) == SHOWN[before],
        f"{tag}: до «Speichern» витрина прежняя",
    )
    _save(rep, page, tag, js, "event")
    rep.check(
        _shown(page, js, rep, other, tag, out, f"storefront_{shared}") == SHOWN[shared],
        f"{tag}: после «Speichern» общий вид — «{shared}»",
    )
    # ── своя структура одного события ──
    _window_checks(rep, page, tag, js, out, code, "fenster_objekt")
    shows = _current(page)  # 21a3: без ключа — "" («wie die Website»)
    mine = _other(shows, shared)
    _pick(rep, page, tag, js, code, mine)
    _save(rep, page, tag, js, code)
    rep.check(
        _shown(page, js, rep, own, tag, out, f"storefront_own_{mine}") == SHOWN[mine],
        f"{tag}: у события свой вид — «{mine}»",
    )
    rep.check(
        _shown(page, js, rep, other, tag) == SHOWN[shared],
        f"{tag}: соседнее событие — общий вид «{shared}»",
    )
    # ── общий вид меняют ещё раз: событие со своим видом его не подхватывает ──
    again = _other(shared, mine)
    _pick(rep, page, tag, js, "event", again)
    _save(rep, page, tag, js, "event")
    rep.check(
        _shown(page, js, rep, other, tag) == SHOWN[again], f"{tag}: общий вид сменён на «{again}»"
    )
    rep.check(
        _shown(page, js, rep, own, tag) == SHOWN[mine], f"{tag}: свой вид события остался «{mine}»"
    )
    _open_window(page, js, rep, code)
    rep.check(_current(page) == mine, f"{tag}: окно события показывает свой вид «{mine}»")
    # ── все три вида на витрине (Zeilen, Kacheln, Kalender): обзор общего вида кругом ──
    for view in VIEWS:
        if _current_shared(page, js, rep, other, tag) != view:
            _pick(rep, page, tag, js, "event", view)
            _save(rep, page, tag, js, "event")
        rep.check(
            _shown(page, js, rep, other, tag, out, f"storefront_all_{view}") == SHOWN[view],
            f"{tag}: витрина — вид «{view}»",
        )


def main(out: str) -> None:
    with open(os.path.join(out, "setup.json")) as fh:
        st = json.load(fh)
    rep = sl.Report()
    with sl.launch() as browser:
        for w, h, lang, js in sl.matrix():
            tag = f"{w} {lang} {'js' if js else 'nojs'}"
            print(f"— {tag}")
            page = sl.open_page(browser, w, h, js=js, lang=lang)
            if rep.check(sl.login(page, sl.BASE_URL, EMAIL, PASSWORD), f"{tag}: вход"):
                walk(rep, page, tag, js, st, out)
            page.context.close()
    rep.finish("21a2")


if __name__ == "__main__":
    if "--setup" in sys.argv:
        setup(sys.argv[-1])
        sys.exit(0)
    main(sys.argv[1])

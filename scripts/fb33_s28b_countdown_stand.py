"""FB-33 28b: обратный отсчёт по WCAG 2.2.2 (пауза, без aria-live, reduced-motion, без JS).

Одна кнопка `[data-cd-pause]` на страницу для обоих тикеров (`[data-countdown]` в
`templates/storefront/_base.html` и сегменты `[data-cd]` в `_countdown_script.html`).

    python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand --noreload
    uv run python scripts/text_pages_stand.py --setup          # тенант ptx, один раз
    uv run python scripts/fb33_s28b_countdown_stand.py --setup  # акции S28B + язык ru
    uv run --no-project --with playwright python scripts/fb33_s28b_countdown_stand.py <папка>

Не входит в CI (там нет браузера).
"""

from __future__ import annotations

import re
import subprocess
import sys

import standlib as sl

SETUP = """
from datetime import timedelta
from django.utils import timezone
from django_tenants.utils import schema_context
from apps.tenants.models import Tenant
t = Tenant.objects.get(schema_name="ptx")
t.disabled_modules = [m for m in (t.disabled_modules or []) if m != "promotions"]
if "ru" not in (t.enabled_locales or []):  # витрина говорит только на языках бизнеса
    t.enabled_locales = [*(t.enabled_locales or ["de"]), "ru"]
t.save(update_fields=["disabled_modules", "enabled_locales"])
with schema_context("ptx"):
    from apps.promotions.models import Promotion
    Promotion.all_objects.filter(title__de__startswith="S28B").delete()
    now = timezone.now()
    for i, title in enumerate(["S28B Eins", "S28B Zwei", "S28B Drei"]):
        Promotion.objects.create(title={"de": title}, status="active", promo_type="discount",
            discount_percent=10 + i, starts_at=now - timedelta(days=1),
            ends_at=now + timedelta(days=2, hours=2, minutes=13 + i), show_countdown=True)
print("READY")
"""

DATE_RE = re.compile(r"\d\d\.\d\d\. \d\d:\d\d")
HMS_RE = re.compile(r"\d\d:\d\d")
CYR = re.compile(r"[а-яёіїє]", re.I)
TICK_WAIT = 2600  # мс: «на паузе текст не меняется 2+ секунды»


def _setup() -> int:
    run = subprocess.run(
        [sys.executable, "manage.py", "shell", "--settings=config.settings.stand", "-c", SETUP],
        capture_output=True,
        text=True,
    )
    print(run.stdout[-300:], run.stderr[-300:])
    return 0 if "READY" in run.stdout else 1


def promo_url(page) -> str:
    """Адрес детали первой акции S28B — из списка `/aktionen/`."""
    page.goto(sl.BASE_URL + "/aktionen/")
    return page.evaluate(
        "(() => { const a = [...document.querySelectorAll('a[href*=\"/p/\"]')][0];"
        " return a ? a.getAttribute('href') : ''; })()"
    )


def pause_checks(rep, page, tag, lang, js_texts):
    """Пункт 1: одна кнопка, первая в main, вне a/button, видимая, ≥ 44 px, одна остановка Tab."""
    btns = page.locator("[data-cd-pause]")
    n = btns.count()
    if not rep.check(n == 1, f"{tag}: ровно одна [data-cd-pause] ({n})", code="cd-pause-count"):
        return None
    btn = btns.first
    info = page.evaluate(
        """() => {
          const b = document.querySelector('[data-cd-pause]');
          const m = document.querySelector('main');
          const r = b.getBoundingClientRect();
          return {first: m.firstElementChild === b, inMain: m.contains(b),
                  nested: !!(b.parentElement && b.parentElement.closest('a,button')),
                  h: r.height, w: r.width, aria: b.getAttribute('aria-pressed'),
                  mains: document.querySelectorAll('main').length};
        }"""
    )
    rep.check(
        info["inMain"] and info["first"], f"{tag}: кнопка первая в <main>", code="cd-pause-first"
    )
    rep.check(not info["nested"], f"{tag}: кнопка не внутри a/button", code="cd-pause-nested")
    rep.check(btn.is_visible(), f"{tag}: кнопка видима", code="cd-pause-visible")
    rep.check(info["h"] >= 44, f"{tag}: высота кнопки {info['h']:.0f}px ≥ 44", code="a11y-target")
    # Tab: сколько раз фокус попадает на кнопку за круг по странице
    page.evaluate("document.activeElement && document.activeElement.blur()")
    stops = 0
    for _ in range(80):
        page.keyboard.press("Tab")
        if page.evaluate("document.activeElement.hasAttribute('data-cd-pause')"):
            stops += 1
        if page.evaluate("document.activeElement === document.body") and stops:
            break
    rep.check(stops == 1, f"{tag}: Tab — одна остановка на кнопке ({stops})", code="cd-pause-tab")
    return btn


def snapshot(page):
    return page.evaluate(
        "[...document.querySelectorAll('[data-countdown],[data-cd-s]')].map(e=>e.textContent).join('|')"
    )


def run_pause_flow(rep, page, tag, lang, btn):
    """Пункт 2: подписи, пауза держит текст 2+ с, возобновление — меняет."""
    label0 = btn.inner_text().strip()
    rep.check(
        "anhalten" in label0 if lang == "de" else CYR.search(label0),
        f"{tag}: подпись до клика «{label0}»",
        code="cd-label",
    )
    # пока идёт — меняется
    before = snapshot(page)
    try:
        page.wait_for_function(
            "b => [...document.querySelectorAll('[data-countdown],[data-cd-s]')].map(e=>e.textContent).join('|') !== b",
            arg=before,
            timeout=3500,
        )
        ticking = True
    except Exception:  # noqa: BLE001
        ticking = False
    rep.check(ticking, f"{tag}: до паузы текст отсчёта меняется", code="cd-ticking")
    btn.click()
    label1 = btn.inner_text().strip()
    rep.check(
        ("fortsetzen" in label1) if lang == "de" else (CYR.search(label1) and label1 != label0),
        f"{tag}: после клика «{label1}»",
        code="cd-label",
    )
    page.wait_for_timeout(300)  # дать закончиться уже идущему тику
    frozen = snapshot(page)
    page.wait_for_timeout(TICK_WAIT)
    rep.check(
        snapshot(page) == frozen,
        f"{tag}: на паузе текст не меняется {TICK_WAIT} мс",
        code="cd-frozen",
    )
    btn.click()
    try:
        page.wait_for_function(
            "b => [...document.querySelectorAll('[data-countdown],[data-cd-s]')].map(e=>e.textContent).join('|') !== b",
            arg=frozen,
            timeout=3500,
        )
        resumed = True
    except Exception:  # noqa: BLE001
        resumed = False
    rep.check(resumed, f"{tag}: после возобновления текст меняется", code="cd-resume")
    rep.check(btn.inner_text().strip() == label0, f"{tag}: подпись вернулась", code="cd-label")


def no_live(rep, page, tag):
    """Пункт 3: ни aria-live, ни role=timer у отсчётов (и у их предков до main)."""
    bad = page.evaluate(
        """() => [...document.querySelectorAll('[data-countdown],[data-cd]')].filter(e =>
            e.closest('[aria-live],[role=timer],[role=status],[role=alert]')
            || e.querySelector('[aria-live],[role=timer]')).length"""
    )
    rep.check(bad == 0, f"{tag}: нет aria-live/role=timer у отсчётов ({bad})", code="cd-live")


def reduced_checks(rep, page, tag, lang, detail):
    """Пункт 4: reduced-motion — старт на паузе, без секунд, единицы вместо «02:13»."""
    btn = page.locator("[data-cd-pause]")
    if not rep.check(btn.count() == 1, f"{tag}: reduced: кнопка есть", code="cd-pause-count"):
        return
    label = btn.first.inner_text().strip()
    rep.check(
        ("fortsetzen" in label) if lang == "de" else bool(CYR.search(label)),
        f"{tag}: reduced: старт на паузе «{label}»",
        code="cd-reduced",
    )
    if detail:
        secs = page.evaluate("[...document.querySelectorAll('[data-cd-s]')].map(e=>e.textContent)")
        rep.check(
            secs and all(s == "–" for s in secs),
            f"{tag}: reduced: секунды «–» {secs[:2]}",
            code="cd-reduced",
        )
        page.wait_for_timeout(1500)
        secs = page.evaluate("[...document.querySelectorAll('[data-cd-s]')].map(e=>e.textContent)")
        rep.check(
            all(s == "–" for s in secs), f"{tag}: reduced: секунды остаются «–»", code="cd-reduced"
        )
    else:
        # 29e: единицы — формы ngettext из #sf-cd-plural («1 Tag 11 Stunden 9 Minuten»), а не «Std./min»
        words = page.evaluate(
            "(() => { const p = JSON.parse(document.getElementById('sf-cd-plural').textContent);"
            " return Object.values(p).flatMap(o => Object.values(o)).map(f => f.replace('%(n)s', '').trim()); })()"
        )
        lab = words
        texts = page.evaluate(
            "[...document.querySelectorAll('[data-countdown]')].map(e=>e.textContent)"
        )
        ok = bool(texts) and all(
            not HMS_RE.search(t)
            and all(w.isdigit() or w in words for w in t.split())
            and any(w in words for w in t.split())
            for t in texts
        )
        rep.check(
            ok,
            f"{tag}: reduced: единицы ({', '.join(sorted(set(words))[:4])}…), без «02:13»: {texts[:2]}",
            code="cd-reduced",
        )
        if lang == "ru":
            rep.check(
                bool(CYR.search("".join(lab))),
                f"{tag}: reduced: единицы по-русски {lab}",
                code="cd-i18n",
            )


def nojs_checks(rep, page, tag, detail):
    """Пункт 5: без JS — «bis дд.мм. ЧЧ:ММ», строка [data-cd-nojs], кнопки нет."""
    rep.check(
        page.locator("[data-cd-pause]").count() == 0, f"{tag}: без JS кнопки нет", code="cd-nojs"
    )
    if detail:
        n = page.locator("[data-cd-nojs]")
        vis = n.count() > 0 and n.first.is_visible()
        txt = n.first.inner_text() if n.count() else ""
        rep.check(
            vis and DATE_RE.search(txt),
            f"{tag}: без JS [data-cd-nojs] видна «{txt.strip()}»",
            code="cd-nojs",
        )
    else:
        texts = page.evaluate(
            "[...document.querySelectorAll('[data-countdown]')].map(e=>e.textContent.trim())"
        )
        rep.check(
            bool(texts) and all(DATE_RE.search(t) for t in texts),
            f"{tag}: без JS срок «{texts[:1]}»",
            code="cd-nojs",
        )


def js_lead_checks(rep, page, tag, detail):
    """Пункт 5 (с JS): [data-cd-nojs] скрыта, [data-cd-js] показана."""
    if detail:
        hid = page.evaluate("[...document.querySelectorAll('[data-cd-nojs]')].every(e => e.hidden)")
        rep.check(hid, f"{tag}: с JS [data-cd-nojs] скрыта", code="cd-nojs")
        txt = page.evaluate(
            "document.querySelector('[data-cd-d]') && document.querySelector('[data-cd-d]').textContent"
        )
        rep.check(txt not in (None, ""), f"{tag}: сегмент дней заполнен ({txt})", code="cd-nojs")
    else:
        shown = page.evaluate(
            "[...document.querySelectorAll('[data-cd-js]')].every(e => !e.hidden && e.textContent.trim())"
        )
        rep.check(shown, f"{tag}: с JS [data-cd-js] показан", code="cd-nojs")


def visit(rep, browser, w, h, lang, js, out, name, path, detail, reduced=None):
    tag = f"{w} {lang} {'js' if js else 'nojs'}{' reduce' if reduced else ''} {name}"
    page = sl.open_page(browser, w, h, js=js, lang=lang, reduced_motion=reduced)
    resp = page.goto(sl.BASE_URL + path)
    sl.settle(page, js, rep)
    rep.check(resp.status < 400, f"{tag}: ответ {resp.status}", code="status")
    over = sl.overflow(page)
    rep.check(over <= 0, f"{tag}: без гор. скролла ({over}px)", code="overflow")
    marker = "[data-cd]" if detail else "[data-countdown]"
    if not rep.check(
        page.locator(marker).count() > 0, f"{tag}: отсчёт на странице", code="cd-present"
    ):
        page.context.close()
        return
    if not js:
        nojs_checks(rep, page, tag, detail)
    else:
        page.wait_for_timeout(1200)  # первый тик + кнопка
        js_lead_checks(rep, page, tag, detail)
        no_live(rep, page, tag)
        if reduced:
            reduced_checks(rep, page, tag, lang, detail)
        btn = pause_checks(rep, page, tag, lang, None)
        if btn is not None and not reduced:
            run_pause_flow(rep, page, tag, lang, btn)
        sl.a11y_check(rep, page, tag, scope="main", minimum=24)
    rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})", code="js")
    sl.shot(page, out, f"{name}_{w}_{lang}_{'js' if js else 'nojs'}{'_reduce' if reduced else ''}")
    page.context.close()


def main() -> None:
    if "--setup" in sys.argv:
        sys.exit(_setup())
    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/stand28b"
    rep = sl.Report()
    with sl.launch() as browser:
        probe = sl.open_page(browser, 1440, 900, js=False, lang="de")
        detail_path = promo_url(probe)
        probe.context.close()
        if not rep.check(bool(detail_path), f"деталь акции найдена ({detail_path})", code="setup"):
            rep.finish()
        for w, h, lang, js in sl.matrix():
            visit(rep, browser, w, h, lang, js, out, "home", "/", False)
            visit(rep, browser, w, h, lang, js, out, "aktionen", "/aktionen/", False)
            visit(rep, browser, w, h, lang, js, out, "detail", detail_path, True)
            if js:
                visit(rep, browser, w, h, lang, js, out, "home", "/", False, reduced="reduce")
                visit(
                    rep, browser, w, h, lang, js, out, "detail", detail_path, True, reduced="reduce"
                )
    rep.finish()


if __name__ == "__main__":
    main()

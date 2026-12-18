"""FB-33 стопка 24, волна A — приёмка витрины: якоря тура, кольцо FAQ, полоса «Anfrage», корзина.

План — `docs/fb33-stack24-plan-2026-12-13.md` (24a–24e). Обход `standlib.matrix()`: 1440/390 × de/ru ×
без JS/с JS; на каждой странице — `a11y_check` (витрина — 24 px) и горизонтальный скролл.

Стенд-БД (свежая, на базе ветки):

    psql -c "CREATE DATABASE platform_s24_stand"
    DB_NAME=platform_s24_stand python manage.py migrate_schemas --shared --settings=config.settings.stand
    DB_NAME=platform_s24_stand python manage.py seed_demo_tenants --kit tours catering shop \
        --settings=config.settings.stand
    DB_NAME=platform_s24_stand python manage.py shell --settings=config.settings.stand \
        < <(python scripts/fb33_s24a_stand.py --setup-code)   # два тура со стартами (в ките туров нет)
    DB_NAME=platform_s24_stand DB_CONN_MAX_AGE=0 python manage.py runserver 0.0.0.0:8000 \
        --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb33_s24a_stand.py <папка-скриншотов>

Проверки:
* 24a — `section#termine` и `section[id^=land-]`: `scroll-margin-top` 96px, после перехода по якорю
  верх секции ниже липкой шапки;
* 24b — `<summary>` FAQ главной магазина в фокусе: контур ≥ 2px и белая подложка;
* 24c — полоса «Anfrage» кейтеринга: текст на акценте ≥ 4,5:1, кнопка и ссылка ≥ 44px, их текст на
  белом ≥ 4,5:1;
* 26j (стопка 26) — страница и список туров, отзывы туров, листинг магазина: приглушённый текст
  `text-gray-600` на кремовом фоне Look ≥ 4,5:1 (`low_contrast`), цена «free» карточки не светлее;
  поле поиска шапки названо (`aria-label`, не только placeholder);
* 24e — корзина с товаром: ✕, «Apply» ≥ 44px, эмодзи строк скрыты («+ Add more» и 🛒 — охраняемые
  эталоны fb31p5, остаток 24e-guarded);
* 29f (6) — шапка группы акций (`templates/storefront/promo_group/_header.html`) магазина: группы
  `Stand-Countdown` (шапка «Countdown», сегментный отсчёт), `Stand-Prospekt` и `Stand-Standard` из
  `SETUP_CODE`; `/aktionen/?gruppe=…` — шапка `[data-group-head]` с названием группы, без JS — срок
  `[data-cd-nojs]` «bis дд.мм. ЧЧ:ММ» (год — только не текущий, 29e), с JS — сегмент дней заполнен; без гор.
  скролла и `a11y_check`.
"""

from __future__ import annotations

import re
import sys

import standlib as sl

PORT = re.search(r":(\d+)$", sl.BASE_URL)
PORT = f":{PORT.group(1)}" if PORT else ""
SCHEME_HOST = "http://{}." + sl.BASE_DOMAIN + PORT

SETUP_CODE = """
from django.utils import timezone
from django_tenants.utils import schema_context
with schema_context("touren"):
    from apps.events.models import Event, Tour
    for country, slug in (("Indien", "stand-indien"), ("Norwegen", "stand-norwegen")):
        tour, _ = Tour.objects.get_or_create(slug=slug, defaults=dict(
            title=f"Stand-Tour {country}", is_published=True, country=country,
            itinerary=[{"day": 1, "title": "Start", "visibility": "public"}]))
        for days in (30, 60, 90):
            Event.objects.get_or_create(tour=tour, title=f"{country} {days}", defaults=dict(
                status=Event.STATUS_PUBLISHED, price_cents=149000,
                starts_at=timezone.now() + timezone.timedelta(days=days)))
# 29f (6): три группы акций магазина — шапки «Countdown», «Prospekt» и обычная (promo_group/_header.html)
from apps.tenants.models import Tenant
shop = Tenant.objects.get(schema_name="shop")
cfg = dict(shop.site_config or {})
# вид группы — строки страницы группы `page_blocks[<host>]` (коды `promo_groups` больше не читаются)
from apps.core import page_parts as pp
from apps.promotions.promo_parts import PROMO_GROUP
from apps.tenants.siteconfig import promo_group_host
blocks = dict(cfg.get("page_blocks") or {})
for key, code in (("Stand-Countdown", "countdown"), ("Stand-Prospekt", "prospekt")):
    blocks[promo_group_host(key)] = pp.rows_for(PROMO_GROUP, pp.from_code(PROMO_GROUP, code))
cfg["page_blocks"] = blocks
shop.disabled_modules = [m for m in (shop.disabled_modules or []) if m != "promotions"]
shop.site_config = cfg
shop.save(update_fields=["site_config", "disabled_modules"])
with schema_context("shop"):
    from apps.promotions.models import Promotion
    Promotion.all_objects.filter(title__de__startswith="S24A ").delete()
    now = timezone.now()
    for i, group in enumerate(("Stand-Countdown", "Stand-Countdown", "Stand-Prospekt", "Stand-Standard")):
        Promotion.objects.create(title={"de": f"S24A {group} {i}"}, status="active",
            promo_type="discount", discount_percent=10 + i, group=group,
            starts_at=now - timezone.timedelta(days=1),
            ends_at=now + timezone.timedelta(days=3, hours=4 + i), show_countdown=True)
print("READY")
"""

_RGB = "s => (s.match(/\\d+(\\.\\d+)?/g) || []).slice(0, 3).map(Number)"


def _rgb(page, handle, prop):
    return page.evaluate(f"([el, p]) => ({_RGB})(getComputedStyle(el)[p])", [handle, prop])


def _box(handle):
    box = handle.bounding_box() or {"width": 0, "height": 0}
    return box["width"], box["height"]


def anchors(rep, page, tag, js):
    """24a: якорь не уходит под липкую шапку."""
    base = SCHEME_HOST.format("touren")
    for path, sel in (
        ("/tour/stand-indien/#termine", "section#termine"),
        ("/touren/#land-norwegen", "#land-norwegen"),
    ):
        resp = page.goto(base + path)
        sl.settle(page, js, rep)
        status = resp.status if resp is not None else 0  # 24A-stand-dark L2: goto без ответа → None
        rep.check(0 < status < 400, f"{tag} {path}: ответ {status}", code="status")
        el = page.query_selector(sel)
        if not rep.check(el is not None, f"{tag} {path}: якорь {sel}", code="24a"):
            continue
        # отступ якоря = scroll-margin якоря + scroll-padding корня (под липкой шапкой margin снят — 24-B L4)
        gap = page.evaluate(
            "el => parseFloat(getComputedStyle(el).scrollMarginTop)"
            " + parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop || 0)",
            el,
        )
        rep.check(gap == 96, f"{tag} {path}: отступ якоря {gap}px", code="24a")
        page.evaluate("el => el.scrollIntoView()", el)
        top = page.evaluate("el => el.getBoundingClientRect().top", el)
        head = page.evaluate(
            "() => { const h = [...document.querySelectorAll('header, nav')].find(e => "
            "['sticky','fixed'].includes(getComputedStyle(e).position) && e.getBoundingClientRect().top <= 0.5); "
            "return h ? h.getBoundingClientRect().bottom : 0; }"
        )
        if not head:
            # 24A-stand-dark M2: без липкой шапки сравнение холостое — отметка, а не ✓
            rep.note(f"{tag} {path}: липкой шапки нет — проверка «якорь под шапкой» не применима")
        else:
            rep.check(
                top >= head - 0.5,
                f"{tag} {path}: верх якоря {top:.0f} ≥ низ шапки {head:.0f}",
                code="24a",
            )
            pad = page.evaluate("() => getComputedStyle(document.documentElement).scrollPaddingTop")
            rep.check(pad == "96px", f"{tag} {path}: scroll-padding-top {pad}", code="24A-scroll")
        rep.check(sl.overflow(page) <= 0, f"{tag} {path}: без гор. скролла", code="overflow")
        sl.a11y_check(rep, page, f"{tag} {path}")


def faq_ring(rep, page, tag, js, out):
    """24b: кольцо фокуса у <summary> FAQ — с клавиатуры."""
    page.goto(SCHEME_HOST.format("shop") + "/")
    sl.settle(page, js, rep)
    summary = page.query_selector("[data-faq-list] summary")
    if not rep.check(summary is not None, f"{tag} shop /: FAQ на главной", code="24b"):
        return
    page.evaluate("el => el.scrollIntoView({block: 'center'})", summary)
    page.keyboard.press("Tab")  # клавиатурный режим: :focus-visible у последующего focus()
    summary.focus()
    ring = page.evaluate(
        "el => { const s = getComputedStyle(el); return [el.matches(':focus-visible'), s.outlineStyle, "
        "parseFloat(s.outlineWidth), s.outlineColor, s.boxShadow]; }",
        summary,
    )
    visible, style, width, color, shadow = ring
    rep.check(
        visible and style != "none" and width >= 2, f"{tag}: кольцо summary {ring}", code="24b"
    )
    rep.check("255, 255, 255" in shadow, f"{tag}: белая подложка кольца ({shadow})", code="24b")
    sl.shot(page, out, f"faq_{tag.replace(' ', '_')}")
    sl.a11y_check(rep, page, f"{tag} shop /")


def anfrage_band(rep, page, tag, js, out):
    """24c: полоса «Anfrage» кейтеринга."""
    page.goto(SCHEME_HOST.format("catering") + "/")
    sl.settle(page, js, rep)
    band = page.query_selector("[data-anfrage-band]")
    if not rep.check(band is not None, f"{tag} catering /: полоса Anfrage", code="24c"):
        return
    page.evaluate("el => el.scrollIntoView({block: 'center'})", band)
    bg = _rgb(page, band, "backgroundColor")
    h2 = band.query_selector("h2")
    ratio = sl.contrast_ratio(_rgb(page, h2, "color"), bg)
    rep.check(ratio >= 4.5, f"{tag}: заголовок на акценте {ratio:.2f}:1", code="24c")
    for el in band.query_selector_all("p, label > span"):
        r = sl.contrast_ratio(_rgb(page, el, "color"), bg)
        rep.check(r >= 4.5, f"{tag}: подпись полосы {r:.2f}:1", code="24c", quiet=True)
    # 24A-stand-dark: текст кнопок — против их СОБСТВЕННОГО фона, в светлой и тёмной теме
    for theme in ("light", "dark"):
        page.evaluate("d => document.documentElement.classList.toggle('dark', d)", theme == "dark")
        for el in band.query_selector_all("button[type=submit], a.bg-white"):
            w, h = _box(el)
            rep.check(h >= 44, f"{tag} {theme}: цель полосы {w:.0f}×{h:.0f}", code="24c")
            r = sl.contrast_ratio(_rgb(page, el, "color"), _rgb(page, el, "backgroundColor"))
            rep.check(r >= 4.5, f"{tag} {theme}: текст кнопки на её фоне {r:.2f}:1", code="24c")
    page.evaluate("() => document.documentElement.classList.remove('dark')")
    rep.check(sl.overflow(page) <= 0, f"{tag} catering /: без гор. скролла", code="overflow")
    sl.shot(page, out, f"band_{tag.replace(' ', '_')}")
    sl.a11y_check(rep, page, f"{tag} catering /")


def cart(rep, page, tag, js, out):
    """24e: корзина с товаром."""
    base = SCHEME_HOST.format("shop")
    page.goto(base + "/warenkorb/")
    sl.settle(page, js, rep)
    if page.query_selector("form[action$='/warenkorb/remove/']") is None:
        page.goto(base + "/")
        form = page.query_selector("form[action$='/warenkorb/add/']")
        if not rep.check(form is not None, f"{tag} shop /: форма «в корзину»", code="24e"):
            return
        # отправка в самой странице: `page.request` не знает правила резолвера стенда (*.siteadaptor.de)
        with page.expect_navigation():
            page.evaluate("f => f.submit()", form)
        page.goto(base + "/warenkorb/")
        sl.settle(page, js, rep)
    for sel, name in (
        ("form[action$='/warenkorb/remove/'] button", "✕"),
        ("form[action$='/warenkorb/code/'] button", "Apply"),
    ):
        el = page.query_selector(sel)
        if not rep.check(el is not None, f"{tag} корзина: {name}", code="24e"):
            continue
        w, h = _box(el)
        rep.check(h >= 44, f"{tag} корзина: {name} {w:.0f}×{h:.0f}", code="24e")
        if name == "✕":  # 24A-cart-names: у ✕ — имя позиции («Entfernen: <товар>»)
            label = el.get_attribute("aria-label") or ""
            rep.check(": " in label, f"{tag} корзина: имя ✕ «{label}»", code="24A-cart")
    hidden = page.evaluate(
        "() => [...document.querySelectorAll('main *')].filter(e => /[🪑🍔📍]/u.test("
        "[...e.childNodes].filter(n => n.nodeType === 3).map(n => n.data).join(''))"
        " && !e.closest('[aria-hidden=true]')).length"
    )
    rep.check(hidden == 0, f"{tag} корзина: эмодзи без aria-hidden — {hidden}", code="24e")
    rep.check(sl.overflow(page) <= 0, f"{tag} корзина: без гор. скролла", code="overflow")
    sl.shot(page, out, f"cart_{tag.replace(' ', '_')}")
    sl.a11y_check(rep, page, f"{tag} корзина")


def contrast_26j(rep, page, tag, js):
    """26j: приглушённый текст тура, отзывов и цены карточки читается на кремовом фоне Look."""
    for host, path in (
        ("touren", "/tour/stand-indien/"),
        ("touren", "/touren/"),
        ("touren", "/bewertungen/"),
        ("shop", "/"),
    ):
        resp = page.goto(SCHEME_HOST.format(host) + path)
        sl.settle(page, js, rep)
        status = resp.status if resp is not None else 0
        if not rep.check(0 < status < 400, f"{tag} {host}{path}: ответ {status}", code="status"):
            continue
        low, _unmeasured = sl.low_contrast(page, "main")
        rep.check(not low, f"{tag} {host}{path}: контраст текста ≥ 4,5:1 {low[:3]}", code="26j")
        field = page.query_selector("header input[type=search]")
        if field is None:
            rep.note(f"{tag} {host}{path}: поиска в шапке нет")
        else:
            label = field.get_attribute("aria-label") or ""
            rep.check(
                bool(label.strip()),
                f"{tag} {host}{path}: поле поиска названо «{label}»",
                code="26j",
            )


GROUPS = (
    ("Stand-Countdown", "countdown"),
    ("Stand-Prospekt", "prospekt"),
    ("Stand-Standard", "standard"),
)
DEADLINE_RE = re.compile(r"\d\d\.\d\d\. \d\d:\d\d")


def promo_groups(rep, page, tag, js, out):
    """29f (6): шапка страницы группы акций — название, срок без JS, сегменты с JS, a11y."""
    from urllib.parse import quote

    for key, head in GROUPS:
        path = f"/aktionen/?gruppe={quote(key)}"
        resp = page.goto(SCHEME_HOST.format("shop") + path)
        sl.settle(page, js, rep)
        status = resp.status if resp is not None else 0
        if not rep.check(0 < status < 400, f"{tag} shop {path}: ответ {status}", code="status"):
            continue
        box = page.query_selector(f'[data-group-head="{head}"]')
        if not rep.check(box is not None, f"{tag} {key}: шапка группы «{head}»", code="29f-group"):
            continue
        rep.check(
            key in box.text_content(), f"{tag} {key}: название группы в шапке", code="29f-group"
        )
        if head == "countdown":
            nojs = page.query_selector("[data-group-head] [data-cd-nojs]")
            text = nojs.inner_text().strip() if nojs else ""
            if not js:
                rep.check(
                    bool(DEADLINE_RE.search(text)) and not re.search(r"\d\d\.\d\d\.\d{4}", text),
                    f"{tag} {key}: срок без JS «{text}»",
                    code="29f-group",
                )
            else:
                page.wait_for_timeout(1200)
                days = page.evaluate(
                    "() => (document.querySelector('[data-group-head] [data-cd-d]') || {}).textContent"
                )
                rep.check(
                    days not in (None, "", "–"),
                    f"{tag} {key}: дни заполнены ({days})",
                    code="29f-group",
                )
        rep.check(sl.overflow(page) <= 0, f"{tag} {key}: без гор. скролла", code="overflow")
        sl.shot(page, out, f"group_{head}_{tag.replace(' ', '_')}")
        sl.a11y_check(rep, page, f"{tag} {key}")


def main(out):
    rep = sl.Report()
    with sl.launch() as browser:
        for w, h, lang, js in sl.matrix():
            tag = f"{w} {lang} {'js' if js else 'nojs'}"
            page = sl.open_page(browser, w, h, js=js, lang=lang, url=SCHEME_HOST.format("shop"))
            for host in ("touren", "catering"):
                page.context.add_cookies(
                    [{"name": sl.LANGUAGE_COOKIE, "value": lang, "url": SCHEME_HOST.format(host)}]
                )
            anchors(rep, page, tag, js)
            faq_ring(rep, page, tag, js, out)
            anfrage_band(rep, page, tag, js, out)
            cart(rep, page, tag, js, out)
            contrast_26j(rep, page, tag, js)
            promo_groups(rep, page, tag, js, out)
            rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})", code="js")
            page.context.close()
    rep.finish("FB-33 24-A")


if __name__ == "__main__":
    if sys.argv[1:] == ["--setup-code"]:
        print(SETUP_CODE)
        sys.exit(0)
    main(sys.argv[1] if len(sys.argv) > 1 else "stand_s24a")

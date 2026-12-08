"""FB-33 стопка 22, срез 22s: стенд доступности витрины и «Menü» — поведение, а не наличие правила
в CSS (план `docs/fb33-stack22-plan-2026-12-08.md` §5 «22s», §7; Л11). Python-Playwright через
`standlib`, не в CI.

Страницы (демо-киты стенд-БД `platform_m39c_stand`, как у `fb33_m39c_targets_stand.py`):
  shop `/` — баннер главной (3 слайда, стрелки, автоход 4 с); shop `/ueber-uns/` — блок «Banner»
  (3 слайда); shop `/sortiment/` — лента слайдера; shop категория — шапка с точками; shop корзина
  с товаром — форма заказа; friseur `/termin/`, retreat `/veranstaltung/` — обложка раздела;
  retreat событие и `/anfrage/`; restaurant `/anfrage/` (радио); ptx `/` — подвал, `<summary>`;
  ptx `/anfrage/` — форма с «*»; friseur `/dashboard/site/menu/` — «Menü» (вход владельца).

Проверки (1440/390 × de/ru × без JS/с JS; `reduce` и `forced-colors` — на 1440 de с JS):
  * без JS точки, стрелки, кнопка паузы не видны и не берут Tab, первый слайд виден, остальные
    `aria-hidden` + `inert`;
  * при `reduce` нет кнопки паузы и смены слайдов; на 390 нет автохода баннера; у обложки автохода
    нет нигде; пауза баннера останавливает смену и снимается;
  * лента слайдера: кнопка паузы первая перед лентой, только с автоходом и без `reduce`;
  * «Menü»: без JS — `<nav>` ссылок с `aria-current`; с JS — tablist, ←/→/Home/End по APG;
  * контраст: текст ≥ 4.5 (`standlib.low_contrast` в областях ст.22), точки и рамки ≥ 3 по вычисленным стилям;
  * цели ссылок 22e (`min-h-[24px]`) ≥ 24 px; `transitionDuration` при `reduce` ≈ 0;
    кольцо фокуса `<summary>`; доступное имя `#id_name` без «*»;
  * отчёт по 2.8 (одинаковые `name` радио в разных группах одной формы) — только отчёт.

Подготовка стенд-БД (идемпотентна, только `DB_NAME=…_stand`; после `fb33_m39c_targets_stand.py --setup`):
    DB_NAME=platform_m39c_stand uv run python scripts/fb33_s22_a11y_stand.py --setup
    DB_NAME=platform_m39c_stand uv run python manage.py runserver 0.0.0.0:8047 \\
        --settings=config.settings.stand --noreload
    STAND_URL=http://ptx.siteadaptor.de:8047 uv run --no-project --with playwright \\
        python scripts/fb33_s22_a11y_stand.py <папка-скриншотов> [--sizes 390] [--langs de] [--quick]

`--setup` даёт `shop` три баннера библиотеки (главная и блок «Banner» на `/ueber-uns/`, интервал
4 с, стрелки). Автоход ленты (`data-sf-speed`) демо-китов не включают: стенд ставит атрибут
скриптом при загрузке (владелец включает его же в настройке ленты). Итог: «N ✓, M ✗».
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

import standlib as sl

DEMO_PASSWORD = "demo-12345678"
MENU_PATH = "/dashboard/site/menu/"
#: интервал баннера (мин. 4 с) + запас
AUTO_WAIT_MS = 5800
#: цели ссылок ст.22 (22e1/22e2): `min-h-[24px]`
LINK_MIN = 24
#: контраст: текст — `standlib.low_contrast`; точки, рамки, кольцо (WCAG 1.4.11)
UI_MIN = 3.0
#: `transitionDuration` при reduce: правило ставит .01ms; допуск 1 мс
REDUCE_MAX_S = 0.001

SETUP = """
from django_tenants.utils import schema_context
from apps.core.models import Banner
from apps.core.pagecache import bump_storefront_cache
from apps.tenants import siteconfig
from apps.tenants.models import Tenant
t = Tenant.objects.get(schema_name="shop")
with schema_context("shop"):
    Banner.objects.filter(legacy_key__startswith="s22s:").delete()
    ids = []
    for k, (tone, overlay) in enumerate((("", ""), ("", "none"), ("dark", "light"))):
        b = Banner.objects.create(title=f"Stand Banner {k + 1}", text="Text zum Banner",
            button_label="Mehr", button_url="/sortiment/", image={"url": "/medien/demo.svg"},
            tone=tone, overlay=overlay, legacy_key=f"s22s:{k}")
        ids.append(str(b.pk))
cfg = dict(t.site_config or {})
cfg["hero_banners"] = {"pick": ids, "arrows": True, "interval": 4}
blocks = dict(cfg.get("page_blocks") or {})
info = [b for b in (blocks.get("info") or []) if b.get("key") != "banner"]
info.append({"key": "banner", "id": "s22sbanner01", "enabled": True,
             "data": {"pick": ids, "arrows": True, "interval": 4}})
blocks["info"] = info
cfg["page_blocks"] = blocks
t.site_config = siteconfig.normalize(cfg)
t.save(update_fields=["site_config"])
bump_storefront_cache("shop")
print("S22S", len(ids), len(t.site_config["page_blocks"]["info"]))
"""

#: ключ → (поддомен, путь или `(путь-откуда, шаблон ссылки)`)
PAGES = {
    "home": ("shop", "/"),
    "block": ("shop", "/ueber-uns/"),
    "strip": ("shop", "/sortiment/"),
    "category": ("shop", ("/sortiment/", r"^/sortiment/[a-z0-9-]+/$")),
    "cover-friseur": ("friseur", "/termin/"),
    "cover-retreat": ("retreat", "/veranstaltung/"),
    "event": ("retreat", ("/veranstaltung/", r"^/veranstaltung/[0-9a-f-]{36}/$")),
    "event-anfrage": ("retreat", "/anfrage/"),
    "footer": ("ptx", "/"),
    "anfrage": ("ptx", "/anfrage/"),
    "radios": ("restaurant-demo", "/anfrage/"),
    "hotel": ("hotel", "/unterkunft/"),
    "promo": ("shop", ("/aktionen/", r"^/p/[0-9a-f-]{36}/$")),
}
#: сначала страницы одного киоска подряд (одна сессия на киоск, корзина — внутри «shop»)
ORDER = (
    "footer",
    "anfrage",
    "home",
    "block",
    "strip",
    "category",
    "promo",
    "cart",
    "cover-friseur",
    "cover-retreat",
    "event",
    "event-anfrage",
    "radios",
    "hotel",
)

_HREFS_JS = "() => [...document.querySelectorAll('a[href]')].map(a => a.getAttribute('href'))"

#: лента: скрипт читает `data-sf-speed` на DOMContentLoaded — ставим атрибут раньше (init-скрипт)
_SPEED_INIT = (
    "document.addEventListener('DOMContentLoaded', () => document.querySelectorAll("
    "'[data-sf-slider]:not([data-sf-speed])').forEach(e => e.setAttribute('data-sf-speed', '4')),"
    " true)"
)

_HERO_JS = """() => [...document.querySelectorAll('[data-hero-slider]')].map(s => {
  const vis = e => !!e && e.checkVisibility({checkVisibilityCSS: true});
  const slides = [...s.querySelectorAll('[data-hero-slide]')];
  const t = s.querySelector('[data-hero-toggle]');
  const on = slides.findIndex(e => !e.hasAttribute('inert'));
  return {
    kind: s.hasAttribute('data-cover-hero') ? 'cover' : s.hasAttribute('data-banner-block') ? 'block' : 'hero',
    auto: s.dataset.heroAuto, n: slides.length, on,
    firstShown: slides.length > 0 && !slides[0].hasAttribute('aria-hidden')
      && getComputedStyle(slides[0]).opacity === '1' && vis(slides[0]),
    othersHidden: slides.slice(1).every(e => e.getAttribute('aria-hidden') === 'true' && e.hasAttribute('inert')),
    toggle: !!t, toggleShown: vis(t), label: t ? t.getAttribute('aria-label') : '',
    dotsShown: vis(s.querySelector('[data-hero-dots]')), dots: s.querySelectorAll('[data-hero-dot]').length,
    arrowsShown: vis(s.querySelector('[data-hero-prev]')) || vis(s.querySelector('[data-hero-next]')),
    arrows: !!s.querySelector('[data-hero-prev]'),
  };
})"""

#: что без JS не должно быть ни видно, ни в Tab
_CONTROLS = (
    "[data-hero-dots], [data-hero-dot], [data-hero-toggle], [data-hero-prev], [data-hero-next], "
    "[data-cat-dots], [data-cat-dot], .sf-slider-dot, .sf-slider-pause, .sf-slider-arrow"
)
_TAB_LIMIT = 150

_CONTROLS_JS = """(sel) => [...document.querySelectorAll(sel)].filter(e => e.checkVisibility(
  {checkVisibilityCSS: true})).map(e => (e.getAttribute('aria-label') || e.className || e.tagName)
  .toString().slice(0, 40))"""

_STRIP_JS = """() => [...document.querySelectorAll('[data-sf-slider]')].map(s => {
  const w = s.parentElement, p = w.querySelector('.sf-slider-pause');
  return {speed: s.getAttribute('data-sf-speed'), pause: !!p, first: !!p && p.nextElementSibling === s,
    left: Math.round(s.scrollLeft), room: s.scrollWidth - s.clientWidth,
    label: p ? p.getAttribute('aria-label') : '', shown: !!p && p.checkVisibility()};
})"""

# --- цвет: композиция фонов предков (вычисленные стили), контраст -------------------------------

_COLOR_JS = r"""
const parse = c => { const m = (c || '').match(/[\d.]+/g); if (!m) return [0, 0, 0, 0];
  return [+m[0], +m[1], +m[2], m.length > 3 ? +m[3] : 1]; };
const over = (top, under) => { const a = top[3];
  return [0, 1, 2].map(i => top[i] * a + under[i] * (1 - a)).concat([1]); };
const lum = c => { const f = v => { v /= 255; return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; };
  return .2126 * f(c[0]) + .7152 * f(c[1]) + .0722 * f(c[2]); };
const ratio = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + .05) / (Math.min(x, y) + .05); };
const chain = (el, base, stopAt) => { const list = [];
  for (let e = el; e; e = e.parentElement) { list.unshift(e); if (e === stopAt) break; }
  return list.reduce((acc, e) => over(parse(getComputedStyle(e).backgroundColor), acc), base); };
const WHITE = [255, 255, 255, 1], BLACK = [0, 0, 0, 1];
"""

#: точки: метка против своей «таблетки» (фон под ней — любое фото: худший из белого и чёрного)
_DOTS_JS = (
    "() => {"
    + _COLOR_JS
    + r"""
  const out = [];
  const specs = [['hero-dot-mark', '[data-hero-dot-mark]', true], ['cat-dot', '[data-cat-dot]', true],
                 ['sf-slider-dot', '.sf-slider-dot', false]];
  for (const [name, sel, photo] of specs) {
    for (const d of document.querySelectorAll(sel)) {
      if (!d.checkVisibility({checkVisibilityCSS: true})) continue;
      const mark = name === 'cat-dot' ? (d.firstElementChild || d) : d;
      let worst = 99;
      for (const base of photo ? [WHITE, BLACK] : [WHITE]) {
        const bg = chain(mark.parentElement, base);
        let fg = chain(mark, base);
        if (name === 'sf-slider-dot') {
          // метка точки ленты — ::before (фон) и 1px-кольцо box-shadow у активной
          const ps = getComputedStyle(mark, '::before');
          fg = over(parse(ps.backgroundColor), bg);
          const ring = (ps.boxShadow || '').match(/(rgba?\([^)]*\))\s+0px\s+0px\s+0px\s+([1-9]\d*)px/);
          if (ring) fg = ratio(over(parse(ring[1]), bg), bg) > ratio(fg, bg) ? over(parse(ring[1]), bg) : fg;
        }
        worst = Math.min(worst, ratio(fg, bg));
        // неактивная точка — бледная метка: рамка/контур тоже считаются
        const cs = getComputedStyle(mark);
        if (parseFloat(cs.borderTopWidth) >= 1 && cs.borderTopStyle !== 'none') {
          const bc = over(parse(cs.borderTopColor), bg);
          worst = Math.max(worst, ratio(bc, bg));
        }
      }
      const cur = (d.getAttribute('aria-current') === 'true') || mark.classList.contains('bg-white');
      out.push({name, cur, ratio: Math.round(worst * 100) / 100,
        w: Math.round(mark.getBoundingClientRect().width * 10) / 10});
    }
  }
  return out; }"""
)

#: рамка кнопки паузы ленты и значок кнопки баннера
_PAUSE_JS = (
    "() => {"
    + _COLOR_JS
    + r"""
  const out = [];
  for (const b of document.querySelectorAll('.sf-slider-pause')) {
    if (!b.checkVisibility()) continue;
    const cs = getComputedStyle(b), bg = chain(b.parentElement, WHITE);
    out.push({name: 'sf-slider-pause рамка', ratio: Math.round(ratio(over(parse(cs.borderTopColor), bg), bg) * 100) / 100,
      icon: Math.round(ratio(parse(cs.color), over(parse(cs.backgroundColor), bg)) * 100) / 100});
  }
  for (const b of document.querySelectorAll('[data-hero-toggle]')) {
    if (!b.checkVisibility()) continue;
    const cs = getComputedStyle(b);
    let worst = 99, ring = 99;
    for (const base of [WHITE, BLACK]) {
      const fill = over(parse(cs.backgroundColor), base);
      worst = Math.min(worst, ratio(parse(cs.color), fill));
      const m = (cs.boxShadow || '').match(/(rgba?\([^)]*\))\s+0px\s+0px\s+0px\s+([1-9]\d*)px/);
      const rc = m ? over(parse(m[1]), base) : fill;
      ring = Math.min(ring, Math.max(ratio(rc, base), ratio(fill, base)));
    }
    out.push({name: 'hero-toggle значок', ratio: Math.round(worst * 100) / 100,
      ring: Math.round(ring * 100) / 100});
  }
  return out; }"""
)

_LINKS_JS = """() => [...document.querySelectorAll('a[class*="min-h-[24px]"]')].filter(
  a => a.checkVisibility()).map(a => { const r = a.getBoundingClientRect();
  return {t: (a.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 28), h: r.height, w: r.width}; })"""

_TRANSITION_JS = """() => { let max = 0, who = '';
  for (const e of document.querySelectorAll('body *')) {
    const cs = getComputedStyle(e);
    for (const v of (cs.transitionDuration + ',' + cs.animationDuration).split(',')) {
      const s = parseFloat(v) * (/ms/.test(v) ? .001 : 1);
      if (s > max && !e.classList.contains('animate-spin')) { max = s; who = e.tagName + '.' + String(e.className).slice(0, 40); }
    }
  }
  const sl = document.querySelector('[data-hero-slide]');
  return {max, who, slide: sl ? getComputedStyle(sl).transitionDuration : null}; }"""

_RADIOS_JS = """() => { const by = {};
  for (const r of document.querySelectorAll('input[type=radio][name]')) {
    const grp = r.closest('fieldset, [role=radiogroup]'), form = r.form;
    const f = form ? (form.getAttribute('action') || '') + '#' + [...document.forms].indexOf(form) : '(без формы)';
    const k = f + ' | ' + r.name;
    (by[k] = by[k] || new Set()).add(grp);  // группа — элемент: подпись зависит от языка
  }
  return Object.entries(by).map(([k, v]) => ({k, n: v.size,
    labels: [...v].map(g => g ? String((g.querySelector('legend') || g).id || g.id || 'группа') : '(без группы)')})); }"""

_FOCUS_JS = (
    "() => {"
    + _COLOR_JS
    + r"""
  const e = document.activeElement;
  if (!e || e.tagName !== 'SUMMARY') return null;
  const cs = getComputedStyle(e);
  const bg = chain(e, WHITE);
  const m = (cs.boxShadow || '').match(/rgba?\([^)]*\)[^,]*/);
  const outline = cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) >= 2;
  const oc = outline ? over(parse(cs.outlineColor), bg) : null;
  return {outline, width: cs.outlineWidth, style: cs.outlineStyle, color: cs.outlineColor,
    shadow: m ? m[0] : '', ratio: oc ? Math.round(ratio(oc, bg) * 100) / 100 : null,
    text: ((e.textContent || '').trim().replace(/\s+/g, ' ') || e.getAttribute('aria-label')
      || e.parentElement.className).slice(0, 40)}; }"""
)

_MENU_JS = """() => ({
  nav: !!document.querySelector('nav[data-menu-tabs]'),
  current: [...document.querySelectorAll('[data-tab][aria-current=page]')].map(e => e.dataset.tab),
  noscript: !!document.querySelector('noscript') && [...document.querySelectorAll('noscript')].some(
    n => /Kopfzeile|Fußzeile/.test(n.textContent)),
  tablist: !!document.querySelector('[role=tablist] [role=tab][data-tab]'),
  tabs: [...document.querySelectorAll('[role=tab][data-tab]')].map(e => ({
    tab: e.dataset.tab, sel: e.getAttribute('aria-selected'), idx: e.tabIndex})),
  active: document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.tab || '' : '',
})"""


def _mode(js) -> str:
    return "js" if js else "nojs"


def _flag(argv, name, default):
    return argv[argv.index(name) + 1].split(",") if name in argv else default


def _site(sub: str) -> str:
    return re.sub(r"//[^.]+\.", f"//{sub}.", sl.BASE_URL, count=1)


class Ctx:
    """Один обход: сочетание, отчёт и накопители итоговых таблиц."""

    def __init__(self, rep, out):
        self.rep = rep
        self.out = out
        self.radios: dict[str, set] = {}  # «страница | форма | name» → группы
        self.ratios: dict[str, dict] = {}  # имя замера → {сочетание: наименьший}
        self.nodata: dict[str, str] = {}
        self.outside: dict[str, int] = {}  # страница → текстов < 4.5:1 вне областей ст.22

    def ratio(self, name, combo, value):
        cur = self.ratios.setdefault(name, {})
        cur[combo] = min(cur.get(combo, 99), value)


def _resolve(pg, base, spec):
    if isinstance(spec, str):
        return spec
    src, pattern = spec
    pg.goto(base + src)
    rx = re.compile(pattern)
    return next((h for h in pg.evaluate(_HREFS_JS) if h and rx.search(h)), None)


def _tab_walk(pg, selector: str) -> list[str]:
    """Табуляция по странице: что из `selector` получило фокус (ждём — ничего)."""
    pg.evaluate("document.activeElement && document.activeElement.blur()")
    hits = []
    for _ in range(_TAB_LIMIT):
        pg.keyboard.press("Tab")
        got = pg.evaluate(
            "(sel) => document.activeElement && document.activeElement.matches(sel)"
            " ? (document.activeElement.getAttribute('aria-label') || document.activeElement.className)"
            ".toString().slice(0, 40) : null",
            selector,
        )
        if got:
            hits.append(got)
        if pg.evaluate("document.activeElement === document.body"):
            break
    return hits


def _hero_checks(cx, pg, combo, where, w, js, rm):
    rep = cx.rep
    heroes = pg.evaluate(_HERO_JS)
    for h in heroes:
        kind, tag = h["kind"], f"{combo} {where} {h['kind']}"
        if h["n"] < 2:
            if kind != "cover":  # баннер главной и блок «Banner» --setup даёт с 3 слайдами
                cx.nodata[f"{where}-{kind}-slides"] = (
                    f"у слайдера {kind} {h['n']} слайд(ов) — --setup не применился?"
                )
            continue
        rep.check(h["firstShown"], f"{tag}: первый слайд виден", code="first")
        if kind == "cover":  # слайды обложки — фоны без содержимого: aria-hidden им не нужен
            if not h["othersHidden"]:
                rep.note("обложка: фоновые слайды без aria-hidden/inert (в них нет содержимого)")
        else:
            rep.check(
                h["othersHidden"], f"{tag}: остальные слайды aria-hidden + inert", code="hidden"
            )
        auto_on = js and h["auto"] != "0" and w >= 768 and rm != "reduce"
        if not js:
            shown = pg.evaluate(_CONTROLS_JS, _CONTROLS)
            rep.check(
                not shown, f"{tag}: без JS управление не видно ({shown[:3]})", code="nojs-vis"
            )
            tabbed = _tab_walk(pg, _CONTROLS)
            rep.check(
                not tabbed, f"{tag}: без JS управление не в Tab ({tabbed[:3]})", code="nojs-tab"
            )
            continue
        rep.check(h["dotsShown"], f"{tag}: с JS точки видны ({h['dots']})", code="dots")
        if kind != "cover":
            rep.check(
                h["arrowsShown"] == h["arrows"],
                f"{tag}: стрелки видны, когда они есть",
                code="arrows",
            )
        if kind == "cover":
            rep.check(not h["toggle"], f"{tag}: у обложки нет кнопки паузы", code="cover-toggle")
        else:
            rep.check(
                h["toggleShown"] == auto_on,
                f"{tag}: кнопка паузы {'есть' if auto_on else 'нет'} (w={w}, reduce={rm == 'reduce'}):"
                f" видна {h['toggleShown']}",
                code="toggle",
            )
        first = h["on"]
        pg.mouse.move(2, 2)
        pg.wait_for_timeout(AUTO_WAIT_MS)
        moved = pg.evaluate(_HERO_JS)
        now = next((x["on"] for x, y in zip(moved, heroes, strict=False) if y is h), first)
        want = auto_on
        rep.check(
            (now != first) == want,
            f"{tag}: смена слайдов {'идёт' if want else 'не идёт'} (w={w}, reduce={rm == 'reduce'}):"
            f" {first}→{now}",
            code="auto",
        )
    return heroes


def _pause_check(cx, pg, combo, where):
    """Пауза баннера: клик по кнопке — смена слайдов стоит, повторный — идёт."""
    rep = cx.rep
    toggle = pg.locator("[data-hero-toggle]:visible").first
    if not toggle.count():
        rep.check(False, f"{combo} {where}: кнопка паузы для проверки", code="pause")
        return
    root = "[data-hero-slider]:not([data-cover-hero])"
    on = lambda: pg.evaluate(  # noqa: E731
        "(r) => [...document.querySelector(r).querySelectorAll('[data-hero-slide]')]"
        ".findIndex(e => !e.hasAttribute('inert'))",
        root,
    )
    toggle.click()
    label = toggle.get_attribute("aria-label") or ""
    pg.mouse.move(2, 2)
    pg.evaluate("document.activeElement && document.activeElement.blur()")
    before = on()
    pg.wait_for_timeout(AUTO_WAIT_MS)
    rep.check(
        on() == before
        and "fortsetzen" in label.lower()
        or on() == before
        and "продолж" in label.lower(),
        f"{combo} {where}: пауза держит слайд {before}→{on()}, подпись «{label}»",
        code="pause",
    )
    toggle.click()
    pg.mouse.move(2, 2)
    pg.evaluate("document.activeElement && document.activeElement.blur()")
    before = on()
    pg.wait_for_timeout(AUTO_WAIT_MS)
    rep.check(
        on() != before,
        f"{combo} {where}: после снятия паузы слайды идут ({before}→{on()})",
        code="resume",
    )


def _strip_checks(cx, pg, combo, where, js, rm):
    rep = cx.rep
    strips = pg.evaluate(_STRIP_JS)
    if not strips:
        cx.nodata["strip"] = "лента слайдера на /sortiment/ shop не найдена"
        return
    if not js:
        rep.check(
            not any(s["pause"] for s in strips) and not pg.evaluate(_CONTROLS_JS, _CONTROLS),
            f"{combo} {where}: без JS нет кнопки паузы и точек ленты",
            code="strip-nojs",
        )
        return
    want = rm != "reduce"
    rep.check(
        any(s["pause"] for s in strips) == want,
        f"{combo} {where}: кнопка паузы ленты {'есть' if want else 'нет'} "
        f"({[s['pause'] for s in strips]})",
        code="strip-pause",
    )
    movable = [(i, s) for i, s in enumerate(strips) if s["room"] > 40]
    if want and movable:
        rep.check(
            all(s["first"] for s in strips if s["pause"]),
            f"{combo} {where}: кнопка паузы ленты первая перед лентой",
            code="strip-first",
        )
        i, s = movable[0]
        pg.mouse.move(2, 2)
        pg.wait_for_timeout(AUTO_WAIT_MS)
        left = pg.evaluate(
            "(i) => Math.round(document.querySelectorAll('[data-sf-slider]')[i].scrollLeft)", i
        )
        rep.check(
            left != s["left"],
            f"{combo} {where}: лента листается ({s['left']}→{left})",
            code="strip-auto",
        )
    elif want:
        cx.nodata["strip-move"] = "у лент /sortiment/ нет прокрутки (карточек меньше ширины)"
    if not want:
        pg.wait_for_timeout(AUTO_WAIT_MS)
        left = pg.evaluate(
            "[...document.querySelectorAll('[data-sf-slider]')].map(s => s.scrollLeft)"
        )
        rep.check(
            not any(left), f"{combo} {where}: при reduce лента стоит ({left})", code="strip-reduce"
        )


def _contrast_checks(cx, pg, combo, where):
    rep = cx.rep
    for d in pg.evaluate(_DOTS_JS):
        cx.ratio(f"точка {d['name']}", combo, d["ratio"])
        rep.check(
            d["ratio"] >= UI_MIN,
            f"{combo} {where}: точка {d['name']} {'активная' if d['cur'] else 'неактивная'} "
            f"{d['ratio']}:1 (порог {UI_MIN:g})",
            sigs=f"точка {d['name']} {'активная' if d['cur'] else 'неактивная'} < {UI_MIN:g}:1",
            code="ui-contrast",
        )
    for d in pg.evaluate(_PAUSE_JS):
        cx.ratio(d["name"], combo, d["ratio"])
        if d["name"].startswith("sf-slider-pause"):
            rep.check(
                d["ratio"] >= UI_MIN and d["icon"] >= sl.CONTRAST_MIN,
                f"{combo} {where}: {d['name']} {d['ratio']}:1, значок {d['icon']}:1",
                code="ui-contrast",
            )
        else:
            rep.check(
                d["ratio"] >= sl.CONTRAST_MIN,
                f"{combo} {where}: {d['name']} {d['ratio']}:1 (порог {sl.CONTRAST_MIN:g})",
                code="ui-contrast",
            )
            rep.note(
                f"кнопка баннера (худший фон, белый/чёрный): граница {d['ring']}:1 (порог {UI_MIN:g})"
                if d["ring"] < UI_MIN
                else "кнопка баннера: граница ≥ 3:1 на белом и чёрном"
            )


def _text_contrast(cx, pg, combo, where, scopes):
    """Текст ≥ 4.5:1 (WCAG 1.4.3) в областях ст.22 — баннер, обложка, шапка категории, подвал,
    форма, «Menü»; по странице целиком — только число (там давние находки вне ст.22)."""
    rep = cx.rep
    for scope in scopes:
        if not pg.locator(scope).count():
            continue
        low, unmeasured = sl.low_contrast(pg, scope)
        rep.check(
            not low,
            f"{combo} {where}: текст в «{scope}» ≥ {sl.CONTRAST_MIN:g}:1 ({len(low)}: {low[:3]})",
            sigs=[f"текст < 4.5:1 в «{scope}»: {x.split(': контраст')[0]}" for x in low] or None,
            code="text-contrast",
        )
        for item in unmeasured[:2]:
            rep.note(f"контраст не измерен в «{scope}» — {item.split(': ')[-1]}")
    whole, _ = sl.low_contrast(pg, "body")
    cx.outside[where] = min(cx.outside.get(where, 999), len(whole))


def _generic(cx, pg, combo, where, w, js, rm, *, scopes=()):
    rep = cx.rep
    _text_contrast(cx, pg, combo, where, scopes)
    for link in pg.evaluate(_LINKS_JS):
        rep.check(
            link["h"] >= LINK_MIN - 0.5 and link["w"] >= LINK_MIN - 0.5,
            f"{combo} {where}: ссылка 22e «{link['t']}» ≥ {LINK_MIN} px ({link['w']:g}×{link['h']:g})",
            sigs=f"ссылка 22e < {LINK_MIN} px: «{link['t']}»",
            code="link24",
        )
    over = sl.overflow(pg)
    rep.check(over <= 0, f"{combo} {where}: без гор. скролла ({over}px)", code="overflow")
    for r in pg.evaluate(_RADIOS_JS):
        cur = cx.radios.setdefault(f"{where} | {r['k']}", [0, r["labels"]])
        cur[0] = max(cur[0], r["n"])
    if js:
        _contrast_checks(cx, pg, combo, where)
    if rm == "reduce" and js:
        t = pg.evaluate(_TRANSITION_JS)
        rep.check(
            t["max"] <= REDUCE_MAX_S,
            f"{combo} {where}: при reduce длительности ≈ 0 (наибольшая {t['max'] * 1000:g} мс, {t['who']})",
            code="reduce-ms",
        )
    if js and rm is None and pg.locator("[data-hero-slide]").count():
        t = pg.evaluate(_TRANSITION_JS)
        rep.check(
            "0.7s" in (t["slide"] or ""),
            f"{combo} {where}: без reduce слайд плавный (замер работает, {t['slide']})",
            code="reduce-ms",
        )


def _required_name(cx, pg, combo, where):
    """`#id_name` в формах с «*»: доступное имя без «*»; поле обязательное."""
    rep = cx.rep
    loc = pg.locator("#id_name")
    if not loc.count() or not loc.first.is_visible():
        return
    snap = loc.first.aria_snapshot()
    m = re.search(r'"([^"]*)"', snap)
    name = m.group(1) if m else ""
    rep.check(
        bool(name) and "*" not in name,
        f"{combo} {where}: имя поля #id_name «{name}» без «*» ({snap.strip()[:60]})",
        code="a11y-name-star",
    )
    required = pg.evaluate(
        "() => { const e = document.getElementById('id_name');"
        " return e.required || e.getAttribute('aria-required') === 'true'; }"
    )
    rep.check(
        required,
        f"{combo} {where}: #id_name обязательное (required/aria-required)",
        code="required",
    )
    mark = pg.locator("label[for=id_name]").first.inner_text()
    rep.check(
        "*" in mark,
        f"{combo} {where}: «*» виден у подписи ({mark.strip()[:30]})",
        code="star-visible",
    )


def _summary_focus(cx, pg, combo, where, js, rm, fc):
    rep = cx.rep
    if not js or not pg.locator("summary:visible").count():
        return
    pg.evaluate("document.activeElement && document.activeElement.blur()")
    got = None
    for _ in range(_TAB_LIMIT):
        pg.keyboard.press("Tab")
        got = pg.evaluate(_FOCUS_JS)
        if got:
            pg.wait_for_timeout(400)  # кольцо переходит плавно (transition) — меряем установившееся
            got = pg.evaluate(_FOCUS_JS)
        if got or pg.evaluate("document.activeElement === document.body"):
            break
    if not got:
        cx.nodata["summary"] = "Tab не дошёл до <summary> (нет в порядке фокуса)"
        return
    cx.ratio("кольцо <summary>", combo, got["ratio"] or 0)
    rep.check(
        got["outline"] and (fc or (got["ratio"] or 0) >= UI_MIN),
        f"{combo} {where}: кольцо <summary> «{got['text']}»: {got['style']} {got['width']} "
        f"{got['color']}, контраст {got['ratio']}:1, тень «{got['shadow']}»",
        code="summary-ring",
    )
    sl.shot(pg, cx.out, f"s22s_summary_{combo.replace(' ', '_')}", full=False)


def _storefront(cx, browser, w, h, lang, js, rm, fc, kits):
    combo = f"{w} {lang} {_mode(js)}" + (" reduce" if rm else "") + (" forced-colors" if fc else "")
    rep = cx.rep
    by_sub: dict[str, list[str]] = {}
    for key in ORDER:
        sub = "shop" if key == "cart" else PAGES[key][0]
        if kits and sub not in kits:
            continue
        by_sub.setdefault(sub, []).append(key)
    for sub, keys in by_sub.items():
        base = _site(sub)
        pg = sl.open_page(
            browser, w, h, js=js, lang=lang, url=base, reduced_motion=rm, forced_colors=fc
        )
        if js:
            pg.add_init_script(_SPEED_INIT)
        for key in keys:
            if key == "cart":
                path = _cart_path(cx, pg, base, combo)
            else:
                path = _resolve(pg, base, PAGES[key][1])
            if not rep.check(
                path is not None, f"{combo} {sub}: страница {key} найдена", code="page"
            ):
                continue
            resp = pg.goto(base + path)
            where = f"{sub}{path}"
            if not rep.check(resp.status < 400, f"{combo} {where}: {resp.status}", code="status"):
                continue
            if fc:
                rep.check(
                    pg.evaluate("matchMedia('(forced-colors: active)').matches"),
                    f"{combo} {where}: forced-colors включён",
                    code="fc",
                )
            heroes = []
            if key in ("home", "block", "cover-friseur", "cover-retreat", "category"):
                heroes = _hero_checks(cx, pg, combo, where, w, js, rm)
                if key in ("home", "block", "cover-friseur", "cover-retreat") and not heroes:
                    cx.nodata[key] = "слайдер не найден (нет данных)"
                if not js and key == "category":
                    shown = pg.evaluate(_CONTROLS_JS, _CONTROLS)
                    rep.check(
                        not shown,
                        f"{combo} {where}: без JS точки шапки не видны ({shown[:3]})",
                        code="nojs-vis",
                    )
                    tabbed = _tab_walk(pg, _CONTROLS)
                    rep.check(
                        not tabbed, f"{combo} {where}: без JS точки шапки не в Tab", code="nojs-tab"
                    )
                if js and key == "category":
                    marks = pg.evaluate(
                        "[...document.querySelectorAll('[data-cat-dot]')].filter(e => e.checkVisibility()).length"
                    )
                    if not marks:
                        cx.nodata["category"] = (
                            "точки шапки категории не найдены (нужен --setup m39c)"
                        )
            if key == "home" and js and rm is None and not fc and w >= 768 and lang == "de":
                _pause_check(cx, pg, combo, where)
            if key == "strip":
                _strip_checks(cx, pg, combo, where, js, rm)
            _generic(cx, pg, combo, where, w, js, rm, scopes=_scopes(key))
            if key in ("anfrage", "event-anfrage", "cart"):
                _required_name(cx, pg, combo, where)
            if key == "footer":
                _summary_focus(cx, pg, combo, where, js, rm, bool(fc))
            if key == "home" and w == 1440 and lang == "de":
                sl.shot(pg, cx.out, f"s22s_home_{combo.replace(' ', '_')}", full=False)
        rep.check(not pg.js_errors, f"{combo} {sub}: без ошибок JS ({pg.js_errors[:2]})", code="js")
        pg.context.close()


def _scopes(key):
    """Области ст.22 страницы: слайдеры, шапка категории, подвал, форма с «*»."""
    scopes = ["[data-hero-slider]", "[data-category-header]", "footer:has([data-sf-footer-inner])"]
    if key in ("anfrage", "event-anfrage", "cart", "radios"):
        scopes.append("main form:has(#id_name), main form:has(input[required])")
    return scopes


def _cart_path(cx, pg, base, combo):
    """Корзина с товаром: форма «в корзину» на странице товара (работает и без JS)."""
    pg.goto(base + "/sortiment/")
    prod = next(
        (
            h
            for h in pg.evaluate(_HREFS_JS)
            if h and re.match(r"^/sortiment/[a-z0-9-]+/[a-z0-9-]+/$", h)
        ),
        None,
    )
    if not prod:
        return None
    pg.goto(base + prod)
    btn = pg.locator("form[action$='/warenkorb/add/'] button[type=submit]:visible").first
    if not btn.count():
        cx.nodata["cart"] = "на странице товара нет формы «в корзину»"
        return "/warenkorb/"
    btn.click()  # с JS — fetch без перехода, без JS — переход: ждём и то и другое
    pg.wait_for_load_state()
    pg.wait_for_timeout(1500)
    return "/warenkorb/"


# --- «Menü» (кабинет) ---------------------------------------------------------------------------


def _menu_part(cx, browser, w, h, lang, js, rm, fc):
    rep = cx.rep
    combo = f"{w} {lang} {_mode(js)}" + (" reduce" if rm else "") + (" forced-colors" if fc else "")
    base = _site("friseur")
    pg = sl.open_page(
        browser, w, h, js=js, lang=lang, url=base, reduced_motion=rm, forced_colors=fc
    )
    if not sl.login(pg, base, "friseur@example.com", DEMO_PASSWORD):
        rep.check(False, f"{combo} «Menü»: вход friseur@example.com", code="login")
        pg.context.close()
        return
    pg.goto(base + MENU_PATH + "?tab=bottom")
    sl.settle(pg, js, rep)
    st = pg.evaluate(_MENU_JS)
    where = "friseur/dashboard/site/menu/?tab=bottom"
    if not js:
        rep.check(
            st["nav"] and not st["tablist"],
            f"{combo} «Menü»: без JS — <nav> ссылок, не tablist",
            code="menu-nojs",
        )
        rep.check(
            st["current"] == ["bottom"],
            f"{combo} «Menü»: aria-current у текущей ({st['current']})",
            code="menu-current",
        )
        rep.check(
            not st["noscript"],
            f"{combo} «Menü»: нет <noscript>-дубля вкладок",
            code="menu-noscript",
        )
    else:
        rep.check(st["tablist"], f"{combo} «Menü»: с JS — tablist", code="menu-tablist")
        sel = [t["tab"] for t in st["tabs"] if t["sel"] == "true"]
        stops = [t["tab"] for t in st["tabs"] if t["idx"] >= 0]
        rep.check(
            sel == ["bottom"] and stops == ["bottom"],
            f"{combo} «Menü»: выбрана и в Tab одна ({sel}, {stops})",
            code="menu-roving",
        )
        pg.locator("[role=tab][data-tab=bottom]").focus()
        walk = (
            ("ArrowRight", "footer"),
            ("ArrowRight", "top"),
            ("ArrowLeft", "footer"),
            ("Home", "top"),
            ("End", "footer"),
            ("ArrowLeft", "bottom"),
        )
        for key, want in walk:
            pg.keyboard.press(key)
            pg.wait_for_timeout(120)
            now = pg.evaluate(_MENU_JS)
            sel = [t["tab"] for t in now["tabs"] if t["sel"] == "true"]
            rep.check(
                now["active"] == want and sel == [want],
                f"{combo} «Menü»: {key} → фокус {now['active']!r}, выбрана {sel} (ждали {want})",
                sigs=f"«Menü»: {key} ведёт не туда",
                code="menu-keys",
            )
    _generic(cx, pg, combo, where, w, js, rm, scopes=("[data-menu-tabs]", "#menu-form"))
    rep.check(not pg.js_errors, f"{combo} «Menü»: без ошибок JS ({pg.js_errors[:2]})", code="js")
    pg.context.close()


def _radio_report(cx):
    print("\nотчёт по 2.8 — одинаковые name у радио в разных группах одной формы:")
    suspects = {k: g for k, g in cx.radios.items() if g[0] > 1}
    for k, g in sorted(cx.radios.items()):
        print(f"  {'!' if g[0] > 1 else ' '} {k}: групп {g[0]} {g[1]}")
    if not cx.radios:
        print("  радио на обойдённых страницах не найдено")
    print(
        f"  итог 2.8: {len(cx.radios)} имён радио, подозрительных (≥ 2 групп в одной форме): {len(suspects)}"
    )


# пропуск без ✗: прокрутка ленты зависит от числа карточек и ширины окна, не от --setup
OPTIONAL_NODATA = frozenset({"strip-move"})


def _tables(cx):
    print("\nнаименьший контраст по замерам (точки/рамки/кольцо ≥ 3:1):")
    for name, by in sorted(cx.ratios.items()):
        cells = "  ".join(f"{c}: {v:g}" for c, v in sorted(by.items()))
        print(f"  {name:<28} {cells}")
    if cx.outside:
        print(
            "\nтекстов < 4.5:1 на странице целиком (справка, вне областей ст.22; наименьшее по сочетаниям):"
        )
        for where, n in sorted(cx.outside.items()):
            print(f"  {where:<46} {n}")
    for k, v in cx.nodata.items():
        print(f"  нет данных [{k}]: {v}")


def main():
    argv = sys.argv[1:]
    if argv[:1] == ["--setup"]:
        if not os.environ.get("DB_NAME", "").endswith("_stand"):
            sys.exit("--setup пишет в БД: только стенд-БД (DB_NAME=…_stand)")
        done = subprocess.run(
            [sys.executable, "manage.py", "shell", "--settings=config.settings.stand", "-c", SETUP],
            capture_output=True,
            text=True,
            check=False,
        )
        print((done.stdout + done.stderr)[-400:])
        sys.exit(done.returncode)
    if not argv or argv[0].startswith("--"):
        sys.exit(__doc__)
    out = argv[0]
    sizes = [s for s in sl.SIZES if str(s[0]) in _flag(argv, "--sizes", ["1440", "390"])]
    langs = _flag(argv, "--langs", list(sl.LANGS))
    kits = _flag(argv, "--kits", None)
    rep = sl.Report(quiet=not os.environ.get("STAND_VERBOSE"))
    cx = Ctx(rep, out)
    combos = [(w, h, lang, js, None, None) for w, h, lang, js in sl.matrix(sizes, langs)]
    if "--quick" not in argv:
        combos += [(1440, 900, "de", True, "reduce", None), (1440, 900, "de", True, None, "active")]
    with sl.launch() as browser:
        for w, h, lang, js, rm, fc in combos:
            print(f"— {w} {lang} {_mode(js)} {rm or ''} {fc or ''}".rstrip())
            _storefront(cx, browser, w, h, lang, js, rm, fc, kits)
            if not kits or "friseur" in kits:
                _menu_part(cx, browser, w, h, lang, js, rm, fc)
    _radio_report(cx)
    _tables(cx)
    # ревью 22s M2: «нет данных» по тому, что обязаны дать --setup и init-скрипт, — ✗, не зелёный итог
    for k, v in sorted(cx.nodata.items()):
        if k in OPTIONAL_NODATA:
            continue
        rep.check(False, f"нет данных [{k}]: {v}", code="nodata")
    rep.finish("FB-33 22s доступность")


if __name__ == "__main__":
    main()

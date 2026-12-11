"""FB-33 стопка 21, срез 21f: стенд числа колонок плиток вида в окне блока (1440 и 390, de и ru,
с JS и без): три колонки у Team/Galerie/FAQ там, где влезают (плитка не уже 6.5rem; в узкой
панели без JS — две), две — у «Karte» и списков; схема и подпись каждой плитки — целиком в её
content-box (допуск 0), плитки — внутри окна (без JS — внутри панели), цели ≥ 44 px. Живой тенант
`ptx` через `standlib`.

Запуск (тенант — `scripts/text_pages_stand.py --setup`; в конфиге сайта — секции team, gallery,
faq, список `l1` и ссылочный блок `tr1`):
    python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb33_s21f_stand.py <папка скриншотов>
Итог: «N ✓, M ✗».
"""

import sys

import standlib as sl

CASES = (  # (запрос, ожидаемое число колонок, подпись)
    ("seite=home&block=team&tab=wie", 3, "Team"),
    ("seite=home&block=gallery&tab=wie", 3, "Galerie"),
    ("seite=home&block=faq&tab=wie", 3, "FAQ"),
    ("seite=text&block=tr1&tab=wie", 3, "Team (Ref)"),
    ("seite=home&block=l1&tab=wie", 2, "Karte"),  # 23w: группа «Karte» формы «Darstellung»
)
GRID = "[data-schema-view-tiles] > div.grid"
#: 21f (a11y HIGH): ширина колонки, ниже которой третьей колонке не место — 6.5rem плитки, gap 0.5rem
MIN_TILE, GAP = 104, 8
MEASURE = """(sel) => {
  const grid = [...document.querySelectorAll(sel)].find(e => e.offsetHeight > 0); if (!grid) return null;
  const root = grid.closest('dialog') || grid.closest('[data-schema-panel]') || document.querySelector('main') || document.body;
  const r = root.getBoundingClientRect(), g = grid.getBoundingClientRect();
  const tiles = [...grid.children].map(t => t.getBoundingClientRect());
  const cols = new Set(tiles.map(t => Math.round(t.left))).size;
  const EPS = 0.01;  // допуск 0 (только шум дробных пикселей)
  const inside = (b, c) => b.width === 0 || (b.left >= c.left - EPS && b.right <= c.right + EPS);
  const spill = [];
  for (const tile of grid.querySelectorAll('[data-schema-view-tile]')) {
    const st = getComputedStyle(tile), o = tile.getBoundingClientRect();
    const c = {left: o.left + parseFloat(st.borderLeftWidth) + parseFloat(st.paddingLeft),
               right: o.right - parseFloat(st.borderRightWidth) - parseFloat(st.paddingRight)};
    for (const th of tile.querySelectorAll('[data-style-thumb]'))
      if (!inside(th.getBoundingClientRect(), c)) spill.push(tile.dataset.schemaViewTile + ': схема');
    for (const sp of tile.querySelectorAll(':scope > span:not([data-style-thumb])')) {
      const rg = document.createRange(); rg.selectNodeContents(sp);
      for (const b of rg.getClientRects())
        if (!inside(b, c)) { spill.push(tile.dataset.schemaViewTile + ': ' + sp.textContent.trim()); break; }
    }
  }
  return {cols, minH: Math.min(...tiles.map(t => t.height)),
    outside: tiles.filter(t => t.right > r.right + EPS || t.left < r.left - EPS).length,
    spill, gridW: g.width, tiles: tiles.length, root: root.tagName,
    cls: (grid.className.match(/grid-cols-\\S+/) || [''])[0]};
}"""


def _want(m, cap):
    """Сколько колонок влезает в ширину сетки (потолок `cap`): плитка не уже MIN_TILE."""
    return max(1, min(cap, int((m["gridW"] + GAP) // (MIN_TILE + GAP))))


rep = sl.Report()
with sl.launch() as browser:
    for w, h, lang, js in sl.matrix():
        page = sl.open_page(browser, w, h, js=js, lang=lang)
        if not rep.check(sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), f"{w} {lang}: вход"):
            page.context.close()
            continue
        for query, want, name in CASES:
            tag = f"{w} {lang} {'js' if js else 'nojs'} {name}"
            resp = page.goto(f"{sl.BASE_URL}/dashboard/site/aufbau/?{query}")
            sl.settle(page, js, rep)
            rep.check(resp.status < 400, f"{tag}: ответ {resp.status}", code="status")
            m = page.evaluate(MEASURE, GRID)
            if not rep.check(m is not None, f"{tag}: плитки на месте"):
                continue
            cols = want if want == 2 else _want(m, want)
            rep.check(
                m["cols"] == cols,
                f"{tag}: колонок в вёрстке {m['cols']} (нужно {cols}, сетка {m['gridW']:.0f} px)",
            )
            if want == 2:
                rep.check(m["cls"] == "grid-cols-2", f"{tag}: класс {m['cls']}")
            where = "панели" if m["root"] == "ASIDE" else "окна"
            rep.check(m["outside"] == 0, f"{tag}: плитки внутри {where} ({m['outside']} вне)")
            rep.check(not m["spill"], f"{tag}: схема и подпись внутри плитки ({m['spill'][:3]})")
            rep.check(m["minH"] >= 44, f"{tag}: высота плитки ≥ 44 ({m['minH']:.0f})")
            rep.check(sl.overflow(page) <= 0, f"{tag}: без гор. скролла")
            rep.check(not page.js_errors, f"{tag}: без ошибок JS")
            scope = "dialog.ui-bwin" if js else "main"
            sl.a11y_check(rep, page, tag, scope=scope, minimum=44)
            sl.shot(
                page, sys.argv[1], f"s21f_{name.split()[0]}_{w}_{lang}_{'js' if js else 'nojs'}"
            )
        page.context.close()
rep.finish()

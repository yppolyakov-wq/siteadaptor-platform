"""FB-33 стопка 21, срез 21f: стенд числа колонок плиток вида в окне блока (1440 и 390, de и ru,
с JS и без): три колонки у Team/Galerie/FAQ, две — у «Karte» и списков; плитки не вылезают из
окна, цели ≥ 44 px. Живой тенант `ptx` через `standlib`.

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
    ("seite=home&block=l1&tab=karte", 2, "Karte"),
)
GRID = "[data-schema-view-tiles] > div.grid"
MEASURE = """(sel) => {
  const grid = [...document.querySelectorAll(sel)].find(e => e.offsetHeight > 0); if (!grid) return null;
  const root = grid.closest('dialog') || document.querySelector('main') || document.body;
  const r = root.getBoundingClientRect(), g = grid.getBoundingClientRect();
  const tiles = [...grid.children].map(t => t.getBoundingClientRect());
  const cols = new Set(tiles.map(t => Math.round(t.left))).size;
  return {cols, minH: Math.min(...tiles.map(t => t.height)),
    outside: tiles.filter(t => t.right > r.right + 1 || t.left < r.left - 1).length,
    spill: [...grid.querySelectorAll('[data-style-thumb]')].filter(e => {
      const t = e.closest('[data-schema-view-tile]').getBoundingClientRect(), b = e.getBoundingClientRect();
      return b.right > t.right + 1; }).length,
    gridW: Math.round(g.width), tiles: tiles.length,
    cls: grid.className.match(/grid-cols-\\d/)[0]};
}"""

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
            rep.check(m["cls"] == f"grid-cols-{want}", f"{tag}: класс {m['cls']}")
            rep.check(m["cols"] == want, f"{tag}: колонок в вёрстке {m['cols']} (нужно {want})")
            rep.check(m["outside"] == 0, f"{tag}: плитки внутри окна ({m['outside']} вне)")
            rep.check(m["spill"] == 0, f"{tag}: схема не вылезает из плитки ({m['spill']})")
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

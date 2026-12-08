"""FB-33 стопка 21, срез 21g: стенд формы карточки «Nur Text» на витрине (1440 и 390, de и ru, с JS
и без): карточки товаров и акций без фото в той же сетке (имя, текст, цена, кнопка), фото у
объектов не удалены (в БД остаются), кнопка заказа ≥ 44 px и с именем товара в подписи, без
дубля `title`, нет горизонтального скролла, в окне блока (вкладка «Karte» списка) плитка формы
«Nur Text» и подпись «Zeile mit Foto». Живой тенант `ptx` через `standlib`.

Запуск (тенант — `scripts/text_pages_stand.py --setup`):
    DB_NAME=<имя>_stand uv run python scripts/fb33_s21g_stand.py --setup
    python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb33_s21g_stand.py <папка скриншотов>
    DB_NAME=<имя>_stand uv run python scripts/fb33_s21g_stand.py --reset   # вернуть конфиг сайта
Итог: «N ✓, M ✗».
"""

import json
import os
import subprocess
import sys

SLUG = "ptx"
SETUP = f"""
import json
from django_tenants.utils import schema_context
from apps.tenants.models import Tenant
from apps.catalog.tests.factories import CategoryFactory, ProductFactory
from apps.promotions.tests.factories import PromotionFactory
tenant = Tenant.objects.get(schema_name={SLUG!r})
with schema_context({SLUG!r}):
    from apps.catalog.models import Category, Product
    from apps.promotions.models import Promotion
    Product.objects.filter(sku__startswith="M21G-").delete()
    Category.objects.filter(slug__startswith="m21g-").delete()
    Promotion.objects.filter(title__de__startswith="M21G ").delete()
    cat = CategoryFactory(slug="m21g-brot", name={{"de": "Brot", "en": "Bread"}})
    for i in range(4):
        ProductFactory(category=cat, sku=f"M21G-{{i}}", base_price="4.20",
            name={{"de": f"M21G Roggenbrot {{i}}", "ru": f"M21G Хлеб {{i}}"}},
            description={{"de": "Frisch aus dem Steinofen, mit Sauerteig gebacken.",
                         "ru": "Свежий, из каменной печи, на закваске."}},
            images=[{{"url": "/static/img/og-default.png"}}], badge="neu" if i == 0 else "")
    ProductFactory(category=cat, sku="M21G-OUT", base_price="3.10", stock_quantity=0,
        name={{"de": "M21G Ausverkauft", "ru": "M21G Нет в наличии"}})
    # со скидкой — чтобы «!bg-red-700» (акция) и «bg-rose-700» (товар с promo_badge) отрисовались
    for i in range(3):
        PromotionFactory(title={{"de": f"M21G Aktion {{i}}", "ru": f"M21G Акция {{i}}"}},
                         discount_percent=20)
    # длинное слово без пробелов — проверка «cutWord»/переполнения на 390 (круг 2, MEDIUM-2)
    PromotionFactory(title={{"de": "M21G Sommerschlussverkaufswochenende Spezialangebot",
                            "ru": "M21G Сверхдлиннаяраспродажавыходногодня"}},
                     discount_percent=20)
    PromotionFactory(title={{"de": "M21G Brotaktion", "ru": "M21G Акция на хлеб"}},
                     product=Product.objects.get(sku="M21G-0"), discount_percent=20)
cfg = dict(tenant.site_config or {{}})
cfg["_s21g_backup"] = {{"site_defaults": cfg.get("site_defaults", {{}}),
                        "sections": cfg.get("sections", []),
                        "wishlist": cfg.get("wishlist", "__none__"),
                        "locales": list(tenant.enabled_locales or [])}}
cfg["wishlist"] = True  # сердечко «Merkzettel» — проверяем его место, подпись и цвет
if "ru" not in (tenant.enabled_locales or []):  # без этого проход «ru» шёл бы по-немецки
    tenant.enabled_locales = [*(tenant.enabled_locales or ["de"]), "ru"]
sd = dict(cfg.get("site_defaults") or {{}})
sd["card_style"] = "nur_text"
sd["promo_card"] = "nur_text"
cfg["site_defaults"] = sd
keep = [s for s in cfg.get("sections") or [] if not str(s.get("id", "")).startswith("m21g")]
cfg["sections"] = keep + [
    {{"key": "list", "id": "m21gp", "enabled": True, "data": {{"source": "products"}}}},
    {{"key": "list", "id": "m21ga", "enabled": True, "data": {{"source": "promotions"}}}},
]
tenant.site_config = cfg
tenant.save(update_fields=["site_config", "enabled_locales"])
with schema_context({SLUG!r}):
    from apps.catalog.models import Product
    print("SETUP" + json.dumps({{"photos": Product.objects.filter(sku__startswith="M21G-")
        .exclude(images=[]).count()}}))
"""

RESET = f"""
from apps.tenants.models import Tenant
tenant = Tenant.objects.get(schema_name={SLUG!r})
cfg = dict(tenant.site_config or {{}})
back = cfg.pop("_s21g_backup", None)
if back is not None:
    cfg["site_defaults"] = back["site_defaults"]
    cfg["sections"] = back["sections"]
tenant.site_config = cfg
tenant.save(update_fields=["site_config"])
print("SETUP{{}}")
"""

CARD = ".sf-card"
MEASURE = """() => {
  const cards = [...document.querySelectorAll('.sf-card')].filter(c => c.offsetHeight > 0
    && (c.textContent.includes('M21G')));
  const btn = [...document.querySelectorAll('.js-add-btn')].filter(b => b.offsetHeight > 0);
  return {
    cards: cards.length,
    withImg: cards.filter(c => c.querySelector('img')).length,
    bigBtn: btn.filter(b => b.getBoundingClientRect().width >= 43.9
      && b.getBoundingClientRect().height >= 43.9).length,
    btns: btn.length,
    unnamed: btn.filter(b => !/M21G/.test(b.getAttribute('aria-label') || '')).length,
    titled: btn.filter(b => b.hasAttribute('title')).length,
    hearts: cards.filter(c => c.querySelector('[data-wish-btn]')).length,
    heartAfterLink: cards.filter(c => { const f = c.querySelector('[data-wish-form]');
      const a = c.querySelector('a[href]');
      return f && a && (a.compareDocumentPosition(f) & Node.DOCUMENT_POSITION_FOLLOWING); }).length,
    heartNamed: cards.filter(c => { const b = c.querySelector('[data-wish-btn]');
      return b && /M21G/.test(b.getAttribute('aria-label') || ''); }).length,
    heartDark: cards.filter(c => { const b = c.querySelector('[data-wish-btn][data-on="0"]');
      return b && b.classList.contains('text-gray-600'); }).length,
    cutWord: [...document.querySelectorAll('.sf-card h3')].filter(h => h.offsetHeight > 0
      && h.textContent.includes('M21G') && h.scrollWidth > h.clientWidth + 1).length,
    chipBg: [...document.querySelectorAll('[data-nur-text-chips] *')]
      .map(e => getComputedStyle(e).backgroundColor).filter(c => c !== 'rgba(0, 0, 0, 0)'),
    pricedPromo: cards.filter(c => c.querySelector('[data-nur-text-chips]')).length,
  };
}"""


def _orm(code: str) -> dict:
    db = os.environ.get("DB_NAME", "")
    if not db.endswith("_stand"):
        sys.exit("--setup и --reset — только на стенд-БД (DB_NAME=…_stand)")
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


if len(sys.argv) > 1 and sys.argv[1] in ("--setup", "--reset"):
    print(_orm(SETUP if sys.argv[1] == "--setup" else RESET))
    sys.exit(0)

import standlib as sl  # noqa: E402

PAGES = (("", "Startseite"), ("aktionen/", "Aktionen"))
rep = sl.Report()
with sl.launch() as browser:
    for w, h, lang, js in sl.matrix():
        page = sl.open_page(browser, w, h, js=js, lang=lang)
        for path, name in PAGES:
            tag = f"{w} {lang} {'js' if js else 'nojs'} {name}"
            resp = page.goto(f"{sl.BASE_URL}/{path}")
            sl.settle(page, js, rep)
            rep.check(resp.status < 400, f"{tag}: ответ {resp.status}", code="status")
            if lang == "ru":
                sw = page.evaluate("() => document.documentElement.lang")
                rep.check(sw == "ru", f"{tag}: html lang={sw}")
                body = page.inner_text("main")
                rep.check("Хлеб" in body or "Акци" in body, f"{tag}: витрина по-русски")
            m = page.evaluate(MEASURE)
            rep.check(m["cards"] > 0, f"{tag}: карточки «Nur Text» на месте ({m['cards']})")
            rep.check(m["withImg"] == 0, f"{tag}: у карточек нет фото ({m['withImg']})")
            if name == "Startseite":
                rep.check(m["btns"] > 0, f"{tag}: есть кнопки заказа ({m['btns']})")
                rep.check(
                    m["bigBtn"] == m["btns"], f"{tag}: кнопки ≥ 44 px ({m['bigBtn']}/{m['btns']})"
                )
                rep.check(m["unnamed"] == 0, f"{tag}: имя товара в подписи кнопки ({m['unnamed']})")
                rep.check(m["titled"] == 0, f"{tag}: без дубля title у кнопки ({m['titled']})")
            rep.check(m["hearts"] > 0, f"{tag}: сердечки на месте ({m['hearts']})")
            rep.check(m["heartAfterLink"] == m["hearts"], f"{tag}: сердечко в DOM после ссылки")
            rep.check(m["heartNamed"] == m["hearts"], f"{tag}: подпись сердечка с именем")
            rep.check(m["heartDark"] == m["hearts"], f"{tag}: пустое сердечко text-gray-600")
            rep.check(m["cutWord"] == 0, f"{tag}: имя не вылезает за колонку ({m['cutWord']})")
            rep.check(m["pricedPromo"] > 0, f"{tag}: чип акции/метки есть ({m['pricedPromo']})")
            rep.check(
                not any(c in ("rgb(255, 255, 255)", "rgb(255, 228, 230)") for c in m["chipBg"]),
                f"{tag}: чип не белый на белом ({set(m['chipBg'])})",
            )
            rep.check(sl.overflow(page) <= 0, f"{tag}: без гор. скролла")
            rep.check(not page.js_errors, f"{tag}: без ошибок JS")
            sl.a11y_check(rep, page, tag, scope="main", minimum=24)
            sl.shot(page, sys.argv[1], f"s21g_{name}_{w}_{lang}_{'js' if js else 'nojs'}")
        page.context.close()
rep.finish()

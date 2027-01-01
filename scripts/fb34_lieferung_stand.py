"""FB-34.60: стенд доставки — цена по индексу на первом экране «Lieferung» и в корзине равна `shipping.quote`.

Правило «самый длинный префикс» есть и в браузере (`templates/storefront/_zone_pick.html`), и на сервере;
тест без браузера их не сравнит. Данные — демо `restaurant` на стенд-БД:

    DB_NAME=<…_stand> uv run python scripts/fb34_lieferung_stand.py --setup
    STAND_URL=http://restaurant-demo.siteadaptor.de:<порт> uv run --no-project --with playwright \\
        python scripts/fb34_lieferung_stand.py <папка-скриншотов>

`--setup` меняет способы доставки демо (самовывоз и курьер с зонами) — только на стенд-БД."""

import json
import os
import sys
import tempfile
from pathlib import Path

import standlib as sl

QUOTES = Path(tempfile.gettempdir()) / "fb34_lieferung_quotes.json"
HOME = "/?preview=1&bundle=lieferung"
MENU = "/sortiment/?preview=1&bundle=lieferung"
DISH = "/sortiment/vorspeisen/pizza-probe/?preview=1&bundle=lieferung"
CODES = ("42651", "42653", "42655", "42699", "50667", "29221", "42 651", "4265")
ZONES = [
    {"plz": "42651, 42653", "fee_cents": 990, "free_cents": 5000, "min_cents": 1500},
    {"plz": "426", "fee_cents": 490},
    {"plz": "4265", "fee_cents": 0},
    {"plz": "29", "fee_cents": 250, "min_cents": 9000},
]


def setup() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.stand")
    import django

    django.setup()
    from django.conf import settings
    from django_tenants.utils import schema_context

    from apps.orders import shipping
    from apps.orders.models import ShippingMethod
    from apps.tenants.models import Tenant

    if not settings.DATABASES["default"]["NAME"].endswith("_stand"):
        sys.exit("только на стенд-БД (DB_NAME=…_stand)")
    tenant = Tenant.objects.get(schema_name="restaurant_demo")
    with schema_context(tenant.schema_name):
        ShippingMethod.objects.update(active=False)
        ShippingMethod.objects.create(kind="pickup")
        courier = ShippingMethod.objects.create(
            kind="courier", fee_cents=390, min_order_cents=1000, zones=ZONES
        )
        _pizza()
        out = {}
        for code in CODES:
            digits = code.replace(" ", "")
            out[code] = shipping.quote(courier, 0, digits) if len(digits) == 5 else None
    QUOTES.write_text(json.dumps(out))
    print("READY", QUOTES)


def _pizza() -> None:
    """Блюдо с размерами «N cm» и добавками: у демо такого пока нет."""
    from decimal import Decimal

    from apps.catalog.models import ModifierGroup, ModifierOption, Product, ProductVariant

    seen = Product.objects.filter(category__slug="vorspeisen").exclude(images=[]).first()
    pizza, _new = Product.objects.update_or_create(
        slug="pizza-probe",
        defaults={
            "name": {"de": "Margherita"},
            "description": {"de": "Tomaten, Mozzarella und frisches Basilikum."},
            "category": seen.category,
            "base_price": Decimal("8.50"),
            "images": seen.images,
            "is_active": True,
        },
    )
    pizza.variants.all().delete()
    pizza.modifier_groups.all().delete()
    for at, (label, price) in enumerate((("26 cm", "8.50"), ("32 cm", "9.90"), ("40 cm", "13.90"))):
        ProductVariant.objects.create(
            product=pizza, label=label, price=Decimal(price), sort_order=at
        )
    group = ModifierGroup.objects.create(product=pizza, name="Was soll noch drauf?", max_select=6)
    for label, price in (("Oliven", "1.20"), ("Champignons", "1.00"), ("Salami", "1.50")):
        ModifierOption.objects.create(group=group, label=label, price_delta=Decimal(price))


def euro(cents: int) -> str:
    return f"{cents / 100:.2f}".replace(".", ",")


def _home(rep, page, tag, quotes) -> None:
    before = page.inner_text("[data-lf-fee]")
    for code, quote in quotes.items():
        page.fill("#lf-plz", code)
        fee, minimum = page.inner_text("[data-lf-fee]"), page.inner_text("[data-lf-min]")
        if quote is None:
            rep.check(fee == before, f"{tag}: {code} — ещё не весь, цена «{fee}»", code="home")
            continue
        cents = quote["fee_cents"]
        same = euro(cents) in fee if cents else not any(ch.isdigit() for ch in fee)
        same = same and euro(quote["min_cents"]) in minimum
        rep.check(same, f"{tag}: {code} — «{fee}», «{minimum}», в заказе {cents}", code="home")


def _cart(rep, page, tag, quotes) -> None:
    page.evaluate(
        "document.querySelector('[data-grid=products] form[data-tk-form] button').click()"
    )
    page.wait_for_function(
        "[...document.querySelectorAll('[data-cart-badge]')].some(b => +b.textContent > 0)"
    )
    page.fill("#lf-plz", "42699")
    page.click("[data-lf-card] button[type=submit]")
    page.wait_for_url("**/sortiment/")
    rep.check("42699" not in page.url, f"{tag}: индекса в адресе нет", code="privacy")
    page.goto(sl.BASE_URL + "/warenkorb/")
    state = page.evaluate(
        "[document.getElementById('ff-plz').value,"
        " document.querySelector('[data-ship-option]:checked').dataset.kind,"
        " document.querySelector('[data-ship-zones]:not(.hidden) [data-zone-seen]').value]"
    )
    want = ["42699", "courier", str(quotes["42699"]["fee_cents"])]
    rep.check(state == want, f"{tag}: корзина приняла выбор {state}", code="cart")
    page.goto(sl.BASE_URL + HOME)
    page.locator("input[name=weg][value=pickup]").check(force=True)
    rep.check(page.locator("#lf-plz").is_hidden(), f"{tag}: самовывоз без индекса", code="home")
    page.goto(sl.BASE_URL + "/warenkorb/")
    kind = page.evaluate("document.querySelector('[data-ship-option]:checked').dataset.kind")
    rep.check(kind == "pickup", f"{tag}: корзина приняла самовывоз ({kind})", code="cart")


def _menu(rep, page, tag) -> None:
    """Корзина рядом: «+» у блюда и «−» в корзине меняют сумму без перехода, фокус остаётся."""
    before = page.inner_text("[data-tk-bag] [data-tk-total]")
    page.locator(".lf-dish [data-tk-form] button").nth(1).click()
    changed = "t => document.querySelector('[data-tk-bag] [data-tk-total]').textContent !== t"
    page.wait_for_function(changed, arg=before)
    total = page.inner_text("[data-tk-bag] [data-tk-total]")
    more = page.locator("[id^=lf-more-]").first
    name = more.get_attribute("id")
    more.focus()
    page.keyboard.press("Enter")
    page.wait_for_function(changed, arg=total)
    rep.check(
        page.evaluate("document.activeElement.id") == name, f"{tag}: фокус на «+»", code="focus"
    )
    qty = more.locator("xpath=ancestor::div[contains(@class, 'lf-step')]").locator("> .lf-num")
    old = int("".join(ch for ch in qty.inner_text() if ch.isdigit()))
    page.evaluate(
        "id => { for (let i = 0; i < 3; i++) document.getElementById(id).click(); }", name
    )
    page.wait_for_timeout(1500)
    new = int("".join(ch for ch in qty.inner_text() if ch.isdigit()))
    rep.check(new == old + 3, f"{tag}: три «+» подряд — {old} → {new}", code="queue")
    total = page.inner_text("[data-tk-bag] [data-tk-total]")
    page.goto(sl.BASE_URL + "/warenkorb/")
    rep.check(total in page.inner_text("main"), f"{tag}: в корзине та же сумма {total}", code="sum")


def _dish(rep, page, tag, out, w, lang) -> None:
    """Блюдо: кольцо следует за размером, сумма на кнопке — та же, что ляжет в корзину."""
    page.locator("input[name=variant]").nth(1).check(force=True)
    page.locator("input[name=mod]").first.check(force=True)
    page.wait_for_function(
        "document.querySelector('[data-tk-price]').textContent.includes('11,10')"
    )
    ring = page.locator("[data-lf-ring][data-on]").inner_text()
    rep.check(ring == "32 cm", f"{tag}: кольцо {ring}", code="ring")
    sl.shot(page, out, f"gericht_{w}_{lang}")
    with page.expect_response("**/warenkorb/add/"):  # счётчик уже не ноль: корзина с прошлых шагов
        page.click(".lf-form button[type=submit]")
    page.goto(sl.BASE_URL + "/warenkorb/?preview=1&bundle=lieferung")
    rep.check("11,10" in page.inner_text("main"), f"{tag}: в корзине 11,10", code="sum")
    said = page.locator(".lf-cart").inner_text()
    want = page.locator("[data-grand-total]").inner_text() if w >= 640 else ""
    rep.check(want in said, f"{tag}: сумма в шапке — «{said}»", code="head-sum")
    over = sl.overflow(page)
    rep.check(over <= 0, f"{tag}: касса без гор. скролла ({over}px)", code="overflow")
    for scope in ("header", "main", "footer"):
        sl.a11y_check(rep, page, f"{tag} касса {scope}", scope=scope, minimum=24)
    sl.shot(page, out, f"kasse_{w}_{lang}")
    page.locator("#sf-menu-open").click()
    page.wait_for_timeout(600)
    sl.a11y_check(rep, page, f"{tag} меню", scope="#sf-menu", minimum=24)
    sl.shot(page, out, f"menue_{w}_{lang}")


def main(out: str) -> None:
    quotes = json.loads(QUOTES.read_text())
    rep = sl.Report()
    with sl.launch() as browser:
        for w, h, lang, js in sl.matrix():
            page = sl.open_page(browser, w, h, js=js, lang=lang)
            page.set_default_timeout(8000)
            tag = f"{w} {lang} {'js' if js else 'nojs'}"
            resp = page.goto(sl.BASE_URL + HOME)
            sl.settle(page, js, rep)
            rep.check(resp.status < 400, f"{tag}: ответ {resp.status}", code="status")
            over = sl.overflow(page)
            rep.check(over <= 0, f"{tag}: без гор. скролла ({over}px)", code="overflow")
            for scope in ("[data-lf-start]", ".lf-where"):
                sl.a11y_check(rep, page, f"{tag} {scope}", scope=scope, minimum=24)
            sl.shot(page, out, f"lieferung_{w}_{lang}_{'js' if js else 'nojs'}", full=True)
            if js:
                _home(rep, page, tag, quotes)
                page.fill("#lf-plz", "42651")
                sl.shot(page, out, f"lieferung_plz_{w}_{lang}")
                _cart(rep, page, tag, quotes)
            else:
                rep.check(page.locator("#lf-plz").is_hidden(), f"{tag}: поле скрыто", code="nojs")
                rep.check(
                    page.locator("[data-lf-card] button").is_visible(),
                    f"{tag}: кнопка есть",
                    code="nojs",
                )
            page.goto(sl.BASE_URL + MENU)
            sl.settle(page, js, rep)
            over = sl.overflow(page)
            rep.check(over <= 0, f"{tag}: «Bestellen» без гор. скролла ({over}px)", code="overflow")
            sl.a11y_check(rep, page, f"{tag} «Bestellen»", scope="[data-lf-order]", minimum=24)
            sl.shot(page, out, f"bestellen_{w}_{lang}_{'js' if js else 'nojs'}")
            if js and w >= 1024:
                _menu(rep, page, tag)
            page.goto(sl.BASE_URL + DISH)
            sl.settle(page, js, rep)
            over = sl.overflow(page)
            rep.check(over <= 0, f"{tag}: блюдо без гор. скролла ({over}px)", code="overflow")
            for scope in (".lf-form", "[data-sf-section=product_related]"):
                sl.a11y_check(rep, page, f"{tag} блюдо {scope}", scope=scope, minimum=24)
            if js:
                _dish(rep, page, tag, out, w, lang)
            rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})")
            page.context.close()
    rep.finish()


if __name__ == "__main__":
    if "--setup" in sys.argv:
        setup()
    else:
        main(sys.argv[1])

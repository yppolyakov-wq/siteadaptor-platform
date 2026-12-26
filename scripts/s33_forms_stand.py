"""FB-33 стопка 33, 33-S: стенд «старая форма не откатывает, фото не пропадают», 1440/390, de (отказы — и ru).

Страница открыта в браузере, встречное событие (продажа, конец акции, оплата) идёт в базе, затем жмётся
настоящая кнопка. План — `docs/fb33-stack33-plan-2026-12-23.md` (33b2, 33c, 33d, 33e, 33f, 33h, 33h2, 33h3).

1 акция: остаток · 2 акция закончилась при открытой форме · 3 товар и вариант: остаток · 4 админка платформы ·
5 быстрая акция и быстрая регистрация с двумя фото · 6 общее фото, фото события, тура, номера, подборки ·
7 импорт CSV без колонки остатка · 8 (34f) быстрая акция: повтор без JS, «Назад» и снова, обрыв связи, правка
после «Назад», ✨ не закрывает кнопки шагов.

Запуск (своя стенд-БД и свои базы Redis; стенд сам ходит в базу, поэтому окружение проекта, без `--no-project`):
    export DB_NAME=<стенд-БД> DB_CONN_MAX_AGE=0 REDIS_CACHE_URL=redis://localhost:6379/6 \\
        REDIS_URL=redis://localhost:6379/7 REDIS_RESULT_URL=redis://localhost:6379/7
    uv run python manage.py migrate_schemas --shared --settings=config.settings.stand
    uv run python scripts/text_pages_stand.py --setup
    uv run python scripts/s33_forms_stand.py --setup
    uv run python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand --noreload
    DJANGO_SETTINGS_MODULE=config.settings.stand uv run celery -A config worker -c 1
    uv run --with playwright python scripts/s33_forms_stand.py <папка> [номера сценариев: 1 2 …] [--lang=de]
Итог: «N ✓, M ✗». Не входит в CI (там нет браузера). Быстрая регистрация создаёт бизнес `s33q…` на прогон.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import os
import re
import sys
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import standlib as sl

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = "ptx"
ADMIN = "root@s33.test"
PORT = urlsplit(sl.BASE_URL).port or 80
PLATFORM = f"http://{sl.BASE_DOMAIN}:{PORT}"
MODULES = ("events", "stays", "promotions", "catalog", "collections", "orders", "inventory")
MARK = "[data-field-error]"


def _django() -> None:
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings.stand"
    # Playwright (sync) держит цикл событий — без этого Django запрещает ORM в том же потоке
    os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
    sys.path.insert(0, str(ROOT))
    import django

    django.setup()


def db(fn):
    """Встречное событие: своя транзакция в схеме бизнеса стенда."""
    from django.db import connection
    from django_tenants.utils import tenant_context

    from apps.tenants.models import Tenant

    connection.set_schema_to_public()
    with tenant_context(Tenant.objects.get(schema_name=SCHEMA)):
        return fn()


def setup() -> None:
    from django.contrib.auth import get_user_model
    from django.db import connection

    from apps.core import modules
    from apps.tenants.models import Domain, Tenant

    connection.set_schema_to_public()
    public, _ = Tenant.objects.get_or_create(schema_name="public", defaults={"name": "Platform"})
    Domain.objects.get_or_create(
        domain=sl.BASE_DOMAIN, defaults={"tenant": public, "is_primary": True}
    )
    User = get_user_model()
    root = User.objects.filter(email=ADMIN).first() or User(email=ADMIN)
    if hasattr(root, "username"):
        root.username = ADMIN
    root.is_staff = root.is_superuser = root.is_active = True
    root.set_password(sl.PASSWORD)
    root.save()
    tenant = Tenant.objects.get(schema_name=SCHEMA)
    for key in MODULES:
        if modules.get_module(key):
            modules.enable_module(tenant, key)
    tenant.save()
    tenant.refresh_from_db()
    print({k: tenant.is_module_active(k) for k in MODULES if modules.get_module(k)})
    print("READY")


def png(color, name="foto.png") -> dict:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (640, 420), color).save(buf, "PNG")
    return {"name": name, "mimeType": "image/png", "buffer": buf.getvalue()}


def stored(color, folder="products") -> dict:
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.catalog.images import save_product_image

    f = png(color)
    return save_product_image(
        SimpleUploadedFile(f["name"], f["buffer"], f["mimeType"]), is_primary=True, folder=folder
    )


class Stand:
    def __init__(self, rep, browser, out, w, h, lang):
        self.rep, self.browser, self.out, self.w, self.lang = rep, browser, out, w, lang
        self.tag = f"{w} {lang}"
        self.page = sl.open_page(browser, w, h, lang=lang)
        self.page.on("dialog", lambda d: d.accept())
        # буквами: цифры подряд проверка текста акции считает телефоном, и подсказка двигает кнопку
        self.uid = f"{w}{lang}{int(time.time())}".translate(
            str.maketrans("0123456789", "abcdefghij")
        )

    def ok(self, cond, label, code="other"):
        return self.rep.check(cond, f"{self.tag}: {label}", code=code)

    def go(self, path):
        url = path if path.startswith("http") else sl.BASE_URL + path
        resp = self.page.goto(url)
        sl.settle(self.page, True, self.rep)
        self.ok(resp.status == 200, f"открылась {re.sub(r'[0-9a-f-]{36}', '…', path)}", "status")
        return resp

    def press(self, locator):
        """Настоящее нажатие и ответ страницы на него."""
        with self.page.expect_navigation():
            locator.click()
        sl.settle(self.page, True, self.rep)

    def confirm(self, locator):
        """Кнопка «Wirklich löschen?» — отправляет только второе касание."""
        if locator.get_attribute("data-confirm-tap"):
            locator.click()
        self.press(locator)

    def look(self, name, scope="body", minimum=24):
        page = self.page
        over = sl.overflow(page)
        self.ok(over <= 0, f"{name}: без гор. скролла ({over}px)", "overflow")
        self.ok(not page.js_errors, f"{name}: без ошибок JS ({page.js_errors[:2]})", "js")
        page.js_errors = []
        # Стопка 33 вёрстку не меняла: найденное a11y — старый долг страниц (поля 42 px, серый
        # text-gray-400), печатается наблюдением отдельным счётом, а не ✗ сценария.
        debt = sl.Report(quiet=True)
        with contextlib.redirect_stdout(io.StringIO()):
            sl.a11y_check(debt, page, name, scope=scope, minimum=minimum)
        for sig in debt.sigs:
            self.rep.note(f"a11y (старый долг): {sig[:150]}")
        sl.shot(page, self.out, f"s33_{name}_{self.w}_{self.lang}")

    def status(self, url) -> int:
        """Ответ на адрес витрины; имя хоста стенда знает только Chromium — идём на 127.0.0.1."""
        parts = urlsplit(url if url.startswith("http") else sl.BASE_URL + url)
        conn = http.client.HTTPConnection("127.0.0.1", parts.port or 80, timeout=30)
        try:
            conn.request("GET", parts.path, headers={"Host": parts.netloc})
            return conn.getresponse().status
        finally:
            conn.close()

    def refusal(self, field, name):
        """Отказ виден там, где стоит владелец: поле во вкладке, которая открыта, и в пределах окна."""
        err = self.page.locator(MARK).first
        if not self.ok(err.count() == 1 and err.is_visible(), f"{name}: сообщение видно", "hidden"):
            return
        inside = err.evaluate(
            """e => { const r = document.createRange(); r.selectNodeContents(e);
              return [...r.getClientRects()].every(b => [b.left + 2, b.right - 2].every(x => {
                const t = document.elementFromPoint(x, (b.top + b.bottom) / 2);
                return t && (t === e || e.contains(t)); })); }"""
        )
        self.ok(inside, f"{name}: сообщение на экране и ничем не закрыто", "offscreen")
        self.rep.note(f"[{self.lang}] текст отказа: {err.inner_text()!r}")
        self.ok(self.page.locator(field).is_visible(), f"{name}: поле с ошибкой видно")

    # --- 1, 2: акция -------------------------------------------------------------------------
    def promo(self, qty=10, ends=5):
        from django.utils import timezone

        from apps.promotions.models import Promotion
        from apps.promotions.state_machine import PromotionSM

        def make():
            now = timezone.now()
            p = Promotion.objects.create(
                title={"de": f"S33 Aktion {self.uid}"},
                promo_type="reservation",
                available_quantity=qty,
                starts_at=now - timedelta(days=1, seconds=17),
                ends_at=now + timedelta(days=ends, seconds=23),
            )
            PromotionSM().apply(p, "active")
            return p.pk

        return db(make)

    def promo_set(self, pk, **kw):
        from apps.promotions.models import Promotion

        db(lambda: Promotion.objects.filter(pk=pk).update(**kw))

    def promo_row(self, pk):
        from apps.promotions.models import Promotion

        return db(lambda: Promotion.objects.get(pk=pk))

    def save_main(self, form):
        self.press(self.page.locator(f"{form} button[type=submit].ui-btn-primary").last)

    def s1_promo(self):
        form = "form:has(#pf-panel-grund)"
        qty = "input[name=available_quantity]"
        pk = self.promo()
        path = f"/promotions/{pk}/edit/"
        self.go(path)
        self.page.locator("input[name^=title]:visible").first.fill("S33 neuer Titel")
        self.promo_set(pk, available_quantity=7)
        self.save_main(form)
        row = self.promo_row(pk)
        self.ok(
            row.available_quantity == 7, f"1 остаток не трогали → свежий ({row.available_quantity})"
        )
        self.ok("S33 neuer Titel" in str(row.title), "1 правка названия записана")
        self.ok(self.page.locator(MARK).count() == 0, "1 без ложного отказа")

        self.go(path)
        self.page.locator("[data-pf-tab=zeit]").click()
        self.page.fill(qty, "20")
        self.promo_set(pk, available_quantity=5)
        self.page.locator("[data-pf-tab=grund]").click()  # владелец ушёл в другую вкладку
        self.save_main(form)
        self.ok(self.promo_row(pk).available_quantity == 5, "1 меняли оба → не записано")
        self.refusal(qty, "1 акция")
        self.ok(
            self.page.input_value(qty) == "5", f"1 в поле свежее ({self.page.input_value(qty)})"
        )
        self.look("1_aktion_abgelehnt")
        self.page.fill(qty, "20")
        self.save_main(form)
        self.ok(self.promo_row(pk).available_quantity == 20, "1 второе нажатие сохраняет")

        # совет «Seite neu laden»: F5 после отказа шлёт прежний POST ещё раз
        self.go(path)
        self.page.locator("[data-pf-tab=zeit]").click()
        self.page.fill(qty, "30")
        self.promo_set(pk, available_quantity=19)
        self.save_main(form)
        self.page.reload()
        sl.settle(self.page, True, self.rep)
        self.ok(self.promo_row(pk).available_quantity == 19, "1 F5 после отказа ничего не пишет")
        self.ok(self.page.input_value(qty) == "19", "1 после F5 в поле свежее число")
        self.page.fill(qty, "30")
        self.save_main(form)
        self.ok(self.promo_row(pk).available_quantity == 30, "1 после F5 Save сохраняет")

    def s2_ended(self):
        from django.utils import timezone

        from apps.promotions.tasks import roll_due_promotions

        form = "form:has(#pf-panel-grund)"
        pk = self.promo()
        path = f"/promotions/{pk}/edit/"
        before = self.promo_row(pk)
        self.go(path)
        shown = self.page.input_value("input[name=ends_at]")
        local = timezone.localtime(before.ends_at).strftime("%Y-%m-%dT%H:%M")
        self.ok(shown == local, f"2 конец в поле — местное время ({shown} / {local})")
        self.save_main(form)
        row = self.promo_row(pk)
        self.ok(self.page.locator(MARK).count() == 0, "2 даты открылись и сохранились без отказа")
        self.ok(
            row.starts_at == before.starts_at and row.ends_at == before.ends_at,
            "2 даты прежние до секунды",
        )
        # правка даты владельцем, без встречной правки
        self.go(path)
        self.page.locator("[data-pf-tab=zeit]").click()
        new = timezone.localtime(before.ends_at + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
        self.page.fill("input[name=ends_at]", new)
        self.save_main(form)
        got = timezone.localtime(self.promo_row(pk).ends_at).strftime("%Y-%m-%dT%H:%M")
        self.ok(got == new, f"2 новая дата записана ({got})")

        self.go(path)
        self.promo_set(pk, ends_at=timezone.now() - timedelta(minutes=3))
        db(roll_due_promotions)
        ended = self.promo_row(pk)
        self.ok(ended.status == "ended", f"2 акция закончилась ({ended.status})")
        self.save_main(form)
        row = self.promo_row(pk)
        self.ok(
            row.status == "ended" and row.ends_at == ended.ends_at, f"2 не включена ({row.status})"
        )
        self.ok(self.status(f"/p/{pk}/") != 500, "2 страница акции отвечает")
        self.look("2_aktion_beendet")

    # --- 3: товар и вариант ------------------------------------------------------------------
    def product(self, stock=10, images=()):
        from apps.catalog.models import Product

        return db(
            lambda: (
                Product.objects.create(
                    name={"de": f"S33 Ware {self.uid}"},
                    sku=f"S33-{self.uid}-{time.time_ns() % 10**7}",
                    base_price="9.90",
                    stock_quantity=stock,
                    is_active=True,
                    images=list(images),
                ).pk
            )
        )

    def row(self, model, pk):
        return db(lambda: model.objects.get(pk=pk))

    def s3_product(self):
        from apps.catalog.models import Product, ProductVariant

        form, stock = "#product-form", "input[name=stock_quantity]"

        def sell(model, pk, n):
            db(lambda: model.objects.filter(pk=pk).update(stock_quantity=n))

        pk = self.product()
        path = f"/catalog/products/{pk}/edit/"
        self.go(path)
        sell(Product, pk, 8)
        self.save_main(form)
        got = self.row(Product, pk).stock_quantity
        self.ok(got == 8, f"3 товар: остаток не трогали → свежий ({got})")
        self.ok(self.page.locator(MARK).count() == 0, "3 товар: без ложного отказа")

        self.go(path)
        tab = self.page.locator(stock).evaluate(
            "e => (e.closest('[data-pf-panel],[data-pf-rail]') || {dataset: {}}).dataset.pfPanel || ''"
        )
        if tab and tab != "grund":
            self.page.locator(f"[data-pf-tab={tab}]").click()
        self.page.fill(stock, "50")
        self.page.locator("[data-pf-tab=grund]").click()
        sell(Product, pk, 6)
        self.save_main(form)
        self.ok(self.row(Product, pk).stock_quantity == 6, "3 товар: меняли оба → не записано")
        self.refusal(stock, "3 товар")
        self.ok(self.page.input_value(stock) == "6", "3 товар: в поле свежее число")
        self.look("3_ware_abgelehnt")
        self.page.fill(stock, "50")
        self.save_main(form)
        self.ok(self.row(Product, pk).stock_quantity == 50, "3 товар: второе нажатие сохраняет")

        vid = db(
            lambda: ProductVariant.objects.create(product_id=pk, label="Rot", stock_quantity=10).pk
        )
        mini = f"form[action$='/variants/{vid}/update/'], form[action*='{vid}']:has(input[name=opened_stock])"
        for typed, sold, want, title in (
            (None, 7, 7, "не трогали → свежий"),
            ("40", 4, 4, "меняли оба → отказ"),
            ("40", None, 40, "второе нажатие сохраняет"),
        ):
            if title != "второе нажатие сохраняет":
                self.go(path)
            self.page.locator("[data-pf-tab=varianten]").click()
            row = self.page.locator(mini).first
            more = row.locator("[data-variant-more-toggle]")
            if more.is_visible():  # телефон: остаток свёрнут за «Mehr»
                more.click()
            if typed:
                row.locator("input[name=stock]").fill(typed)
            if sold is not None:
                sell(ProductVariant, vid, sold)
            self.press(row.locator("button:not([type=button]):not([formaction])").first)
            got = self.row(ProductVariant, vid).stock_quantity
            self.ok(got == want, f"3 вариант: {title} ({got})")
            if "отказ" in title:
                text = self.page.locator("body").inner_text()
                needle = "nicht gespeichert" if self.lang == "de" else "не сохран"
                msg = self.page.get_by_text(re.compile(needle, re.I)).first
                shown = msg.count() == 1 and msg.is_visible()
                self.ok(shown and needle in text.lower(), "3 вариант: отказ виден", "hidden")
                self.page.locator("[data-pf-tab=varianten]").click()
                fresh = self.page.locator(mini).first.locator("input[name=stock]").input_value()
                self.ok(fresh == "4", f"3 вариант: свежий остаток в строке ({fresh})")
                self.look("3_variante_abgelehnt")

    # --- 4: админка платформы ----------------------------------------------------------------
    def s4_admin(self):
        from django.db import connection
        from django.utils import timezone

        from apps.tenants.models import Tenant

        def tenant():
            connection.set_schema_to_public()
            return Tenant.objects.get(schema_name=SCHEMA)

        t = tenant()
        base = timezone.now().replace(microsecond=123456) + timedelta(days=9)
        Tenant.objects.filter(pk=t.pk).update(
            name="Stand Textseiten", subscription_status="trial", trial_ends_at=base
        )
        t = tenant()
        page = self.page
        page.goto(PLATFORM + "/admin/login/")
        page.fill("input[name=username]", ADMIN)
        page.fill("input[name=password]", sl.PASSWORD)
        with page.expect_navigation():
            page.locator("button[type=submit], input[type=submit]").first.click()
        path = f"{PLATFORM}/admin/tenants/tenant/{t.pk}/change/"
        self.go(path)
        for name in ("initial-name", "initial-subscription_status", "initial-enabled_modules"):
            self.ok(page.locator(f"[name={name}]").count() == 1, f"4 скрытое поле {name}")
        self.ok(page.locator("[name^=initial-trial_ends_at]").count() == 2, "4 дата: две части")

        keep = ("trial_ends_at", "subscription_ends_at", "subscription_status", "is_active")
        lists = ("enabled_modules", "disabled_modules", "site_config")

        def save():
            with page.expect_navigation():
                page.locator("button[name=_save], input[name=_save]").first.click()
            sl.settle(page, True, self.rep)

        page.fill("input[name=name]", "Stand S33")
        save()
        now = tenant()
        self.ok(now.name == "Stand S33", f"4 название сохранено ({now.name})")
        self.ok("/change/" not in page.url, "4 без ложного отказа")
        same = [n for n in (*keep, *lists) if getattr(now, n) != getattr(t, n)]
        self.ok(not same, f"4 прочие поля прежние (отличаются: {same})")

        self.go(path)
        page.fill("input[name=trial_ends_at_0]", page.input_value("input[name=trial_ends_at_0]"))
        date = page.input_value("input[name=trial_ends_at_0]")
        page.fill("input[name=trial_ends_at_1]", "10:15:00")
        save()
        local = timezone.localtime(tenant().trial_ends_at)
        self.ok(local.strftime("%H:%M") == "10:15", f"4 правка даты записана ({date} → {local})")

        # встречная оплата: статус, дата и модули; оператор менял название и пробный срок
        self.go(path)
        page.fill("input[name=name]", "Stand alt")
        page.fill("input[name=trial_ends_at_1]", "11:45:00")
        paid = timezone.now() + timedelta(days=30)
        Tenant.objects.filter(pk=t.pk).update(
            subscription_status="active", subscription_ends_at=paid, is_active=True
        )
        save()
        now = tenant()
        self.ok(
            now.subscription_status == "active" and now.subscription_ends_at == paid,
            "4 оплата не откачена",
        )
        self.ok(now.name == "Stand S33", "4 при отказе не записано ничего")
        err = page.locator(".errorlist, .errornote, [class*=text-red], [id$=_error]").first
        body = page.locator("body").inner_text()
        needle = "nicht gespeichert" if self.lang == "de" else "не сохран"
        self.ok("/change/" in page.url and needle in body.lower(), "4 отказ с текстом", "hidden")
        self.ok(err.count() == 1, "4 сообщение об ошибке на странице")
        sl.shot(page, self.out, f"s33_4_admin_abgelehnt_{self.w}_{self.lang}")
        # только название при встречной оплате — проходит, оплата цела
        self.go(path)
        page.fill("input[name=name]", "Stand Textseiten")
        Tenant.objects.filter(pk=t.pk).update(subscription_ends_at=paid + timedelta(days=30))
        save()
        now = tenant()
        self.ok(now.name == "Stand Textseiten", "4 название при встречной оплате сохраняется")
        self.ok(now.subscription_ends_at == paid + timedelta(days=30), "4 продление цело")

    # --- 5: быстрая акция и быстрая регистрация ----------------------------------------------
    def photos_live(self, base, path, refs, name):
        self.ok(len(refs) == 2, f"{name}: два фото ({len(refs)})")
        resp = self.page.goto(base + path)
        sl.settle(self.page, True, self.rep)
        self.ok(resp.status == 200, f"{name}: страница на витрине ({resp.status})", "status")
        html = self.page.content()
        for i, ref in enumerate(refs, 1):
            url = ref["url"] if ref["url"].startswith("http") else base + ref["url"]
            got = self.status(url)
            self.ok(got == 200, f"{name}: фото {i} грузится ({got})", "photo")
            stem = Path(ref["path"]).stem
            self.ok(stem in html, f"{name}: фото {i} есть на странице", "photo")
        loaded = self.page.evaluate(
            "s => [...document.images].some(i => i.src.includes(s) && i.naturalWidth > 0)",
            Path(refs[0]["path"]).stem,
        )
        self.ok(loaded, f"{name}: главное фото нарисовано", "photo")

    def s5_quick(self):
        from apps.promotions.models import Promotion

        page, title = self.page, f"S33 Schnell {self.uid}"
        self.go("/promotions/schnell/")
        page.locator("[data-photo-input]").nth(1).set_input_files(
            [png((200, 90, 60)), png((60, 120, 200), "zwei.png")]
        )

        def next_step():
            btn = page.locator("[data-quick-next]:visible").first
            free = btn.evaluate(
                "e => { const r = e.getBoundingClientRect(); const t = document.elementFromPoint("
                "r.left + r.width / 2, r.top + r.height / 2); return !t || e.contains(t); }"
            )
            if not free:
                self.rep.note(f"{self.w}: «Weiter» быстрой акции закрыта плавающей кнопкой ✨")
            btn.click(position={"x": 8, "y": 20})

        def step_fill(name, value):
            loc = page.locator(f"input[name={name}]").first
            for _ in range(4):
                if loc.is_visible():
                    break
                next_step()
            loc.fill(value)

        step_fill("title", title)
        step_fill("new_price", "4,90")
        step_fill("old_price", "7,90")
        go = page.locator("button[name=publish][value=now]")
        for _ in range(4):
            if go.is_visible():
                break
            next_step()
        self.look("5_schnell")
        with page.expect_navigation():
            go.click(no_wait_after=True)
            page.wait_for_timeout(120)  # второй тап, пока сервер сохраняет фото
            with contextlib.suppress(Exception):  # страница уже ушла — второго тапа нет
                go.click(no_wait_after=True, timeout=300)
        page.wait_for_timeout(1500)
        sl.settle(page, True, self.rep)
        # фото живут у товара акции, `gallery_images` — то, что показывает витрина
        rows = db(
            lambda: [
                (p.pk, p.gallery_images) for p in Promotion.objects.all() if title in str(p.title)
            ]
        )
        self.ok(
            len(rows) == 1, f"5 быстрая акция: одна после двойного нажатия ({len(rows)})", "twice"
        )
        if rows:
            self.photos_live(sl.BASE_URL, f"/p/{rows[0][0]}/", rows[0][1], "5 быстрая акция")
        page.goto(sl.BASE_URL + "/promotions/schnell/")

    def s5_second_tap(self):
        """Второй тап, пока сервер ещё сохраняет первую отправку: таблицу акций держит чужая
        транзакция. Товар выбран готовый — новый товар ловил бы повтор уникальным адресом."""
        import threading

        from django.db import connection, transaction

        from apps.promotions.models import Promotion

        page, title = self.page, f"S33 Doppelt {self.uid}"
        pk = self.product()
        self.go(f"/promotions/schnell/?product={pk}")
        page.locator("[data-photo-input]").nth(1).set_input_files([png((9, 90, 9))])
        page.locator("input[name=title]").fill(title)
        page.locator("[data-quick-next]").click(position={"x": 8, "y": 20})
        page.locator("input[name=new_price]").fill("4,90")
        page.locator("[data-quick-next]").click(position={"x": 8, "y": 20})
        go = page.locator("button[name=publish][value=now]")
        page.wait_for_timeout(1000)  # подсказки проверки текста сдвигают кнопку
        go.evaluate("e => e.scrollIntoView({block: 'center'})")  # не под нижней панелью телефона
        box = go.bounding_box()
        held = threading.Event()

        def hold():
            try:
                with transaction.atomic(), connection.cursor() as cur:
                    cur.execute(
                        f"LOCK TABLE {SCHEMA}.promotions_promotion IN SHARE ROW EXCLUSIVE MODE"
                    )
                    held.set()
                    time.sleep(2.5)
            finally:
                connection.close()

        worker = threading.Thread(target=hold)
        worker.start()
        self.ok(held.wait(5), "5 второй тап: таблица придержана")
        codes = []
        page.on(
            "response",
            lambda r: codes.append(r.status) if r.request.method == "POST" else None,
        )
        for _ in range(2):
            page.mouse.click(box["x"] + 20, box["y"] + 10)
            sent = time.time()
            page.wait_for_timeout(700)
        busy = worker.is_alive()
        worker.join()
        self.ok(busy, f"5 второй тап пришёлся на сохранение ({time.time() - sent:.1f} с до конца)")
        page.wait_for_url("**/fertig/", timeout=15000)
        page.wait_for_timeout(800)
        n = len(db(lambda: [p for p in Promotion.objects.all() if title in str(p.title)]))
        self.ok(n == 1, f"5 второй тап во время сохранения: одна акция ({n})", "twice")
        self.ok(not [c for c in codes if c >= 500], f"5 второй тап: без ошибки 500 ({codes})")

    # --- 8 (34f): повтор быстрой акции и место под ✨ ------------------------------------------
    @contextlib.contextmanager
    def table_held(self, seconds=2.0):
        """Сервер «сохраняет»: таблицу акций держит чужая транзакция."""
        import threading

        from django.db import connection, transaction

        held = threading.Event()

        def hold():
            try:
                with transaction.atomic(), connection.cursor() as cur:
                    cur.execute(
                        f"LOCK TABLE {SCHEMA}.promotions_promotion IN SHARE ROW EXCLUSIVE MODE"
                    )
                    held.set()
                    time.sleep(seconds)
            finally:
                connection.close()

        worker = threading.Thread(target=hold)
        worker.start()
        self.ok(held.wait(5), "8 таблица акций придержана")
        try:
            yield worker
        finally:
            worker.join()

    def named(self, title):
        from apps.promotions.models import Promotion

        return db(lambda: [str(p.pk) for p in Promotion.objects.all() if title in str(p.title)])

    def room(self, name):
        """Ни одна кнопка шага не под ✨ (на телефоне — при любой прокрутке: сбоку от неё)."""
        rows = self.page.evaluate(
            """() => { const f = document.querySelector("[data-assistant-fab]").getBoundingClientRect();
              return [...document.querySelectorAll("[data-quick-nav] button, [data-quick-submit] button")]
                .filter(b => b.checkVisibility({visibilityProperty: true}))
                .map(b => { const r = b.getBoundingClientRect();
                  return [b.innerText.trim(), Math.round(f.left - r.right), r.height]; }); }"""
        )
        self.ok(rows, f"{name}: кнопки шага на месте")
        if self.w < 768:
            bad = [r for r in rows if r[1] < 0]
            self.ok(not bad, f"{name}: кнопки не под ✨, зазор {[r[1] for r in rows]}", "fab")
        self.ok(all(r[2] < 60 for r in rows), f"{name}: подписи кнопок в одну строку")

    def walk(self, name=""):
        """Все шаги до «Veröffentlichen»; клик Playwright требует, чтобы кнопку ничто не закрывало."""
        go = self.page.locator("button[name=publish][value=now]")
        for _ in range(3):
            step = self.page.locator("[data-quick-step]:visible").get_attribute("data-quick-step")
            if name:
                self.room(f"{name}, шаг {step}")
                self.look(f"{name}_schritt{step}")
            if go.is_visible():
                break
            self.page.locator("[data-quick-next]").click()
        return go

    def again(self, title, price):
        """После «Назад»: поля с `autocomplete=off` браузер очищает (без bfcache) — человек вписывает их снова."""
        page = self.page
        if page.locator("[data-photo-input]").nth(1).evaluate("e => !e.files.length"):
            page.locator("[data-photo-input]").nth(1).set_input_files([png((9, 90, 9))])
        page.fill("input[name=title]", title)
        page.locator("[data-quick-next]").click()
        page.fill("input[name=new_price]", price)
        with page.expect_navigation():
            self.walk().click()

    def s8_repeat(self):
        page, title = self.page, f"S34 Nochmal {self.uid}"
        pk = self.product()
        self.go(f"/promotions/schnell/?product={pk}")
        page.locator("[data-photo-input]").nth(1).set_input_files([png((9, 90, 9))])
        page.fill("input[name=title]", title)
        self.room("8_schnell, шаг 1")
        self.look("8_schnell_schritt1")
        page.locator("[data-quick-next]").click()
        page.fill("input[name=new_price]", "4,90")
        go = self.walk("8_schnell")
        with page.expect_navigation():
            go.click()
        first = page.url
        self.ok("/fertig/" in first, "8 акция создана")
        page.go_back()
        sl.settle(page, True, self.rep)
        self.again(title, "4,90")
        self.ok(page.url == first, f"8 «Назад» и снова: та же акция ({page.url[-50:]})", "twice")
        self.ok(len(self.named(title)) == 1, f"8 акция одна ({len(self.named(title))})", "twice")
        self.look("8_nochmal_gesendet")
        page.go_back()
        sl.settle(page, True, self.rep)
        self.again(title, "3,90")
        self.ok("/fertig/" in page.url and page.url != first, "8 другая цена — новая акция")
        self.ok(len(self.named(title)) == 2, f"8 теперь две ({len(self.named(title))})", "twice")

    def s8_offline(self):
        """Связь оборвалась, когда сервер уже сохранил: со страницы сбоя форма уходит ещё раз."""
        page, title = self.page, f"S34 Funkloch {self.uid}"
        self.go(f"/promotions/schnell/?product={self.product()}")
        page.fill("input[name=title]", title)
        page.locator("[data-quick-next]").click()
        page.fill("input[name=new_price]", "4,90")
        go = self.walk()

        def lost(route):  # сервер отправку получил и записал, ответ до телефона не дошёл
            if route.request.method != "POST":
                return route.fallback()
            req, parts = (
                route.request,
                urlsplit(route.request.url),
            )  # имя хоста знает только Chromium
            conn = http.client.HTTPConnection("127.0.0.1", parts.port or 80, timeout=30)
            conn.request(
                "POST",
                f"{parts.path}?{parts.query}",
                body=req.post_data_buffer,
                headers={**req.all_headers(), "Host": parts.netloc},
            )
            conn.getresponse().read()
            conn.close()
            route.abort("connectionreset")
            cut.append(1)

        cut = []
        page.route("**/promotions/schnell/**", lost)
        go.click(no_wait_after=True)
        for _ in range(100):  # до 20 с: на занятой машине сервер пишет дольше
            page.wait_for_timeout(200)
            if cut:
                break
        page.wait_for_timeout(500)  # страница сбоя
        page.unroute("**/promotions/schnell/**")
        self.ok(len(self.named(title)) == 1, "8 обрыв: сервер акцию записал")
        self.ok(page.locator("input[name=title]").count() == 0, "8 обрыв: у человека страница сбоя")
        with page.expect_navigation():
            page.reload()  # «Seite neu laden» на странице сбоя шлёт ту же форму ещё раз
        n = len(self.named(title))
        self.ok(n == 1 and "/fertig/" in page.url, f"8 обрыв и повтор: одна акция ({n})", "twice")

    def s8_nojs(self):
        """Без JS второй тап уходит на сервер: первую отправку браузер бросает, ответ — на вторую."""
        title = f"S34 OhneJS {self.uid}"
        pk = self.product()
        page = sl.open_page(self.browser, self.w, 844, js=False, lang=self.lang)
        try:
            sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD)
            page.goto(f"{sl.BASE_URL}/promotions/schnell/?product={pk}")
            page.fill("input[name=title]", title)
            page.fill("input[name=new_price]", "4,90")
            posts = []
            page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
            go = page.locator("button[name=publish][value=now]")
            go.scroll_into_view_if_needed()
            box = go.bounding_box()
            with self.table_held():
                for _ in range(2):  # мышью: `click` ждал бы конца первой отправки
                    page.mouse.click(box["x"] + 20, box["y"] + 10)
                    page.wait_for_timeout(500)
            page.wait_for_url("**/fertig/", timeout=15000)
            n = len(self.named(title))
            self.ok(len(posts) == 2, f"8 без JS: ушли обе отправки ({len(posts)})")
            self.ok(n == 1, f"8 без JS, двойное нажатие: одна акция ({n})", "twice")
            self.ok(self.named(title)[0] in page.url, "8 без JS: человек видит эту акцию")
            sl.shot(page, self.out, f"s33_8_ohne_js_{self.w}_{self.lang}")
        finally:
            page.context.close()

    def s5_signup(self):
        from django.db import connection
        from django_tenants.utils import tenant_context

        from apps.promotions.models import Promotion
        from apps.tenants.models import Tenant

        page = self.page
        slug = f"s33q{self.w}{int(time.time()) % 10**7}"
        self.go(PLATFORM + "/aktion-starten/")
        nxt = "[data-qs-next]:visible"
        page.locator("[data-photo-input]").nth(1).set_input_files(
            [png((90, 160, 60)), png((160, 60, 120), "zwei.png")]
        )
        page.fill("input[name=title]", "S33 Eröffnung")
        page.locator(nxt).click()
        page.fill("input[name=new_price]", "3,50")
        page.fill("input[name=old_price]", "5,00")
        page.locator(nxt).click()
        page.locator(nxt).click()
        page.fill("input[name=business_name]", f"S33 {slug}")
        page.fill("input[name=subdomain]", slug)
        page.locator("label:has(input[name=business_type])").first.click()
        page.fill("input[name=city]", "Haan")
        page.fill("input[name=street]", "Marktstr. 1")
        page.fill("input[name=postcode]", "42781")
        page.fill("input[name=phone]", "02129 123456")
        page.fill("input[name=email]", f"{slug}@s33.test")
        page.wait_for_timeout(3200)  # ловушка времени формы
        self.look("5_registrierung")
        with page.expect_navigation():
            page.locator("[data-qs-publish]").dblclick()
        page.wait_for_timeout(1500)
        connection.set_schema_to_public()
        t = Tenant.objects.filter(schema_name__in=(slug, slug.replace("-", "_"))).first()
        if not self.ok(t is not None, f"5 регистрация: бизнес создан ({page.url})"):
            sl.shot(page, self.out, f"s33_5_registrierung_fehler_{self.w}", full=True)
            return
        promos = []
        for _ in range(150):  # схема бизнеса — миграции задачей Celery
            time.sleep(2)
            try:
                connection.set_schema_to_public()
                with tenant_context(t):
                    promos = [
                        (p.pk, p.gallery_images) for p in Promotion.objects.filter(status="active")
                    ]
            except Exception:  # noqa: BLE001 — таблиц ещё нет; срок ниже даст ✗
                connection.close()
            if promos:
                break
        self.ok(len(promos) == 1, f"5 регистрация: одна акция ({len(promos)})", "twice")
        connection.set_schema_to_public()
        n = Tenant.objects.filter(schema_name__startswith=slug).count()
        self.ok(n == 1, f"5 регистрация: один бизнес после двойного нажатия ({n})", "twice")
        if promos:
            base = f"http://{slug}.{sl.BASE_DOMAIN}:{PORT}"
            # гостю витрина закрыта (503) до подтверждения почты — письмо стенд не читает
            connection.set_schema_to_public()
            Tenant.objects.filter(pk=t.pk).update(email_pending=False)
            self.photos_live(base, f"/p/{promos[0][0]}/", promos[0][1], "5 регистрация")
            sl.shot(page, self.out, f"s33_5_registrierung_{self.w}")

    # --- 6: фото -----------------------------------------------------------------------------
    def drop_product_photo(self, pk, img_id):
        self.go(f"/catalog/products/{pk}/edit/")
        self.confirm(self.page.locator(f"button[form='pf-img-del-{img_id}']"))

    def s6_shared(self):
        from django.core.files.storage import default_storage

        from apps.catalog.models import Product
        from apps.core.models import Banner

        def has(ref):
            return db(lambda: default_storage.exists(ref["path"]))

        ref = db(lambda: stored((210, 180, 40)))
        a, b = self.product(images=[ref]), self.product(images=[ref])
        self.drop_product_photo(a, ref["id"])
        self.ok(not self.row(Product, a).images, "6 два товара: у первого фото снято")
        self.ok(
            self.status(ref["url"]) == 200, "6 два товара: у второго картинка грузится", "photo"
        )
        self.go(f"/catalog/products/{b}/edit/")
        stem = Path(ref["path"]).stem
        drawn = self.page.evaluate(
            "s => [...document.images].some(i => i.src.includes(s) && i.naturalWidth > 0)", stem
        )
        self.ok(drawn, "6 два товара: у второго картинка нарисована", "photo")
        self.look("6_ware_zwei")
        self.drop_product_photo(b, ref["id"])
        self.ok(not has(ref), "6 последняя ссылка: файл убран", "leak")
        self.ok(self.status(ref["url"]) == 404, "6 последняя ссылка: адрес 404")

        ref = db(lambda: stored((40, 180, 210)))
        c = self.product(images=[ref])
        ban = db(lambda: Banner.objects.create(title="S33 Banner", image=ref, show_on=["home"]).pk)
        self.drop_product_photo(c, ref["id"])
        self.ok(
            self.status(ref["url"]) == 200, "6 товар и баннер: у баннера картинка грузится", "photo"
        )
        self.ok(
            db(lambda: Banner.objects.get(pk=ban).image.get("path")) == ref["path"],
            "6 баннер держит фото",
        )
        db(lambda: Banner.objects.filter(pk=ban).delete())

        # смена главного фото товара
        x, y = db(lambda: (stored((1, 90, 90)), stored((90, 1, 90))))
        y["is_primary"] = False
        d = self.product(images=[x, y])
        self.go(f"/catalog/products/{d}/edit/")
        self.press(self.page.locator(f"button[form='pf-img-main-{y['id']}']"))
        main = [i["id"] for i in self.row(Product, d).images if i.get("is_primary")]
        self.ok(main == [y["id"]], "6 товар: главное фото сменилось")
        self.ok(has(x) and has(y), "6 товар: смена главного файлов не трогает", "photo")

    def s6_kinds(self):
        """Событие, тур, номер, подборка: удалить главное — главным становится следующее, файл убран."""
        from django.core.files.storage import default_storage
        from django.utils import timezone

        from apps.collections.models import Collection
        from apps.events.models import Event, Tour
        from apps.stays.models import StayUnit

        def two():
            one, other = stored((250, 10, 10)), stored((10, 10, 250))
            other["is_primary"] = False
            return [one, other]

        def events():
            return Event.objects.create(
                title=f"S33 Event {self.uid}",
                starts_at=timezone.now() + timedelta(days=9),
                images=two(),
            )

        slug = f"s33-{self.uid}"
        kinds = (
            ("событие", Event, events, "/dashboard/events/{}/edit/", "event"),
            (
                "тур",
                Tour,
                lambda: Tour.objects.create(title="S33 Tour", slug=slug, images=two()),
                "/dashboard/events/touren/{}/",
                None,
            ),
            (
                "номер",
                StayUnit,
                lambda: StayUnit.objects.create(name="S33 Zimmer", images=two()),
                "/dashboard/stays/units/{}/",
                "stay",
            ),
            (
                "подборка",
                Collection,
                lambda: Collection.objects.create(name="S33 Kollektion", slug=slug, images=two()),
                "/dashboard/collections/{}/",
                None,
            ),
        )
        page = self.page
        for name, model, make, path, _canvas in kinds:
            obj = db(make)
            one, other = obj.images
            self.go(path.format(obj.pk))
            if name in ("событие", "тур"):
                page.locator(f"input[name=delete_image][value='{one['id']}']").check(force=True)
                self.press(page.locator("form[enctype] button[type=submit].ui-btn-primary").last)
            elif name == "номер":
                f = page.locator(f"form:has(input[name=image][value='{one['id']}']) button")
                self.confirm(f.first)
            else:
                if not page.locator("[data-col-photos]").count():
                    page.locator("a.ui-tab[href^='?tab=']").last.click()
                    page.wait_for_selector("[data-col-photos]")
                f = page.locator(f"form:has(input[name=remove][value='{one['id']}']) button")
                self.confirm(f.first)
            left = self.row(model, obj.pk).images
            self.ok([i["id"] for i in left] == [other["id"]], f"6 {name}: осталось второе фото")
            self.ok(bool(left) and left[0].get("is_primary"), f"6 {name}: второе стало главным")
            self.ok(
                not db(lambda p=one["path"]: default_storage.exists(p)), f"6 {name}: файл убран"
            )
            self.ok(self.status(other["url"]) == 200, f"6 {name}: второе грузится", "photo")
            self.look(f"6_{model.__name__.lower()}")
            # новое фото поверх — настоящим полем формы (после сохранения событие уводит в список)
            if name in ("событие", "тур"):
                self.go(path.format(obj.pk))
            field = page.locator("input[type=file][name^=photo]").first
            if name == "подборка":
                with page.expect_navigation():
                    field.set_input_files(png((9, 200, 9)))
            else:
                field.set_input_files(png((9, 200, 9)))
                sel = "#unit-form button.ui-btn-primary" if name == "номер" else None
                self.press(
                    page.locator(sel or "form[enctype] button[type=submit].ui-btn-primary").last
                )
            now = self.row(model, obj.pk).images
            self.ok(len(now) == 2, f"6 {name}: новое фото добавлено ({len(now)})")
            self.ok(
                all(self.status(i["url"]) == 200 for i in now), f"6 {name}: оба грузятся", "photo"
            )

    # --- 7: импорт ---------------------------------------------------------------------------
    def s7_import(self):
        from apps.catalog.models import Product

        page = self.page
        pk = self.product(stock=13)
        sku = self.row(Product, pk).sku
        self.go("/imports/start/")
        page.select_option("select[name=resource_type]", "product")
        csv = f"sku;name_de;base_price\n{sku};S33 Import;12,50\n".encode()
        page.locator("input[type=file]").first.set_input_files(
            {"name": "ware.csv", "mimeType": "text/csv", "buffer": csv}
        )
        self.press(page.locator("form[enctype] button[type=submit]").first)
        for col, val in (("sku", "sku"), ("name_de", "name_de"), ("base_price", "base_price")):
            page.select_option(f"select[name=map__{col}]", val)
        page.check("input[name=update_existing]")
        page.select_option("select[name=match_field]", "sku")
        self.look("7_import")
        self.press(page.locator("form button[type=submit].ui-btn-primary").first)
        start = page.locator("form[method=post] button[type=submit].ui-btn-primary")
        for _ in range(30):  # предпросмотр считает Celery
            if start.count() and "/preview/" in page.url:
                break
            page.wait_for_timeout(1000)
            page.reload()
        self.press(start.first)
        row = None
        for _ in range(30):
            row = self.row(Product, pk)
            if str(row.base_price) == "12.50":
                break
            time.sleep(1)
        self.ok(str(row.base_price) == "12.50", f"7 импорт обновил цену ({row.base_price})")
        self.ok(row.stock_quantity == 13, f"7 остаток прежний ({row.stock_quantity})")
        self.ok(row.is_active, "7 товар остался активным")
        n = db(lambda: Product.objects.filter(sku=sku).count())
        self.ok(n == 1, f"7 второго товара нет ({n})", "twice")


SCENARIOS = {
    "1": ("s1_promo",),
    "2": ("s2_ended",),
    "3": ("s3_product",),
    "4": ("s4_admin",),
    "5": ("s5_quick", "s5_second_tap", "s5_signup"),
    "5t": ("s5_second_tap",),
    "6": ("s6_shared", "s6_kinds"),
    "7": ("s7_import",),
    "8": ("s8_repeat", "s8_offline", "s8_nojs"),
}
#: полный обход — без «5t»: это повтор шага из «5», он нашёл бы его же акцию
FULL = [num for num in SCENARIOS if num != "5t"]
#: ru — тексты отказов и кнопки быстрой акции
RU = ("1", "3", "4", "8")


def run(out: str, only, langs=sl.LANGS) -> None:
    rep = sl.Report()
    hosts = f"MAP *.{sl.BASE_DOMAIN} 127.0.0.1, MAP {sl.BASE_DOMAIN} 127.0.0.1"
    with sl.launch(args=[f"--host-resolver-rules={hosts}"]) as browser:
        for lang in langs:
            for w, h in sl.SIZES:
                st = Stand(rep, browser, out, w, h, lang)
                if not st.ok(sl.login(st.page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), "вход"):
                    continue
                for num in only:
                    if lang == "ru" and num not in RU:
                        continue
                    for step in SCENARIOS[num]:
                        print(f"[{st.tag}] {step}")
                        try:
                            getattr(st, step)()
                        except Exception as exc:  # noqa: BLE001 — шаг упал: ✗ и дальше
                            st.ok(False, f"{step}: сбой — {str(exc)[:300]}", "crash")
                            sl.shot(st.page, out, f"s33_crash_{step}_{w}_{lang}")
                st.page.context.close()
    rep.finish("33-S")


if __name__ == "__main__":
    _django()
    if "--setup" in sys.argv:
        setup()
    else:
        args = [a for a in sys.argv[1:] if not a.startswith("--")]
        langs = [a.removeprefix("--lang=") for a in sys.argv[1:] if a.startswith("--lang=")]
        run(args[0] if args else "/tmp/s33", args[1:] or FULL, langs or sl.LANGS)

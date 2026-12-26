"""FB-33 стопка 34, 34-S: стенд «Подготовка к запуску», 1440/390, de и ru.

План — `docs/fb33-stack34-plan-2026-12-24.md`. Сценарии:

abo — плашка о неоплате и отмене, экран «Abo & Rechnung» во всех состояниях, куда ведут кнопки (Stripe
подменён: портал, новая подписка, «уже оплачено», не отвечает), кто плашку не видит; de — и без JS ·
werbung — продвижение идёт, стоит, снова идёт: акция, событие, номер · schnell — быстрая акция (34f) ·
import — CSV и XLSX, превью и итог, отставший перевод, нечитаемый файл, повторное сопоставление, прайс-лист ·
formular — отказ «проверьте значение» · kauf — корзина с акцией и подарком → отмена; запись с опцией.

Запуск (своя стенд-БД и свои базы Redis; окружение проекта, без `--no-project`):
    export DB_NAME=<стенд-БД> DB_CONN_MAX_AGE=0 REDIS_CACHE_URL=redis://localhost:6379/6 \\
        REDIS_URL=redis://localhost:6379/7 REDIS_RESULT_URL=redis://localhost:6379/7
    uv run python manage.py migrate_schemas --shared --settings=config.settings.stand
    uv run python scripts/text_pages_stand.py --setup
    uv run python scripts/s33_forms_stand.py --setup
    uv run python scripts/s34_stand.py --setup
    uv run python scripts/s34_stand.py --serve          # вместо runserver: Stripe подменён в этом процессе
    DJANGO_SETTINGS_MODULE=config.settings.stand uv run celery -A config worker -c 2
    uv run --with playwright python scripts/s34_stand.py <папка> [abo werbung …] [--lang=de] [--width=390]
Разные сценарии можно гнать одновременно, один и тот же — нет. Итог: «N ✓, M ✗». Не входит в CI.
"""

from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import s33_forms_stand as s33
import standlib as sl
from s33_forms_stand import db

ABO = "ptabo"
ABO_URL = sl.BASE_URL.replace("//ptx.", f"//{ABO}.")
STAFF = f"staff@{ABO}.test"
CUSTOMER = "cus_stand_abo"
#: что «знает» подставной Stripe — файл на клиента: {"subs": [статусы], "down": bool}
STRIPE_DIR = Path(tempfile.gettempdir()) / f"s34_stripe_{os.environ.get('DB_NAME', '')}"
PORTAL = "https://billing.stripe.com/p/session/stand"
CHECKOUT = "https://checkout.stripe.com/c/pay/stand"
BANNER = "[data-subscription-closing]"
WAITING = "main .text-amber-700.mt-3"

#: у `main` кабинета `overflow-x: clip` — широкое не прокручивается, а молча обрезается
CUT = """() => { const out = [], edge = document.documentElement.clientWidth + 1;
  for (const e of document.querySelectorAll('main *')) {
    const r = e.getBoundingClientRect();
    if (!r.width || !r.height || r.right <= edge || r.left >= edge || !e.checkVisibility()) continue;
    if (e.closest('[data-lf-sort], #ch-link')) continue;  // старые: сортировка списков и «Open QR» (ru, 390) — roadmap
    let p = e.parentElement, own = false;
    for (; p && p.tagName !== 'MAIN'; p = p.parentElement)
      own = own || ['auto', 'scroll', 'hidden'].includes(getComputedStyle(p).overflowX)
        && p.getBoundingClientRect().right <= edge;
    if (!own) out.push(e.tagName + '.' + String(e.className).slice(0, 40) + ' ' + Math.round(r.right));
  }
  return out; }"""

LIMITS = ("order", "termin")

WORDS = {
    "de": {
        "unpaid": "nicht eingegangen",
        "canceled": "beendet",
        "paid": "ist bezahlt",
        "silent": "antwortet gerade nicht",
        "paused": "pausiert, noch",
        "running": "Aktiv beworben bis",
        "unreadable": "lässt sich nicht lesen",
        "lagged": "die Übersetzungen sind noch die alten",
        "failed": "fehlgeschlagen",
    },
    "ru": {
        "unpaid": "оплат",
        "canceled": "подписк",
        "paid": "оплачен",
        "silent": "не отвеча",
        "paused": "паузе",
        "running": "до",
        "unreadable": "не читается",
        "lagged": "перевод",
        "failed": "не удалась",
    },
}


# --- сервер с подставным Stripe ---------------------------------------------------------------


def stripe_knows(customer, *subs, down=False) -> None:
    STRIPE_DIR.mkdir(exist_ok=True)
    draft = STRIPE_DIR / f"{customer}.new"
    draft.write_text(json.dumps({"subs": subs, "down": down}))
    draft.replace(STRIPE_DIR / customer)  # сервер читает в другом процессе


def _patch_stripe() -> None:
    """Клиент Stripe этого процесса отвечает по `STRIPE_DIR`; сети нет, ответы — `StripeObject`."""
    import uuid

    import stripe
    from django.utils import timezone

    from apps.billing import connect
    from apps.billing.tests import platform_fake as fake

    def known(customer) -> dict:
        path = STRIPE_DIR / customer
        row = json.loads(path.read_text()) if path.exists() else {}
        if row.get("down"):
            raise stripe.error.APIConnectionError("stand: Stripe down")
        return row

    def to(url):
        def create(**kw):
            known(kw["customer"])
            return {"url": url}

        return fake._Svc(create)

    def platform_client():
        client = fake._NS()
        client.v1 = v1 = fake._NS()
        v1.customers = fake._Svc(lambda **kw: {"id": f"cus_{uuid.uuid4().hex[:12]}"})
        v1.checkout, v1.billing_portal = fake._NS(), fake._NS()
        v1.checkout.sessions, v1.billing_portal.sessions = to(CHECKOUT), to(PORTAL)
        return client

    class Subscriptions(fake.FakeSubscriptions):
        def list(self, params=None, options=None):
            customer, end = params["customer"], timezone.now() + timedelta(days=20)
            subs = known(customer).get("subs", [])
            self.customers = {customer: [fake.sub(s, end=end, id=f"sub_{s}") for s in subs]}
            return super().list(params, options)

    def sync_client(timeout):
        client = fake._NS()
        client.v1 = fake._NS()
        client.v1.subscriptions = Subscriptions({})
        return client

    connect._platform_client, connect._sync_client = platform_client, sync_client


def serve() -> None:
    os.environ["STRIPE_PRICE_ID"] = "price_stand"
    os.environ["STRIPE_TEST_SECRET_KEY"] = "sk_test_stand"  # noqa: S105 — ключа нет, сети тоже
    s33._django()
    _patch_stripe()
    from django.core.management import call_command

    call_command("runserver", f"0.0.0.0:{s33.PORT}", "--noreload")


# --- подготовка -------------------------------------------------------------------------------


def setup() -> None:
    from django.contrib.auth import get_user_model
    from django.db import connection
    from django.utils import timezone
    from django_tenants.utils import tenant_context

    from apps.core import modules
    from apps.core.models import Membership
    from apps.tenants import onboarding
    from apps.tenants.models import Domain, Tenant
    from apps.tenants.services import create_business

    connection.set_schema_to_public()
    ptx = Tenant.objects.get(schema_name=s33.SCHEMA)
    modules.enable_module(ptx, "booking")
    ptx.save()
    abo = Tenant.objects.filter(schema_name=ABO).first()
    if not ptx.stripe_customer_id:
        Tenant.objects.filter(pk=ptx.pk).update(stripe_customer_id="cus_stand_ptx")
    if abo is None:
        abo, _ = create_business(
            business_name="Stand Abo",
            slug=ABO,
            business_type="online_shop",
            city="Haan",
            email=f"owner@{ABO}.test",
            password=sl.PASSWORD,
        )
    abo.published_at = abo.published_at or timezone.now()
    abo.save(update_fields=["published_at"])
    onboarding.mark_complete(abo)
    Domain.objects.update_or_create(
        domain=f"{ABO}.{sl.BASE_DOMAIN}", defaults={"tenant": abo, "is_primary": True}
    )
    with tenant_context(abo):
        User = get_user_model()
        user = User.objects.filter(email=STAFF).first()
        if user is None:
            user = User.objects.create_user(username=STAFF, email=STAFF, password=sl.PASSWORD)
        Membership.objects.update_or_create(user=user, defaults={"role": Membership.ROLE_STAFF})
    print("booking", ptx.is_module_active("booking"))
    print("READY")


class Stand(s33.Stand):
    base = sl.BASE_URL

    def has(self, word, text, label, code="text"):
        want = WORDS[self.lang][word]
        return self.ok(want.lower() in text.lower(), f"{label} («{want}»)", code)

    def go(self, path):
        return super().go(path if path.startswith("http") else self.base + path)

    def look(self, name, scope="body", minimum=24):
        super().look(name, scope, minimum)
        cut = self.page.evaluate(CUT)
        self.ok(not cut, f"{name}: ничего не обрезано справа ({cut[:3]})", "cut")

    def fresh(self, name, scope, minimum=44):
        """Новое в стопке 34 — строго: цели нажатия, имена, контраст."""
        self.look(name)
        sl.a11y_check(
            self.rep, self.page, f"{self.tag}: {name} {scope}", scope=scope, minimum=minimum
        )

    def leaves_to(self, locator, url, label):
        """Нажатие уводит в Stripe: сам адрес на стенде никуда не ведёт, важно — куда идёт браузер."""
        page, seen = self.page, []
        page.on("request", lambda r: seen.append(r.url) if r.is_navigation_request() else None)
        locator.click(no_wait_after=True)
        for _ in range(50):
            if any("stripe.com" in u for u in seen):
                break
            page.wait_for_timeout(100)
        self.ok(any(u.startswith(url) for u in seen), f"{label} → {url} ({seen[-1:]})", "target")
        page.wait_for_timeout(300)

    # --- abo ----------------------------------------------------------------------------------
    def abo(self, status, *, ends=None, sent=None, **kw):
        """Состояние подписки: `ends` — дней от сегодня, `sent` — дней назад ушло письмо о неоплате."""
        from django.db import connection
        from django.utils import timezone
        from django_tenants.utils import tenant_context

        from apps.billing.tests.platform_fake import warned
        from apps.notifications.models import Notification
        from apps.tenants.models import Tenant

        connection.set_schema_to_public()
        now = timezone.now()
        fields = {
            "subscription_status": status,
            "subscription_ends_at": now + timedelta(days=ends) if ends is not None else None,
            "stripe_customer_id": CUSTOMER,
            "is_demo": False,
            "is_active": True,
            **kw,
        }
        Tenant.objects.filter(schema_name=ABO).update(**fields)
        tenant = Tenant.objects.get(schema_name=ABO)
        with tenant_context(tenant):
            Notification.objects.filter(type="subscription_unpaid").delete()
            if sent is not None:
                warned(tenant, at=now - timedelta(days=sent))
        connection.set_schema_to_public()
        return tenant

    def abo_banner(self, js=True):
        """Кто и что видит; «Jetzt bezahlen» ведёт на экран подписки."""
        from apps.billing import closing

        page = self.page
        for status, word, ends, sent, dated in (
            ("past_due", "unpaid", -2, 2, True),
            ("past_due", "unpaid", -2, None, True),  # письмо ещё не ушло
            ("past_due", "unpaid", -30, 20, False),  # день наступил
            ("canceled", "canceled", 5, None, True),
            ("canceled", "canceled", -20, None, False),
        ):
            tenant = self.abo(status, ends=ends, sent=sent)
            name = f"abo {status}{'' if dated else ' Tag da'}{'' if js else ' ohne JS'}"
            self.go("/dashboard/orders/")
            box = page.locator(BANNER)
            if not self.ok(box.count() == 1 and box.is_visible(), f"{name}: плашка видна"):
                continue
            text = box.inner_text()
            self.has(word, text, f"{name}: о чём плашка")
            day = f"{closing.closes_on(tenant):%d.%m.%Y}"
            self.ok(
                (day in text) == dated, f"{name}: дата {day} {'есть' if dated else 'не названа'}"
            )
            self.ok(self.lang == "de" or "Website" not in text, f"{name}: без немецкого", "text")
            self.fresh(name.replace(" ", "_"), BANNER)
            self.press(box.locator("a"))
            self.ok(page.url.endswith("/dashboard/billing/"), f"{name}: кнопка — на экран подписки")
            self.ok(page.locator(f"{BANNER} a").count() == 0, f"{name}: там ссылки на себя нет")

    def abo_nobody(self):
        page = self.page
        for status in ("active", "trial", "trial_expired", "suspended"):
            self.abo(status, ends=20)
            self.go("/dashboard/orders/")
            self.ok(page.locator(BANNER).count() == 0, f"abo {status}: плашки нет")
        self.abo("past_due", ends=-2, sent=2, is_demo=True)
        self.go("/dashboard/orders/")
        self.ok(page.locator(BANNER).count() == 0, "abo demo: плашки нет")
        self.abo("past_due", ends=-2, sent=2)
        other = sl.open_page(self.browser, self.w, 844, lang=self.lang, url=self.base)
        try:
            self.ok(sl.login(other, self.base, STAFF, sl.PASSWORD), "abo сотрудник: вход")
            resp = other.goto(self.base + "/dashboard/orders/")
            self.ok(resp.status == 200, f"abo сотрудник: экран открылся ({resp.status})", "status")
            self.ok(other.locator(BANNER).count() == 0, "abo сотрудник: плашки нет")
        finally:
            other.context.close()

    def abo_paid(self):
        from django.db import connection

        from apps.billing.services import activate_subscription
        from apps.tenants.models import Tenant

        tenant = self.abo("past_due", ends=-2, sent=2)
        self.go("/dashboard/")
        self.ok(self.page.locator(BANNER).count() == 1, "abo: до оплаты плашка есть")
        connection.set_schema_to_public()
        activate_subscription(tenant)
        self.page.reload()
        self.ok(self.page.locator(BANNER).count() == 0, "abo: оплатил — плашки нет")
        self.ok(Tenant.objects.get(pk=tenant.pk).is_active, "abo: бизнес открыт")

    def abo_screen(self, js=True):
        """Экран подписки во всех состояниях и куда ведут его кнопки."""
        page, mark = self.page, "" if js else " ohne JS"
        pay = page.locator("form[action$='/billing/checkout/'] button")
        manage = page.locator("form[action$='/billing/portal/'] button")
        for status, ends, sent, subs, goal in (
            ("trial", None, None, (), CHECKOUT),
            ("trial_expired", None, None, (), CHECKOUT),
            ("past_due", -2, 2, ("past_due",), PORTAL),
            ("past_due", -2, 2, ("canceled",), CHECKOUT),  # Stripe уже закрыл подписку
            ("suspended", -30, None, ("unpaid",), PORTAL),
            ("canceled", 5, None, ("canceled",), CHECKOUT),
        ):
            name = f"Abo-Seite {status}/{subs[0] if subs else '-'}{mark}"
            self.abo(status, ends=ends, sent=sent)
            stripe_knows(CUSTOMER, *subs)
            self.go("/dashboard/billing/")
            if not self.ok(pay.count() == 1 and pay.is_enabled(), f"{name}: кнопка оплаты"):
                continue
            self.fresh(re.sub(r"\W+", "_", name), "form[action$='/billing/checkout/']")
            self.rep.note(f"[{self.lang}] {status}: «{pay.inner_text()}»")
            shown = page.locator("main").inner_text()
            self.ok(
                not re.search(r"\b(past_due|trial_expired)\b", shown),
                f"{name}: без машинных слов",
                "raw",
            )
            self.leaves_to(pay, goal, f"{name}: кнопка оплаты")
        self.abo("active", ends=20)
        stripe_knows(CUSTOMER, "active")
        self.go("/dashboard/billing/")
        self.ok(pay.count() == 0, f"Abo-Seite active{mark}: платить нечего")
        self.look(f"Abo-Seite_active{mark.replace(' ', '_')}")
        self.leaves_to(manage, PORTAL, f"Abo-Seite active{mark}: «Verwalten»")

    def abo_answers(self):
        from apps.tenants.models import Tenant

        page = self.page
        pay = page.locator("form[action$='/billing/checkout/'] button")
        self.abo("past_due", ends=-2, sent=2)
        stripe_knows(CUSTOMER, "active")
        self.go("/dashboard/billing/")
        self.press(pay)
        self.has("paid", page.locator("body").inner_text(), "abo уже оплачено: сообщение")
        self.ok(page.locator(BANNER).count() == 0, "abo уже оплачено: плашки больше нет")
        status = Tenant.objects.get(schema_name=ABO).subscription_status
        self.ok(status == "active", f"abo уже оплачено: статус догнал ({status})")
        self.look("abo_schon_bezahlt")
        for button in ("checkout", "portal"):
            self.abo("past_due", ends=-2, sent=2)
            stripe_knows(CUSTOMER, "past_due", down=True)
            self.go("/dashboard/billing/")
            self.press(page.locator(f"form[action$='/billing/{button}/'] button"))
            self.has("silent", page.locator("body").inner_text(), f"abo Stripe молчит ({button})")
            self.ok(
                page.locator(BANNER).count() == 1, f"abo Stripe молчит ({button}): плашка на месте"
            )
            self.look(f"abo_stripe_stumm_{button}")
        stripe_knows(CUSTOMER, "past_due")

    def abo_nojs(self):
        if self.lang != "de":
            return
        with_js = self.page
        self.page = sl.open_page(self.browser, self.w, 844, js=False, lang=self.lang, url=self.base)
        try:
            self.ok(
                sl.login(self.page, self.base, f"owner@{ABO}.test", sl.PASSWORD), "без JS: вход"
            )
            self.abo_banner(js=False)
            self.abo_screen(js=False)
        finally:
            self.page.context.close()
            self.page = with_js

    # --- werbung ------------------------------------------------------------------------------
    def advert(self, kind, make, off, on, sync, path):
        """Оплатили 7 дней → идут; предложение сняли → стоят с остатком; вернули → идут дальше."""
        from django.db import connection

        from apps.billing import featured_terms
        from apps.tenants.models import Tenant

        page = self.page
        pk = db(make)
        db(lambda: sync(s33.SCHEMA, str(pk)))
        connection.set_schema_to_public()
        tenant = Tenant.objects.get(schema_name=s33.SCHEMA)
        paid = featured_terms.pay(
            tenant_id=tenant.pk,
            tenant_schema=s33.SCHEMA,
            kind=kind,
            source_ref=str(pk),
            days=7,
            payment_ref=f"pi_{kind}_{self.uid}",
        )
        self.ok(paid == "booked", f"{kind}: оплата учтена ({paid})")
        self.go(path.format(pk))
        self.has("running", page.locator("main").inner_text(), f"{kind}: идёт")
        self.look(f"werbung_{kind}_laeuft")
        db(lambda: (off(pk), sync(s33.SCHEMA, str(pk))))
        self.go(path.format(pk))
        text = page.locator("main").inner_text()
        self.has("paused", text, f"{kind}: на паузе")
        self.ok(re.search(r"\b7\b", text), f"{kind}: остаток 7 дней")
        self.ok(self.lang == "de" or "pausiert" not in text, f"{kind}: без немецкого", "text")
        self.fresh(f"werbung_{kind}_pausiert", ".ui-card:has(.text-amber-700.mt-3)")
        db(lambda: (on(pk), sync(s33.SCHEMA, str(pk))))
        self.go(path.format(pk))
        text = page.locator("main").inner_text()
        self.has("running", text, f"{kind}: вернулось — снова идёт")
        self.ok(WORDS[self.lang]["paused"] not in text, f"{kind}: о паузе больше ни слова")
        buy = page.locator("form[action$='/checkout/'] button").first
        customer = Tenant.objects.get(schema_name=s33.SCHEMA).stripe_customer_id
        if customer:
            stripe_knows(customer, down=True)
            self.press(buy)
            self.has("silent", page.locator("main").inner_text(), f"{kind}: Stripe молчит")
            stripe_knows(customer)
        self.leaves_to(buy, CHECKOUT, f"{kind}: «Kaufen»")

    def werbung_promo(self):
        from apps.aggregator.tasks import sync_listing
        from apps.promotions.models import Promotion
        from apps.promotions.state_machine import PromotionSM

        def turn(status):
            return lambda pk: PromotionSM().apply(Promotion.objects.get(pk=pk), status)

        self.advert(
            "promotion", self.promo, turn("paused"), turn("active"), sync_listing,
            "/promotions/{}/feature/",
        )  # fmt: skip

    def werbung_event(self):
        from django.utils import timezone

        from apps.aggregator.tasks import sync_event_listing
        from apps.events.models import Event

        def make():
            day = timezone.now() + timedelta(days=30)
            row = Event.objects.create(
                title=f"S34 Fest {self.uid}", starts_at=day, status="published"
            )
            return row.pk

        def turn(status):
            return lambda pk: Event.objects.filter(pk=pk).update(status=status)

        self.advert(
            "event", make, turn("draft"), turn("published"), sync_event_listing,
            "/dashboard/events/{}/feature/",
        )  # fmt: skip

    def werbung_stay(self):
        from apps.aggregator.tasks import sync_stay_listing
        from apps.stays.models import StayUnit

        def turn(on):
            return lambda pk: StayUnit.objects.filter(pk=pk).update(is_active=on)

        self.advert(
            "stay",
            lambda: StayUnit.objects.create(name=f"S34 Zimmer {self.uid}", price_cents=9000).pk,
            turn(False), turn(True), sync_stay_listing,
            "/dashboard/stays/units/{}/feature/",
        )  # fmt: skip

    # --- import -------------------------------------------------------------------------------
    def upload(self, kind, name, data):
        page = self.page
        self.go("/imports/start/")
        page.select_option("select[name=resource_type]", kind)
        page.locator("input[type=file]").first.set_input_files(
            {"name": name, "mimeType": "application/octet-stream", "buffer": data}
        )
        self.press(page.locator("form[enctype] button[type=submit]").first)

    def preview(self, mapping=None, update=False, match=None):
        """Сопоставить колонки (по умолчанию — одноимённые) и дождаться готового превью."""
        page = self.page
        for select in page.locator("select[name^=map__]").all():
            col = select.get_attribute("name")[5:]
            select.select_option((mapping or {}).get(col, col))
        if update:
            page.check("input[name=update_existing]")
        if match:
            page.select_option("select[name=match_field]", match)
        with page.expect_navigation():
            page.locator("form button[type=submit].ui-btn-primary").first.click()
        done = "main form[method=post] button.ui-btn-primary, [data-import-failed]"
        page.wait_for_selector(done, timeout=40000)  # страница перечитывает себя сама
        sl.settle(page, True, self.rep)

    def job(self):
        from apps.imports.models import ImportJob

        return db(lambda: ImportJob.objects.latest("created_at"))

    def run_import(self):
        page = self.page
        self.press(page.locator("main form[method=post] button.ui-btn-primary"))
        for _ in range(60):
            if self.job().status in ("completed", "failed"):
                break
            page.wait_for_timeout(500)
        page.reload()
        sl.settle(page, True, self.rep)
        self.ok(self.job().status == "completed", f"импорт закончен ({self.job().status})")

    def import_csv(self):
        from apps.catalog.models import Product

        page, u = self.page, self.uid
        old = db(
            lambda: (
                Product.objects.create(
                    name={"de": "Altbrot", "en": "Old bread"},
                    sku=f"A-{u}",
                    base_price="2",
                    stock_quantity=9,
                ).pk
            )
        )
        rows = (
            ("sku", "name_de", "base_price", "stock_quantity", "is_active", "category_slug"),
            (f"G-{u}", "Gut", "1.200,50", "12", "ja", ""),
            (f"A-{u}", "Neubrot", "3,10", "8", "ja", ""),
            (f"B1-{u}", "Stück", "2,50", "12 Stk", "ja", ""),
            (f"B2-{u}", "Preis", "1.200", "3", "ja", ""),
            (f"B3-{u}", "Flagge", "2,50", "3", "vielleicht", ""),
            (f"B4-{u}", "Kategorie", "2,50", "3", "ja", "gibt-es-nicht"),
        )
        self.upload("product", "ware.csv", "\n".join(";".join(r) for r in rows).encode())
        self.preview(update=True, match="sku")
        job = self.job()
        self.ok(
            (job.ok_rows, job.error_rows) == (2, 4),
            f"CSV превью: 2 годных, 4 с ошибкой ({job.ok_rows}, {job.error_rows})",
        )
        self.ok(page.locator("[data-error-row]").count() == 4, "CSV превью: причины четырёх строк")
        self.fresh("import_vorschau", "main .ui-table", 0)
        self.fresh("import_vorschau_zahlen", "main .grid", 0)
        self.run_import()
        self.ok(
            page.locator("[data-error-row]").count() == 4, "CSV итог: причины видны и после импорта"
        )
        lag = page.locator("[data-i18n-lagged]")
        if self.ok(lag.count() == 1, "CSV итог: строка об отставшем переводе"):
            self.has("lagged", lag.inner_text(), "CSV итог: текст об отставшем переводе")
            self.fresh("import_ergebnis", "#import-status-card", 0)
        got = db(lambda: {p.sku: p for p in Product.objects.filter(sku__endswith=u)})
        self.ok(set(got) == {f"G-{u}", f"A-{u}"}, f"CSV: записаны только годные ({sorted(got)})")
        self.ok(str(got[f"G-{u}"].base_price) == "1200.50", "CSV: «1.200,50» — это 1200,50")
        row = got[f"A-{u}"]
        self.ok(row.pk == old and row.stock_quantity == 8, "CSV: прежний товар обновлён")
        self.ok(row.name.get("en") == "Old bread", "CSV: перевод не стёрт")

    def import_xlsx(self):
        from django.utils import timezone
        from openpyxl import Workbook

        from apps.promotions.models import Promotion

        page, u, year = self.page, self.uid, timezone.localdate().year + 1
        book = Workbook()
        sheet = book.active
        sheet.append(["title_de", "price_override", "starts_at", "ends_at"])
        sheet.append([f"Tag {u}", 4.5, datetime(year, 1, 10), datetime(year, 1, 31)])
        sheet.append([f"Uhr {u}", "4,50", datetime(year, 1, 10, 9), datetime(year, 1, 31, 18)])
        sheet.append([f"Text {u}", "4,50", "", f"31.1.{year}"])
        sheet.append([f"Falsch {u}", "4,50", "", f"01/31/{year}"])
        for cell in sheet["C2"], sheet["D2"]:
            cell.number_format = "DD.MM.YYYY"
        buf = io.BytesIO()
        book.save(buf)
        self.upload("promotion", "aktionen.xlsx", buf.getvalue())
        self.preview()
        self.ok(page.locator("[data-error-row]").count() == 1, "XLSX превью: одна строка с ошибкой")
        self.look("import_xlsx")
        self.run_import()
        ends = db(
            lambda: {
                p.title["de"].split()[0]: timezone.localtime(p.ends_at).strftime("%d.%m. %H:%M")
                for p in Promotion.objects.all()
                if u in str(p.title)
            }
        )
        want = {"Tag": "31.01. 23:59", "Uhr": "31.01. 18:00", "Text": "31.01. 23:59"}
        self.ok(ends == want, f"XLSX: «Ende» без времени — конец дня ({ends})")

    def import_unreadable(self):
        page = self.page
        for name, data in (
            ("excel.csv", "sku;name_de\n1;Brötchen\n".encode("cp1252")),
            ("kaputt.xlsx", b"PK\x03\x04 kein Excel"),
        ):
            self.upload("product", name, data)
            text = page.locator("body").inner_text()
            self.has("unreadable", text, f"{name}: понятный отказ")
            self.look(f"import_unlesbar_{name.split('.')[1]}")
        from apps.imports.models import ImportJob

        pk = db(
            lambda: (
                ImportJob.objects.create(
                    resource_type="product",
                    status="failed",
                    error_summary="Traceback (most recent call)",
                ).pk
            )
        )
        self.go(f"/imports/{pk}/status/")
        self.ok(
            "Traceback" not in page.locator("body").inner_text(), "старый сбой: без трассировки"
        )
        self.fresh("import_abgebrochen", "#import-status-card", 0)

    def import_again(self):
        """Колонки перепутали → «Назад» → сопоставили верно: превью считается заново."""
        from apps.catalog.models import Product

        page, u = self.page, self.uid
        data = f"nr;text;geld\nR-{u};Brot;2,50\n".encode()
        self.upload("product", "wieder.csv", data)
        maps = page.url
        self.preview({"nr": "sku", "text": "base_price", "geld": "name_de"})
        self.ok(self.job().error_rows == 1, "повторное сопоставление: сначала ошибка")
        self.go(maps)
        self.preview({"nr": "sku", "text": "name_de", "geld": "base_price"})
        job = self.job()
        self.ok(
            (job.total_rows, job.ok_rows) == (1, 1),
            f"превью заново ({job.total_rows}, {job.ok_rows})",
        )
        self.run_import()
        rows = db(
            lambda: list(Product.objects.filter(sku=f"R-{u}").values_list("base_price", flat=True))
        )
        self.ok(
            [str(r) for r in rows] == ["2.50"], f"повторное сопоставление: записано верно ({rows})"
        )

    def import_prices(self):
        from apps.catalog.models import Product, ProductVariant

        page, u = self.page, self.uid

        def make(sku):
            ware = Product.objects.create(
                name={"de": f"{sku} {u}"}, sku=f"{sku}-{u}", base_price="2"
            )
            ProductVariant.objects.create(
                product=ware, label="100 g", content_amount=100, price="2", stock_quantity=4
            )

        for sku in ("P1", "P2"):
            db(lambda sku=sku: make(sku))
        data = f"Artikel;Packung;Preis\nP1-{u};100 g;3,75\nP2-{u};100 g;1.200\nP9-{u};100 g;2,00\n".encode()
        self.upload("price_list", "preise.csv", data)
        self.ok(
            page.locator("[data-price-list-hint]").count() == 1, "прайс-лист: подсказка на экране"
        )
        self.preview({"Artikel": "sku", "Packung": "size", "Preis": "price"})
        self.ok(page.locator("[data-error-row]").count() == 2, "прайс-лист: две строки с ошибкой")
        self.look("import_preisliste")
        self.run_import()
        got = db(
            lambda: dict(Product.objects.filter(sku__endswith=u).values_list("sku", "base_price"))
        )
        got = {k.split("-")[0]: str(v) for k, v in got.items() if k[0] == "P"}
        self.ok(got == {"P1": "3.75", "P2": "2.00"}, f"прайс-лист: изменена только годная ({got})")

    # --- kauf ---------------------------------------------------------------------------------
    def guest(self):
        from django.core.cache import cache

        for scope in LIMITS:  # заказов с одного адреса — не больше пяти; у гостей стенда он один
            cache.delete(f"rl:{scope}:127.0.0.1")
        self.page.context.close()
        self.page = sl.open_page(self.browser, self.w, 844, lang=self.lang)
        self.page.on("dialog", lambda d: d.accept())

    def owner(self):
        self.guest()
        self.ok(sl.login(self.page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), "вход в кабинет")

    def act(self, target):
        """«Nächster Schritt» на карточке сделки: выбрать, «Status ändern», подтвердить в окне."""
        page = self.page
        page.select_option("#deal-status-target", target)
        page.locator("[data-deal-status-go]").click()
        self.press(page.locator("[data-deal-status-dialog] button[type=submit]").last)

    def kauf_order(self):
        """Корзина → заказ с акцией и подарком → отмена в кабинете → склад и лимиты вернулись."""
        from django.utils import timezone

        from apps.catalog.models import Product
        from apps.orders.models import Order
        from apps.promotions.models import Promotion

        now = timezone.now()

        def make():
            goods = [
                Product.objects.create(
                    name={"de": f"S34 {name} {self.uid}"},
                    sku=f"K{n}-{self.uid}",
                    base_price=price,
                    stock_quantity=stock,
                    is_active=True,
                )
                for n, (name, price, stock) in enumerate((("Kuchen", "10", 10), ("Keks", "2", 5)))
            ]
            common = {
                "status": "active",
                "available_quantity": 6,
                "max_per_customer": 5,
                "starts_at": now - timedelta(days=1),
                "ends_at": now + timedelta(days=5),
            }
            deal = Promotion.objects.create(
                title={"de": f"S34 Rabatt {self.uid}"}, promo_type="discount", product=goods[0],
                discount_percent=30, **common,
            )  # fmt: skip
            gift = Promotion.objects.create(
                title={"de": f"S34 Geschenk {self.uid}"}, product=goods[1],
                metadata={"gift_min_order": "5.00"}, **common,
            )  # fmt: skip
            return [g.pk for g in goods], [deal.pk, gift.pk], goods[0].slug

        goods, promos, _slug = db(make)

        def state():
            left = db(lambda: dict(Product.objects.values_list("pk", "stock_quantity")))
            limit = db(lambda: dict(Promotion.objects.values_list("pk", "available_quantity")))
            return [left[g] for g in goods] + [limit[p] for p in promos]

        try:
            before = state()
            self.guest()
            page = self.page
            url = db(lambda: Product.objects.get(pk=goods[0]).get_absolute_url())
            self.go(url)
            self.look("kauf_ware")
            add = page.locator("form[action='/warenkorb/add/'] button[type=submit]")
            add.locator("visible=true").first.click()
            page.wait_for_timeout(1000)
            self.go("/warenkorb/")
            self.ok("7,00" in page.locator("body").inner_text(), "корзина: цена акции 7,00")
            self.look("kauf_korb")
            form = page.locator("#checkout-form")
            for field, value in (
                ("name", "S34 Kunde"),
                ("email", f"kunde{self.uid}@s34.test"),
                ("phone", "02129 1234"),
                ("street", "Marktstr. 1"),
                ("postal_code", "42781"),
                ("zip", "42781"),
                ("city", "Haan"),
            ):
                box = form.locator(f"input[name={field}]")
                if box.count() and box.first.is_visible():
                    box.first.fill(value)
            slot = form.locator("select[name=pickup_slot]")
            if slot.count() and slot.is_visible():
                slot.select_option(index=1)
            for box in page.locator("input[type=checkbox][required]").all():
                if box.is_visible():
                    box.check()
            self.press(page.locator("button[form=checkout-form]").locator("visible=true").last)
            found = re.search(r"/bestellung/([^/]+)/", page.url)
            if not self.ok(found, f"заказ оформлен ({page.url})"):
                sl.shot(page, self.out, f"s34_kauf_fehler_{self.w}_{self.lang}", full=True)
                return
            self.look("kauf_bestellt")
            order = db(lambda: Order.objects.get(reference_code=found.group(1)))
            lines = db(lambda: list(order.items.values_list("title_snapshot", "unit_price")))
            self.ok(
                len(lines) == 2 and any(not p for _t, p in lines),
                f"в заказе товар и подарок ({lines})",
            )
            after = state()
            self.ok(
                after == [n - 1 for n in before], f"склад и лимиты списаны ({before} → {after})"
            )
            self.owner()
            self.go(f"/dashboard/orders/{order.pk}/")
            self.act("cancelled")
            status = db(lambda: Order.objects.get(pk=order.pk).status)
            self.ok(status == "cancelled", f"заказ отменён в кабинете ({status})")
            self.ok(state() == before, f"склад и лимиты вернулись ({state()})")
            self.look("kauf_storniert")
        finally:
            db(lambda: Promotion.objects.filter(pk__in=promos).update(status="ended"))

    def kauf_booking(self):
        """Запись с платной опцией со склада → опцию убрали → добавили → отменили."""
        from datetime import time as clock

        from apps.booking.models import AvailabilityRule, Booking, Resource, Service
        from apps.catalog.models import Product
        from apps.core.models import Extra

        def make():
            ware = Product.objects.create(
                name={"de": f"S34 Öl {self.uid}"},
                sku=f"O-{self.uid}",
                base_price="5",
                stock_quantity=5,
            )
            place = Resource.objects.create(name=f"S34 Platz {self.uid}", capacity=1)
            for day in range(7):
                AvailabilityRule.objects.create(
                    resource=place, weekday=day, start_time=clock(0, 0), end_time=clock(23, 0),
                    slot_minutes=60,
                )  # fmt: skip
            service = Service.objects.create(
                name=f"S34 Massage {self.uid}", price_cents=3000, duration_minutes=60
            )
            service.resources.add(place)
            extra = Extra.objects.create(
                label=f"S34 Öl {self.uid}", price_cents=500, scope=Extra.SCOPE_BOOKING,
                entity_kind="service", entity_id=str(service.pk), tracker=Extra.TRACKER_STOCK,
                product=ware,
            )  # fmt: skip
            return ware.pk, service.pk, extra.pk

        ware, service, extra = db(make)

        def stock():
            return db(lambda: Product.objects.get(pk=ware).stock_quantity)

        self.guest()
        page = self.page
        self.go(f"/termin/leistung/{service}/")
        free = page.locator("a[data-slot=free]")
        if not free.count():
            nxt = page.locator("a[href*='?tag=']").filter(has_text="→")
            self.press(nxt.first)
        self.look("kauf_termin")
        free.first.click()
        page.wait_for_timeout(900)
        page.locator(f"input[name=extra][value='{extra}']").locator("visible=true").first.check()
        opener = page.locator("[data-modal-open='buybox-modal']").locator("visible=true")
        if opener.count():
            opener.first.click()
            page.wait_for_timeout(400)
        page.locator("input[name=name]").locator("visible=true").first.fill("S34 Kundin")
        page.locator("input[name=email]").locator("visible=true").first.fill(
            f"t{self.uid}@s34.test"
        )
        for box in page.locator("input[type=checkbox][required]").all():
            if box.is_visible():
                box.check()
        self.look("kauf_termin_formular")
        send = "button[type=submit][form='buybox-form'], form#buybox-form button[type=submit]"
        self.press(page.locator(send).locator("visible=true").last)
        found = re.search(r"/t/([^/]+)/", page.url)
        if not self.ok(found, f"запись оформлена ({page.url})"):
            sl.shot(page, self.out, f"s34_termin_fehler_{self.w}_{self.lang}", full=True)
            return
        self.ok(stock() == 4, f"запись с опцией: остаток 4 ({stock()})")
        pk = db(lambda: Booking.objects.get(reference_code=found.group(1)).pk)
        self.owner()
        page = self.page
        for step, on, want in (
            ("убрали", False, 5),
            ("добавили", True, 4),
            ("ещё раз убрали", False, 5),
            ("вернули", True, 4),
        ):
            self.go(f"/dashboard/booking/termin/{pk}/")
            form = page.locator("form:has(input[name=action][value=extras])")
            page.locator("details:has(input[name=action][value=extras]) > summary").click()
            form.locator(f"input[name=extra][value='{extra}']").set_checked(on)
            self.press(form.locator("button.ui-btn-primary"))
            self.ok(stock() == want, f"опцию {step}: остаток {want} ({stock()})")
        self.look("kauf_termin_kabinett")
        self.act("cancelled")
        status = db(lambda: Booking.objects.get(pk=pk).status)
        self.ok(status == "cancelled", f"запись отменена ({status})")
        self.ok(stock() == 5, f"запись отменена: остаток 5 ({stock()})")


SCENARIOS = {
    "abo": ("abo_banner", "abo_nobody", "abo_paid", "abo_screen", "abo_answers", "abo_nojs"),
    "werbung": ("werbung_promo", "werbung_event", "werbung_stay"),
    "schnell": ("s8_repeat", "s8_offline", "s8_nojs"),
    "import": ("import_csv", "import_xlsx", "import_unreadable", "import_again", "import_prices"),
    "formular": ("s1_promo", "s3_product"),
    "kauf": ("kauf_order", "kauf_booking"),
}


def run(out, only, langs, widths) -> None:
    rep = sl.Report()
    hosts = f"MAP *.{sl.BASE_DOMAIN} 127.0.0.1, MAP {sl.BASE_DOMAIN} 127.0.0.1, MAP *.stripe.com 127.0.0.1"
    counts = {}
    with sl.launch(args=[f"--host-resolver-rules={hosts}", "--no-proxy-server"]) as browser:
        for num in only:
            was = rep.ok, len(rep.fail)
            for lang in langs:
                for w, h in sl.SIZES:
                    if w not in widths:
                        continue
                    st = Stand(rep, browser, out, w, h, lang)
                    st.uid = num[:3] + st.uid  # сценарии идут одновременно в одной базе
                    email = sl.EMAIL
                    if num == "abo":
                        st.page.context.close()
                        st.base, email = ABO_URL, f"owner@{ABO}.test"
                        st.page = sl.open_page(browser, w, h, lang=lang, url=ABO_URL)
                        st.abo("trial")
                    if not st.ok(sl.login(st.page, st.base, email, sl.PASSWORD), "вход"):
                        continue
                    for step in SCENARIOS[num]:
                        print(f"[{st.tag}] {step}")
                        try:
                            getattr(st, step)()
                        except Exception as exc:  # noqa: BLE001 — шаг упал: ✗ и дальше
                            st.ok(False, f"{step}: сбой — {str(exc)[:400]}", "crash")
                            sl.shot(st.page, out, f"s34_crash_{step}_{w}_{lang}")
                    st.page.context.close()
            counts[num] = rep.ok - was[0], len(rep.fail) - was[1]
    for num, (good, bad) in counts.items():
        print(f"{num}: {good} ✓, {bad} ✗")
    rep.finish("34-S")


if __name__ == "__main__":
    if "--serve" in sys.argv:
        serve()
        sys.exit()
    s33._django()
    if "--setup" in sys.argv:
        setup()
        sys.exit()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    langs = [a[7:] for a in sys.argv if a.startswith("--lang=")] or list(sl.LANGS)
    widths = [int(a[8:]) for a in sys.argv if a.startswith("--width=")] or [w for w, _h in sl.SIZES]
    run(args[0] if args else "s34-shots", args[1:] or list(SCENARIOS), langs, widths)

"""KA-GP: «золотые пути» покупателя — браузерный стенд (Playwright, Chromium).

Проходит два пути так, как их проходит человек с телефона (390 px), и проверяет,
что в конце появилась настоящая сделка:

  GP-1  Aktionen-lite (демо `klingenbrot`): главная → акция «Zurücklegen» → форма →
        страница подтверждения /r/<code>/ → сделка `Reservation` в БД.
  GP-2  Click & Collect (демо `shop`): каталог → товар → в корзину → корзина →
        самовывоз, имя/почта → заказ /bestellung/<code>/ → `Order` в БД.
  GP-3  Termine (демо `friseur`, KA-12 E11.1): /termin/ → услуга → свободное время
        (при пустом дне — «ближайший свободный») → форма → /t/<code>/ → `Booking` в БД.
  GP-4  Zimmer (демо `hotel`, KA-12 Z-0): /unterkunft/ → номер → первый свободный
        диапазон (сдвиг по неделям) → форма → /s/<code>/ → `StayBooking` в БД.
  GP-5  Tickets (демо `touren`, KA-12 T-0): /veranstaltung/ → дата → форма билета →
        /e/<code>/ → `Ticket` в БД.
  GP-6  Anfragen (демо `handwerker`, KA-12 A-0): /anfrage/ → тема с меткой, имя, почта,
        PLZ → «Danke» → `Job` в БД (кода клиенту нет — поиск по метке в теме) →
        /auftrag/<token>/ открывается.
  GP-7  Gastro (демо `restaurant`, KA-12 GA-0): /termin/ → стол → свободное время →
        форма (2 гостя) → /t/<code>/ → `Booking` в БД (ждёт подтверждения).

Плюс общие проверки на каждой странице: нет JS-ошибок, нет горизонтального
скролла, ответ 2xx.

Запуск (сервер стенда уже работает, демо засеяны):

    python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand
    uv run --with playwright python scripts/golden_paths.py

Хосты демо (`*.siteadaptor.de`) направляются на локальный сервер правилом
резолвера Chromium — без правки /etc/hosts. Сценарий НЕ входит в CI (там нет
браузера); его гоняют перед мержем изменений витрины и чекаута.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import uuid
from datetime import date, timedelta

from playwright.sync_api import sync_playwright

CHROME = "/opt/pw-browsers/chromium"  # путь без номера версии, как в `standlib`
BASE = "siteadaptor.de"


class Run:
    def __init__(self):
        self.ok = 0
        self.fail = []

    def check(self, cond, label):
        if cond:
            self.ok += 1
            print(f"  ✓ {label}")
        else:
            self.fail.append(label)
            print(f"  ✗ {label}")


def _page_health(run, page, errors, label):
    width = page.evaluate("document.documentElement.scrollWidth")
    run.check(width <= 392, f"{label}: без горизонтального скролла ({width}px)")
    run.check(not errors, f"{label}: без JS-ошибок {errors[:2]}")
    errors.clear()


def _db_has(model, code, schema):
    """Сделка с этим кодом есть в схеме демо (через manage.py shell)."""
    code_py = (
        "from django_tenants.utils import schema_context\n"
        f"from django.apps import apps\n"
        f"with schema_context({schema!r}):\n"
        f"    m = apps.get_model({model!r})\n"
        f"    print('FOUND' if m.objects.filter(reference_code={code!r}).exists() else 'MISSING')\n"
    )
    out = subprocess.run(
        [sys.executable, "manage.py", "shell", "-c", code_py],
        capture_output=True,
        text=True,
        check=False,
    )
    return "FOUND" in out.stdout


def gp1_aktionen(run, ctx, port):
    print("GP-1 Aktionen-lite (klingenbrot)")
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    resp = page.goto(f"http://klingenbrot.{BASE}:{port}/")
    run.check(resp and resp.ok, "главная открывается")
    _page_health(run, page, errors, "главная")
    link = page.locator("a[href^='/p/']").first
    run.check(link.count() == 1, "на главной есть акция")
    link.click()
    page.wait_for_load_state()
    _page_health(run, page, errors, "акция")
    form = page.locator("form[action$='/reserve/']")
    run.check(form.count() == 1, "у акции есть форма «Zurücklegen»")
    if not form.count():
        return
    if not form.is_visible():  # форма живёт в диалоге за кнопкой (HF-волна)
        page.locator("a,button").filter(has_text="Zurücklegen").locator(
            "visible=true"
        ).first.click()
        page.wait_for_timeout(300)
    run.check(form.is_visible(), "кнопка открывает форму")
    tag = uuid.uuid4().hex[:6]
    form.locator("input[name='name']").fill(f"GP Kunde {tag}")
    form.locator("input[name='email']").fill(f"gp-{tag}@example.com")
    form.locator("button[type='submit']").click()
    page.wait_for_load_state()
    m = re.search(r"/r/([^/]+)/", page.url)
    if not m:  # форма вернулась с ошибкой (например, лимит частоты при повторных прогонах)
        err = page.locator(".errorlist, [role='alert'], .text-red-600").all_inner_texts()
        print("    ошибка формы:", " | ".join(t.strip() for t in err if t.strip())[:200])
    run.check(bool(m), f"подтверждение /r/<code>/ ({page.url})")
    _page_health(run, page, errors, "подтверждение")
    if m:
        run.check(page.get_by_text(m.group(1)).count() > 0, "код показан покупателю")
        run.check(_db_has("promotions.Reservation", m.group(1), "klingenbrot"), "резерв в БД")


def gp2_click_collect(run, ctx, port):
    print("GP-2 Click & Collect (shop)")
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    resp = page.goto(f"http://shop.{BASE}:{port}/sortiment/")
    run.check(resp and resp.ok, "каталог открывается")
    _page_health(run, page, errors, "каталог")
    product = page.locator("a[href^='/sortiment/'][href$='/']").filter(
        has_not=page.locator("img[alt='']")
    )
    hrefs = [h for h in product.evaluate_all("els => els.map(e => e.getAttribute('href'))")]
    target = next((h for h in hrefs if h.count("/") >= 4), None)
    run.check(bool(target), "в каталоге есть товар")
    if not target:
        return
    page.goto(f"http://shop.{BASE}:{port}{target}")
    _page_health(run, page, errors, "товар")
    add = page.locator("form[action='/warenkorb/add/'] button[type='submit']").first
    run.check(add.count() == 1, "кнопка «в корзину»")
    add.click()
    page.wait_for_timeout(800)
    page.goto(f"http://shop.{BASE}:{port}/warenkorb/")
    _page_health(run, page, errors, "корзина")
    checkout = page.locator("form[action$='/warenkorb/bestellen/']")
    run.check(checkout.count() == 1, "в корзине есть форма заказа")
    if not checkout.count():
        return
    tag = uuid.uuid4().hex[:6]
    checkout.locator("input[name='name']").fill(f"GP Kunde {tag}")
    checkout.locator("input[name='email']").fill(f"gp-{tag}@example.com")
    slot = checkout.locator("select[name='pickup_slot']")
    if slot.count() and slot.is_visible():
        options = slot.locator("option[value]:not([value=''])")
        if options.count():
            slot.select_option(options.first.get_attribute("value"))
    for box in page.locator(
        "input[form='checkout-form'][required], form#checkout-form input[type='checkbox'][required]"
    ).all():
        box.check()
    # Кнопка «Zahlungspflichtig bestellen» вынесена из формы (`form="checkout-form"`).
    page.locator("button[form='checkout-form']").last.click()
    page.wait_for_load_state()
    m = re.search(r"/bestellung/([^/]+)/", page.url)
    run.check(bool(m), f"подтверждение заказа ({page.url})")
    _page_health(run, page, errors, "подтверждение заказа")
    if m:
        run.check(_db_has("orders.Order", m.group(1), "shop"), "заказ в БД")


def gp3_termine(run, ctx, port):
    print("GP-3 Termine (friseur)")
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    host = f"http://friseur.{BASE}:{port}"
    resp = page.goto(f"{host}/termin/")
    run.check(resp and resp.ok, "/termin/ открывается")
    _page_health(run, page, errors, "/termin/")
    hrefs = page.locator("a[href*='/leistung/']").evaluate_all(
        "els => els.map(e => e.getAttribute('href'))"
    )
    pk = next(
        (m.group(1) for h in hrefs if (m := re.search(r"/leistung/([0-9a-f-]{36})/", h))), None
    )
    run.check(bool(pk), "на /termin/ есть услуга")
    if not pk:
        return
    page.goto(f"{host}/termin/leistung/{pk}/")
    _page_health(run, page, errors, "выбор времени")
    free = page.locator("a[data-slot='free']")
    for _hop in range(7):  # пустой день → «ближайший свободный термин»
        if free.count():
            break
        nxt = page.locator("a[href*='?tag=']").filter(has_text="→")
        if not nxt.count():
            break
        nxt.first.click()
        page.wait_for_timeout(700)
        free = page.locator("a[data-slot='free']")
    run.check(free.count() > 0, "есть свободное время (иначе демо без окна — причина в R8)")
    if not free.count():
        return
    free.first.click()
    page.wait_for_timeout(700)
    form = page.locator("form#buybox-form")
    run.check(form.count() == 1, "после выбора времени появилась форма записи")
    if not form.count():
        return
    opener = page.locator("[data-modal-open='buybox-modal']")
    if opener.count() and opener.first.is_visible():
        opener.first.click()
        page.wait_for_timeout(300)
    tag = uuid.uuid4().hex[:6]
    page.locator("input[name='name']").locator("visible=true").first.fill(f"GP Kunde {tag}")
    page.locator("input[name='email']").locator("visible=true").first.fill(f"gp-{tag}@example.com")
    for box in page.locator("input[type='checkbox'][required]").all():
        if box.is_visible():
            box.check()
    page.locator(
        "button[type='submit'][form='buybox-form'], form#buybox-form button[type='submit']"
    ).locator("visible=true").last.click()
    page.wait_for_load_state()
    m = re.search(r"/t/([^/]+)/", page.url)
    if not m:
        err = page.locator(".errorlist, [role='alert'], .text-red-600").all_inner_texts()
        print("    ошибка формы:", " | ".join(t.strip() for t in err if t.strip())[:200])
    run.check(bool(m), f"подтверждение /t/<code>/ ({page.url})")
    _page_health(run, page, errors, "подтверждение записи")
    if m:
        run.check(page.get_by_text(m.group(1)).count() > 0, "код показан покупателю")
        run.check(_db_has("booking.Booking", m.group(1), "friseur"), "запись в БД")


def gp4_zimmer(run, ctx, port):
    """KA-12 Z-0: номер → свободные даты → форма → /s/<code>/ → бронь в БД."""
    print("GP-4 Zimmer (hotel)")
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    host = f"http://hotel.{BASE}:{port}"
    resp = page.goto(f"{host}/unterkunft/")
    run.check(resp and resp.ok, "/unterkunft/ открывается")
    _page_health(run, page, errors, "/unterkunft/")
    hrefs = page.locator("a[href*='/unterkunft/']").evaluate_all(
        "els => els.map(e => e.getAttribute('href'))"
    )
    pk = next(
        (m.group(1) for h in hrefs if (m := re.search(r"/unterkunft/([0-9a-f-]{36})/", h))), None
    )
    run.check(bool(pk), "на /unterkunft/ есть номер")
    if not pk:
        return
    form = page.locator("form#buybox-form")
    start = date.today() + timedelta(days=21)
    for week in range(8):  # свободный диапазон: сдвиг на неделю, пока номер не свободен
        von = start + timedelta(days=7 * week)
        bis = von + timedelta(days=2)
        page.goto(f"{host}/unterkunft/{pk}/?von={von.isoformat()}&bis={bis.isoformat()}&erw=2")
        form = page.locator("form#buybox-form")
        if form.count():
            break
    _page_health(run, page, errors, "страница номера с датами")
    run.check(form.count() == 1, "для дат появилась форма брони")
    if not form.count():
        return
    opener = page.locator("[data-modal-open='buybox-modal']")
    if opener.count() and opener.first.is_visible():
        opener.first.click()
        page.wait_for_timeout(300)
    tag = uuid.uuid4().hex[:6]
    page.locator("input[name='name']").locator("visible=true").first.fill(f"GP Gast {tag}")
    page.locator("input[name='email']").locator("visible=true").first.fill(f"gp-{tag}@example.com")
    for box in page.locator("input[type='checkbox'][required]").all():
        if box.is_visible():
            box.check()
    page.locator(
        "button[type='submit'][form='buybox-form'], form#buybox-form button[type='submit']"
    ).locator("visible=true").last.click()
    page.wait_for_load_state()
    m = re.search(r"/s/([^/?]+)/", page.url)
    if not m:
        err = page.locator(".errorlist, [role='alert'], .text-red-600").all_inner_texts()
        print("    ошибка формы:", " | ".join(t.strip() for t in err if t.strip())[:200])
    run.check(bool(m), f"подтверждение /s/<code>/ ({page.url})")
    _page_health(run, page, errors, "подтверждение брони")
    if m:
        run.check(page.get_by_text(m.group(1)).count() > 0, "код показан гостю")
        run.check(_db_has("stays.StayBooking", m.group(1), "hotel"), "бронь в БД")


def gp5_tickets(run, ctx, port):
    """KA-12 T-0: дата события → форма билета → /e/<code>/ → билет в БД."""
    print("GP-5 Tickets (touren)")
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    host = f"http://touren.{BASE}:{port}"
    resp = page.goto(f"{host}/veranstaltung/")
    run.check(resp and resp.ok, "/veranstaltung/ открывается")
    _page_health(run, page, errors, "/veranstaltung/")
    hrefs = page.locator("a[href*='/veranstaltung/']").evaluate_all(
        "els => els.map(e => e.getAttribute('href'))"
    )
    pks = []
    for h in hrefs:
        m = re.search(r"/veranstaltung/([0-9a-f-]{36})/", h or "")
        if m and m.group(1) not in pks:
            pks.append(m.group(1))
    run.check(bool(pks), "на /veranstaltung/ есть дата")
    form = page.locator("form[action$='/buchen/']")
    for pk in pks[:6]:  # первая дата с открытой продажей (не распродана/не прошла)
        page.goto(f"{host}/veranstaltung/{pk}/")
        form = page.locator("form[action$='/buchen/']")
        if form.count():
            break
    _page_health(run, page, errors, "страница даты")
    run.check(form.count() == 1, "на странице даты есть форма билета")
    if not form.count():
        return
    opener = page.locator("[data-modal-open='buybox-modal']")
    if opener.count() and opener.first.is_visible():
        opener.first.click()
        page.wait_for_timeout(300)
    nxt = form.locator("[data-rv1-next]")  # RV1: шаг 1 — места, «Weiter» открывает данные
    if nxt.count() and nxt.first.is_visible():
        nxt.first.click()
        page.wait_for_timeout(300)
    tag = uuid.uuid4().hex[:6]
    form.locator("input[name='name']").locator("visible=true").first.fill(f"GP Teilnehmer {tag}")
    form.locator("input[name='email']").locator("visible=true").first.fill(f"gp-{tag}@example.com")
    for box in form.locator("input[type='checkbox'][required]").all():
        if box.is_visible():
            box.check()
    form.locator("button[type='submit']").locator("visible=true").last.click()
    page.wait_for_load_state()
    m = re.search(r"/e/([^/?]+)/", page.url)
    if not m:
        err = page.locator(".errorlist, [role='alert'], .text-red-600").all_inner_texts()
        print("    ошибка формы:", " | ".join(t.strip() for t in err if t.strip())[:200])
    run.check(bool(m), f"подтверждение /e/<code>/ ({page.url})")
    _page_health(run, page, errors, "подтверждение билета")
    if m:
        run.check(page.get_by_text(m.group(1)).count() > 0, "код показан участнику")
        run.check(_db_has("events.Ticket", m.group(1), "touren"), "билет в БД")


def _db_job_token(tag, schema):
    """public_token заявки с меткой в теме (у /anfrage/ кода клиенту нет)."""
    code_py = (
        "from django_tenants.utils import schema_context\n"
        "from apps.jobs.models import Job\n"
        f"with schema_context({schema!r}):\n"
        f"    j = Job.objects.filter(title__startswith={'GP ' + tag!r}).first()\n"
        "    print('TOKEN', j.public_token if j else '')\n"
    )
    out = subprocess.run(
        [sys.executable, "manage.py", "shell", "-c", code_py],
        capture_output=True,
        text=True,
        check=False,
    )
    m = re.search(r"TOKEN ([0-9a-f-]{36})", out.stdout)
    return m.group(1) if m else ""


def gp6_anfragen(run, ctx, port):
    """KA-12 A-0: /anfrage/ → «Danke» → заявка в БД → страница статуса заявки."""
    print("GP-6 Anfragen (handwerker)")
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    host = f"http://handwerker.{BASE}:{port}"
    resp = page.goto(f"{host}/anfrage/")
    run.check(resp and resp.ok, "/anfrage/ открывается")
    _page_health(run, page, errors, "/anfrage/")
    form = page.locator("form[action$='/anfrage/']").first
    run.check(form.count() == 1, "на /anfrage/ есть форма")
    if not form.count():
        return
    tag = uuid.uuid4().hex[:6]
    form.locator("[name='title']").fill(f"GP {tag} Bad sanieren")
    form.locator("[name='name']").fill(f"GP Kunde {tag}")
    form.locator("[name='email']").fill(f"gp-{tag}@example.com")
    plz = form.locator("[name='site_plz']")
    if plz.count():
        plz.fill("42651")
    for box in form.locator("input[type='checkbox'][required]").all():
        if box.is_visible():
            box.check()
    form.locator("button[type='submit']").locator("visible=true").last.click()
    page.wait_for_load_state()
    _page_health(run, page, errors, "после отправки")
    token = _db_job_token(tag, "handwerker")
    run.check(bool(token), "заявка в БД")
    if token:
        resp = page.goto(f"{host}/auftrag/{token}/")
        run.check(resp and resp.ok, "/auftrag/<token>/ открывается")
        _page_health(run, page, errors, "статус заявки")


def gp7_gastro(run, ctx, port):
    print("GP-7 Gastro (restaurant)")
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    host = f"http://restaurant-demo.{BASE}:{port}"
    resp = page.goto(f"{host}/termin/")
    run.check(resp and resp.ok, "/termin/ открывается")
    _page_health(run, page, errors, "/termin/")
    if not re.search(r"/termin/(tisch|[0-9a-f-]{36})/", page.url):
        hrefs = page.locator("a[href*='/termin/']").evaluate_all(
            "els => els.map(e => e.getAttribute('href'))"
        )
        pk = next(
            (m.group(1) for h in hrefs if (m := re.search(r"/termin/([0-9a-f-]{36})/", h))),
            None,
        )
        run.check(bool(pk), "на /termin/ есть стол")
        if not pk:
            return
        page.goto(f"{host}/termin/{pk}/")
    _page_health(run, page, errors, "выбор времени")
    free = page.locator("a[href*='slot=']")
    for _hop in range(7):  # пустой день → следующий
        if free.count():
            break
        nxt = page.locator("a[href*='?tag=']").filter(has_text="→")
        if not nxt.count():
            break
        nxt.first.click()
        page.wait_for_timeout(700)
        free = page.locator("a[href*='slot=']")
    run.check(free.count() > 0, "есть свободное время у стола")
    if not free.count():
        return
    free.first.click()
    page.wait_for_load_state()
    tag = uuid.uuid4().hex[:6]
    page.locator("input[name='name']").first.fill(f"GP Gast {tag}")
    if page.locator("input[name='party_size']").first.is_visible():  # «Tisch»: гости выбраны выше
        page.locator("input[name='party_size']").first.fill("2")
    page.locator("input[name='email']").first.fill(f"gp-{tag}@example.com")
    for box in page.locator("input[type='checkbox'][required]").all():
        if box.is_visible():
            box.check()
    page.locator("form[action*='/buchen/'] button[type='submit']").last.click()
    page.wait_for_load_state()
    m = re.search(r"/t/([^/]+)/", page.url)
    run.check(bool(m), f"подтверждение /t/<code>/ ({page.url})")
    _page_health(run, page, errors, "подтверждение брони стола")
    if m:
        run.check(_db_has("booking.Booking", m.group(1), "restaurant_demo"), "бронь стола в БД")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    run = Run()
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=CHROME,
            args=[f"--host-resolver-rules=MAP *.{BASE} 127.0.0.1"],
        )
        ctx = browser.new_context(viewport={"width": 390, "height": 844}, locale="de-DE")
        gp1_aktionen(run, ctx, args.port)
        gp2_click_collect(run, ctx, args.port)
        gp3_termine(run, ctx, args.port)
        gp4_zimmer(run, ctx, args.port)
        gp5_tickets(run, ctx, args.port)
        gp6_anfragen(run, ctx, args.port)
        gp7_gastro(run, ctx, args.port)
        browser.close()
    print(f"\n{run.ok} ok, {len(run.fail)} fail")
    for f in run.fail:
        print("  FAIL:", f)
    sys.exit(1 if run.fail else 0)


if __name__ == "__main__":
    main()

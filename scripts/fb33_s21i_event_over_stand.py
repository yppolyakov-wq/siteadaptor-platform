"""FB-33 стопка 21, срез 21i: стенд «прошедшее событие на витрине не бронируется» (retreat).

Что проверяет (1440×900 и 390×844, de и ru, без JS и с JS):
- деталь прошедшего события: формы брони и листа ожидания нет, панели покупки и кнопок
  «к форме» нет, в карточке цены и в разделе `#buchen` — «Veranstaltung ist vorbei» текстом
  (не цветом), без гор. скролла, `a11y_check` по своим элементам;
- прямой POST на `/buchen/` (форма скрыта — токен CSRF берём со страницы будущего события):
  ответ — возврат к `#buchen`, одно сообщение `role="alert"`, постоянная строка раздела его не
  дублирует; с JS фокус — на сообщении (`focus_kept`);
- прямой POST на `/warteliste/` распроданного прошедшего события — то же;
- страница неоплаченного билета прошедшего события: кнопки «Jetzt bezahlen» нет, строка
  «Veranstaltung ist vorbei» есть; прямой заход на `/e/<код>/bezahlen/` возвращает на билет;
- контроль: у будущего события форма и панель покупки на месте;
- `--check` (ORM): у прошедших событий не прибавилось ни билетов, ни записей листа ожидания.

Запуск (только стенд-БД, имя кончается на `_stand`; демо-кит `retreat`):

    DB_NAME=platform_21i_stand uv run python scripts/fb33_s21i_event_over_stand.py --setup <папка>
    DB_NAME=platform_21i_stand DB_CONN_MAX_AGE=0 uv run python manage.py runserver \\
        0.0.0.0:8121 --settings=config.settings.stand --noreload
    STAND_URL=http://retreat.siteadaptor.de:8121 \\
        uv run --no-project --with playwright==1.55.0 python scripts/fb33_s21i_event_over_stand.py <папка>
    DB_NAME=platform_21i_stand uv run python scripts/fb33_s21i_event_over_stand.py --check <папка>

Итог «N ✓, 0 ✗».
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from urllib.parse import urlsplit

import standlib as sl

SLUG = "retreat"
_IP = iter(range(1, 250))
#: свои элементы среза
OVER = "[data-event-over]"
CONTACT = {"name": "Erika Stand", "email": "erika-21i@example.com", "quantity": "1"}

_COUNTS = """
    counts = {
        "tickets": Ticket.objects.filter(event__title__startswith="21i Stand vorbei").count(),
        "waitlist": EventWaitlistEntry.objects.filter(
            event__title__startswith="21i Stand vorbei"
        ).count(),
    }
"""

SETUP = f"""
import json
from datetime import timedelta
from django.utils import timezone
from django_tenants.utils import schema_context
from apps.tenants.models import Tenant
t = Tenant.objects.get(schema_name={SLUG!r})
if "ru" not in (t.enabled_locales or []):
    t.enabled_locales = [*(t.enabled_locales or ["de"]), "ru"]
    t.save(update_fields=["enabled_locales"])
with schema_context({SLUG!r}):
    from apps.events.models import Event, EventWaitlistEntry, Ticket
    from apps.events.services import book_ticket
    now = timezone.now()
    gone = dict(starts_at=now - timedelta(days=2), ends_at=now - timedelta(days=1))
    base = dict(status=Event.STATUS_PUBLISHED, questions=[], registration_fields=[])
    past, _ = Event.objects.get_or_create(
        title="21i Stand vorbei", defaults=dict(price_cents=2500, capacity=10, **gone, **base)
    )
    full, _ = Event.objects.get_or_create(
        title="21i Stand vorbei ausgebucht", defaults=dict(price_cents=0, capacity=1, **gone, **base)
    )
    ahead, _ = Event.objects.get_or_create(
        title="21i Stand kommt noch",
        defaults=dict(price_cents=0, capacity=0, starts_at=now + timedelta(days=60), **base),
    )
    # билеты — без канала витрины (как касса кабинета): прошедшее событие их принимает
    ticket = past.tickets.first() or book_ticket(past, name="Stand Gast", email="21i@example.com")
    Ticket.objects.filter(pk=ticket.pk).update(payment_state=Ticket.PAYMENT_PENDING)
    if not full.tickets.exists():
        book_ticket(full, name="Stand Voll", auto_confirm=True)
{_COUNTS}
    print("SETUP" + json.dumps({{
        "past": str(past.pk), "full": str(full.pk), "ahead": str(ahead.pk),
        "code": ticket.reference_code, **counts,
    }}))
"""

CHECK = f"""
import json
from django_tenants.utils import schema_context
with schema_context({SLUG!r}):
    from apps.events.models import EventWaitlistEntry, Ticket
{_COUNTS}
    print("SETUP" + json.dumps(counts))
"""


def _orm(code: str) -> dict:
    db = os.environ.get("DB_NAME", "")
    if not db.endswith("_stand"):
        sys.exit("--setup и --check — только на стенд-БД (DB_NAME=…_stand)")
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


def setup(out: str) -> None:
    data = _orm(SETUP)
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "setup.json"), "w") as fh:
        json.dump(data, fh)
    print("setup:", data)


def check(out: str) -> None:
    """После обхода: у прошедших событий не прибавилось ни билетов, ни записей ожидания."""
    with open(os.path.join(out, "setup.json")) as fh:
        before = json.load(fh)
    after = _orm(CHECK)
    rep = sl.Report()
    for key in ("tickets", "waitlist"):
        rep.check(
            after[key] == before[key], f"БД: {key} у прошедших — {before[key]} → {after[key]}"
        )
    rep.finish("21i БД")


def _page(browser, w, h, js, lang):
    """Свой адрес клиента на страницу: лимит брони — 5 запросов за 10 минут с адреса."""
    page = sl.open_page(browser, w, h, js=js, lang=lang)
    page.context.set_extra_http_headers({"X-Forwarded-For": f"10.21.{next(_IP)}.1"})
    return page


def _token(page, ahead) -> str:
    """Токен CSRF: у прошедшего события формы нет — берём у будущего (тот же cookie контекста)."""
    page.goto(f"{sl.BASE_URL}/veranstaltung/{ahead}/")
    return page.locator("input[name=csrfmiddlewaretoken]").first.get_attribute("value")


def _post(page, path, data, js):
    """POST напрямую, мимо формы. С JS — собранной на странице формой (навигация браузера);
    без JS — запросом контекста на 127.0.0.1 с `Host` поддомена (запрос контекста не знает
    `--host-resolver-rules` браузера), куки ответа переносим на поддомен. Возвращает статус
    ответа на POST (с JS — None: браузер сам ушёл по redirect)."""
    if js:
        with page.expect_navigation():
            page.evaluate(
                """([path, data]) => { const f = document.createElement('form');
                  f.method = 'post'; f.action = path;
                  for (const [k, v] of Object.entries(data)) { const i = document.createElement('input');
                    i.type = 'hidden'; i.name = k; i.value = v; f.appendChild(i); }
                  document.body.appendChild(f); f.submit(); }""",
                [path, data],
            )
        return None
    base = urlsplit(sl.BASE_URL)
    cookies = "; ".join(f"{c['name']}={c['value']}" for c in page.context.cookies(sl.BASE_URL))
    res = page.context.request.post(
        f"{base.scheme}://127.0.0.1:{base.port}{path}",
        form=data,
        headers={"Host": base.netloc, "Cookie": cookies, "Referer": sl.BASE_URL + path},
        max_redirects=0,
    )
    jar = []
    for h in res.headers_array:
        if h["name"].lower() == "set-cookie":
            name, _, rest = h["value"].partition("=")
            jar.append({"name": name.strip(), "value": rest.split(";")[0], "url": sl.BASE_URL})
    if jar:
        page.context.add_cookies(jar)
    location = res.headers.get("location", "")
    page.goto("about:blank")  # тот же адрес с якорем браузер иначе не перезагрузит
    page.goto(location if location.startswith("http") else sl.BASE_URL + location)
    return res.status


def _no_way_to_book(rep, page, tag):
    for sel, what in (
        ('form[action$="/buchen/"]', "формы брони"),
        ('form[action$="/warteliste/"]', "формы листа ожидания"),
        ("[data-buybar]", "панели покупки"),
        ('a[href="#buchen"]', "кнопки «к форме»"),
        ('a[href$="/bezahlen/"]', "кнопки оплаты"),
    ):
        rep.check(page.locator(sel).count() == 0, f"{tag}: нет {what}", code="over")


def _common(rep, page, tag, js, scope):
    over = sl.overflow(page)
    rep.check(over <= 0, f"{tag}: без гор. скролла ({over}px)", code="overflow")
    rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})")
    sl.a11y_check(rep, page, tag, scope=scope, minimum=24)


def detail(browser, rep, w, h, lang, js, st, out):
    tag = f"{w} {lang} {'js' if js else 'nojs'} деталь"
    page = _page(browser, w, h, js, lang)
    token = _token(page, st["ahead"])
    # контроль: будущее событие бронируется
    rep.check(
        page.locator('form[action$="/buchen/"]').count() == 1, f"{tag}: контроль — форма есть"
    )
    rep.check(page.locator("[data-buybar]").count() == 1, f"{tag}: контроль — панель покупки есть")
    rep.check(page.locator(OVER).count() == 0, f"{tag}: контроль — без «vorbei»")

    for key, action in (("past", "buchen"), ("full", "warteliste")):
        t = f"{tag} {key}"
        url = f"{sl.BASE_URL}/veranstaltung/{st[key]}/"
        resp = page.goto(url)
        sl.settle(page, js, rep)
        rep.check(resp.status == 200, f"{t}: страница {resp.status}", code="status")
        _no_way_to_book(rep, page, t)
        marks = page.locator(OVER)
        rep.check(
            marks.count() == 2, f"{t}: «vorbei» в карточке цены и в #buchen ({marks.count()})"
        )
        rep.check(
            all(
                marks.nth(i).is_visible() and marks.nth(i).inner_text().strip()
                for i in range(marks.count())
            ),
            f"{t}: «vorbei» видно текстом",
        )
        rep.check(page.locator("#buchen h2").count() == 1, f"{t}: заголовок раздела один")
        rep.check(page.locator("#buchen [role=alert]").count() == 0, f"{t}: без отказа — без alert")
        _common(rep, page, t, js, "#buchen")
        sl.shot(page, out, f"detail_{key}_{w}_{lang}_{'js' if js else 'nojs'}", full=True)

        # прямой POST мимо формы
        status = _post(
            page,
            f"/veranstaltung/{st[key]}/{action}/",
            {"csrfmiddlewaretoken": token, **CONTACT},
            js,
        )
        sl.settle(page, js, rep)
        t = f"{t} POST"
        if status is not None:
            rep.check(status == 302, f"{t}: ответ {status} (redirect)", code="status")
        rep.check(
            page.url.endswith(f"/veranstaltung/{st[key]}/#buchen"),
            f"{t}: возврат к #buchen ({page.url})",
        )
        alerts = page.locator("#buchen [role=alert]")
        rep.check(alerts.count() == 1, f"{t}: одно сообщение-отказ ({alerts.count()})")
        rep.check(
            page.locator(f"#buchen {OVER}").count() == 0,
            f"{t}: постоянная строка не дублирует отказ",
        )
        _no_way_to_book(rep, page, t)
        if js:
            sl.focus_kept(rep, page, t)
        _common(rep, page, t, js, "#buchen")
        sl.shot(page, out, f"refused_{key}_{w}_{lang}_{'js' if js else 'nojs'}")
        # повтор страницы: отказ — один раз, постоянная строка вернулась
        page.reload()
        rep.check(page.locator("#buchen [role=alert]").count() == 0, f"{t}: отказ показан один раз")
        rep.check(page.locator(f"#buchen {OVER}").count() == 1, f"{t}: постоянная строка на месте")
    page.context.close()


def ticket(browser, rep, w, h, lang, js, st, out):
    tag = f"{w} {lang} {'js' if js else 'nojs'} билет"
    page = _page(browser, w, h, js, lang)
    resp = page.goto(f"{sl.BASE_URL}/e/{st['code']}/")
    sl.settle(page, js, rep)
    rep.check(resp.status == 200, f"{tag}: страница билета {resp.status}", code="status")
    rep.check(page.locator('a[href$="/bezahlen/"]').count() == 0, f"{tag}: кнопки оплаты нет")
    mark = page.locator(OVER)
    rep.check(mark.count() == 1 and mark.first.is_visible(), f"{tag}: «vorbei» вместо кнопки")
    _common(rep, page, tag, js, OVER)
    # прежнее на странице билета (серый текст `text-gray-400`) — срез не трогает: наблюдением
    for item in sl.low_contrast(page, "main")[0]:
        rep.note(f"прежнее (страница билета, контраст): {item}")
    sl.shot(page, out, f"ticket_{w}_{lang}_{'js' if js else 'nojs'}")
    page.goto(f"{sl.BASE_URL}/e/{st['code']}/bezahlen/")
    rep.check(
        urlsplit(page.url).path == f"/e/{st['code']}/"
        and urlsplit(page.url).netloc == urlsplit(sl.BASE_URL).netloc,
        f"{tag}: прямой заход на оплату — назад на билет ({page.url})",
    )
    page.context.close()


def main(out: str) -> None:
    with open(os.path.join(out, "setup.json")) as fh:
        st = json.load(fh)
    rep = sl.Report()
    with sl.launch() as browser:
        for w, h, lang, js in sl.matrix():
            detail(browser, rep, w, h, lang, js, st, out)
            ticket(browser, rep, w, h, lang, js, st, out)
    rep.finish("21i прошедшее событие")


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--setup":
        setup(sys.argv[2])
    elif len(sys.argv) >= 3 and sys.argv[1] == "--check":
        check(sys.argv[2])
    elif len(sys.argv) >= 2:
        main(sys.argv[1])
    else:
        sys.exit(__doc__)

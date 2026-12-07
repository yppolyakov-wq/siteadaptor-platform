"""FB-33 стопка 21, срез 21c2: стенд блока «Rückruf» (1440 и 390, de и ru, с JS и без).

«Anfrage» — блок по умолчанию после формы (якорь `#rueckruf`), отправка возвращает к блоку с
итогом; «Kontakt» — блок, добавленный в «Seitenaufbau» (возврат на «Kontakt», повтор той же
формы — один лид); главная — формы нет; «+ Block» — пункт есть на страницах и нет на главной;
у окна блока нет вкладки «Felder»; модуль заявок выключен — блока нет ни на странице, ни в меню.

    uv run python scripts/text_pages_stand.py --setup        # один раз (тенант ptx)
    uv run python scripts/text_pages_stand.py --jobs         # модуль заявок
    uv run python scripts/fb33_s21c2_stand.py --setup        # блок на «Kontakt»
    python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb33_s21c2_stand.py <папка> --ref <id>
Сервер на другом порту — `STAND_URL=http://ptx.siteadaptor.de:<порт>`. Итог: «N ✓, 0 ✗».
Chromium — /opt/pw-browsers/chromium (playwright install не запускать). Не входит в CI.
"""

import subprocess
import sys
import time

import standlib as sl

REF_ARG = "--ref"
KEY = "rueckruf"
MIN_TARGET = 44
AUFBAU = "/dashboard/site/aufbau/"

SETUP = """
from apps.core import site_schema
from apps.tenants.models import Tenant
t = Tenant.objects.get(schema_name="ptx")
rows = [b for b in (t.site_config.get("page_blocks") or {}).get("message", [])
        if b.get("key") == "rueckruf"]
print("REF", rows[0]["id"] if rows else site_schema.apply(t, "contact", "add", block_type="rueckruf"))
"""

#: счётчик лимита приёмника — один на бизнес и сеть: стенд шлёт форму чаще лимита
RESET = """
from django.core.cache import cache
cache.delete("rl:rueckruf:ptx:127.0.0.1")
print("OK")
"""

MODULE = """
from apps.tenants.models import Tenant
t = Tenant.objects.get(schema_name="ptx")
off = [m for m in (t.disabled_modules or []) if m != "jobs"]
t.disabled_modules = off if {on} else [*off, "jobs"]
t.save(update_fields=["disabled_modules"])
print("JOBS", t.is_module_active("jobs"))
"""

LEADS = """
from django_tenants.utils import schema_context
from apps.jobs.models import Job
with schema_context("ptx"):
    for phone in {phones!r}:
        print("LEADS", phone, Job.objects.filter(customer__phone=phone).count())
"""

HEIGHTS = """(sel) => [...document.querySelectorAll(sel + ' input:not([type=hidden]):not([name=website]), '
  + sel + ' button')].map(e => Math.round(e.getBoundingClientRect().height))"""


def shell(code: str) -> str:
    """Код в окружении проекта (у стенда своё, без Django: `uv run --no-project`)."""
    return subprocess.run(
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
        check=True,
    ).stdout


def submit(page, block: str, name: str, phone: str) -> None:
    page.fill(f"{block} input[name=name]", name)
    page.fill(f"{block} input[name=phone]", phone)
    page.click(f"{block} button[type=submit]")
    page.wait_for_load_state("load")


def storefront(rep, page, out_dir, tag, js, ref, phones) -> None:
    stamp = str(int(time.time() * 1000))[-9:]
    # «Anfrage»: блок по умолчанию после формы, якорь прежний
    page.goto(f"{sl.BASE_URL}/anfrage/")
    sl.settle(page, js, rep)
    block = page.locator("[data-callback]")
    rep.check(block.count() == 1, f"{tag}: «Anfrage» — блоков «Rückruf» {block.count()}")
    rep.check(
        page.locator("section#rueckruf[data-callback]").count() == 1, f"{tag}: якорь #rueckruf"
    )
    form_y = page.locator("input[name=title]").first.bounding_box()
    box = block.first.bounding_box()
    rep.check(
        bool(form_y and box and box["y"] > form_y["y"]),
        f"{tag}: «Rückruf» стоит после формы заявки",
    )
    heights = page.evaluate(HEIGHTS, "[data-callback]")
    rep.check(
        len(heights) == 4 and min(heights) >= MIN_TARGET,
        f"{tag}: поля и кнопка блока ≥ {MIN_TARGET}px ({heights})",
    )
    sl.a11y_check(rep, page, f"{tag} anfrage", scope="[data-callback]")
    rep.check(sl.overflow(page) <= 0, f"{tag}: «Anfrage» без горизонтального скролла")
    sl.shot(page, out_dir, f"anfrage_{tag.replace(' ', '_')}", full=True)
    phone = f"0151 {stamp}1"
    phones[phone] = 1
    submit(page, "#rueckruf", "Stand Anfrage", phone)
    rep.check(
        page.url.endswith("/anfrage/#rueckruf"), f"{tag}: возврат на «Anfrage» к блоку ({page.url})"
    )
    rep.check(
        page.locator("#rueckruf [role=status]").count() == 1,
        f"{tag}: «Danke» внутри блока «Anfrage»",
    )
    sl.focus_kept(rep, page, f"{tag} anfrage")
    # «Kontakt»: блок из «Seitenaufbau», возврат на ту же страницу, повтор — один лид
    anchor = f"#rueckruf-{ref}"
    page.goto(f"{sl.BASE_URL}/nachricht/")
    sl.settle(page, js, rep)
    rep.check(
        page.locator("[data-callback]").count() == 1 and page.locator(anchor).count() == 1,
        f"{tag}: «Kontakt» — один блок с якорем {anchor}",
    )
    ids = page.evaluate("[...document.querySelectorAll('[id]')].map(e => e.id)")
    rep.check(len(ids) == len(set(ids)), f"{tag}: «Kontakt» — id не повторяются")
    sl.a11y_check(rep, page, f"{tag} kontakt", scope="[data-callback]")
    rep.check(sl.overflow(page) <= 0, f"{tag}: «Kontakt» без горизонтального скролла")
    sl.shot(page, out_dir, f"kontakt_{tag.replace(' ', '_')}", full=True)
    phone = f"0152 {stamp}2"
    phones[phone] = 1
    for attempt in ("первая отправка", "повтор той же формы"):
        if attempt != "первая отправка":
            page.goto(f"{sl.BASE_URL}/nachricht/")
        submit(page, anchor, "Stand Kontakt", phone)
        rep.check(
            page.url.endswith(f"/nachricht/{anchor}"),
            f"{tag}: {attempt} — возврат на «Kontakt» ({page.url})",
        )
        rep.check(
            page.locator(f"{anchor} [role=status]").count() == 1,
            f"{tag}: {attempt} — «Danke» в блоке",
        )
        sl.focus_kept(rep, page, f"{tag} kontakt, {attempt}")
    sl.shot(page, out_dir, f"kontakt_danke_{tag.replace(' ', '_')}")
    page.reload()
    rep.check(
        page.locator(f"{anchor} [role=status]").count() == 0,
        f"{tag}: итог одноразовый (после перезагрузки нет)",
    )
    # главная: формы нет
    page.goto(f"{sl.BASE_URL}/")
    sl.settle(page, js, rep)
    rep.check(
        page.locator("[data-callback]").count() == 0, f"{tag}: на главной формы «Rückruf» нет"
    )


def cabinet(rep, page, out_dir, tag, js, ref) -> None:
    option = f"button[name=type][value={KEY}]"
    page.goto(f"{sl.BASE_URL}{AUFBAU}?seite=contact")
    sl.settle(page, js, rep)
    rep.check(
        page.locator(option).count() >= 1, f"{tag}: «+ Block» на «Kontakt» предлагает «Rückruf»"
    )
    rep.check(sl.overflow(page) <= 0, f"{tag}: «Seitenaufbau» без горизонтального скролла")
    page.goto(f"{sl.BASE_URL}{AUFBAU}?seite=home")
    sl.settle(page, js, rep)
    rep.check(
        page.locator(option).count() == 0, f"{tag}: «+ Block» на главной «Rückruf» не предлагает"
    )
    page.goto(f"{sl.BASE_URL}{AUFBAU}?seite=contact&block={ref}")
    sl.settle(page, js, rep)
    felder = page.locator("[href*='tab=felder'], #schema-tab-felder, [data-tab=felder]").count()
    rep.check(felder == 0, f"{tag}: у окна блока нет вкладки «Felder» ({felder})")
    rep.check(sl.overflow(page) <= 0, f"{tag}: окно блока без горизонтального скролла")
    rep.check(not page.js_errors, f"{tag}: нет ошибок JS ({page.js_errors})")
    sl.shot(page, out_dir, f"window_{tag.replace(' ', '_')}")
    page.goto(f"{sl.BASE_URL}{AUFBAU}?seite=anfrage")
    sl.settle(page, js, rep)
    row = page.locator("[href*='block=rr-anfrage']").count()
    rep.check(row >= 1, f"{tag}: схема «Anfrage» показывает строку «Rückruf» по умолчанию ({row})")
    sl.shot(page, out_dir, f"aufbau_anfrage_{tag.replace(' ', '_')}")


def module_off(rep, browser, ref) -> None:
    """Модуль заявок выключен: блока нет ни на странице, ни в «+ Block» (и снова включить)."""
    tag = "jobs off 1440 de nojs"
    print(f"— {tag}")
    rep.check("JOBS False" in shell(MODULE.format(on=False)), f"{tag}: модуль выключен")
    try:
        page = sl.open_page(browser, 1440, 900, js=False, lang="de")
        page.goto(f"{sl.BASE_URL}/nachricht/")
        rep.check(page.locator("[data-callback]").count() == 0, f"{tag}: на «Kontakt» блока нет")
        rep.check(
            page.locator("input[name=csrfmiddlewaretoken][form], [action*='rueckruf']").count()
            == 0,
            f"{tag}: формы на приёмник нет",
        )
        if rep.check(sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), f"{tag}: вход"):
            page.goto(f"{sl.BASE_URL}{AUFBAU}?seite=contact")
            option = page.locator(f"button[name=type][value={KEY}]").count()
            rep.check(option == 0, f"{tag}: «+ Block» блок не предлагает ({option})")
        page.context.close()
    finally:
        rep.check("JOBS True" in shell(MODULE.format(on=True)), f"{tag}: модуль включён обратно")


def run(out_dir: str, ref: str) -> None:
    rep = sl.Report()
    phones: dict[str, int] = {}
    with sl.launch() as browser:
        for w, h, lang, js in sl.matrix():
            tag = f"{w} {lang} {'js' if js else 'nojs'}"
            print(f"— {tag}")
            shell(RESET)
            page = sl.open_page(browser, w, h, js=js, lang=lang)
            storefront(rep, page, out_dir, tag, js, ref, phones)
            if rep.check(sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), f"{tag}: вход"):
                cabinet(rep, page, out_dir, tag, js, ref)
            page.context.close()
        module_off(rep, browser, ref)
    for line in shell(LEADS.format(phones=sorted(phones))).splitlines():
        if line.startswith("LEADS"):
            count = int(line.rsplit(" ", 1)[1])
            rep.check(
                count == 1, f"лидов на телефон {line.split(' ', 1)[1].rsplit(' ', 1)[0]}: {count}"
            )
    rep.finish("21c2")


if __name__ == "__main__":
    if "--setup" in sys.argv:
        out = shell(SETUP)
        print(next(line for line in out.splitlines() if line.startswith("REF")))
        sys.exit(0)
    run(sys.argv[1], sys.argv[sys.argv.index(REF_ARG) + 1] if REF_ARG in sys.argv else "")

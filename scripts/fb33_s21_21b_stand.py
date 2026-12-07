"""FB-33 стопка 21, срез 21b: стенд блока «Visitenkarte» (1440 и 390, de и ru, с JS и без).

Окно блока (строка «Inhalt» со ссылкой на настройки, виды семьи «Kontakt»), страница «Über uns»
с карточкой и без неё (нет адреса и телефона — блок на витрине не рисуется); главная с блоком —
обёртка как у соседних C-блоков (ревью среза: рамка ≤ 48rem, поля ≥ 16px на 1440 и 390).

    uv run python scripts/text_pages_stand.py --setup        # один раз (тенант ptx)
    uv run python scripts/fb33_s21_21b_stand.py --setup      # блок на «Über uns» и на главной
    python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb33_s21_21b_stand.py <папка>
Сервер на другом порту — `STAND_URL=http://ptx.siteadaptor.de:<порт>`. Итог: «N ✓, 0 ✗».
Chromium — /opt/pw-browsers/chromium (playwright install не запускать). Не входит в CI.
"""

import subprocess
import sys

import standlib as sl

REF_ARG = "--ref"
ABOUT = "/ueber-uns/"
ADDRESS = "Klingenstraße 12\n42651 Solingen"
PHONE = "0212 123 45 67"

SETUP = f"""
from apps.core import site_schema
from apps.tenants.models import Tenant
t = Tenant.objects.get(schema_name="ptx")
t.address, t.contact_phone, t.owner_phone = {ADDRESS!r}, {PHONE!r}, ""
t.save(update_fields=["address", "contact_phone", "owner_phone"])
about = [b for b in (t.site_config.get("page_blocks") or {{}}).get("info", [])
         if b.get("key") == "visitenkarte"]
ref = about[0]["id"] if about else site_schema.apply(t, "text", "add", block_type="visitenkarte")
print("REF", ref)
t.refresh_from_db()
home = [b for b in (t.site_config.get("sections") or []) if b.get("key") == "visitenkarte"]
if not home:
    site_schema.apply(t, "home", "add", block_type="visitenkarte")
"""

#: ревью среза: рамка карточки на главной — в контейнере ширины соседних C-блоков
MAX_CARD = 768  # max-w-3xl = 48rem
MIN_GAP = 16  # px-4

#: «пусто» / «заполнено»: без адреса и телефона блок на витрине не рисуется
CARD = """
from apps.tenants.models import Tenant
t = Tenant.objects.get(schema_name="ptx")
if {on}:
    t.address, t.contact_phone = {address!r}, {phone!r}
else:
    t.address, t.contact_phone = "", ""
t.owner_phone = ""
t.save(update_fields=["address", "contact_phone", "owner_phone"])
print("OK")
"""


def shell(code: str) -> str:
    return subprocess.run(
        [sys.executable, "manage.py", "shell", "--settings=config.settings.stand", "-c", code],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def set_card(on: bool) -> None:
    shell(CARD.format(on=on, address=ADDRESS, phone=PHONE))


def run(out_dir: str, ref: str) -> None:
    rep = sl.Report()
    window = f"{sl.BASE_URL}/dashboard/site/aufbau/?seite=text&block={ref}"
    with sl.launch() as browser:
        for state in ("filled", "empty"):
            set_card(state == "filled")
            for w, h, lang, js in sl.matrix():
                tag = f"{state} {w} {lang} {'js' if js else 'nojs'}"
                print(f"— {tag}")
                page = sl.open_page(browser, w, h, js=js, lang=lang)
                if not rep.check(
                    sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), f"{tag}: вход"
                ):
                    page.context.close()
                    continue
                page.goto(window)
                sl.settle(page, js, rep)
                rep.check(
                    page.locator("[data-inhalt-summary]").count() == 1, f"{tag}: строка «Inhalt»"
                )
                link = page.locator("[data-inhalt-link]")
                rep.check(
                    link.count() == 1 and "/settings/" in (link.first.get_attribute("href") or ""),
                    f"{tag}: ссылка на настройки бизнеса",
                )
                note = page.locator("[data-inhalt-summary]").inner_text()
                warned = "Adresse oder Telefon fehlt" in note or "Нет адреса или телефона" in note
                rep.check(
                    warned == (state == "empty"),
                    f"{tag}: предупреждение «Adresse oder Telefon fehlt» — {'есть' if warned else 'нет'}",
                )
                rep.check(sl.overflow(page) <= 0, f"{tag}: окно без горизонтального скролла")
                rep.check(not page.js_errors, f"{tag}: нет ошибок JS ({page.js_errors})")
                sl.shot(page, out_dir, f"window_{state}_{w}_{lang}_{'js' if js else 'nojs'}")
                page.goto(f"{window}&tab=wie")
                views = page.locator("form[data-schema-switch] button[name=value]")
                got = sorted(views.evaluate_all("bs => bs.map(b => b.value)"))
                rep.check(
                    got == ["contact_card", "visitenkarte"],
                    f"{tag}: виды семьи «Kontakt» — Karte и Visitenkarte ({got})",
                )
                page.goto(f"{sl.BASE_URL}{ABOUT}")
                sl.settle(page, js, rep)
                cards = page.locator("[data-business-card]").count()
                rep.check(
                    cards == (1 if state == "filled" else 0),
                    f"{tag}: «Über uns» — карточек {cards}",
                )
                rep.check(sl.overflow(page) <= 0, f"{tag}: витрина без горизонтального скролла")
                sl.shot(
                    page, out_dir, f"shop_{state}_{w}_{lang}_{'js' if js else 'nojs'}", full=True
                )
                if state == "filled":
                    page.goto(f"{sl.BASE_URL}/")
                    sl.settle(page, js, rep)
                    card = page.locator("[data-business-card]")
                    box = card.first.bounding_box() if card.count() == 1 else None
                    rep.check(box is not None, f"{tag}: главная — карточка {card.count()}")
                    if box:
                        right = w - box["x"] - box["width"]
                        rep.check(
                            box["width"] <= MAX_CARD and box["x"] >= MIN_GAP and right >= MIN_GAP,
                            f"{tag}: главная — рамка {box['width']:.0f}px, поля "
                            f"{box['x']:.0f}/{right:.0f}px",
                        )
                    rep.check(sl.overflow(page) <= 0, f"{tag}: главная без горизонтального скролла")
                    sl.shot(page, out_dir, f"home_{w}_{lang}_{'js' if js else 'nojs'}", full=True)
                page.context.close()
        set_card(True)
    rep.finish("21b")


if __name__ == "__main__":
    if "--setup" in sys.argv:
        out = shell(SETUP)
        print(next(line for line in out.splitlines() if line.startswith("REF")))
        sys.exit(0)
    run(sys.argv[1], sys.argv[sys.argv.index(REF_ARG) + 1] if REF_ARG in sys.argv else "")

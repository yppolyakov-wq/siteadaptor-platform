"""PT-5.1: стенд экрана «Aktionstypen» (`/promotions/typen/`) — плитки «Wie im Design (X)» ·
«Standard» · формы, строка «Wie im Design: X · im Design ändern →», подсказка под «Save»
(план `docs/pt-5.1-aktionstypen-plan-2026-12-13.md`, вариант B). 1440/390 × de/ru × JS/без JS.

Три типа: «PT51 Std» (`card: standard`), «PT51 Erbt» (без своей формы, Design = Coupon),
«PT51 Ring» (своя форма). С JS — клик по «Standard» отмечает плитку, скрытое поле = `standard`.

Запуск:
    uv run python scripts/text_pages_stand.py --setup          # один раз (тенант ptx)
    uv run python scripts/pt51_aktionstypen_stand.py --setup   # акции и настройки типов
    python manage.py runserver 0.0.0.0:8000 --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/pt51_aktionstypen_stand.py <папка>
Итог: «N ✓, 0 ✗».
"""

import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

SLUG = "ptx"

SETUP = f"""
from django_tenants.utils import schema_context
from apps.tenants.models import Tenant
from apps.promotions.models import Promotion
tenant = Tenant.objects.get(schema_name={SLUG!r})
with schema_context({SLUG!r}):
    Promotion.objects.filter(group__startswith="PT51 ").delete()
    for g in ("PT51 Std", "PT51 Erbt", "PT51 Ring"):
        Promotion.objects.create(title={{"de": g + " Aktion"}}, status="active",
            promo_type="discount", discount_percent=10, group=g)
cfg = dict(tenant.site_config or {{}})
groups = {{k: v for k, v in (cfg.get("promo_groups") or {{}}).items() if not k.startswith("PT51 ")}}
groups["PT51 Std"] = {{"card": "standard"}}
groups["PT51 Ring"] = {{"card": "ring"}}
cfg["promo_groups"] = groups
cfg["site_defaults"] = {{**(cfg.get("site_defaults") or {{}}), "promo_card": "coupon"}}
tenant.site_config = cfg
tenant.save(update_fields=["site_config"])
print("PT51 READY")
"""

if len(sys.argv) > 1 and sys.argv[1] == "--setup":
    out = subprocess.run(
        [sys.executable, "manage.py", "shell", "--settings=config.settings.stand", "-c", SETUP],
        capture_output=True,
        text=True,
        check=False,
    )
    print((out.stdout + out.stderr)[-1500:])
    sys.exit(0 if "PT51 READY" in out.stdout else 1)

import standlib  # noqa: E402 — после --setup (там Playwright не нужен)

OUT = sys.argv[1] if len(sys.argv) > 1 else "/tmp/pt51-stand"
PATH = "/promotions/typen/"

TEXT = {
    "de": {
        "inherit": "Wie im Design (Coupon)",
        "standard": "Standard",
        "line": "Wie im Design: Coupon",
        "link": "im Design ändern",
        "sum_std": "Kartenform: Standard",
        "sum_inh": "Kartenform: Wie im Design (Coupon)",
        "hint": "Leer = wie im Design (Kartenform) bzw. wie auf der Aktionsseite (Raster).",
    },
    "ru": {
        "inherit": "Как в дизайне (Купон)",
        "standard": "Стандартный",
        "line": "Как в дизайне: Купон",
        "link": "изменить в дизайне",
        "sum_std": "Форма карточки: Стандартный",
        "sum_inh": "Форма карточки: Как в дизайне (Купон)",
        "hint": "Пусто = как в дизайне (форма карточки) или как на странице акций (сетка).",
    },
}


def card(page, key):
    return page.locator(f'details[data-promo-type="{key}"]')


def tile(page, key, cf):
    return card(page, key).locator(f'[data-cf-key="{cf}"]')


def norm(s):
    return " ".join((s or "").split())


def run():
    rep = standlib.Report()
    with standlib.launch() as browser:
        for w, h, lang, js in standlib.matrix():
            tag = f"{w}/{lang}/{'js' if js else 'nojs'}"
            t = TEXT[lang]
            page = standlib.open_page(browser, w, h, js=js, lang=lang)
            if not standlib.login(page, standlib.BASE_URL, standlib.EMAIL, standlib.PASSWORD):
                rep.check(False, f"{tag}: вход владельца")
                page.context.close()
                continue
            page.goto(standlib.BASE_URL + PATH)
            standlib.settle(page, js, rep)
            # раскрыть типы (без JS <details> открывается кликом по summary — это не скрипт)
            for key in ("PT51 Std", "PT51 Erbt", "PT51 Ring"):
                if card(page, key).get_attribute("open") is None:
                    card(page, key).locator("summary").click()
            std, erbt, ring = "PT51 Std", "PT51 Erbt", "PT51 Ring"
            rep.check(
                tile(page, std, "standard").get_attribute("aria-pressed") == "true",
                f"{tag}: тип standard — отмечена «Standard»",
            )
            rep.check(
                tile(page, erbt, "").get_attribute("aria-pressed") == "true"
                and norm(tile(page, erbt, "").inner_text()) == t["inherit"],
                f"{tag}: тип без формы — «{t['inherit']}» отмечена",
            )
            rep.check(
                tile(page, ring, "ring").get_attribute("aria-pressed") == "true",
                f"{tag}: тип со своей формой — отмечена своя",
            )
            rep.check(
                norm(tile(page, std, "standard").inner_text()) == t["standard"],
                f"{tag}: подпись «{t['standard']}» только у ключа standard",
            )
            summ = norm(card(page, std).locator("[data-type-summary]").inner_text())
            rep.check(t["sum_std"] in summ, f"{tag}: сводка standard ({summ})")
            summ = norm(card(page, erbt).locator("[data-type-summary]").inner_text())
            rep.check(t["sum_inh"] in summ, f"{tag}: сводка наследования ({summ})")
            line = card(page, erbt).locator("[data-type-card-inherit]")
            rep.check(
                t["line"] in norm(line.inner_text()) and t["link"] in norm(line.inner_text()),
                f"{tag}: строка наследования ({norm(line.inner_text())})",
            )
            href = line.locator("a").get_attribute("href") or ""
            rep.check("tab=karten#dd-promo_card_form" in href, f"{tag}: ссылка в Design ({href})")
            hint = norm(page.locator("form[action$='/typen/speichern/']").inner_text())
            rep.check(t["hint"] in hint, f"{tag}: подсказка под Save")
            rep.check(standlib.overflow(page) <= 0, f"{tag}: без горизонтального скролла")
            standlib.a11y_check(rep, page, tag, scope=f'details[data-promo-type="{erbt}"]')
            if js:
                tile(page, erbt, "standard").click()
                hidden = card(page, erbt).locator("input[type=hidden]").input_value()
                rep.check(
                    hidden == "standard"
                    and tile(page, erbt, "standard").get_attribute("aria-pressed") == "true"
                    and tile(page, erbt, "").get_attribute("aria-pressed") == "false",
                    f"{tag}: клик по «Standard» — значение standard",
                )
            card(page, erbt).scroll_into_view_if_needed()
            standlib.shot(page, OUT, f"pt51-{w}-{lang}-{'js' if js else 'nojs'}", full=True)
            rep.check(not page.js_errors, f"{tag}: ошибок JS нет ({page.js_errors[:2]})")
            page.context.close()
    rep.finish("PT-5.1 Aktionstypen")


if __name__ == "__main__":
    run()

"""FB-33 стопка 23, срез 23h: часть «Zeigen auf» окна блока (ответ владельца №1).

Окно своего блока главной `?seite=home&block=s23h1&tab=wie`: под «Platz» — `<fieldset>` с тремя
флажками устройств и своей кнопкой «Übernehmen» (`op=hidden_on`, обычная отправка). Проверяем:
- со скриптами POST несёт `op=hidden_on` (форма вне `FORMS` aufbau.js — иначе `apply()` подменил бы
  операцию на `update`); без JS — то же;
- после «Übernehmen» и после отказа фокус на `#schema-tab-geraete` (не на body), итог «Übernommen.»
  в `role="status"`, отказ «последний флажок» — в `role="alert"` внутри части, флажки — сохранённое;
- флажки-подписи ≥ 44 px, на 390 — одна колонка; a11y окна; без горизонтальной прокрутки;
- ревью 23h M1: со скриптами смена «Darstellung» (радио формы полей, окно секции `faq`) подменяет
  панель целиком — неприменённый снятый флажок «Zeigen auf» переживает подмену.

Обход: 390/768/1440 × de/ru и uk на 390 × без JS/с JS; скриншоты.

Запуск (своя стенд-БД, тенант `ptx`):
    createdb platform_s23h; DB_NAME=platform_s23h python manage.py migrate_schemas --shared
    DB_NAME=platform_s23h uv run python scripts/text_pages_stand.py --setup
    DB_NAME=platform_s23h uv run python scripts/fb33_s23h_geraete_stand.py --setup  # блок s23h1
    DB_NAME=platform_s23h DB_CONN_MAX_AGE=0 python manage.py runserver 0.0.0.0:8000 \\
        --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb33_s23h_geraete_stand.py <папка>
Итог: «N ✓, M ✗»; правки живут только в черновике сессии (каждый проход — новый вход).
"""

from __future__ import annotations

import subprocess
import sys

#: свой текстовый блок главной `s23h1` (у него «Platz» и «Zeigen auf»)
SETUP = """
from apps.tenants.models import Tenant
t = Tenant.objects.get(schema_name="ptx")
cfg = dict(t.site_config or {})
secs = [s for s in (cfg.get("sections") or []) if s.get("id") != "s23h1"]
secs.append({"key": "text", "id": "s23h1", "enabled": True,
             "data": {"title": "Stand 23h", "body": "Zeigen auf"}})
if not any(s.get("key") == "faq" for s in secs):  # ревью 23h M1: радио «Darstellung»
    secs.append({"key": "faq", "enabled": True})
cfg["sections"] = secs
t.site_config = cfg
t.save(update_fields=["site_config"])
print("READY")
"""

PANEL = "[data-schema-panel]"
PART = '[data-window-part="geraete"]'
SIZES = ((390, 844), (768, 1024), (1440, 900))


def _setup() -> None:
    out = subprocess.run(
        [sys.executable, "manage.py", "shell", "--settings=config.settings.stand", "-c", SETUP],
        capture_output=True,
        text=True,
        check=False,
    )
    print((out.stdout + out.stderr)[-400:])
    sys.exit(0 if "READY" in out.stdout else 1)


def _window(sl, page, js):
    page.goto(f"{sl.BASE_URL}/dashboard/site/aufbau/?seite=home&block=s23h1&tab=wie")
    sl.settle(page, js)
    page.wait_for_selector(f"{PANEL} {PART} [data-schema-geraete]", state="attached", timeout=15000)


def _boxes(page) -> dict:
    return page.eval_on_selector_all(
        f'{PANEL} {PART} input[name="zeigen"]',
        "els => Object.fromEntries(els.map(e => [e.value, e.checked]))",
    )


def _label_boxes(page) -> list:
    return page.eval_on_selector_all(
        f"{PANEL} {PART} label[data-schema-geraet]",
        "els => els.map(e => { const r = e.getBoundingClientRect();"
        " return [Math.round(r.left), Math.round(r.top), Math.round(r.height)]; })",
    )


def _submit(sl, page, js, rep, tag):
    """«Übernehmen» части; со скриптами — смотрим тело POST."""
    button = page.locator(f"{PANEL} {PART} [data-schema-geraete-apply]")
    if js:
        with page.expect_request(lambda r: r.method == "POST") as req:
            button.click()
        body = req.value.post_data or ""
        rep.check("op=hidden_on" in body, f"{tag}: POST несёт op=hidden_on ({body[:80]})")
        rep.check("op=update" not in body, f"{tag}: POST без op=update")
    else:
        button.click()
    page.wait_for_load_state("load")
    sl.settle(page, js)
    page.wait_for_selector(f"{PANEL} {PART}", state="attached", timeout=15000)


def _kept_on_swap(sl, page, rep, tag):
    """Ревью 23h M1: снятый, но не применённый флажок переживает подмену панели (радио
    «Darstellung» окна секции `faq` — `apply()` с `whole`)."""
    page.goto(f"{sl.BASE_URL}/dashboard/site/aufbau/?seite=home&block=faq&tab=wie")
    sl.settle(page, True)
    page.wait_for_selector(f"{PANEL} {PART} [data-schema-geraete]", state="attached", timeout=15000)
    page.locator(f'{PANEL} {PART} label[data-schema-geraet="tablet"]').click()
    old = page.query_selector(f"{PANEL} {PART} [data-schema-geraete]")
    page.locator(f'{PANEL} label:has(input[name="f_style"]:not(:checked))').first.click()
    try:
        page.wait_for_function("el => !el.isConnected", arg=old, timeout=15000)
        swapped = True
    except Exception:  # noqa: BLE001 — стенд: нет подмены — это ✗ ниже, не падение
        swapped = False
    rep.check(swapped, f"{tag}: «Darstellung» подменила панель")
    page.wait_for_selector(f"{PANEL} {PART} [data-schema-geraete]", state="attached", timeout=15000)
    rep.check(
        _boxes(page) == {"mobile": True, "tablet": False, "desktop": True},
        f"{tag}: снятый флажок пережил подмену панели ({_boxes(page)})",
        code="m1-geraete-kept",
    )


def _focus_on_part(page) -> str:
    return page.evaluate("document.activeElement && document.activeElement.id || ''")


def main() -> None:  # noqa: PLR0915 — один линейный сценарий стенда
    if "--setup" in sys.argv:
        _setup()
    import standlib as sl

    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/fb33_s23h_geraete_shots"
    rep = sl.Report()
    runs = list(sl.matrix(sizes=SIZES)) + [(390, 844, "uk", js) for js in sl.JS_MODES]
    with sl.launch() as browser:
        for w, h, lang, js in runs:
            mode = "js" if js else "nojs"
            tag = f"{w} {lang} {mode}"
            page = sl.open_page(browser, w, h, js=js, lang=lang)
            if not rep.check(sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), f"{tag}: вход"):
                page.context.close()
                continue
            _window(sl, page, js)
            scope = "dialog.ui-bwin" if js else PANEL
            rep.check(sl.overflow(page) <= 0, f"{tag}: без гор. скролла", code="overflow")
            sl.a11y_check(rep, page, f"{tag} wie", scope=scope, minimum=44)
            labels = _label_boxes(page)
            rep.check(
                len(labels) == 3 and all(hh >= 44 for _x, _y, hh in labels),
                f"{tag}: три подписи-флажка ≥ 44 px ({labels})",
                code="a11y-target",
            )
            if w < 640:
                lefts = {x for x, _y, _hh in labels}
                rep.check(len(lefts) == 1, f"{tag}: на телефоне одна колонка ({labels})")
            rep.check(
                _boxes(page) == {"mobile": True, "tablet": True, "desktop": True},
                f"{tag}: все флажки отмечены (ничего не скрыто)",
            )
            page.locator(f'{PANEL} {PART} label[data-schema-geraet="tablet"]').click()
            sl.shot(page, out, f"geraete_{w}_{lang}_{mode}")
            _submit(sl, page, js, rep, tag)
            sl.focus_kept(rep, page, f"{tag} после «Übernehmen»")
            rep.check(
                _focus_on_part(page) == "schema-tab-geraete",
                f"{tag}: фокус на «Zeigen auf» ({_focus_on_part(page)})",
                code="a11y-focus",
            )
            rep.check(
                _boxes(page) == {"mobile": True, "tablet": False, "desktop": True},
                f"{tag}: Tablet снят и сохранён в черновике ({_boxes(page)})",
            )
            said = page.locator(f"{PANEL} {PART} [data-schema-geraete-said]").inner_text()
            rep.check(bool(said.strip()), f"{tag}: итог в role=status части ({said!r})")
            # последний флажок: снимаем оба оставшихся — отказ внутри части
            for d in ("mobile", "desktop"):
                page.locator(f'{PANEL} {PART} label[data-schema-geraet="{d}"]').click()
            _submit(sl, page, js, rep, f"{tag} пусто")
            sl.focus_kept(rep, page, f"{tag} после отказа")
            alert = page.locator(f"{PANEL} {PART} [data-schema-geraete-error]")
            rep.check(alert.count() == 1, f"{tag}: отказ в role=alert внутри части")
            rep.check(
                _boxes(page) == {"mobile": True, "tablet": False, "desktop": True},
                f"{tag}: после отказа флажки — сохранённое ({_boxes(page)})",
            )
            rep.check(sl.overflow(page) <= 0, f"{tag}: отказ без гор. скролла", code="overflow")
            sl.shot(page, out, f"geraete_refused_{w}_{lang}_{mode}")
            if js:
                _kept_on_swap(sl, page, rep, tag)
            rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})")
            page.context.close()
    rep.finish("fb33_s23h_geraete_stand")


if __name__ == "__main__":
    main()

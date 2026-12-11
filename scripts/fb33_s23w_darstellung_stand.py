"""FB-33 стопка 23, срез 23w: одна форма «Darstellung» на вкладке «Wie anordnen» (решение №2).

Окно своего блока «Liste» главной `?seite=home&block=s23w1&tab=wie`: в форме `#bw-form-listview` две
группы `<fieldset>/<legend>` — «Ansicht» (вид списка) и «Karte» (плитки «Wie im Design (X)»,
«Standard», формы); одна кнопка «Übernehmen». Проверяем:
- одна отправка без JS сохраняет обе оси (вывод и карточку «Standard»); со скриптами каждая плитка
  применяется сама, обе оси переживают перезагрузку;
- фокус после сохранения не на body (`standlib.focus_kept`);
- плитки и кнопки формы ≥ 44 px; a11y окна; без горизонтальной прокрутки (390 ru);
- старая ссылка `?tab=karte` открывает «Wie anordnen»;
- на «Wie anordnen» нет `data-window-hint`.

Обход: 1440/390 × de/ru × без JS/с JS; скриншоты.

Запуск (своя стенд-БД, тенант `ptx`):
    createdb platform_s23w; DB_NAME=platform_s23w python manage.py migrate_schemas --shared
    DB_NAME=platform_s23w uv run python scripts/text_pages_stand.py --setup
    DB_NAME=platform_s23w uv run python scripts/fb33_s23w_darstellung_stand.py --setup  # блок s23w1
    DB_NAME=platform_s23w DB_CONN_MAX_AGE=0 python manage.py runserver 0.0.0.0:8000 \\
        --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb33_s23w_darstellung_stand.py <папка>
Итог: «N ✓, M ✗»; правки живут только в черновике сессии (каждый проход — новый вход).
"""

from __future__ import annotations

import subprocess
import sys

#: свой блок «Liste» главной `s23w1` (товары: у него и вид, и карточка)
SETUP = """
from apps.tenants.models import Tenant
t = Tenant.objects.get(schema_name="ptx")
cfg = dict(t.site_config or {})
secs = [s for s in (cfg.get("sections") or []) if s.get("id") != "s23w1"]
secs.append({"key": "list", "id": "s23w1", "enabled": True, "data": {"source": "products"}})
cfg["sections"] = secs
t.site_config = cfg
t.save(update_fields=["site_config"])
print("READY")
"""

PANEL = "[data-schema-panel]"
FORM = "#bw-form-listview"
URL = "/dashboard/site/aufbau/?seite=home&block=s23w1&tab="


def _setup() -> None:
    out = subprocess.run(
        [sys.executable, "manage.py", "shell", "--settings=config.settings.stand", "-c", SETUP],
        capture_output=True,
        text=True,
        check=False,
    )
    print((out.stdout + out.stderr)[-400:])
    sys.exit(0 if "READY" in out.stdout else 1)


def _window(sl, page, js, tab="wie"):
    page.goto(sl.BASE_URL + URL + tab)
    sl.settle(page, js)
    page.wait_for_selector(f"{PANEL} {FORM}", state="attached", timeout=15000)


def _checked(page, name) -> str:
    return page.evaluate(
        "n => { const e = document.querySelector("
        "`[data-schema-panel] #bw-form-listview input[name=${n}]:checked`); return e ? e.value : null; }",
        name,
    )


def _heights(page) -> list:
    return page.eval_on_selector_all(
        f"{PANEL} {FORM} label:has(input[type=radio]), {PANEL} {FORM} button",
        "els => els.filter(e => e.offsetParent).map(e => Math.round(e.getBoundingClientRect().height))",
    )


def _pick(sl, page, js, name, value):
    """Плитка радио формы «Darstellung»; со скриптами — ждём подмену панели после правки."""
    label = page.locator(f'{PANEL} {FORM} label:has(input[name="{name}"][value="{value}"])')
    if not js:
        label.click()
        return
    old = page.query_selector(f"{PANEL} {FORM}")
    label.click()
    try:
        page.wait_for_function("el => !el.isConnected", arg=old, timeout=15000)
    except Exception:  # noqa: BLE001 — стенд: нет подмены — увидим по значению ниже
        pass
    page.wait_for_selector(f"{PANEL} {FORM}", state="attached", timeout=15000)
    sl.settle(page, js)


def main() -> None:  # noqa: PLR0915 — один линейный сценарий стенда
    if "--setup" in sys.argv:
        _setup()
    import standlib as sl

    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/fb33_s23w_shots"
    rep = sl.Report()
    with sl.launch() as browser:
        for w, h, lang, js in sl.matrix():
            mode = "js" if js else "nojs"
            tag = f"{w} {lang} {mode}"
            page = sl.open_page(browser, w, h, js=js, lang=lang)
            if not rep.check(sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), f"{tag}: вход"):
                page.context.close()
                continue
            _window(sl, page, js)
            scope = "dialog.ui-bwin" if js else PANEL
            forms = page.locator(f'{PANEL} [data-window-tab="wie"] {FORM}').count()
            rep.check(forms == 1, f"{tag}: одна форма «Darstellung» на «wie» ({forms})")
            legends = page.locator(f"{PANEL} {FORM} legend").count()
            rep.check(legends == 2, f"{tag}: ровно две legend ({legends})")
            hint = page.locator(f'{PANEL} [data-window-tab="wie"] [data-window-hint]').count()
            rep.check(hint == 0, f"{tag}: на «wie» нет data-window-hint")
            rep.check(sl.overflow(page) <= 0, f"{tag}: без гор. скролла", code="overflow")
            sl.a11y_check(rep, page, f"{tag} wie", scope=scope, minimum=44)
            tall = _heights(page)
            rep.check(
                bool(tall) and min(tall) >= 44, f"{tag}: цели формы ≥ 44 px ({min(tall or [0])})"
            )
            sl.shot(page, out, f"darstellung_{w}_{lang}_{mode}")
            # обе оси одной формой: вывод «Slider» и карточка «Standard»
            _pick(sl, page, js, "f_out", "slider")
            _pick(sl, page, js, "f_card", "standard")
            if not js:
                page.locator(f'{PANEL} {FORM} button[value="update"]').click()
                page.wait_for_load_state("load")
                sl.settle(page, js)
                page.wait_for_selector(f"{PANEL} {FORM}", state="attached", timeout=15000)
            sl.focus_kept(rep, page, f"{tag} после сохранения")
            _window(sl, page, js)
            got = (_checked(page, "f_out"), _checked(page, "f_card"))
            rep.check(got == ("slider", "standard"), f"{tag}: обе оси сохранены ({got})")
            rep.check(sl.overflow(page) <= 0, f"{tag}: после сохранения без гор. скролла")
            sl.shot(page, out, f"darstellung_saved_{w}_{lang}_{mode}")
            # старая ссылка на вкладку «Karte»
            _window(sl, page, js, tab="karte")
            shown = page.locator(f'{PANEL} [data-window-tab="wie"]:not([hidden])').count()
            rep.check(shown == 1, f"{tag}: ?tab=karte открывает «wie»")
            rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})")
            page.context.close()
    rep.finish("fb33_s23w_darstellung_stand")


if __name__ == "__main__":
    main()

"""FB-33 стопка 23, срез 23u (S15-usp-wie, ловушка Л47): окно полосы доверия `usp_bar`.

Пункт roadmap S15-usp-wie: «у `usp_bar` „Wie anordnen“ по-прежнему ссылками, без JS набранное
теряется». Стенд сначала повторяет дефект (план стопки 23 §5a: «сначала стенд»): на вкладке «Texte»
набираем новый пункт полосы и, не нажимая «Übernehmen», уходим кнопкой вкладки «Wie anordnen»;
затем открываем «Texte» заново и ищем набранное. Кнопки вкладок — `<a>` (ссылки) или
`<button form=…>` (применяют форму) — пишем наблюдением.

Обход: 1440/390 × de/ru × без JS/с JS; на каждой открытой вкладке — `a11y_check` (окно, 44 px),
без горизонтальной прокрутки, без ошибок JS; скриншоты.

Запуск (своя стенд-БД, тенант `ptx`):
    createdb platform_s23u; DB_NAME=platform_s23u python manage.py migrate_schemas --shared
    DB_NAME=platform_s23u uv run python scripts/text_pages_stand.py --setup     # → READY
    DB_NAME=platform_s23u uv run python scripts/fb33_s23_usp_stand.py --setup  # полоса включена
    DB_NAME=platform_s23u DB_CONN_MAX_AGE=0 python manage.py runserver 0.0.0.0:8000 \\
        --settings=config.settings.stand --noreload
    uv run --no-project --with playwright python scripts/fb33_s23_usp_stand.py <папка>
Итог: «N ✓, M ✗»; правки живут только в черновике сессии (каждый проход — новый вход).
"""

from __future__ import annotations

import subprocess
import sys

#: полоса доверия включена, один пункт (`text_pages_stand.py --setup` её не включает)
SETUP = """
from apps.tenants.models import Tenant
t = Tenant.objects.get(schema_name="ptx")
cfg = dict(t.site_config or {})
secs = [s for s in (cfg.get("sections") or []) if s.get("key") != "usp_bar"]
cfg["sections"] = [{"key": "hero"}, {"key": "usp_bar", "enabled": True}] + [
    s for s in secs if s.get("key") != "hero"]
cfg["usp_bar"] = [{"icon": "check", "label": "Versand", "text": ""}]
t.site_config = cfg
t.save(update_fields=["site_config"])
print("READY")
"""

TYPED = "Stand 23u"
PANEL = "[data-schema-panel]"


def _setup() -> None:
    out = subprocess.run(
        [sys.executable, "manage.py", "shell", "--settings=config.settings.stand", "-c", SETUP],
        capture_output=True,
        text=True,
        check=False,
    )
    print((out.stdout + out.stderr)[-400:])
    sys.exit(0 if "READY" in out.stdout else 1)


def _window(sl, page, js, tab):
    page.goto(f"{sl.BASE_URL}/dashboard/site/aufbau/?seite=home&block=usp_bar&tab={tab}")
    sl.settle(page, js)
    page.wait_for_selector(f'{PANEL} [data-window-tab="{tab}"]', state="attached", timeout=15000)


def _tab_kinds(page) -> list[str]:
    return page.eval_on_selector_all(
        f"{PANEL} [data-window-tab-link]",
        "els => els.map(e => e.getAttribute('data-window-tab-link') + ':' + e.tagName.toLowerCase())",
    )


def _typed_kept(page) -> bool:
    return page.eval_on_selector_all(
        f'{PANEL} input[name^="f_usp_"][name$="_label"]',
        "(els, t) => els.some(e => e.value === t)",
        TYPED,
    )


def main() -> None:  # noqa: PLR0915 — один линейный сценарий стенда
    if "--setup" in sys.argv:
        _setup()
    import standlib as sl

    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/fb33_s23_usp_shots"
    rep = sl.Report()
    with sl.launch() as browser:
        for w, h, lang, js in sl.matrix():
            mode = "js" if js else "nojs"
            tag = f"{w} {lang} {mode}"
            page = sl.open_page(browser, w, h, js=js, lang=lang)
            if not rep.check(sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), f"{tag}: вход"):
                page.context.close()
                continue
            _window(sl, page, js, "texte")
            scope = "dialog.ui-bwin" if js else PANEL
            rep.check(sl.overflow(page) <= 0, f"{tag}: texte без гор. скролла", code="overflow")
            sl.a11y_check(rep, page, f"{tag} texte", scope=scope, minimum=44)
            rep.note(f"{tag}: вкладки на «Texte» — {_tab_kinds(page)}")
            n = page.locator(f"{PANEL} [data-schema-usp-item]").count()
            new = page.locator(f"{PANEL} [data-schema-usp-new]")
            if new.get_attribute("open") is None:
                new.locator("summary").click()
            field = page.locator(f'{PANEL} input[name="f_usp_{n}_label"]')
            field.fill(TYPED)
            field.dispatch_event("change")  # со скриптами правка уходит по `change`
            if js:
                page.wait_for_function(
                    "!+document.documentElement.getAttribute('data-schema-busy')", timeout=15000
                )
            sl.shot(page, out, f"usp_texte_{w}_{lang}_{mode}")
            page.locator(f'{PANEL} [data-window-tab-link="wie"]').click()
            page.wait_for_selector(
                f'{PANEL} [data-window-tab="wie"]:not([hidden])', state="visible", timeout=15000
            )
            sl.settle(page, js)
            rep.check(sl.overflow(page) <= 0, f"{tag}: wie без гор. скролла", code="overflow")
            sl.a11y_check(rep, page, f"{tag} wie", scope=scope, minimum=44)
            rep.note(f"{tag}: вкладки на «Wie anordnen» — {_tab_kinds(page)}")
            sl.shot(page, out, f"usp_wie_{w}_{lang}_{mode}")
            _window(sl, page, js, "texte")
            rep.check(
                _typed_kept(page),
                f"{tag}: набранный на «Texte» пункт пережил переход на «Wie anordnen»",
                code="lost",
            )
            rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})")
            page.context.close()
    rep.finish("fb33_s23_usp_stand")


if __name__ == "__main__":
    main()

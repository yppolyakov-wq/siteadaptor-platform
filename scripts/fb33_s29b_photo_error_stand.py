"""FB-33 стопка 29, срез 29b: стенд «отказ загрузки фото в Студии — причина по-немецки в alert», 1440/390, de.

Что проверяет (план `docs/fb33-stack29-plan-2026-12-15.md`, 29b):
- в Студии (`/dashboard/site/home/`) кнопка фото на канве C-блока `image` и на карточке товара получает
  файл, который не картинка; патч отвечает JSON `{error}` 400 (`catalog.images.photo_error`), и текст
  причины по-немецки («Zulässige Formate…» / «Keine gültige Bilddatei.») стоит в `#home-prev-alert` (`role=alert`) — не общий текст;
- у живой области роль `alert`; без ошибок JS, без горизонтальной прокрутки, `a11y_check` (кабинет — 44).

Запуск (своя стенд-БД; тенант `ptx` ставит `scripts/text_pages_stand.py --setup`):
    DB_NAME=<стенд-БД> uv run python scripts/text_pages_stand.py --setup
    DB_NAME=<стенд-БД> uv run python scripts/fb33_s29b_photo_error_stand.py --setup
    DB_NAME=<стенд-БД> DB_CONN_MAX_AGE=0 python manage.py runserver 0.0.0.0:8000 \\
        --settings=config.settings.stand --noreload
    DB_NAME=<стенд-БД> uv run --no-project --with playwright python scripts/fb33_s29b_photo_error_stand.py <папка>
Итог: «N ✓, M ✗». Не входит в CI (там нет браузера).
"""

from __future__ import annotations

import subprocess
import sys

import standlib as sl

BID = "s29b-img"
PRODUCT_PATH = "/sortiment/p/s29b/"
#: причины отказа файла по-немецки (`catalog.images.validate_image`)
REASONS = ("Keine gültige Bilddatei.", "Zulässige Formate: JPEG, PNG, WEBP.")

SETUP = f"""
from django_tenants.utils import schema_context
from apps.tenants.models import Tenant
from apps.tenants import siteconfig
t = Tenant.objects.get(schema_name="ptx")
cfg = siteconfig.normalize(t.site_config or {{}})
cfg["sections"] = [s for s in cfg.get("sections", []) if s.get("id") != "{BID}"]
cfg["sections"].append({{"key": "image", "id": "{BID}", "enabled": True, "order": 1,
                         "data": {{"url": "/static/s29b-old.png", "caption": "S29B"}}}})
Tenant.objects.filter(pk=t.pk).update(site_config=siteconfig.normalize(cfg))
with schema_context("ptx"):
    from apps.catalog.models import Product
    p, _ = Product.objects.get_or_create(sku="S29B", defaults={{"name": "S29B Ware", "base_price": 5}})
    p.is_active = True
    p.images = [{{"id": "s29b-1", "url": "/static/s29b.png", "is_primary": True, "sort_order": 0}}]
    p.save()
print("READY")
"""


def setup() -> None:
    out = subprocess.run(
        [sys.executable, "manage.py", "shell", "--settings=config.settings.stand", "-c", SETUP],
        capture_output=True,
        text=True,
        check=False,
    )
    print(out.stdout.strip() or out.stderr[-1500:])
    sys.exit(0 if "READY" in out.stdout else 1)


def upload_bad(rep, page, frame, selector: str, tag: str) -> None:
    btn = frame.locator(selector).first
    if not rep.check(btn.count() == 1, f"{tag}: кнопка фото на канве ({selector})"):
        return
    with page.expect_response(lambda r: "photo" in r.url and r.request.method == "POST") as rr:
        with page.expect_file_chooser() as fc:
            btn.evaluate("el => el.click()")
        fc.value.set_files(
            files=[{"name": "kaputt.png", "mimeType": "image/png", "buffer": b"kein bild"}]
        )
    resp = rr.value
    body = resp.json() if resp.status == 400 else {}
    rep.check(
        resp.status == 400 and body.get("error") in REASONS,
        f"{tag}: ответ 400 JSON {{error}} ({resp.status} {body})",
        code="json",
    )
    alert = page.locator("#home-prev-alert")
    page.wait_for_function(
        "t => (document.getElementById('home-prev-alert').textContent || '').includes(t)",
        arg=body.get("error") or "\u0000",
        timeout=3000,
    )
    rep.check(
        bool(body.get("error")) and body["error"] in alert.inner_text(),
        f"{tag}: причина в alert ({alert.inner_text()!r})",
    )


def _wait_canvas(page) -> None:
    page.wait_for_function(
        "() => { const f = document.getElementById('home-prev-frame');"
        " return f && f.contentDocument && f.contentDocument.querySelector('[data-photo-edit]'); }",
        timeout=15000,
    )


def run(out: str) -> None:
    rep = sl.Report()
    with sl.launch() as browser:
        for w, h in sl.SIZES:
            tag = f"29b {w} de js"
            page = sl.open_page(browser, w, h, js=True, lang="de")
            if not rep.check(sl.login(page, sl.BASE_URL, sl.EMAIL, sl.PASSWORD), f"{tag}: вход"):
                page.context.close()
                continue
            page.goto(sl.BASE_URL + "/dashboard/site/home/")
            sl.settle(page, True, rep)
            rep.check(
                page.locator("#home-prev-alert").get_attribute("role") == "alert",
                f"{tag}: живая область — role=alert",
            )
            frame = page.frame_locator("#home-prev-frame")
            _wait_canvas(page)
            upload_bad(
                rep, page, frame, f"[data-edit-model=cblock][data-edit-pk='{BID}']", f"{tag} C-блок"
            )
            # карточка товара — страница товара на канве (`?page=` — путь витрины)
            page.goto(sl.BASE_URL + "/dashboard/site/home/?page=" + PRODUCT_PATH)
            sl.settle(page, True, rep)
            _wait_canvas(page)
            upload_bad(
                rep,
                page,
                frame,
                "[data-photo-edit][data-edit-model=product]:not([data-photo-op=remove])",
                f"{tag} товар",
            )
            rep.check(not page.js_errors, f"{tag}: без ошибок JS ({page.js_errors[:2]})", code="js")
            over = sl.overflow(page)
            rep.check(over <= 0, f"{tag}: без гор. скролла ({over}px)", code="overflow")
            sl.a11y_check(rep, page, tag, minimum=44)
            sl.shot(page, out, f"s29b_photo_error_{w}")
            page.context.close()
    rep.finish("29b photo error")


if __name__ == "__main__":
    if "--setup" in sys.argv:
        setup()
    run(sys.argv[1] if len(sys.argv) > 1 else "/tmp/fb33_s29b_shots")

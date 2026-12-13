"""FB-33 стопка 24, волна B — Студия и кабинет (24f…24l) и хвосты волны A (24A-*).

План — `docs/fb33-stack24-plan-2026-12-13.md` §1 (волна B), §3.1 (ответы владельца 3 и 4), передача
§46 (хвосты волны A). Замки до кода: где поведения ещё нет — strict xfail (снимается кодом среза).
"""

from __future__ import annotations

import json
import logging
import re
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from apps.core import colors

ROOT = Path(__file__).resolve().parents[3]
TPL = ROOT / "templates"
CSS_SRC = ROOT / "static" / "src" / "app.css"
CSS_OUT = ROOT / "static" / "css" / "app.css"
LANGS = ("de", "en", "tr", "ru", "uk")


def _css(path: Path) -> str:
    text = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
    return re.sub(r"\s+", "", text)


# ───────── 24A-ink-mid: чернила на «средних» акцентах ≥ 4,5:1 ─────────


def test_24A_ink_mid_accent_reaches_aa():
    """Акцент средней яркости (#208890): ни белый, ни #111827 не дают 4,5:1 — чернила чёрные."""
    assert colors.contrast(colors.ink_on("#208890"), "#208890") >= colors.AA
    worst = min(
        colors.contrast(colors.ink_on(h), h)
        for h in (
            f"#{r:02x}{g:02x}{b:02x}"
            for r in range(0, 256, 16)
            for g in range(0, 256, 16)
            for b in range(0, 256, 16)
        )
    )
    assert worst >= colors.AA


def test_24A_ink_unchanged_where_it_already_passes():
    """Прежние ответы не сдвигаются (эталоны витрин и портала): чёрный — только там, где оба < 4,5."""
    assert colors.ink_on("#C2410C") == "#ffffff"
    assert colors.ink_on("#FDE047") == "#111827"
    assert colors.ink_on("#22C55E") == "#111827"
    assert colors.ink_on("junk") == "#ffffff"


# ───────── 24A-cart-names: у ✕ строк корзины — имя позиции ─────────


def test_24A_cart_remove_buttons_named_per_row():
    src = (TPL / "storefront" / "cart.html").read_text(encoding="utf-8")
    assert "{% blocktrans with name=r.product %}Entfernen: {{ name }}{% endblocktrans %}" in src
    assert (
        "{% blocktrans with name=cr.combo.name_localized %}Entfernen: {{ name }}{% endblocktrans %}"
        in src
    )
    assert "aria-label=\"{% trans 'Remove' %}\"" not in src
    for lang in LANGS:
        po = (ROOT / "locale" / lang / "LC_MESSAGES" / "django.po").read_text(encoding="utf-8")
        assert '\nmsgid "Entfernen: %(name)s"\n' in po, lang


# ───────── 24A-scroll-padding: Tab-фокус не уходит под липкую шапку (2.4.11) ─────────


def test_24A_scroll_padding_under_sticky_header():
    for path in (CSS_SRC, CSS_OUT):
        css = _css(path)
        assert re.search(
            r':root:has\(header\[data-sf-section="?header"?\]\.sticky\)\{scroll-padding-top:6rem',
            css,
        ), path.name


# ───────── 24f: тост STALE Студии висит до ✕ (решение владельца 3) ─────────

SITE_HOME = TPL / "tenant" / "site_home.html"


def _flash_block() -> str:
    src = SITE_HOME.read_text(encoding="utf-8")
    start = src.index('<div id="bld-flash"')
    return src[start : src.index("{% endif %}", src.index("</script>", start))]


def test_24f_warning_toast_has_close_and_does_not_autohide():
    block = _flash_block()
    assert "data-flash-sticky" in block  # предупреждение помечено
    assert "data-flash-close" in block and "aria-label" in block  # кнопка ✕ с именем
    assert "min-h-[44px]" in block or "min-h-11" in block  # цель 44 px
    # автоскрытие не трогает предупреждение: удаляются только не-липкие тосты
    assert ":not([data-flash-sticky])" in block


def test_24f_live_region_announces_after_load():
    """Текст, стоящий в live-области с загрузки, читалки не объявляют: скрипт вставляет его заново."""
    block = _flash_block()
    assert "data-flash-text" in block
    assert re.search(r"textContent\s*=\s*\"\"", block)


# ───────── 24g: подпись плашки — из «+ Block», иначе «Block» (решение владельца 4) ─────────


def test_24g_bar_labels_from_block_menu():
    from apps.core import block_catalog
    from apps.tenants import siteconfig

    labels = block_catalog.bar_labels()
    assert labels["text"] == block_catalog.menu_label("text")
    assert set(labels) == set(siteconfig.CBLOCK_LABELS)


def test_24g_bar_never_shows_technical_key():
    src = SITE_HOME.read_text(encoding="utf-8")
    assert 'json_script:"bld-block-labels"' in src
    assert "|| abKey;" not in src  # прежний фолбэк — техключ (`product_reviews`, `items`)
    assert "data-ab-fallback=\"{% trans 'Block' %}\"" in src


# ───────── 24i: мусор и JSON-массив в теле автосохранения превью → 400 с записью в лог ─────────


def _draft_req(tenant, body: bytes):
    from django.contrib.sessions.middleware import SessionMiddleware
    from django.test import RequestFactory

    req = RequestFactory().post(
        "/dashboard/site/preview/draft/", data=body, content_type="application/json"
    )
    SessionMiddleware(lambda r: None).process_request(req)
    req.user = SimpleNamespace(is_authenticated=True)
    req.tenant = tenant
    return req


@pytest.mark.django_db
@pytest.mark.parametrize("body", [b"[1, 2]", b"not json", b'"text"'])
def test_24i_preview_draft_bad_body_is_400_and_logged(body, caplog):
    from apps.core import views
    from apps.tenants.tests.factories import TenantFactory

    tenant = TenantFactory(slug="s24i", name="P")
    with caplog.at_level(logging.WARNING, logger="apps.core.views"):
        resp = views.site_preview_draft(_draft_req(tenant, body))
    assert resp.status_code == 400
    assert any("preview draft" in r.getMessage() for r in caplog.records)


@pytest.mark.django_db
def test_24i_preview_draft_empty_body_still_204():
    from apps.core import views
    from apps.tenants.tests.factories import TenantFactory

    tenant = TenantFactory(slug="s24i0", name="P")
    assert views.site_preview_draft(_draft_req(tenant, b"")).status_code == 204


# ───────── 24j: патч фото читает конфиг под той же блокировкой, что пишет (Л50) ─────────


def _photo_req(tenant, bid):
    from django.contrib.sessions.middleware import SessionMiddleware
    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.test import RequestFactory
    from PIL import Image

    req = RequestFactory().post("/dashboard/site/cblock-photo/", data={"pk": bid})
    SessionMiddleware(lambda r: None).process_request(req)
    buf = BytesIO()
    Image.new("RGB", (40, 40), "#abc").save(buf, format="PNG")
    req.FILES["image"] = SimpleUploadedFile("b.png", buf.getvalue(), content_type="image/png")
    req.user = SimpleNamespace(is_authenticated=True)
    req.tenant = tenant
    return req


@pytest.mark.django_db
def test_24j_concurrent_autosave_survives_photo_patch(tmp_path, settings, monkeypatch):
    """Вторая транзакция (автосохранение черновика в другой вкладке) пишет `_draft`/`_draft_ts`/`_draft_htx`
    и опубликованный текст между загрузкой запроса и записью патча фото — патч их не откатывает."""
    from apps.catalog import images
    from apps.core import views
    from apps.tenants import siteconfig
    from apps.tenants.models import Tenant
    from apps.tenants.tests.factories import TenantFactory

    settings.MEDIA_ROOT = str(tmp_path)
    old = siteconfig.normalize(
        {"sections": [{"key": "image", "id": "ph1", "data": {"url": "/alt.jpg"}}]}
    )
    tenant = TenantFactory(
        slug="s24j", name="P", site_config={**old, "_draft": old, "_draft_ts": "t-old"}
    )
    fresh_draft = siteconfig.normalize(
        {"sections": [{"key": "image", "id": "ph1", "data": {"url": "/d.jpg", "caption": "neu"}}]}
    )
    real_save = images.save_product_image

    def save_and_race(upload, folder):
        ref = real_save(upload, folder=folder)
        with views.transaction.atomic():  # чужая транзакция успела раньше блокировки патча
            row = Tenant.objects.select_for_update().get(pk=tenant.pk)
            cfg = dict(row.site_config)
            cfg.update(
                {
                    "_draft": fresh_draft,
                    "_draft_ts": "t-new",
                    "_draft_htx": {"hero": "0123456789abcdef"},
                }
            )
            cfg["hero_title"] = "Neu veröffentlicht"
            Tenant.objects.filter(pk=row.pk).update(site_config=cfg)
        return ref

    monkeypatch.setattr(images, "save_product_image", save_and_race)
    stale = Tenant.objects.get(pk=tenant.pk)  # запрос загрузил строку до чужой записи
    resp = views.site_cblock_photo_edit(_photo_req(stale, "ph1"))
    assert resp.status_code == 200
    url = json.loads(resp.content)["url"]
    stored = Tenant.objects.get(pk=tenant.pk).site_config
    assert stored["_draft_ts"] == "t-new"
    assert stored["_draft_htx"] == {"hero": "0123456789abcdef"}
    assert stored["hero_title"] == "Neu veröffentlicht"
    draft_block = next(s for s in stored["_draft"]["sections"] if s.get("id") == "ph1")
    assert draft_block["data"] == {**draft_block["data"], "url": url, "caption": "neu"}
    pub_block = next(s for s in stored["sections"] if s.get("id") == "ph1")
    assert pub_block["data"]["url"] == url


@pytest.mark.django_db
def test_24j_photo_patch_writes_only_config_and_busts_cache(tmp_path, settings, monkeypatch):
    """Запись — единственный писатель Студии `_studio_store` (замок AST M6c1): только `site_config` и
    `updated_at` (чужой столбец, изменённый другой транзакцией, цел) и сброс кэша витрины (SE-5a).
    Отступление от «update, не save» плана: `update` обошёл бы сигнал сброса кэша — витрина
    показывала бы старое фото."""
    from apps.core import pagecache, views
    from apps.tenants import siteconfig
    from apps.tenants.models import Tenant
    from apps.tenants.tests.factories import TenantFactory

    settings.MEDIA_ROOT = str(tmp_path)
    cfg = siteconfig.normalize(
        {"sections": [{"key": "image", "id": "ph2", "data": {"url": "/a.jpg"}}]}
    )
    tenant = TenantFactory(slug="s24j2", name="Alt", site_config=cfg)
    stale = Tenant.objects.get(pk=tenant.pk)
    Tenant.objects.filter(pk=tenant.pk).update(name="Neu")  # другая транзакция, другой столбец
    bumped = []
    monkeypatch.setattr(pagecache, "bump_storefront_cache", lambda schema: bumped.append(schema))
    resp = views.site_cblock_photo_edit(_photo_req(stale, "ph2"))
    assert resp.status_code == 200
    url = json.loads(resp.content)["url"]
    fresh = Tenant.objects.get(pk=tenant.pk)
    assert fresh.name == "Neu"
    assert (
        next(s for s in fresh.site_config["sections"] if s.get("id") == "ph2")["data"]["url"] == url
    )
    assert stale.site_config["sections"][0]["data"]["url"] == url  # объект запроса — свежий
    assert bumped == [tenant.schema_name]


# ───────── 24k: пресет страницы выравнивает переводы блоков (realign_block_overlays) ─────────


def test_24k_preset_keeps_owner_translation_on_owner_block():
    from apps.core import page_presets
    from apps.tenants import siteconfig

    cfg = siteconfig.normalize(
        {
            "page_blocks": {
                "info": [
                    {"key": "text", "id": "pb-about-text-1", "data": {"title": "Preset"}},
                    {"key": "text", "id": "own1", "data": {"title": "Mein Block"}},
                ]
            }
        }
    )
    cfg["i18n"] = {
        "en": {
            "page_blocks": {
                "info": [{"data": {"title": "EN preset"}}, {"data": {"title": "EN mine"}}]
            }
        }
    }
    assert page_presets.apply_page_preset(cfg, "info", "bild")
    rows = cfg["page_blocks"]["info"]
    own_at = next(i for i, b in enumerate(rows) if b.get("id") == "own1")
    tr = cfg["i18n"]["en"]["page_blocks"]["info"]
    assert tr[own_at] == {"data": {"title": "EN mine"}}
    assert {"data": {"title": "EN preset"}} not in tr


# ───────── 24l: доска KDS — контраст и цели 44 px ─────────


def test_24l_kds_contrast_and_targets():
    board = (TPL / "orders" / "_kitchen_board.html").read_text(encoding="utf-8")
    page = (TPL / "orders" / "kitchen.html").read_text(encoding="utf-8")
    assert "text-gray-400" not in board and "text-gray-300" not in board
    buttons = re.findall(r"<button[^>]*>", board)
    assert buttons and all("min-h-[44px]" in b for b in buttons)
    links = re.findall(r'<a href="\{% url \'orders:[^>]*>', page)
    assert links and all("min-h-[44px]" in a for a in links)


# ───────── правки ревью 24-B (один круг: django, a11y, security, silent-failure) ─────────


@pytest.mark.django_db
def test_24i_review_deep_nesting_and_log_has_tenant_not_body(caplog):
    """security LOW-1: глубокая вложенность (RecursionError) — тоже 400; лог — схема и длина, без тела."""
    from apps.core import views
    from apps.tenants.tests.factories import TenantFactory

    tenant = TenantFactory(slug="s24ir", name="P")
    for body in (b"[" * 100_000 + b"]" * 100_000, b"geheim-text"):
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="apps.core.views"):
            assert views.site_preview_draft(_draft_req(tenant, body)).status_code == 400
        msg = " ".join(r.getMessage() for r in caplog.records)
        assert tenant.schema_name in msg and "geheim" not in msg


def test_24i_review_client_checks_response_ok():
    """silent-failure HIGH: автосохранение превью не пишет «Unsaved preview» поверх 400/403/500."""
    src = SITE_HOME.read_text(encoding="utf-8")
    start = src.index("  function push() {")
    push = src[start : src.index("\n  }\n", start)]
    assert "if (!r.ok)" in push
    assert "Vorschau nicht gespeichert" in push


def test_24j_review_row_read_and_store_in_one_locked_atomic():
    """django/security MEDIUM: чтение строки под `select_for_update` и запись — в ОДНОМ `with atomic()`,
    `request.tenant.site_config` в функции не читается (замок гонки сам этого не ловит)."""
    import ast
    import inspect

    from apps.core import views

    fn = ast.parse(inspect.getsource(views.site_cblock_photo_edit)).body[0]
    src = ast.unparse(fn)
    assert "request.tenant.site_config" not in src
    withs = [
        ast.unparse(n)
        for n in ast.walk(fn)
        if isinstance(n, ast.With) and "transaction.atomic" in ast.unparse(n.items[0].context_expr)
    ]
    assert any("select_for_update" in w and "_studio_store" in w for w in withs)


@pytest.mark.django_db
def test_24j_review_block_not_found_logs_and_drops_upload(tmp_path, settings, caplog):
    """silent-failure MEDIUM: 404 «block not found» — запись в лог и загруженный файл удалён (не сирота)."""
    from apps.core import views
    from apps.tenants import siteconfig
    from apps.tenants.tests.factories import TenantFactory

    settings.MEDIA_ROOT = str(tmp_path)
    cfg = siteconfig.normalize(
        {"sections": [{"key": "image", "id": "ph3", "data": {"url": "/a.jpg"}}]}
    )
    tenant = TenantFactory(slug="s24j3", name="P", site_config=cfg)
    with caplog.at_level(logging.WARNING, logger="apps.core.views"):
        resp = views.site_cblock_photo_edit(_photo_req(tenant, "weg"))
    assert resp.status_code == 404
    assert any("weg" in r.getMessage() for r in caplog.records)
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


def test_24f_review_live_regions_escape_and_focus():
    """a11y M1–M4 и django LOW: одна live-область на тост (у контейнера роли нет), объявление после `load`,
    Esc закрывает предупреждение, фокус после ✕ не теряется, липкость — по `'warning' in m.tags`."""
    block = _flash_block()
    head = block[: block.index(">")]
    assert "role=" not in head
    assert "'warning' in m.tags" in block
    assert 'addEventListener("load"' in block
    assert '"Escape"' in block
    assert ".focus(" in block
    assert "{% trans 'Hinweis schließen' %}" in block


def test_24g_review_bar_is_named_group():
    """a11y M5: у плашки — `role="group"` с именем от подписи блока (кнопки знают, к чему относятся)."""
    src = SITE_HOME.read_text(encoding="utf-8")
    bar = src[src.index('<div id="bld-action-bar"') :]
    bar = bar[: bar.index(">")]
    assert 'role="group"' in bar and 'aria-labelledby="bld-ab-name"' in bar
    assert '<span id="bld-ab-name" data-ab="name">' in src


def test_24l_review_kds_buttons_contrast():
    """a11y HIGH: белый на sky-600 — 4,1:1, на green-600 — 3,3:1; кнопки — 700 (≥ 4,5:1)."""
    board = (TPL / "orders" / "_kitchen_board.html").read_text(encoding="utf-8")
    assert "bg-sky-600" not in board and "bg-green-600" not in board
    assert "bg-sky-700" in board and "bg-green-700" in board


def test_24A_review_cart_remove_name_has_variant():
    """django MEDIUM / a11y L3: две строки одного товара с разными вариантами — разные имена ✕."""
    src = (TPL / "storefront" / "cart.html").read_text(encoding="utf-8")
    assert (
        "{% blocktrans with name=r.product v=r.variant.label_localized %}Entfernen: {{ name }} · {{ v }}{% endblocktrans %}"
        in src
    )
    for lang in LANGS:
        po = (ROOT / "locale" / lang / "LC_MESSAGES" / "django.po").read_text(encoding="utf-8")
        assert '\nmsgid "Entfernen: %(name)s · %(v)s"\n' in po, lang


def test_24A_review_scroll_margin_not_doubled_under_sticky_header():
    """a11y L4: `scroll-padding-top` корня складывается со `scroll-margin-top` якоря — под липкой шапкой
    отступ якорей снимается (иначе ≈ 12rem)."""
    for path in (CSS_SRC, CSS_OUT):
        css = _css(path)
        assert re.search(
            r':root:has\(header\[data-sf-section="?header"?\]\.sticky\):is\([^)]*\.scroll-mt-24[^)]*\)\{scroll-margin-top:0',
            css,
        ), path.name

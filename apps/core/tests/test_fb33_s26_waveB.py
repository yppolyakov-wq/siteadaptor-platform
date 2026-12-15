"""FB-33 стопка 26, волна B (24B-review-rest): замки до кода.

26d — фото блока, который есть только в черновике, патчит черновик (не 404), клиент говорит об ошибке;
26h — `aria-pressed` у кнопки видимости плашки Студии; 26e — сборка шаблона выравнивает переводы C-блоков
при сортировке; 26f — сброс кэша витрины после коммита; 26i — мёртвые константы `context.py`.
"""

import json
import re
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
SITE_HOME = ROOT / "templates" / "tenant" / "site_home.html"


def _photo_req(tenant, bid, *, session_draft=None):
    req = RequestFactory().post("/dashboard/site/cblock-photo/", data={"pk": bid})
    SessionMiddleware(lambda r: None).process_request(req)
    if session_draft is not None:
        req.session["site_preview_draft"] = session_draft
    buf = BytesIO()
    Image.new("RGB", (40, 40), "#abc").save(buf, format="PNG")
    req.FILES["image"] = SimpleUploadedFile("b.png", buf.getvalue(), content_type="image/png")
    req.user = SimpleNamespace(is_authenticated=True)
    req.tenant = tenant
    return req


def _url_of(cfg, bid):
    from apps.tenants import siteconfig

    rows = siteconfig.normalize(cfg)["sections"]
    return next(s for s in rows if s.get("id") == bid)["data"].get("url")


# ───────── 26d: блок только в черновике ─────────


@pytest.mark.django_db
def test_26d_block_only_in_db_draft_patches_draft_not_published(tmp_path, settings, monkeypatch):
    from apps.catalog import images
    from apps.core.views import site_cblock_photo_edit
    from apps.tenants import siteconfig
    from apps.tenants.tests.factories import TenantFactory

    settings.MEDIA_ROOT = str(tmp_path)
    dropped = []
    monkeypatch.setattr(images, "delete_stored_image", dropped.append)
    published = siteconfig.normalize({"sections": []})
    draft = siteconfig.normalize(
        {"sections": [{"key": "image", "id": "neu1", "data": {"url": "/old.jpg"}}]}
    )
    cfg = {**published, "_draft": draft, "_draft_ts": "2026-12-14T10:00:00", "_draft_lang": "ru"}
    tenant = TenantFactory(slug="s26d1", name="P", site_config=cfg)
    resp = site_cblock_photo_edit(_photo_req(tenant, "neu1", session_draft=dict(draft)))
    assert resp.status_code == 200
    url = json.loads(resp.content)["url"]
    tenant.refresh_from_db()
    assert not [
        s for s in tenant.site_config["sections"] if s.get("id") == "neu1"
    ]  # опубликованное
    assert _url_of(tenant.site_config["_draft"], "neu1") == url
    assert tenant.site_config["_draft_ts"] == "2026-12-14T10:00:00"
    assert tenant.site_config["_draft_lang"] == "ru"
    assert dropped == []  # файл не удалён


@pytest.mark.django_db
def test_26d_block_only_in_session_draft_patches_session(tmp_path, settings):
    from apps.core.views import site_cblock_photo_edit
    from apps.tenants import siteconfig
    from apps.tenants.tests.factories import TenantFactory

    settings.MEDIA_ROOT = str(tmp_path)
    published = siteconfig.normalize({"sections": []})
    sess = siteconfig.normalize(
        {"sections": [{"key": "image_text", "id": "neu2", "data": {"url": "/old.jpg"}}]}
    )
    tenant = TenantFactory(slug="s26d2", name="P", site_config=published)
    req = _photo_req(tenant, "neu2", session_draft=sess)
    resp = site_cblock_photo_edit(req)
    assert resp.status_code == 200
    url = json.loads(resp.content)["url"]
    assert _url_of(req.session["site_preview_draft"], "neu2") == url
    tenant.refresh_from_db()
    assert "_draft" not in tenant.site_config
    assert not [s for s in tenant.site_config["sections"] if s.get("id") == "neu2"]


def test_26d_photo_client_reports_failure():
    """Клиент патча фото (общий для всех моделей): `!r.ok` — не молчание; 400 — текст ответа, иначе общий."""
    src = SITE_HOME.read_text(encoding="utf-8")
    body = src[src.index("function postPhoto(fd)") :]
    body = body[: body.index('if (op === "remove")')]
    assert "r.status === 400" in body
    assert "d.error" in body
    assert "{% trans 'Vorschau nicht gespeichert — bitte erneut versuchen.' %}" in body


def test_26d_review_photo_failures_are_announced():
    """Ревью a11y/silent MEDIUM: сеть, редирект на вход и не-JSON — не «Saved ✓» и не пустой статус; отказ
    говорит живая область (всегда в DOM, видна и на узком экране), `push()` — туда же."""
    src = SITE_HOME.read_text(encoding="utf-8")
    alert = re.search(r'<[a-z]+ id="home-prev-alert"[^>]*>', src).group(0)
    assert (
        'role="alert"' in alert
    )  # FB-33 29b: было role=status (28-C-review-low (7)) and "hidden" not in alert and "text-red-700" in alert
    body = src[src.index("function postPhoto(fd)") :]
    body = body[: body.index('if (op === "remove")')]
    assert "r.redirected" in body
    assert ".catch(function () { sayPrevError(fallback); })" in body
    assert 'status.textContent = ""' not in body
    push = src[src.index("function push()") :]
    push = push[: push.index("\n  }\n")]
    assert "sayPrevError(" in push and 'status.textContent = ""' not in push


# ───────── 26h: aria-pressed у «👁» плашки ─────────


def test_26h_visibility_button_is_a_toggle():
    src = SITE_HOME.read_text(encoding="utf-8")
    button = re.search(r'<button[^>]*data-ab="vis"[^>]*>', src).group(0)
    # FB-33 28h (6): в разметке состояния нет — до первого `syncBar` оно неизвестно
    assert "aria-pressed" not in button
    sync = src[src.index("function syncBar(") :]
    sync = sync[: sync.index("STU-13: имя блока")]
    assert 'setAttribute("aria-pressed"' in sync


# ───────── 26e: сборка шаблона сортирует блоки — переводы едут за блоком ─────────


def test_26e_bundle_order_keeps_cblock_translation_on_its_block():
    from apps.tenants import siteconfig, sitetemplates

    cfg = siteconfig.normalize(
        {
            "sections": [
                {"key": "text", "id": "t1", "data": {"title": "Text"}},
                {"key": "image", "id": "i1", "data": {"title": "Bild"}},
            ]
        }
    )
    rows = cfg["sections"]
    at_t = next(i for i, s in enumerate(rows) if s.get("id") == "t1")
    tr = [{} for _ in rows]
    tr[at_t] = {"data": {"title": "EN text"}}
    cfg["i18n"] = {"en": {"sections": tr}}
    keys = [s["key"] for s in rows]
    order = ["image", *[k for k in keys if k != "image"]]
    sitetemplates._apply_bundle_axes(cfg, {"sections_order": order})
    new_at = next(i for i, s in enumerate(cfg["sections"]) if s.get("id") == "t1")
    assert new_at != at_t  # перестановка состоялась
    assert cfg["i18n"]["en"]["sections"][new_at] == {"data": {"title": "EN text"}}


def test_26e_review_preview_bundle_leaves_caller_i18n_untouched():
    """django-reviewer HIGH: превью сборки (`apply_preview_bundle`, на GET) — на копии: выравнивание
    переводов не правит `i18n` вызывающего (конфиг тенанта/сессии), двойное применение — тот же итог."""
    import copy

    from apps.tenants import siteconfig, sitetemplates

    cfg = siteconfig.normalize(
        {
            "sections": [
                {"key": "text", "id": "t1", "data": {"title": "Text"}},
                {"key": "image", "id": "i1", "data": {"title": "Bild"}},
            ]
        }
    )
    at_t = next(i for i, s in enumerate(cfg["sections"]) if s.get("id") == "t1")
    tr = [{} for _ in cfg["sections"]]
    tr[at_t] = {"data": {"title": "EN text"}}
    cfg["i18n"] = {"en": {"sections": tr}}
    order = ["image", *[s["key"] for s in cfg["sections"] if s["key"] != "image"]]
    key = "s26e-review"
    monkey = {"key": key, "config": {"sections_order": order}}
    sitetemplates._BUNDLE_BY_KEY[key] = monkey
    try:
        before = copy.deepcopy(cfg)
        first = sitetemplates.apply_preview_bundle(cfg, key)
        assert cfg == before  # вызывающий не тронут
        second = sitetemplates.apply_preview_bundle(cfg, key)
        assert first["i18n"] == second["i18n"]
        new_at = next(i for i, s in enumerate(first["sections"]) if s.get("id") == "t1")
        assert first["i18n"]["en"]["sections"][new_at] == {"data": {"title": "EN text"}}
    finally:
        sitetemplates._BUNDLE_BY_KEY.pop(key, None)


def test_26e_review_preset_only_bundle_preview_leaves_caller_i18n_untouched():
    """Проверочный круг django MEDIUM: сборка только со страничными пресетами (без `sections_order`) —
    `apply_page_preset` тоже выравнивает оверлей на месте; превью не правит `i18n` вызывающего."""
    import copy

    from apps.tenants import siteconfig, sitetemplates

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
    key = "s26e-review-preset"
    sitetemplates._BUNDLE_BY_KEY[key] = {"key": key, "config": {"page_presets": {"info": "bild"}}}
    try:
        before = copy.deepcopy(cfg)
        sitetemplates.apply_preview_bundle(cfg, key)
        assert cfg == before
    finally:
        sitetemplates._BUNDLE_BY_KEY.pop(key, None)


# ───────── 26f: сброс кэша витрины — после коммита ─────────


@pytest.mark.django_db
def test_26f_cache_bust_runs_on_commit_and_survives_redis_failure(
    monkeypatch, django_capture_on_commit_callbacks
):
    from apps.core import pagecache
    from apps.tenants.tests.factories import TenantFactory

    tenant = TenantFactory(slug="s26f", name="P")
    bumped = []
    monkeypatch.setattr(pagecache, "bump_storefront_cache", lambda schema: bumped.append(schema))
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        tenant.save(update_fields=["site_config", "updated_at"])
        assert bumped == [tenant.schema_name]  # сразу — читатели вне транзакции
    assert len(callbacks) == 1
    assert bumped == [tenant.schema_name] * 2  # и после коммита — закрывает окно старого кэша

    def boom(*args, **kwargs):
        raise ConnectionError("redis down")

    monkeypatch.undo()  # настоящий `bump_storefront_cache` (fail-open), падает сам Redis
    monkeypatch.setattr(pagecache.cache, "set", boom)
    monkeypatch.setattr(pagecache.cache, "incr", boom)  # 28h: сброс — add+incr
    with django_capture_on_commit_callbacks(execute=True):
        tenant.save(update_fields=["site_config", "updated_at"])  # без 500 при записанном конфиге
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        tenant.save(update_fields=["name"])
    assert callbacks == []  # не конфиг — не сбрасываем


def test_26f_receiver_uses_robust_on_commit():
    import inspect

    from apps.tenants import apps as tenant_apps

    src = inspect.getsource(tenant_apps._bump_storefront_cache_on_config_save)
    assert "transaction.on_commit(" in src and "robust=True" in src


# ───────── 26i: мёртвые константы ─────────


def test_26i_no_dead_ink_constants():
    from apps.core import context

    assert not hasattr(context, "_INK_DARK") and not hasattr(context, "_INK_LIGHT")

"""FB-33 стопка 28, срез 28h (`26d-review-low` (1)–(6)).

(1) ответы патча фото C-блока — немецкие строки интерфейса (400 «Kein Bild ausgewählt.», 404 «Block nicht
    mehr vorhanden — Seite neu laden.»), JS показывает `error` ответа как есть;
(2) черновик сессии копируется глубоко — `_patch` не меняет сессию до записи;
(3) сироты `media/cblock/` — без кода, строка roadmap;
(4) `bump_storefront_cache` — `cache.add` + `cache.incr`: версия строго растёт, у двух переплетённых вызовов —
    разные значения (не «+2»), сбой — fail-open;
(5) сигнал сбрасывает кэш и при полном `Tenant.save()` (`update_fields is None`); сторож: запись
    `.update(site_config=…)` мимо сигнала — со сбросом кэша или в списке «только черновик»;
(6) у «👁» плашки нет `aria-pressed` в разметке — его ставит `syncBar`.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path

import pytest

from apps.core import pagecache, views
from apps.core.tests.test_fb33_s24b_studio import _photo_req
from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory

ROOT = Path(__file__).resolve().parents[3]
SITE_HOME = ROOT / "templates" / "tenant" / "site_home.html"


# ───────── (1) тексты ответов патча фото ─────────


@pytest.mark.django_db
def test_photo_patch_without_image_says_german_text(settings, tmp_path):
    import json

    settings.MEDIA_ROOT = str(tmp_path)
    tenant = TenantFactory(slug="s28h1", name="P")
    req = _photo_req(tenant, "ph1")
    del req.FILES["image"]
    resp = views.site_cblock_photo_edit(req)
    assert resp.status_code == 400
    assert json.loads(resp.content)["error"] == "Kein Bild ausgewählt."


@pytest.mark.django_db
def test_photo_patch_block_gone_says_reload(settings, tmp_path):
    import json

    settings.MEDIA_ROOT = str(tmp_path)
    tenant = TenantFactory(slug="s28h2", name="P", site_config=siteconfig.normalize({}))
    resp = views.site_cblock_photo_edit(_photo_req(tenant, "weg"))
    assert resp.status_code == 404
    assert json.loads(resp.content)["error"] == "Block nicht mehr vorhanden — Seite neu laden."


def test_photo_patch_js_shows_server_error_as_is():
    src = SITE_HOME.read_text(encoding="utf-8")
    post = src[src.index("function postPhoto(fd)") :]
    post = post[: post.index("markSaved(); schedule();")]
    # 404 тоже несёт текст для владельца; 403 middleware («package») — технический код, не показывать
    assert (
        "sayPrevError(((r.status === 400 || r.status === 404) && d && d.error) || fallback)" in post
    )


# ───────── (2) глубокая копия черновика сессии ─────────


@pytest.mark.django_db
def test_photo_patch_does_not_touch_session_before_write(settings, tmp_path, monkeypatch):
    settings.MEDIA_ROOT = str(tmp_path)
    cfg = siteconfig.normalize(
        {"sections": [{"key": "image", "id": "ph2", "data": {"url": "/a.jpg"}}]}
    )
    tenant = TenantFactory(slug="s28h3", name="P", site_config=cfg)
    req = _photo_req(tenant, "ph2")
    sess = siteconfig.normalize(cfg)
    req.session["site_preview_draft"] = sess

    def boom(*a, **k):
        raise RuntimeError("write failed")

    monkeypatch.setattr(views, "_studio_store", boom)
    with pytest.raises(RuntimeError):
        views.site_cblock_photo_edit(req)
    sec = next(s for s in sess["sections"] if s.get("id") == "ph2")
    assert sec["data"]["url"] == "/a.jpg"  # сессия не тронута: запись не прошла


# ───────── (4) версия кэша: add + incr ─────────


class _Interleaving:
    """Кэш, у которого ПОСЛЕ первого обращения внешнего вызова успевает пройти второй вызов целиком."""

    def __init__(self, real, schema):
        self.real, self.schema, self.fired, self.seen = real, schema, False, []

    def _hook(self):
        if not self.fired:
            self.fired = True
            pagecache.bump_storefront_cache(self.schema)
            self.seen.append(self.real.get(f"sfver:{self.schema}"))

    def get(self, *a, **k):
        out = self.real.get(*a, **k)
        self._hook()
        return out

    def add(self, *a, **k):
        out = self.real.add(*a, **k)
        self._hook()
        return out

    def incr(self, *a, **k):
        out = self.real.incr(*a, **k)
        self._hook()
        return out

    def set(self, *a, **k):
        return self.real.set(*a, **k)


def test_bump_two_interleaved_calls_get_distinct_growing_versions(monkeypatch):
    from django.core.cache import cache

    schema = "s28h_ver"
    cache.delete(f"sfver:{schema}")
    spy = _Interleaving(cache, schema)
    monkeypatch.setattr(pagecache, "cache", spy)
    assert pagecache.bump_storefront_cache(schema) is True
    spy.seen.append(cache.get(f"sfver:{schema}"))
    assert spy.seen[0] < spy.seen[1], spy.seen  # строго растёт, у двух вызовов — разные значения
    cache.delete(f"sfver:{schema}")


def test_bump_strictly_grows_from_missing_key():
    from django.core.cache import cache

    schema = "s28h_grow"
    cache.delete(f"sfver:{schema}")
    seen = []
    for _ in range(3):
        assert pagecache.bump_storefront_cache(schema) is True
        seen.append(pagecache._sf_version(schema))
    assert seen == sorted(set(seen)) and seen[0] > 0
    cache.delete(f"sfver:{schema}")


def test_bump_fail_open(monkeypatch, caplog):
    class Broken:
        def __getattr__(self, name):
            def fail(*a, **k):
                raise ConnectionError("redis down")

            return fail

    monkeypatch.setattr(pagecache, "cache", Broken())
    with caplog.at_level(logging.WARNING, logger=pagecache.logger.name):
        assert pagecache.bump_storefront_cache("s28h_down") is False
    assert any("s28h_down" in r.getMessage() for r in caplog.records)


# ───────── (5) сигнал при полном save() и сторож писателей ─────────


@pytest.mark.django_db
def test_full_tenant_save_bumps_storefront_cache(monkeypatch):
    """Полный `save()` существующего бизнеса: `Tenant.save` подставляет все поля — сброс есть."""
    tenant = TenantFactory(slug="s28h5", name="P")
    calls = []
    monkeypatch.setattr(pagecache, "bump_storefront_cache", lambda s: calls.append(s) or True)
    tenant.site_config = {**(tenant.site_config or {}), "hero": {"title": "Neu"}}
    tenant.save()
    assert tenant.schema_name in calls


@pytest.mark.django_db
def test_signal_bumps_when_update_fields_is_none(monkeypatch):
    """M2: `update_fields is None` (создание, `save_base` мимо `Tenant.save`) — тоже сброс."""
    from types import SimpleNamespace

    from apps.tenants.apps import _bump_storefront_cache_on_config_save
    from apps.tenants.models import Tenant

    calls = []
    monkeypatch.setattr(pagecache, "bump_storefront_cache", lambda s: calls.append(s) or True)
    inst = SimpleNamespace(schema_name="s28h_none")
    _bump_storefront_cache_on_config_save(Tenant, inst, None)
    assert calls and set(calls) == {"s28h_none"}


@pytest.mark.django_db
def test_save_of_other_fields_only_does_not_bump(monkeypatch):
    tenant = TenantFactory(slug="s28h6", name="P")
    calls = []
    monkeypatch.setattr(pagecache, "bump_storefront_cache", lambda s: calls.append(s) or True)
    tenant.save(update_fields=["name"])
    assert calls == []


# Запись `.update(site_config=…)` идёт мимо сигнала SE-5a. Без сброса кэша — только те, что меняют
# лишь служебные `_draft*` (опубликованное не меняется) или где сброс — у вызывающего.
_UPDATE_WITHOUT_BUMP = {
    ("apps/core/views.py", "site_preview_draft"),  # автосохранение черновика: только `_draft*`
    ("apps/core/views.py", "_structure_is_stale"),  # уборка `_draft*`
    (
        "apps/core/config_migration.py",
        "write_with_snapshot",
    ),  # send_signals=False: сброс у вызывающего
}


def _update_site_config_writers():
    out = set()
    for path in (ROOT / "apps").rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if "/tests/" in rel or "/migrations/" in rel:
            continue
        src = path.read_text(encoding="utf-8")
        if "update(site_config" not in src:
            continue
        tree = ast.parse(src)
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(fn):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "update"
                    and any(kw.arg == "site_config" for kw in node.keywords)
                ):
                    out.add((rel, fn.name, "bump_storefront_cache" in ast.unparse(fn)))
    return out


def test_site_config_update_writers_reset_storefront_cache():
    writers = _update_site_config_writers()
    assert writers, "сторож ничего не нашёл — поиск сломан"
    names = {(rel, name) for rel, name, _ in writers}
    missing = sorted(
        (rel, name)
        for rel, name, bumps in writers
        if not bumps and (rel, name) not in _UPDATE_WITHOUT_BUMP
    )
    assert not missing, f"запись site_config мимо сигнала без сброса кэша витрины: {missing}"
    assert _UPDATE_WITHOUT_BUMP <= names, "исключение без писателя — убрать из списка"


# ───────── (6) «👁» без aria-pressed в разметке ─────────


def test_visibility_button_has_no_static_pressed_state():
    import re

    src = SITE_HOME.read_text(encoding="utf-8")
    button = re.search(r'<button[^>]*data-ab="vis"[^>]*>', src).group(0)
    assert "aria-pressed" not in button  # до первого syncBar состояние неизвестно
    sync = src[src.index("function syncBar(") :]
    assert 'setAttribute("aria-pressed"' in sync[: sync.index("STU-13: имя блока")]

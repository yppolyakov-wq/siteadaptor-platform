"""FB-33 стопка 29, срез 29c (`28-C-review-low` (1)–(4), (6)): кэш витрины и адрес фото C-блока.

(1) `bump_storefront_cache`: ключ версии вытеснен между `add` и `incr` — одна повторная попытка
    `add`+`incr`, затем лог и `False` (не бесконечно); начальная версия при `add` — от времени
    (`int(time.time())`, решение владельца §3 п.6): после вытеснения версия больше любой прежней,
    ключи старых страниц `…:vN` не совпадают с новыми.
(2) `_sf_version` — сбой кэша в лог (со схемой), а не молча.
(3) Сигнал сброса (`apps/tenants/apps.py`): сбой сброса после коммита — повтор задачей Celery
    (`idempotent_task`, `dedupe_key`), а не только WARNING.
(4) INFO «stale photo» — со схемой и адресами старого и нового фото.
(6) Адрес фото C-блока (`image`/`image_text`) при записи — только свои медиа: путь своего хоста
    (`/…`, не `//`) или `https` хоста хранилища; потолок 500 знаков; уже сохранённый внешний адрес,
    присланный без изменений, не трогается (решение §3 п.5). Один помощник
    `siteconfig.photo_url_ok` — на Save Студии и на патче фото.
"""

from __future__ import annotations

import ast
import logging
import time
from pathlib import Path

import pytest

from apps.core import pagecache
from apps.tenants import siteconfig

ROOT = Path(__file__).resolve().parents[3]
#: Замки до кода (29c): снимаются коммитом реализации.
_TODO = pytest.mark.xfail(strict=True, reason="FB-33 29c: до кода")


def _func(path: str, name: str) -> ast.FunctionDef:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)


# ───────── (1) версия кэша витрины ─────────


@_TODO
def test_version_after_eviction_is_above_any_previous():
    from django.core.cache import cache

    schema = "s29c_evict"
    key = f"sfver:{schema}"
    cache.set(key, 7, None)  # старые страницы лежат под …:v7 (и меньше)
    cache.delete(key)  # Redis вытеснил ключ версии
    before = int(time.time())
    assert pagecache.bump_storefront_cache(schema) is True
    version = pagecache._sf_version(schema)
    assert version > 7 and version >= before, version
    cache.delete(key)


class _EvictOnIncr:
    """Кэш, у которого ключ версии вытесняется перед `incr` (`incr` пропавшего ключа — ValueError)."""

    def __init__(self, real, times):
        self.real, self.times, self.incr_calls = real, times, 0

    def add(self, *a, **k):
        return self.real.add(*a, **k)

    def get(self, *a, **k):
        return self.real.get(*a, **k)

    def incr(self, key, *a, **k):
        self.incr_calls += 1
        if self.incr_calls <= self.times:
            self.real.delete(key)
        return self.real.incr(key, *a, **k)


@_TODO
def test_bump_retries_once_when_key_evicted_between_add_and_incr(monkeypatch):
    from django.core.cache import cache

    schema = "s29c_retry"
    cache.delete(f"sfver:{schema}")
    spy = _EvictOnIncr(cache, times=1)
    monkeypatch.setattr(pagecache, "cache", spy)
    assert pagecache.bump_storefront_cache(schema) is True
    assert spy.incr_calls == 2
    assert cache.get(f"sfver:{schema}") > 0
    cache.delete(f"sfver:{schema}")


@_TODO
def test_bump_gives_up_after_one_retry_and_logs(monkeypatch, caplog):
    from django.core.cache import cache

    schema = "s29c_giveup"
    cache.delete(f"sfver:{schema}")
    spy = _EvictOnIncr(cache, times=10)
    monkeypatch.setattr(pagecache, "cache", spy)
    with caplog.at_level(logging.WARNING, logger=pagecache.logger.name):
        assert pagecache.bump_storefront_cache(schema) is False
    assert spy.incr_calls == 2  # одна повторная попытка, не бесконечно
    assert any(schema in r.getMessage() for r in caplog.records)
    cache.delete(f"sfver:{schema}")


# ───────── (2) чтение версии не молчит ─────────


@_TODO
def test_sf_version_logs_cache_failure(monkeypatch, caplog):
    class Broken:
        def get(self, *a, **k):
            raise ConnectionError("redis down")

    monkeypatch.setattr(pagecache, "cache", Broken())
    monkeypatch.setattr(pagecache, "_page_warned_at", {})
    with caplog.at_level(logging.WARNING, logger=pagecache.logger.name):
        assert pagecache._sf_version("s29c_read") == 0
    assert any("s29c_read" in r.getMessage() for r in caplog.records)


# ───────── (3) повтор сброса задачей Celery ─────────


@_TODO
@pytest.mark.django_db
def test_failed_bump_after_commit_is_retried_by_a_task(
    monkeypatch, django_capture_on_commit_callbacks
):
    from types import SimpleNamespace

    from apps.tenants import tasks
    from apps.tenants.apps import _bump_storefront_cache_on_config_save
    from apps.tenants.models import Tenant

    queued = []
    monkeypatch.setattr(pagecache, "bump_storefront_cache", lambda s: False)
    monkeypatch.setattr(
        tasks.bump_storefront_cache_task, "apply_async", lambda **kw: queued.append(kw)
    )
    with django_capture_on_commit_callbacks(execute=True):
        _bump_storefront_cache_on_config_save(Tenant, SimpleNamespace(schema_name="s29c_q"), None)
    assert len(queued) == 1, queued
    kwargs = queued[0]["kwargs"]
    assert kwargs["schema"] == "s29c_q"
    assert "s29c_q" in kwargs["dedupe_key"]


@_TODO
@pytest.mark.django_db
def test_successful_bump_after_commit_queues_nothing(
    monkeypatch, django_capture_on_commit_callbacks
):
    from types import SimpleNamespace

    from apps.tenants import tasks
    from apps.tenants.apps import _bump_storefront_cache_on_config_save
    from apps.tenants.models import Tenant

    queued = []
    monkeypatch.setattr(pagecache, "bump_storefront_cache", lambda s: True)
    monkeypatch.setattr(
        tasks.bump_storefront_cache_task, "apply_async", lambda **kw: queued.append(kw)
    )
    with django_capture_on_commit_callbacks(execute=True):
        _bump_storefront_cache_on_config_save(Tenant, SimpleNamespace(schema_name="s29c_ok"), None)
    assert queued == []


@_TODO
@pytest.mark.django_db
def test_queue_failure_is_logged_not_raised(
    monkeypatch, caplog, django_capture_on_commit_callbacks
):
    from types import SimpleNamespace

    from apps.tenants import tasks
    from apps.tenants.apps import _bump_storefront_cache_on_config_save
    from apps.tenants.models import Tenant

    def down(**kw):
        raise ConnectionError("broker down")

    monkeypatch.setattr(pagecache, "bump_storefront_cache", lambda s: False)
    monkeypatch.setattr(tasks.bump_storefront_cache_task, "apply_async", down)
    with caplog.at_level(logging.ERROR, logger="apps.tenants.apps"):
        with django_capture_on_commit_callbacks(execute=True):
            _bump_storefront_cache_on_config_save(
                Tenant, SimpleNamespace(schema_name="s29c_broker"), None
            )
    assert any("s29c_broker" in r.getMessage() for r in caplog.records)


@_TODO
def test_task_retries_a_failed_bump_a_bounded_number_of_times(monkeypatch):
    from apps.tenants import tasks

    calls = []
    monkeypatch.setattr(pagecache, "bump_storefront_cache", lambda s: calls.append(s) or False)
    result = tasks.bump_storefront_cache_task.apply(kwargs={"schema": "s29c_t"})
    assert result.failed()
    assert len(calls) == 1 + tasks.bump_storefront_cache_task.max_retries
    assert 1 < len(calls) <= 10


@_TODO
def test_task_succeeds_when_bump_succeeds(monkeypatch):
    from apps.tenants import tasks

    calls = []
    monkeypatch.setattr(pagecache, "bump_storefront_cache", lambda s: calls.append(s) or True)
    result = tasks.bump_storefront_cache_task.apply(kwargs={"schema": "s29c_t2"})
    assert result.successful() and calls == ["s29c_t2"]


# ───────── (4) лог «stale photo» ─────────


@_TODO
def test_stale_photo_log_names_schema_and_both_urls(caplog):
    from django.db import connection

    from apps.core import views

    saved = {"sections": [{"key": "image", "id": "ph1", "data": {"url": "/old.jpg"}}]}
    fresh = {"sections": [{"key": "image", "id": "ph1", "data": {"url": "/new.jpg"}}]}
    with caplog.at_level(logging.INFO, logger="apps.core.views"):
        views._keep_fresh_cblock_photo(saved, fresh, {"cb_ph1_url0": "/old.jpg"})
    msg = next(r.getMessage() for r in caplog.records if "stale photo" in r.getMessage())
    assert "/old.jpg" in msg and "/new.jpg" in msg
    assert str(connection.schema_name) in msg


# ───────── (6) адрес фото C-блока ─────────


@_TODO
@pytest.mark.parametrize(
    "url",
    ["", "/media/cblock/a.jpg", "/static/demo/photos/x.webp", "/old.jpg"],
)
def test_own_photo_urls_are_accepted(url):
    assert siteconfig.photo_url_ok(url) is True


@pytest.mark.parametrize(
    "url",
    [
        "https://tracker.example/pixel.gif",
        "http://tracker.example/pixel.gif",
        "//tracker.example/pixel.gif",
        "/\\tracker.example/pixel.gif",
        "javascript:alert(1)",
        "data:image/gif;base64,R0lGOD",
        "media/a.jpg",
        "/media/" + "a" * 600 + ".jpg",
    ],
)
@_TODO
def test_foreign_or_oversized_photo_urls_are_refused(url):
    assert siteconfig.photo_url_ok(url) is False


@_TODO
def test_https_on_storage_host_is_accepted(monkeypatch):
    from django.core.files.storage import default_storage

    monkeypatch.setattr(
        default_storage, "url", lambda name: f"https://bucket.objects.example/{name}"
    )
    assert siteconfig.photo_url_ok("https://bucket.objects.example/cblock/a.jpg") is True
    assert siteconfig.photo_url_ok("http://bucket.objects.example/cblock/a.jpg") is False
    assert siteconfig.photo_url_ok("https://other.example/cblock/a.jpg") is False


@_TODO
@pytest.mark.parametrize("btype", ["image", "image_text"])
def test_studio_save_refuses_a_foreign_photo_url_with_a_note(btype):
    from apps.core import views

    notes = []
    post = {"cb_b1_url": "https://tracker.example/p.gif"}
    data = views._read_cblock_data(post, "b1", btype, notes, stored={"url": "/media/old.jpg"})
    assert data["url"] == "/media/old.jpg"
    assert notes and any("URL" in str(n) for n in notes)


def test_studio_save_keeps_an_unchanged_stored_external_url():
    from apps.core import views

    notes = []
    old = "https://cdn.example/legacy.jpg"
    data = views._read_cblock_data({"cb_b1_url": old}, "b1", "image", notes, stored={"url": old})
    assert data["url"] == old and notes == []


def test_studio_save_accepts_an_own_media_url():
    from apps.core import views

    notes = []
    data = views._read_cblock_data(
        {"cb_b1_url": "/media/cblock/new.jpg"}, "b1", "image", notes, stored={"url": ""}
    )
    assert data["url"] == "/media/cblock/new.jpg" and notes == []


@_TODO
def test_photo_patch_checks_the_url_through_the_one_helper():
    src = ast.unparse(_func("apps/core/views.py", "site_cblock_photo_edit"))
    assert "photo_url_ok" in src
    src = ast.unparse(_func("apps/core/views.py", "_read_cblock_data"))
    assert "photo_url_ok" in src or "check_photo_url" in src

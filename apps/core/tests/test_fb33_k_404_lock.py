"""FB-33 стопка 20, срез K, пункт 9.10: прогрев кэша 404 витрины под блокировкой.

При промахе запись 404 рисует и кладёт один запрос — тот, кто взял замок (`cache.add`).
Остальные не ждут (сон занял бы синхронный воркер): рисуют страницу сами и в кэш не пишут.
HEAD замок не берёт; держатель после `add` перечитывает кэш.
Замок снимается после записи и при сбое рендера.
"""

import logging
import uuid
from unittest import mock

import pytest
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache import cache
from django.http import HttpResponse
from django.test import RequestFactory
from django.utils import translation

from apps.core import pagecache
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _cached(settings):
    settings.PUBLIC_PAGE_CACHE_TTL = 60


def _req():
    req = RequestFactory().get("/gibt-es-nicht-k/", HTTP_HOST=f"{uuid.uuid4().hex}.test")
    SessionMiddleware(lambda r: None).process_request(req)
    req.user = AnonymousUser()
    req.tenant = TenantFactory.build(schema_name=f"k_{uuid.uuid4().hex[:10]}")
    req.LANGUAGE_CODE = "de"
    return req


def _key(req):
    return pagecache._nf_key(req.tenant.schema_name, "de", req.get_host())


def _page(body=b"<p>404 k</p>"):
    resp = HttpResponse(body, status=404)
    resp["Vary"] = "Accept-Language"
    return resp


class _Renders:
    def __init__(self, body=b"<p>404 k</p>"):
        self.calls = 0
        self.body = body

    def __call__(self):
        self.calls += 1
        return _page(self.body)


def _call(req, render):
    with translation.override("de"):
        return pagecache.cached_not_found(req, render)


class _CacheSpy:
    """Обёртка кэша: пишет вызовы `add` и даёт подмешать действие перед ним."""

    def __init__(self, before_add=None, add_error=None):
        self.adds = []
        self.before_add = before_add
        self.add_error = add_error

    def add(self, key, *args, **kwargs):
        self.adds.append(key)
        if self.add_error is not None:
            raise self.add_error
        if self.before_add is not None:
            self.before_add()
        return cache.add(key, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(cache, name)


def test_busy_lock_renders_at_once_without_sleep_or_write(monkeypatch):
    """Замок занят — не ждём (сон занял бы синхронный воркер): рисуем сами, в кэш не пишем."""
    req = _req()
    key = _key(req)
    assert cache.add(f"{key}:lock", 1, 30)
    sleep = mock.Mock()
    monkeypatch.setattr(pagecache.time, "sleep", sleep)
    render = _Renders()
    resp = _call(req, render)
    assert sleep.call_count == 0, "запрос без замка спит в потоке воркера"
    assert render.calls == 1 and resp.status_code == 404
    assert cache.get(key) is None, "запрос без замка записал 404 в кэш"


def test_after_holder_wrote_next_request_takes_the_entry():
    req = _req()
    key = _key(req)
    assert cache.add(f"{key}:lock", 1, 30)
    cache.set(key, pagecache._pack(_page(b"<p>from holder</p>")), 60)
    render = _Renders()
    resp = _call(req, render)
    assert render.calls == 0
    assert resp.status_code == 404 and b"from holder" in resp.content


def test_head_does_not_take_the_lock(monkeypatch):
    """HEAD запись не пишет — замок ему незачем: параллельный GET остался бы без записи."""
    req = _req()
    req.method = "HEAD"
    key = _key(req)
    spy = _CacheSpy()
    monkeypatch.setattr(pagecache, "cache", spy)
    render = _Renders()
    resp = _call(req, render)
    assert render.calls == 1 and resp.status_code == 404
    assert f"{key}:lock" not in spy.adds, "HEAD взял замок прогрева 404"
    assert cache.get(f"{key}:lock") is None


def test_holder_rechecks_cache_after_taking_lock(monkeypatch):
    """Запись появилась между промахом и `add` — держатель отдаёт её, а не рисует заново."""
    req = _req()
    key = _key(req)
    ready = pagecache._pack(_page(b"<p>raced in</p>"))
    spy = _CacheSpy(before_add=lambda: cache.set(key, ready, 60))
    monkeypatch.setattr(pagecache, "cache", spy)
    render = _Renders()
    resp = _call(req, render)
    assert render.calls == 0, "держатель замка не перечитал кэш после add"
    assert resp.status_code == 404 and b"raced in" in resp.content
    assert cache.get(f"{key}:lock") is None, "замок не снят"


def test_lock_failure_fails_open_with_warning(monkeypatch, caplog):
    """Сбой `cache.add` — страница рисуется (без замка), в журнал WARNING."""
    req = _req()
    monkeypatch.setattr(pagecache, "_nf_warned_at", {})
    monkeypatch.setattr(pagecache, "cache", _CacheSpy(add_error=ConnectionError("redis")))
    render = _Renders()
    with caplog.at_level(logging.WARNING, logger="apps.core.pagecache"):
        resp = _call(req, render)
    assert render.calls == 1 and resp.status_code == 404
    assert any(
        r.levelno == logging.WARNING and "404 cache lock failed" in r.getMessage()
        for r in caplog.records
    )


def test_lock_holder_writes_and_releases():
    req = _req()
    key = _key(req)
    render = _Renders()
    _call(req, render)
    assert render.calls == 1
    assert cache.get(key) is not None
    assert cache.get(f"{key}:lock") is None


def test_lock_released_when_render_fails():
    req = _req()
    key = _key(req)

    def broken():
        raise RuntimeError("render")

    with pytest.raises(RuntimeError):
        _call(req, broken)
    assert cache.get(f"{key}:lock") is None

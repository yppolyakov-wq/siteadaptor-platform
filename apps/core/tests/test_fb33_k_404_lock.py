"""FB-33 стопка 20, срез K, пункт 9.10: прогрев кэша 404 витрины под блокировкой.

При промахе запись 404 рисует и кладёт один запрос — тот, кто взял замок (`cache.add`).
Остальные коротко ждут готовую запись; не дождались — рисуют страницу сами, но в кэш не пишут.
Замок снимается после записи и при сбое рендера.
"""

import uuid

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


def test_waiter_takes_the_entry_of_the_lock_holder(monkeypatch):
    """Замок держит другой запрос; пока ждём, он кладёт запись — свой рендер не нужен."""
    req = _req()
    key = _key(req)
    assert cache.add(f"{key}:lock", 1, 30)
    ready = pagecache._pack(_page(b"<p>from holder</p>"))

    def sleep(_s):
        cache.set(key, ready, 60)

    monkeypatch.setattr(pagecache.time, "sleep", sleep)
    render = _Renders()
    resp = _call(req, render)
    assert render.calls == 0, "ждущий запрос нарисовал 404 сам при чужом прогреве"
    assert resp.status_code == 404 and b"from holder" in resp.content


def test_waiter_that_timed_out_renders_without_writing(monkeypatch):
    req = _req()
    key = _key(req)
    assert cache.add(f"{key}:lock", 1, 30)
    monkeypatch.setattr(pagecache.time, "sleep", lambda _s: None)
    render = _Renders()
    resp = _call(req, render)
    assert render.calls == 1 and resp.status_code == 404
    assert cache.get(key) is None, "запрос без замка записал 404 в кэш"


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

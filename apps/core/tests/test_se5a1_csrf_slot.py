"""SE-5a.1 A: CSRF-токен и nonce CSP вне кэшированного тела — метки и подстановка на выдаче.

Стек собран вручную (Session → Csrf → CSP → Messages → вьюха): у `RequestFactory` нет ни
`request.csp_nonce`, ни Csrf-middleware, а тенант-хост через `Client` потребовал бы домена.
"""

import logging
import re
from types import SimpleNamespace
from unittest import mock

import pytest
from django.conf import settings
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache import cache
from django.http import Http404, HttpResponse, JsonResponse
from django.middleware.csrf import CsrfViewMiddleware
from django.template import engines
from django.template.response import TemplateResponse
from django.test import RequestFactory, override_settings

from apps.core import pagecache
from apps.core.middleware import CSPReportOnlyMiddleware

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
CSP = "default-src 'self'; script-src 'self' 'unsafe-inline'"
ON = {"CACHES": LOCMEM, "PUBLIC_PAGE_CACHE_TTL": 60, "CSP_REPORT_ONLY": CSP}
HEADER = "Content-Security-Policy-Report-Only"
PAGE = (
    '<form method="post">{% csrf_token %}</form><form>{% csrf_token %}</form>'
    '<script{% if request.csp_nonce %} nonce="{{ request.csp_nonce }}"{% endif %}></script>'
)
NONCE_ONLY = '<p>404</p><script nonce="{{ request.csp_nonce }}"></script>'
SLOT = re.compile(rb"sfslot-")
_TOKEN = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')
_NONCE = re.compile(r'nonce="([^"]*)"')
_DECORATORS = [pagecache.cache_storefront_page, pagecache.cache_public_page]


def _render(source, request):
    """Шаблон с процессорами контекста; тенант-заглушку на время рендера прячем — процессоры
    витрины читают с него настройки сайта, а здесь нужен только `csrf_slot`."""
    tenant = request.__dict__.pop("tenant", None)
    try:
        return engines["django"].from_string(source).render({}, request)
    finally:
        if tenant is not None:
            request.tenant = tenant


def _page_view(calls=None, source=PAGE):
    def view(request):
        if calls is not None:
            calls.append(1)
        return HttpResponse(_render(source, request))

    return view


def _send(view, *, cookies=None, method="get", path="/", data=None, seen=None):
    """Запрос через ручной стек middleware; `seen` получает запрос, каким его видела вьюха."""

    def inner(request):
        request.tenant = SimpleNamespace(schema_name="se5a1")
        if seen is not None:
            seen["req"] = request
        return view(request)

    handler = SessionMiddleware(
        CsrfViewMiddleware(CSPReportOnlyMiddleware(MessageMiddleware(inner)))
    )
    request = getattr(RequestFactory(), method)(path, data or {})
    request.COOKIES.update(cookies or {})
    return handler(request)


def _tokens(response):
    return _TOKEN.findall(response.content.decode())


def _header_nonce(response):
    found = re.search(r"'nonce-([^']+)'", response.get(HEADER, ""))
    return found.group(1) if found else None


def _csrf_cookie(response):
    return response.cookies[settings.CSRF_COOKIE_NAME].value


def _post_ok(token, cookie):
    """POST без JS с токеном из тела и кукой из ответа проходит проверку CSRF (не 403)."""
    request = RequestFactory().post("/x/", {"csrfmiddlewaretoken": token})
    request.COOKIES[settings.CSRF_COOKIE_NAME] = cookie
    mw = CsrfViewMiddleware(lambda r: HttpResponse("ok"))
    mw.process_request(request)
    return mw.process_view(request, lambda r: None, (), {}) is None


def _only_record():
    """Единственная запись страницы в locmem (ключ собирает сам декоратор)."""
    store = cache._cache
    keys = [k for k in store if "page2:" in k or "sf404:" in k]
    assert len(keys) == 1, keys
    return cache.get(keys[0].split(":", 2)[2])


# ── 1–2. Страница с формой кэшируется, токен у каждого свой ─────────────────────────


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_page_with_form_is_cached_and_record_holds_slots_not_secrets(decorator):
    cache.clear()
    calls = []
    view = decorator(_page_view(calls))
    first = _send(view)
    second = _send(view)
    assert len(calls) == 1, "второй запрос обязан прийти из кэша"
    record = _only_record()
    assert len(record) == 4 and SLOT.search(record[0])
    assert {kind for kind, _label in record[3]} == {"csrf", "nonce"}
    # §6.1 п.1: в записи нет ни токена, ни nonce первого ответа
    assert _tokens(first)[0].encode() not in record[0]
    assert _header_nonce(first).encode() not in record[0]
    for response in (first, second):
        assert not SLOT.search(response.content)
        assert len(_tokens(response)) == 2 and len(set(_tokens(response))) == 1


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_two_visitors_get_own_tokens_cookies_and_can_post(decorator):
    cache.clear()
    calls = []
    view = decorator(_page_view(calls))
    _send(view)
    a, b = _send(view), _send(view)
    assert len(calls) == 1, "оба посетителя обязаны получить страницу из кэша"
    assert _tokens(a)[0] != _tokens(b)[0], "маска на каждый ответ своя (BREACH)"
    assert _csrf_cookie(a) != _csrf_cookie(b), "секрет у каждого посетителя свой"
    for response in (a, b):
        assert _post_ok(_tokens(response)[0], _csrf_cookie(response))
    assert not _post_ok(_tokens(a)[0], _csrf_cookie(b)), "чужой токен не подходит"
    # посетитель с кукой: секрет прежний, маска новая, POST проходит
    again = _send(view, cookies={settings.CSRF_COOKIE_NAME: _csrf_cookie(a)})
    assert _tokens(again)[0] != _tokens(a)[0]
    assert _post_ok(_tokens(again)[0], _csrf_cookie(a))


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_get_token_is_called_once_per_response(decorator):
    cache.clear()
    view = decorator(_page_view())
    _send(view)
    with mock.patch.object(pagecache, "get_token", wraps=pagecache.get_token) as spy:
        _send(view)
        assert spy.call_count == 1
        _send(view)
        assert spy.call_count == 2


# ── 3. Метки нет ни в одном ответе ─────────────────────────────────────────────────


def _uncached_cookie(request):
    response = HttpResponse(_render(PAGE, request))
    response.set_cookie("own", "1")
    return response


def _uncached_flash(request):
    from django.contrib import messages

    messages.info(request, "Gesendet")
    return HttpResponse(_render(PAGE, request))


def _uncached_session(request):
    request.session["cart"] = {"1": 1}
    return HttpResponse(_render(PAGE, request))


def _uncached_no_store(request):
    response = HttpResponse(_render(PAGE, request))
    response.no_store = True
    return response


def _uncached_status(request):
    return HttpResponse(_render(PAGE, request), status=410)


@pytest.mark.parametrize("decorator", _DECORATORS)
@pytest.mark.parametrize(
    "inner",
    [_uncached_cookie, _uncached_flash, _uncached_session, _uncached_no_store, _uncached_status],
)
@override_settings(**ON)
def test_uncached_miss_is_filled_too(decorator, inner):
    """Л3: промах, не попавший в кэш, рисовался в режиме метки — подстановка обязательна."""
    cache.clear()
    with mock.patch.object(pagecache, "get_token", wraps=pagecache.get_token) as spy:
        response = _send(decorator(inner))
    assert spy.call_count == 1, "страница рисовалась не в режиме метки"
    assert not SLOT.search(response.content)
    assert _post_ok(_tokens(response)[0], _csrf_cookie(response))
    assert _header_nonce(response) == _NONCE.findall(response.content.decode())[0]
    assert not [k for k in cache._cache if "page2:" in k], "личный ответ попал в кэш"


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_http404_and_lazy_response_leave_no_mode_behind(decorator):
    """Л4: режим метки и подмена nonce сняты в finally; ленивый рендер идёт вне режима."""
    cache.clear()
    seen = {}

    def boom(request):
        seen["nonce_inside"] = request.csp_nonce
        raise Http404

    with pytest.raises(Http404):
        _send(decorator(boom), seen=seen)
    request = seen["req"]
    assert not hasattr(request, "_pagecache_slots")
    assert type(request.csp_nonce).__name__ == "CSPNonce"

    def lazy(request):
        return TemplateResponse(request, engines["django"].from_string(PAGE))

    def rendered(request):
        response = decorator(lazy)(request)
        del request.tenant  # процессоры витрины читают с тенанта настройки — здесь не нужны
        return response.render()

    response = _send(rendered)
    assert not SLOT.search(response.content)
    assert _post_ok(_tokens(response)[0], _csrf_cookie(response))
    assert _header_nonce(response) == _NONCE.findall(response.content.decode())[0]
    assert not [k for k in cache._cache if "page2:" in k]


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_nonce_is_swapped_only_while_the_view_runs(decorator):
    cache.clear()
    seen = {}

    def view(request):
        seen["inside"] = str(request.csp_nonce)
        seen["truthy"] = bool(request.csp_nonce)
        seen["callable"] = callable(request.csp_nonce)
        return HttpResponse("x")

    _send(decorator(view), seen=seen)
    assert pagecache.SLOT_RE.fullmatch(seen["inside"].encode())
    assert seen["truthy"] and not seen["callable"]
    assert type(seen["req"].csp_nonce).__name__ == "CSPNonce"
    assert not hasattr(seen["req"], "_pagecache_slots")


# ── 4. Белый список кук ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("decorator", _DECORATORS)
@pytest.mark.parametrize(
    "name",
    ["sessionid", "rueckruf", "messages", "coupon", "", "csrftoken2"],
)
@override_settings(**ON)
def test_foreign_cookie_neither_reads_nor_writes_cache(decorator, name):
    """Л5, Л6: любая кука вне белого списка (в т.ч. кука пустой сессии) — мимо кэша."""
    cache.clear()
    calls = []
    view = decorator(_page_view(calls, source="shared"))
    _send(view, cookies={name: "x" * 32})
    assert not [k for k in cache._cache if "page2:" in k], "запрос с чужой кукой записал кэш"
    _send(view)  # аноним без кук кладёт запись
    _send(view, cookies={name: "x" * 32})
    assert len(calls) == 3, "запрос с чужой кукой прочитал кэш"


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_csrf_and_language_cookies_keep_the_cache(decorator):
    cache.clear()
    calls = []
    view = decorator(_page_view(calls))
    first = _send(view)
    cookies = {settings.CSRF_COOKIE_NAME: _csrf_cookie(first), settings.LANGUAGE_COOKIE_NAME: "de"}
    _send(view, cookies=cookies)
    assert len(calls) == 1


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON, CSRF_COOKIE_NAME="__Host-csrftoken")
def test_cookie_names_come_from_settings_at_call_time(decorator):
    """§6.1 п.3: в проде имя — `__Host-csrftoken`; старая `csrftoken` — чужая (цена)."""
    cache.clear()
    calls = []
    view = decorator(_page_view(calls))
    first = _send(view)
    _send(view, cookies={"__Host-csrftoken": first.cookies["__Host-csrftoken"].value})
    assert len(calls) == 1
    _send(view, cookies={"csrftoken": "x" * 32})
    assert len(calls) == 2


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_malformed_csrf_cookie_miss_is_not_cached(decorator):
    """§6.1 п.10: кука CSRF неверного формата ставит флаг в process_request — не кэшируем."""
    cache.clear()
    calls = []
    view = decorator(_page_view(calls))
    for _ in range(2):
        response = _send(view, cookies={settings.CSRF_COOKIE_NAME: "bad"})
        assert not SLOT.search(response.content)
    assert len(calls) == 2


# ── 6. Машинные ресурсы ────────────────────────────────────────────────────────────


@override_settings(**ON)
def test_machine_resource_is_byte_identical_and_untouched():
    """Л19, §6.1 п.5: JSON меток не несёт — тело байт-в-байт, get_token не зван, private нет."""
    from apps.core.machine_http import machine_resource

    cache.clear()
    calls = []

    def feed(request):
        calls.append(1)
        return JsonResponse({"items": [1, 2], "note": "sfslot"})

    view = machine_resource(pagecache.cache_public_page(feed))
    with mock.patch.object(pagecache, "get_token") as spy:
        first, second = _send(view), _send(view)
    assert len(calls) == 1 and not spy.called
    assert first.content == second.content == b'{"items": [1, 2], "note": "sfslot"}'
    for response in (first, second):
        assert "private" not in response["Cache-Control"] and "public" in response["Cache-Control"]
        assert settings.CSRF_COOKIE_NAME not in response.cookies


# ── 7. Страница 404 ────────────────────────────────────────────────────────────────


def _nf(render):
    return lambda request: pagecache.cached_not_found(request, lambda: render(request))


def _nf_page(calls):
    def render(request):
        calls.append(1)
        return HttpResponse(_render(NONCE_ONLY, request), status=404)

    return render


@override_settings(**ON)
def test_not_found_hit_carries_own_nonce_and_no_csrf():
    cache.clear()
    calls = []
    view = _nf(_nf_page(calls))
    responses = [_send(view, path="/a/"), _send(view, path="/b/"), _send(view, path="/c/")]
    head = _send(view, method="head", path="/d/")
    assert len(calls) == 1
    record = _only_record()
    assert [kind for kind, _label in record[3]] == ["nonce"]
    nonces = set()
    for response in [*responses, head]:
        assert response.status_code == 404 and not SLOT.search(response.content)
        body = _NONCE.findall(response.content.decode())[0]
        assert body and body == _header_nonce(response)
        nonces.add(body)
        assert settings.CSRF_COOKIE_NAME not in response.cookies, "CSRF-кука боту на 404"
        assert "private" in response["Cache-Control"]
    assert len(nonces) == 4


@override_settings(**ON)
def test_not_found_reread_under_lock_is_filled():
    """§6.1 п.4: запись появилась между промахом и замком — вторая точка возврата."""
    cache.clear()
    calls = []
    view = _nf(_nf_page(calls))
    _send(view)
    record = _only_record()
    real_read = pagecache._read_not_found
    reads = []

    def racing(key):
        reads.append(1)
        return None if len(reads) == 1 else real_read(key)

    with mock.patch.object(pagecache, "_read_not_found", side_effect=racing):
        response = _send(view)
    assert len(calls) == 1 and len(reads) == 2 and record
    assert not SLOT.search(response.content)
    assert _NONCE.findall(response.content.decode())[0] == _header_nonce(response)


@override_settings(**ON)
def test_not_found_paths_without_record_and_render_failure():
    """Пути без записи (кука, HEAD-промах, чужой замок) — без режима; сбой render() режим снимает."""
    cache.clear()
    calls = []
    view = _nf(_nf_page(calls))
    for kwargs in ({"cookies": {"x": "1"}}, {"method": "head"}):
        response = _send(view, **kwargs)
        assert not SLOT.search(response.content)
        assert _NONCE.findall(response.content.decode())[0] == _header_nonce(response)
    with mock.patch.object(pagecache, "_take_not_found_lock", return_value=False):
        response = _send(view)
    assert not SLOT.search(response.content)
    assert _NONCE.findall(response.content.decode())[0] == _header_nonce(response)
    assert not [k for k in cache._cache if "sf404:" in k and not k.endswith(":lock")]
    seen = {}

    def boom(request):
        raise RuntimeError("block failed")

    with pytest.raises(RuntimeError):
        _send(_nf(boom), seen=seen)
    assert type(seen["req"].csp_nonce).__name__ == "CSPNonce"
    assert not hasattr(seen["req"], "_pagecache_slots")


@override_settings(**ON)
def test_not_found_mode_has_no_csrf_slot():
    """Л9: на 404 метки токена нет — `{% csrf_token %}` там дал бы настоящий токен и не кэш."""
    cache.clear()
    calls = []

    def with_form(request):
        calls.append(1)
        return HttpResponse(_render(PAGE, request), status=404)

    for _ in range(2):
        response = _send(_nf(with_form))
        assert not SLOT.search(response.content)
        assert _post_ok(_tokens(response)[0], _csrf_cookie(response)), "токен на 404 не настоящий"
    assert len(calls) == 2, "404 с токеном попала в кэш"
    assert not [k for k in cache._cache if "sf404:" in k and not k.endswith(":lock")]


# ── 8, 10. Nonce и Cache-Control ───────────────────────────────────────────────────


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_nonce_in_body_equals_header_on_miss_and_hit(decorator):
    cache.clear()
    view = decorator(_page_view(source=NONCE_ONLY))
    miss, hit1, hit2 = _send(view), _send(view), _send(view)
    bodies = []
    for response in (miss, hit1, hit2):
        body = _NONCE.findall(response.content.decode())[0]
        assert body == _header_nonce(response)
        bodies.append(body)
        # подстановка только nonce: токен не зван, куки нет, но ответ — private
        assert settings.CSRF_COOKIE_NAME not in response.cookies
        assert response["Cache-Control"] == "private"
    assert len(set(bodies)) == 3


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_filled_response_is_private_and_length_is_right(decorator):
    cache.clear()

    def view(request):
        response = HttpResponse(_render(PAGE, request))
        response["Content-Length"] = str(len(response.content))
        return response

    wrapped = decorator(view)
    for response in (_send(wrapped), _send(wrapped)):
        assert "private" in response["Cache-Control"]
        assert "Cookie" in response["Vary"]
        # Л13: чужой Content-Length снят
        assert "Content-Length" not in response or int(response["Content-Length"]) == len(
            response.content
        )


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_response_without_slots_gets_no_cache_control(decorator):
    cache.clear()
    view = decorator(_page_view(source="<p>plain</p>"))
    for response in (_send(view), _send(view)):
        assert "Cache-Control" not in response
        assert response.content == b"<p>plain</p>"
        assert settings.CSRF_COOKIE_NAME not in response.cookies


# ── 11. Формат записи, чужой процесс, сбой подстановки ─────────────────────────────


def _key(decorator):
    request = RequestFactory().get("/")
    host = pagecache._cache_host(request)
    if decorator is pagecache.cache_storefront_page:
        return pagecache._sf_key(request, "se5a1", "de", host)
    return pagecache._pub_key(request, "de", host)


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_old_three_tuple_record_is_a_hit_without_slots(decorator):
    """Л11: записи в Redis на момент выката — кортеж из трёх — читаются как раньше."""
    cache.clear()
    cache.set(_key(decorator), (b"<p>old</p>", "text/html", ""), 60)
    calls = []
    response = _send(decorator(_page_view(calls)))
    assert not calls and response.content == b"<p>old</p>"
    assert "Cache-Control" not in response


def test_pack_default_keeps_callers_working():
    response = HttpResponse("x")
    assert pagecache._pack(response)[:3] == (b"x", "text/html; charset=utf-8", "")


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_record_of_another_process_is_filled_by_its_own_slots(decorator):
    """Л12: два воркера — метки разные; подстановка идёт по меткам ИЗ ЗАПИСИ, не из модуля."""
    cache.clear()
    csrf, nonce = "sfslot-" + "a" * 32, "sfslot-" + "b" * 32
    assert csrf != pagecache.CSRF_SLOT and nonce != pagecache.NONCE_SLOT
    body = f'<input name="csrfmiddlewaretoken" value="{csrf}"><script nonce="{nonce}">'
    record = (body.encode(), "text/html", "", (("csrf", csrf), ("nonce", nonce)))
    cache.set(_key(decorator), record, 60)
    calls = []
    response = _send(decorator(_page_view(calls)))
    assert not calls and not SLOT.search(response.content)
    assert _post_ok(_tokens(response)[0], _csrf_cookie(response))
    assert _NONCE.findall(response.content.decode())[0] == _header_nonce(response)


def test_slots_are_distinct_unguessable_and_same_length():
    """§6.1 п.2: две строки `sfslot-<hex32>`, одной длины, ни одна не префикс другой."""
    csrf, nonce = pagecache.CSRF_SLOT, pagecache.NONCE_SLOT
    assert csrf != nonce and len(csrf) == len(nonce) == len("sfslot-") + 32
    for label in (csrf, nonce):
        assert isinstance(label, str) and pagecache.SLOT_RE.fullmatch(label.encode())


@pytest.mark.parametrize("decorator", _DECORATORS)
@pytest.mark.parametrize(
    ("stray", "slots"),
    [
        ("csrf", ()),  # метка процесса в теле есть, а в записи её нет
        ("nonce", (("csrf", "sfslot-" + "c" * 32),)),  # записана не та метка
        ("csrf", (("nonce", "sfslot-" + "c" * 32),)),
    ],
)
@override_settings(**ON)
def test_leftover_slot_logs_error_drops_record_and_renders_fresh(decorator, stray, slots, caplog):
    """§6.1 п.12–13: остаток СВОЕЙ метки после подстановки — ERROR, запись удалена, рендер заново
    без режима метки. Своя — метка процесса (`CSRF_SLOT`/`NONCE_SLOT`) или метка из записи."""
    cache.clear()
    pagecache._page_warned_at.clear()
    label = {"csrf": pagecache.CSRF_SLOT, "nonce": pagecache.NONCE_SLOT}[stray]
    record = (f'<input value="{label}">'.encode(), "text/html", "", slots)
    key = _key(decorator)
    cache.set(key, record, 60)
    calls = []
    seen = {}
    caplog.set_level(logging.ERROR, logger="apps.core.pagecache")
    response = _send(decorator(_page_view(calls, source=PAGE)), seen=seen)
    assert calls == [1] and not SLOT.search(response.content)
    assert _post_ok(_tokens(response)[0], _csrf_cookie(response)), (
        "повторный рендер — в режиме метки"
    )
    assert not hasattr(seen["req"], "_pagecache_slots")
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and "'/'" in errors[0].getMessage()
    assert cache.get(key) is None, "битая запись осталась — ERROR повторялся бы до TTL"


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_leftover_error_names_the_record_key(decorator, caplog):
    """Ревью A (silent M2): путь главной у всех тенантов `/` — в ERROR идёт ключ записи
    (хост и схема), иначе виновника не найти."""
    cache.clear()
    pagecache._page_warned_at.clear()
    key = _key(decorator)
    cache.set(key, (pagecache.CSRF_SLOT.encode(), "text/html", "", ()), 60)
    caplog.set_level(logging.ERROR, logger="apps.core.pagecache")
    _send(decorator(_page_view()))
    (error,) = [r for r in caplog.records if r.levelno == logging.ERROR]
    message = error.getMessage()
    assert key in message and "testserver" in message
    if decorator is pagecache.cache_storefront_page:
        assert "se5a1" in message
    assert error.exc_info is None, "остаток метки — не исключение, трейсбек тут шум"


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_foreign_full_pattern_in_record_is_text(decorator, caplog):
    """§6.1 п.13: чужой `sfslot-<hex32>` в записи (не метка записи и не метка процесса) — текст:
    хит отдаётся как есть, без ERROR и без удаления записи."""
    cache.clear()
    pagecache._page_warned_at.clear()
    stray = "sfslot-" + "d" * 32
    key = _key(decorator)
    for slots in ((), (("nonce", "sfslot-" + "c" * 32),)):
        cache.set(key, (f"<p>{stray}</p>".encode(), "text/html", "", slots), 60)
        calls = []
        caplog.set_level(logging.ERROR, logger="apps.core.pagecache")
        response = _send(decorator(_page_view(calls)))
        assert not calls and stray.encode() in response.content
        assert not caplog.records and cache.get(key) is not None


def _nf_cache_key():
    request = RequestFactory().get("/")
    return pagecache._nf_key("se5a1", "de", pagecache._cache_host(request))


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_error_windows_are_split_by_reason_and_layer(decorator, caplog):
    """Ревью A (silent M1): остаток метки на 404 не глушит ни остаток на странице, ни исключение
    подстановки на странице; у исключения свой текст и трейсбек."""
    cache.clear()
    pagecache._page_warned_at.clear()
    pagecache._nf_warned_at.clear()
    caplog.set_level(logging.ERROR, logger="apps.core.pagecache")
    leftover = (pagecache.NONCE_SLOT.encode(), "text/html", "", ())
    cache.set(_nf_cache_key(), leftover, 60)
    _send(_nf(_nf_page([])), path="/kaputt/")
    cache.set(_key(decorator), leftover, 60)
    _send(decorator(_page_view()))
    good = (pagecache.CSRF_SLOT.encode(), "text/html", "", (("csrf", pagecache.CSRF_SLOT),))
    cache.set(_key(decorator), good, 60)
    calls = []
    with mock.patch.object(pagecache, "get_token", side_effect=[RuntimeError("csrf down"), "tok"]):
        response = _send(decorator(_page_view(calls, source="<p>fresh</p>")))
    assert calls == [1] and response.content == b"<p>fresh</p>"
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 3, [r.getMessage() for r in errors]
    assert [bool(r.exc_info) for r in errors] == [False, False, True]
    assert errors[2].exc_info[0] is RuntimeError
    assert errors[2].msg != errors[1].msg, "у исключения подстановки — свой текст"
    assert errors[0].msg != errors[1].msg or "sf404:" in errors[0].getMessage()
    # в своём окне повтор молчит
    cache.set(_key(decorator), leftover, 60)
    _send(decorator(_page_view()))
    assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 3


@override_settings(**ON)
def test_render_marked_is_reentrant():
    """Ревью A (silent L1): вложенный рендер в режиме метки возвращает режим и nonce внешнего,
    а не падает на `del` в `finally`."""
    request = RequestFactory().get("/")
    outer_nonce = object()
    request.csp_nonce = outer_nonce
    during = {}

    def inner():
        during["inner"] = request._pagecache_slots
        return HttpResponse("in")

    def outer():
        pagecache._render_marked(request, pagecache._NOT_FOUND_SLOTS, inner)
        during["after_inner"] = request._pagecache_slots
        during["nonce"] = request.csp_nonce
        return HttpResponse("out")

    pagecache._render_marked(request, pagecache._PAGE_SLOTS, outer)
    assert during["inner"] == pagecache._NOT_FOUND_SLOTS
    assert during["after_inner"] == pagecache._PAGE_SLOTS
    assert str(during["nonce"]) == pagecache.NONCE_SLOT, "внешний режим ещё идёт — nonce меткой"
    assert not hasattr(request, "_pagecache_slots") and request.csp_nonce is outer_nonce


@pytest.mark.parametrize("decorator", _DECORATORS)
@pytest.mark.parametrize(
    "slots",
    [
        (("csrf", ""),),
        (("csrf", "x"),),
        "csrf",
        (("csrf",),),
        None,
        (("csrf", b"sfslot-" + b"a" * 32),),
    ],
)
@override_settings(**ON)
def test_record_with_broken_slots_is_a_miss(decorator, slots):
    """Пустая метка в `replace` вставила бы токен между всеми символами — запись = промах."""
    cache.clear()
    cache.set(_key(decorator), (b"<p>poisoned</p>", "text/html", "", slots), 60)
    calls = []
    response = _send(decorator(_page_view(calls, source="<p>fresh</p>")))
    assert calls == [1] and response.content == b"<p>fresh</p>"


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_plain_prefix_in_business_text_is_not_a_failure(decorator, caplog):
    """§6.1 п.13: остаток ищем ТОЧНЫМИ метками — ни слово `sfslot-`, ни полный `sfslot-<hex32>`
    в тексте бизнеса кэшу не мешают (иначе текст бизнеса выключал бы кэш общей страницы)."""
    cache.clear()
    pagecache._page_warned_at.clear()
    calls = []
    full = "sfslot-" + "e" * 32
    assert pagecache.SLOT_RE.fullmatch(full.encode())
    view = decorator(_page_view(calls, source=f"<p>sfslot-angebot {full}</p>" + PAGE))
    caplog.set_level(logging.ERROR, logger="apps.core.pagecache")
    _send(view)
    for _ in range(2):
        response = _send(view)
        assert b"sfslot-angebot" in response.content and full.encode() in response.content
        assert _post_ok(_tokens(response)[0], _csrf_cookie(response))
    assert len(calls) == 1 and not caplog.records
    assert full.encode() in _only_record()[0]


@pytest.mark.parametrize("decorator", _DECORATORS)
@override_settings(**ON)
def test_cache_backend_failure_warns_and_page_still_renders(decorator, caplog):
    """§6.1 п.7: сбой Redis не молчит — WARNING с окном на процесс, страница отдаётся."""
    cache.clear()
    pagecache._page_warned_at.clear()
    caplog.set_level(logging.WARNING, logger="apps.core.pagecache")
    view = decorator(_page_view())
    with (
        mock.patch.object(pagecache.cache, "get", side_effect=ConnectionError("down")),
        mock.patch.object(pagecache.cache, "set", side_effect=ConnectionError("down")),
    ):
        for _ in range(3):
            response = _send(view)
            assert response.status_code == 200 and not SLOT.search(response.content)
    assert len(caplog.records) == 2, "по одной записи на операцию (get, set) за окно"


@override_settings(**ON)
def test_hit_without_csp_nonce_fills_empty_string():
    """§6.1 п.12: у запроса нет `csp_nonce` (RequestFactory) — пустая строка, без ERROR."""
    cache.clear()
    view = pagecache.cache_public_page(_page_view(source=NONCE_ONLY))
    _send(view)
    request = RequestFactory().get("/")
    response = view(request)
    assert b'nonce=""' in response.content and not SLOT.search(response.content)


# ── Процессор ──────────────────────────────────────────────────────────────────────


def test_csrf_slot_processor_is_last_and_silent_outside_the_mode():
    """Л1: свой процессор стоит последним и вне режима метки ключ `csrf_token` не трогает."""
    from apps.core import context_processors

    names = settings.TEMPLATES[0]["OPTIONS"]["context_processors"]
    assert names[-1] == "apps.core.context_processors.csrf_slot"
    request = RequestFactory().get("/")
    assert context_processors.csrf_slot(request) == {}
    request._pagecache_slots = ("nonce",)  # режим 404: метки токена нет
    assert context_processors.csrf_slot(request) == {}
    request._pagecache_slots = ("csrf", "nonce")
    assert context_processors.csrf_slot(request) == {"csrf_token": pagecache.CSRF_SLOT}


def test_token_outside_the_mode_is_real():
    """TTL 0 (тесты, эталоны): режим не включается — `{% csrf_token %}` рисует настоящий токен."""
    response = _send(pagecache.cache_storefront_page(_page_view()))
    assert not SLOT.search(response.content)
    assert _post_ok(_tokens(response)[0], _csrf_cookie(response))


# ── Настоящая главная ──────────────────────────────────────────────────────────────


def _home_tenant(slug):
    from apps.catalog.models import Product
    from apps.tenants.tests.factories import TenantFactory

    tenant = TenantFactory(
        schema_name="public",
        slug=slug,
        name="SE5",
        disabled_modules=[],
        # id задан явно: без него id раздела случайный на каждый рендер (сохранённый конфиг его несёт)
        site_config={"sections": [{"key": "newsletter", "id": "se5news", "enabled": True}]},
    )
    Product.objects.create(
        name={"de": "Brot"}, base_price="2.00", is_active=True, is_featured=True, stock_quantity=5
    )
    return tenant


def _home(tenant, **kwargs):
    from apps.promotions import public_views

    def view(request):
        request.tenant = tenant
        return public_views.storefront_home(request)

    return _send(view, **kwargs)


def _normalized(response):
    body = response.content.decode()
    for token in set(_tokens(response)):
        body = body.replace(token, "X")
    nonce = _header_nonce(response)
    return body.replace(nonce, "X") if nonce else body


@pytest.mark.django_db
@override_settings(**ON, ROOT_URLCONF="config.urls_tenant")
def test_two_misses_of_real_home_are_equal_after_normalization():
    """Л10: кроме токена и nonce, в теле главной нет случайного — иначе оно стало бы общим."""
    tenant = _home_tenant("se5det")
    cache.clear()
    first = _home(tenant)
    cache.clear()
    second = _home(tenant)
    assert "csrfmiddlewaretoken" in first.content.decode()
    assert _normalized(first) == _normalized(second)


@pytest.mark.django_db
@override_settings(**ON, ROOT_URLCONF="config.urls_tenant")
def test_real_home_hit_serves_own_token_and_nonce():
    from apps.tenants import siteconfig

    tenant = _home_tenant("se5hit")
    cache.clear()
    miss = _home(tenant)
    with mock.patch.object(siteconfig, "normalize", side_effect=AssertionError("вьюха вызвана")):
        hit = _home(tenant)
    assert _normalized(miss) == _normalized(hit)
    for response in (miss, hit):
        assert not SLOT.search(response.content)
        assert _post_ok(_tokens(response)[0], _csrf_cookie(response))
        assert _header_nonce(response) in response.content.decode()
        assert "private" in response["Cache-Control"]
    assert _tokens(miss)[0] != _tokens(hit)[0] and _header_nonce(miss) != _header_nonce(hit)


@pytest.mark.django_db
@override_settings(**ON, ROOT_URLCONF="config.urls_tenant")
def test_design_preview_keeps_its_own_cache_control():
    """Предпросмотр дизайна идёт с query — мимо кэша и режима метки, заголовок его собственный."""
    tenant = _home_tenant("se5prev")
    cache.clear()
    response = _home(tenant, data={"preview": "1", "look": "x"})
    assert response["Cache-Control"] == "private, no-store"
    assert not SLOT.search(response.content)
    assert not [k for k in cache._cache if "page2:" in k]


# ── Ревью A: сканер шаблонов и машинные ресурсы ────────────────────────────────────


def test_templates_do_not_filter_token_or_nonce():
    """Ревью A (security): в режиме метки токен и nonce — МЕТКИ; фильтр после них (`|slice`,
    `|upper`, `|urlencode`…) испортил бы метку в записи — подстановка её не нашла бы, а
    посетитель получил бы обрезок вместо токена. Фильтров после них в шаблонах нет."""
    from pathlib import Path

    pattern = re.compile(r"\{\{\s*(?:csrf_token|request\.csp_nonce|csp_nonce)\s*\|")
    root = Path(settings.BASE_DIR) / "templates"
    files = list(root.rglob("*.html")) + list(root.rglob("*.txt")) + list(root.rglob("*.xml"))
    assert len(files) > 100, "сканер не нашёл шаблоны"
    found = [
        f"{path.relative_to(root)}:{number}"
        for path in files
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if pattern.search(line)
    ]
    assert not found, found
    assert pattern.search("{{ csrf_token|slice:':8' }}") and pattern.search(
        "{{request.csp_nonce|upper}}"
    )
    assert not pattern.search("{{ csrf_token }}") and not pattern.search("{{ request.csp_nonce }}")


@override_settings(**ON)
def test_machine_resource_does_not_put_public_over_private():
    """Ревью A: ответ с подстановкой (`private`) под `machine_resource` не становится `public` —
    общий кэш раздал бы чужой токен. Без `private` — как раньше: `public, max-age`."""
    from apps.core.machine_http import machine_resource

    def personal(request):
        response = HttpResponse("x")
        response["Cache-Control"] = "private"
        return response

    header = machine_resource(personal)(RequestFactory().get("/feed/"))["Cache-Control"]
    assert "private" in header and "public" not in header
    plain = machine_resource(lambda r: HttpResponse("x"))(RequestFactory().get("/feed/"))
    assert "public" in plain["Cache-Control"] and "max-age=60" in plain["Cache-Control"]


# ── Полный стек middleware (ревью A, django M2) ────────────────────────────────────


@pytest.mark.django_db
def test_full_stack_home_hit_tokens_pass_real_receivers(settings):
    """`django.test.Client` на хосте тенанта, настоящий стек middleware и настоящие приёмники:
    промах и хит двумя клиентами; токен из тела с кукой ответа проходит `CsrfViewMiddleware`
    (`enforce_csrf_checks`) на подписке и на сердечке; без токена — 403; `Content-Length`
    посчитан после подстановки; меток в теле нет."""
    import uuid

    from django.db import connections
    from django.test import Client

    from apps.catalog.models import Product
    from apps.tenants import siteconfig
    from apps.tenants.tests.factories import DomainFactory, TenantFactory

    settings.PUBLIC_PAGE_CACHE_TTL = 60
    # слаг — свой на прогон: хост входит в ключ, а Redis переживает прогон
    tenant = TenantFactory(
        disabled_modules=[],
        slug=f"se5a1-{uuid.uuid4().hex[:10]}",
        site_config={
            "wishlist": True,
            "sections": [{"key": "newsletter", "id": "se5news", "enabled": True}],
        },
    )
    domain = DomainFactory(tenant=tenant, domain=f"{tenant.slug}.siteadaptor.de")
    product = Product.objects.create(
        name={"de": "Brot"}, base_price="2.00", is_active=True, is_featured=True, stock_quantity=5
    )
    first, second = (Client(HTTP_HOST=domain.domain, enforce_csrf_checks=True) for _ in range(2))
    posts = {}
    # браузер на https шлёт Referer — без него строгая проверка отказала бы раньше токена
    extra = {"secure": True, "HTTP_REFERER": f"https://{domain.domain}/"}
    try:
        miss = first.get("/", secure=True)
        with mock.patch.object(siteconfig, "normalize", side_effect=AssertionError("не хит")):
            hit = second.get("/", secure=True)
        for name, client, page in (("miss", first, miss), ("hit", second, hit)):
            token = _tokens(page)[0]
            posts[name] = (
                client.post(
                    "/newsletter/",
                    {"csrfmiddlewaretoken": token, "email": f"{name}@se5a1.example"},
                    **extra,
                ),
                client.post(f"/merkzettel/{product.pk}/", {"csrfmiddlewaretoken": token}, **extra),
                client.post("/newsletter/", {"email": "x@se5a1.example"}, **extra),
            )
    finally:
        # TenantMainMiddleware оставляет соединение на схеме тенанта
        connections["default"].set_schema_to_public()
    for page in (miss, hit):
        assert page.status_code == 200 and not SLOT.search(page.content)
        assert int(page["Content-Length"]) == len(page.content)
        assert "private" in page["Cache-Control"]
        assert settings.CSRF_COOKIE_NAME in page.cookies
        assert _header_nonce(page) and _header_nonce(page) in page.content.decode()
        assert f"/merkzettel/{product.pk}/" in page.content.decode(), "сердечка на главной нет"
    assert _tokens(miss)[0] != _tokens(hit)[0] and _header_nonce(miss) != _header_nonce(hit)
    assert _csrf_cookie(miss) != _csrf_cookie(hit)
    for name, (signup, heart, bare) in posts.items():
        assert signup.status_code == 200, (name, signup.status_code)
        assert heart.status_code == 302, (name, heart.status_code)
        assert bare.status_code == 403, (name, bare.status_code)

"""Кэш публичных анонимных страниц (P2.2b) — выдача агрегатора/порталов.

Кэшируем целиком отрендеренный HTML только для GET без query-параметров
(первая страница выдачи — практически весь SEO- и пользовательский трафик;
cursor/utm/ch — мимо кэша). Ключ — host+path+язык (один и тот же path на
разных портальных хостах — разные страницы; язык приходит из cookie).

TTL — settings.PUBLIC_PAGE_CACHE_TTL (сек); 0 выключает кэш полностью (так
работают тесты вьюх — иначе они загрязняли бы друг друга отрендеренным HTML).
Инвалидация — только по TTL: выдача терпит минутную задержку, листинги и так
материализуются асинхронно. Fail-open: недоступный Redis не валит страницу.

FB-33 M5a-2: страница 404 витрины — `cached_not_found`, одна запись на хост + язык (тело без
пути), короткий TTL `NOT_FOUND_CACHE_TTL`.
"""

import logging
import time
from functools import wraps

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse
from django.http.request import split_domain_port
from django.utils import translation
from django.utils.cache import patch_vary_headers

logger = logging.getLogger(__name__)

#: FB-33 M5a-2: потолок TTL записи страницы 404, сек (рабочий — не больше PUBLIC_PAGE_CACHE_TTL)
NOT_FOUND_CACHE_TTL = 60
#: FB-33 K (9.10): замок прогрева записи 404 живёт не дольше, сек (держатель упал — истечёт)
NOT_FOUND_LOCK_TTL = 10
#: сколько запрос без замка ждёт готовую запись 404, сек, и за сколько проверок
NOT_FOUND_LOCK_WAIT = 0.5
NOT_FOUND_LOCK_POLLS = 5
#: не чаще одной записи журнала о сбое кэша 404 за столько секунд на процесс
NOT_FOUND_WARN_EVERY = 300
#: когда процесс в последний раз писал о сбое кэша 404 (time.monotonic) — окно на операцию
#: (`prepare`, `get`, `set`): отказ записи не прячется за отказом чтения
_nf_warned_at: dict[str, float] = {}


def _sf_version(schema: str) -> int:
    """SE-5a: текущая версия кэша витрины тенанта (часть ключа). Недоступный Redis → 0."""
    try:
        return cache.get(f"sfver:{schema}") or 0
    except Exception:  # noqa: BLE001
        return 0


def bump_storefront_cache(schema: str) -> bool:
    """SE-5a: сброс кэша витрины тенанта при публикации — инкремент версии в ключе.
    Старые ключи осиротевают и истекают по TTL (без delete_pattern). Fail-open: сбой —
    в лог (со схемой) и `False`, запрос не падает (E8c ревью 1: раньше сбой был не виден)."""
    try:
        cache.set(f"sfver:{schema}", _sf_version(schema) + 1, None)
    except Exception:  # noqa: BLE001
        logger.warning("storefront cache bump failed for %s", schema, exc_info=True)
        return False
    return True


def _cache_host(request) -> str:
    """Хост для ключа — ДОМЕН без порта (нормализованный); '' = мимо кэша.

    Сырой `get_host()` в ключе — способ засорить Redis: ALLOWED_HOSTS проверяет
    домен БЕЗ порта, `TenantMainMiddleware` порт срезает, поэтому аноним, меняя
    `Host: shop.example.de:1`, `:2`, `:31337`, доходит до вьюхи и минтил бы по
    записи на каждый вариант — в том же Redis, где сессии.

    Это ось ХОСТА. Ось пути ограничивают сами вьюхи через `response.no_store`
    (см. `_cacheable`): роут с произвольным сегментом иначе даёт по записи на
    каждый выдуманный адрес.

    Порт отбрасываем, а не отказываемся кэшировать: отказ выключал кэш целиком в
    локальной разработке и на стенде (`runserver :8000`, `TENANT_DOMAIN_BASE`
    с портом) — молча, без единого сигнала, то есть отлаживать кэш-дефекты стало
    бы негде. Для содержимого страницы порт не значим, а кардинальность ключей
    ограничена доменами, которые платформа и так обслуживает.
    """
    return split_domain_port(request.get_host())[0]


def _sf_key(request, schema: str, lang: str, host: str) -> str:
    """Ключ кэша витрины. Отдельная функция, чтобы тесты собирали его тем же
    выражением: иначе смена формата ключа не роняет замки, а обесценивает их."""
    return f"sfpage2:{host}:{schema}:{request.path}:{lang}:v{_sf_version(schema)}"


def _pub_key(request, lang: str, host: str) -> str:
    return f"pubpage2:{host}:{request.path}:{lang}"


def _nf_key(schema: str, lang: str, host: str) -> str:
    """FB-33 M5a-2: ключ страницы 404 — БЕЗ пути: тело одно на любой битый адрес (переключатель
    языка и баннер демо ведут на главную — `not_found_views._page`), поэтому боты, перебирая
    адреса, не плодят записей. Версия — как у витрины: публикация сбрасывает и 404."""
    return f"sf404:{host}:{schema}:{lang}:v{_sf_version(schema)}"


def not_found_ttl() -> int:
    """Рабочий TTL записи 404: короче страничного, 0 (тесты) выключает и его."""
    return max(0, min(getattr(settings, "PUBLIC_PAGE_CACHE_TTL", 0), NOT_FOUND_CACHE_TTL))


def _warn_not_found_cache(op: str, exc: Exception) -> None:
    """Сбой кэша на 404 — страница отдаётся, в журнал WARNING со стеком не чаще окна на
    процесс и операцию: битые адреса шлют боты, запись на каждый залила бы журнал."""
    now = time.monotonic()
    last = _nf_warned_at.get(op)
    if last is not None and now - last < NOT_FOUND_WARN_EVERY:
        return
    _nf_warned_at[op] = now
    logger.warning(
        "storefront 404 cache %s failed, page rendered: %s", op, type(exc).__name__, exc_info=exc
    )


def cached_not_found(request, render):
    """FB-33 M5a-2: страница 404 витрины через кэш; `render()` рисует её при промахе.

    Мимо кэша: TTL 0, не GET/HEAD, любой query, ЛЮБАЯ cookie (язык, согласие, сессия — тело
    могло бы стать личным), непустая сессия, нет схемы или хоста. HEAD запись читает, но не
    пишет. Запись — при тех же проверках `_cacheable`, что у страниц, только с кодом 404; хит —
    тоже 404. Устаревание: поля бизнеса (имя, телефон, часы, цвет) версию не меняют — до TTL
    (минута) 404 может показать прежние, осознанно.

    FB-33 K (9.10): промах греет один запрос — держатель замка (`cache.add`, `NOT_FOUND_LOCK_TTL`);
    остальные ждут его запись до `NOT_FOUND_LOCK_WAIT`, не дождались — рисуют без записи.

    Любой сбой самого кэшевого слоя (хост, сессия, ключ, Redis, проверка и упаковка записи) —
    страница всё равно рисуется, WARNING отсюда: внешний except обработчика ушёл бы в простую
    404 с ERROR. Сбой `render()` — не наш: он уходит вызывающему как есть."""
    try:
        key = _nf_lookup_key(request)
    except Exception as exc:  # noqa: BLE001 — слой кэша не роняет страницу
        _warn_not_found_cache("prepare", exc)
        key = None
    if key is None:
        return render()
    try:
        hit = cache.get(key)
        cached = _unpack(hit, status=404) if hit is not None else None
    except Exception as exc:  # noqa: BLE001 — кэш недоступен: рисуем страницу
        _warn_not_found_cache("get", exc)
        cached = None
    if cached is not None:
        return cached
    lock = f"{key}:lock"
    if not _take_not_found_lock(lock):
        # FB-33 K (9.10): запись греет другой запрос — ждём её коротко; не дождались —
        # рисуем сами, но не пишем (запись — у держателя замка)
        cached = _wait_not_found(key)
        return cached if cached is not None else render()
    try:
        response = render()
        try:
            if request.method == "GET" and _cacheable(request, response, status=404):
                cache.set(key, _pack(response), not_found_ttl())
        except Exception as exc:  # noqa: BLE001
            _warn_not_found_cache("set", exc)
    finally:
        _release_not_found_lock(lock)
    return response


def _take_not_found_lock(lock: str) -> bool:
    """FB-33 K (9.10): замок прогрева записи 404 (`cache.add`); сбой кэша — греем без замка."""
    try:
        return bool(cache.add(lock, 1, NOT_FOUND_LOCK_TTL))
    except Exception as exc:  # noqa: BLE001
        _warn_not_found_cache("lock", exc)
        return True


def _release_not_found_lock(lock: str) -> None:
    try:
        cache.delete(lock)
    except Exception as exc:  # noqa: BLE001 — замок истечёт сам по TTL
        _warn_not_found_cache("unlock", exc)


def _wait_not_found(key: str) -> HttpResponse | None:
    """Ждёт запись 404 держателя замка не дольше `NOT_FOUND_LOCK_WAIT`; None — не дождались."""
    for _ in range(NOT_FOUND_LOCK_POLLS):
        time.sleep(NOT_FOUND_LOCK_WAIT / NOT_FOUND_LOCK_POLLS)
        try:
            hit = cache.get(key)
            cached = _unpack(hit, status=404) if hit is not None else None
        except Exception as exc:  # noqa: BLE001
            _warn_not_found_cache("get", exc)
            return None
        if cached is not None:
            return cached
    return None


def _nf_lookup_key(request) -> str | None:
    """Ключ записи 404 для этого запроса; None — мимо кэша (см. `cached_not_found`)."""
    has_session = hasattr(request, "session") and not request.session.is_empty()
    schema = getattr(getattr(request, "tenant", None), "schema_name", None)
    if (
        not not_found_ttl()
        or request.method not in ("GET", "HEAD")
        or request.GET
        or request.COOKIES
        or not hasattr(request, "session")
        or has_session
        or not schema
    ):
        return None
    host = _cache_host(request)
    if not host:
        return None
    # язык ключа — тот, на котором страница рисуется (активный), а не атрибут запроса
    lang = translation.get_language() or getattr(request, "LANGUAGE_CODE", "") or "de"
    return _nf_key(schema, lang, host)


def _cacheable(request, response, status: int = 200) -> bool:
    """P0-1 (аудит 2026-09-03 §9.3): в ОБЩИЙ кэш нельзя класть персональное.

    Раньше в кэш попадало тело с `{% csrf_token %}`, а на хите отдавался голый
    HttpResponse без Set-Cookie — в течение TTL все анонимы получали токен
    ПЕРВОГО посетителя без своей куки, и любой POST давал 403 (воспроизведено
    пробником). Два признака персонального ответа:
    * `CSRF_COOKIE_NEEDS_UPDATE` — Django 5.1 ставит его в `get_token()` всегда
      (`csrf.py:111`), то есть страница использовала токен; проверяем ДО
      CsrfViewMiddleware.process_response, который флаг сбрасывает;
    * `response.cookies` — вьюха выставила куку (сессия/корзина/согласие).
    Цена: кэшируемых вьюх четыре (главная витрины + три страницы агрегатора);
    их рендеры с формой в разметке перестают кэшироваться для анонимов
    (состояние до SE-5a). Возврат кэша — токен вне тела (JS из куки), отдельно.
    """
    # Код — строгое равенство: страничный кэш не пишет 404, кэш 404 — не пишет 200.
    if response.status_code != status or getattr(response, "streaming", False):
        return False
    # Вьюха может отказаться от кэша сама (`response.no_store = True`) — так
    # ограничивается ось ПУТИ: путь входит в ключ, и роут, принимающий любую
    # строку, дал бы анониму столько записей, сколько он придумает адресов.
    if getattr(response, "no_store", False):
        return False
    # Ленивый TemplateResponse ещё не отрендерен — флаги ниже не выставлены, а
    # `.content` бросил бы ContentNotRenderedError. Не кэшируем ПО ПОСТРОЕНИЮ,
    # а не потому, что исключение случайно проглотилось.
    if not getattr(response, "is_rendered", True):
        return False
    if response.cookies:
        return False
    # Куки от middleware (sessionid, messages) в `response.cookies` ЗДЕСЬ не
    # видны — их ставит process_response позже. Зеркалим их условия: сессия,
    # изменённая во время рендера, и добавленные flash-сообщения = персональный
    # ответ, чужому посетителю его отдавать нельзя.
    session = getattr(request, "session", None)
    if session is not None and getattr(session, "modified", False):
        return False
    # Flash-сообщения: `added_new` — добавлены за рендер; `used` — прочитаны из
    # cookie/сессии и ОТРИСОВАНЫ в теле (итерация storage ставит флаг), после
    # чего middleware стирает cookie. Оба признака = чужой личный текст в HTML.
    messages = getattr(request, "_messages", None)
    if messages is not None and (
        getattr(messages, "added_new", False) or getattr(messages, "used", False)
    ):
        return False
    meta = getattr(request, "META", None) or {}
    return not meta.get("CSRF_COOKIE_NEEDS_UPDATE")


def _pack(response) -> tuple:
    # Vary из вьюхи (напр. Accept-Language) обязан пережить хит: без него
    # промежуточные кэши склеили бы варианты. Vary от middleware (Locale,
    # Session на промахе) ложится на хит-ответ позже сама.
    return (response.content, response.get("Content-Type", "text/html"), response.get("Vary", ""))


def _unpack(hit, status: int = 200) -> HttpResponse | None:
    # Формат записи — кортеж из трёх; старые двухэлементные (`sfpage:`/`pubpage:`)
    # живут под другим префиксом, но чужой формат честно считаем промахом.
    if not (isinstance(hit, tuple) and len(hit) == 3):
        return None
    content, content_type, vary = hit
    response = HttpResponse(content, content_type=content_type, status=status)
    if vary:
        response["Vary"] = vary
    # Ключ кэша ключуется сессией (непустая — мимо кэша), но на хите сессию
    # никто не читает и SessionMiddleware `Vary: Cookie` не ставит — говорим
    # это промежуточным кэшам сами, симметрично промаху.
    patch_vary_headers(response, ("Cookie",))
    return response


def cache_storefront_page(view):
    """SE-5a: кэш HTML витрины тенанта. Как `cache_public_page`, но ключ включает
    версию `site_config` тенанта → публикация (bump_storefront_cache) мгновенно
    инвалидирует выдачу, а не только по TTL. Мимо кэша: непустая сессия (владелец
    залогинен / есть корзина), query-параметры (?preview=1, ?tisch=N), не-GET,
    и — P0-1 — любой ответ с CSRF-токеном или Set-Cookie (см. `_cacheable`)."""

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        ttl = getattr(settings, "PUBLIC_PAGE_CACHE_TTL", 0)
        has_session = hasattr(request, "session") and not request.session.is_empty()
        schema = getattr(getattr(request, "tenant", None), "schema_name", None)
        # Хост — часть ключа (как в cache_public_page, как обещает докстринг
        # модуля): у тенанта одновременно живут субдомен провижининга и
        # подтверждённый кастом-домен, оба проксируются в тот же Django, а тело
        # главной несёт абсолютный URL в LocalBusiness JSON-LD. Без хоста в ключе
        # посетитель кастом-домена получал разметку с адресом субдомена.
        host = _cache_host(request)
        if (
            not ttl
            or request.method != "GET"
            or request.GET
            or has_session
            or not schema
            or not host
        ):
            return view(request, *args, **kwargs)

        lang = getattr(request, "LANGUAGE_CODE", "de")
        # sfpage2: формат записи сменился (кортеж из трёх) — старые ключи
        # осиротеют по TTL, смешивать форматы нельзя.
        key = _sf_key(request, schema, lang, host)
        try:
            hit = cache.get(key)
        except Exception:  # noqa: BLE001
            hit = None
        cached = _unpack(hit) if hit is not None else None
        if cached is not None:
            return cached

        response = view(request, *args, **kwargs)
        if _cacheable(request, response):
            try:
                cache.set(key, _pack(response), ttl)
            except Exception:  # noqa: BLE001
                pass
        return response

    return wrapped


def cache_public_page(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        ttl = getattr(settings, "PUBLIC_PAGE_CACHE_TTL", 0)
        # Непустая сессия = персонализированная страница (вход клиента портала,
        # P2.3) — мимо кэша; анонимы и краулеры сессии не имеют.
        has_session = hasattr(request, "session") and not request.session.is_empty()
        host = _cache_host(request)
        if not ttl or request.method != "GET" or request.GET or has_session or not host:
            return view(request, *args, **kwargs)

        lang = getattr(request, "LANGUAGE_CODE", "de")
        key = _pub_key(request, lang, host)
        try:
            hit = cache.get(key)
        except Exception:  # noqa: BLE001 — кэш недоступен: рендерим как обычно
            hit = None
        cached = _unpack(hit) if hit is not None else None
        if cached is not None:
            return cached

        response = view(request, *args, **kwargs)
        if _cacheable(request, response):
            try:
                cache.set(key, _pack(response), ttl)
            except Exception:  # noqa: BLE001
                pass
        return response

    return wrapped

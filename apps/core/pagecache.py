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

SE-5a.1: личное одного ответа — CSRF-токен формы и nonce CSP — в записи не лежит. Промах рисует
страницу в «режиме метки»: вместо токена и nonce шаблон выводит метки `sfslot-<hex32>`
(`CSRF_SLOT`, `NONCE_SLOT`; токен — процессор `context_processors.csrf_slot`, nonce — подмена
`request.csp_nonce`). Запись — тело с метками и их список; на КАЖДОЙ выдаче (хит и любой промах)
`_fill` подставляет токен этого посетителя (`get_token` — новая маска на ответ, BREACH) и nonce
этого ответа. Метка посетителю не уходит никогда: остаток — ERROR, запись удаляется, страница
рисуется заново без режима. В кэш входят только запросы без кук, кроме CSRF и языка
(`_shared_cookies_only`): любая другая кука могла бы сделать тело личным.
"""

import logging
import re
import secrets
import time
from functools import wraps

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse
from django.http.request import split_domain_port
from django.middleware.csrf import get_token
from django.utils import translation
from django.utils.cache import patch_cache_control, patch_vary_headers

logger = logging.getLogger(__name__)

#: FB-33 M5a-2: потолок TTL записи страницы 404, сек (рабочий — не больше PUBLIC_PAGE_CACHE_TTL)
NOT_FOUND_CACHE_TTL = 60
#: FB-33 K (9.10): замок прогрева записи 404 живёт не дольше, сек (держатель упал — истечёт)
NOT_FOUND_LOCK_TTL = 10
#: не чаще одной записи журнала о сбое кэша 404 за столько секунд на процесс
NOT_FOUND_WARN_EVERY = 300
#: когда процесс в последний раз писал о сбое кэша 404 (time.monotonic) — окно на операцию
#: (`prepare`, `get`, `set`, `lock`, `unlock`): отказ записи не прячется за отказом чтения
_nf_warned_at: dict[str, float] = {}
#: SE-5a.1: не чаще одной записи журнала о сбое кэша страниц за столько секунд на процесс
PAGE_WARN_EVERY = 300
#: окна журнала страничного кэша по операциям (`get`, `set`, `delete`) и по сбоям подстановки —
#: отдельно причина и слой (`fill-left:page`, `fill-exc:page`, `fill-left:404`, `fill-exc:404`):
#: остаток метки не глушит исключение, сбой на битых адресах не глушит сбой главной
_page_warned_at: dict[str, float] = {}
#: сколько символов ключа записи идёт в журнал (в ключе — путь запроса, он чужой)
_LOG_KEY_MAX = 300

#: SE-5a.1: вид полной метки — по нему проверяем метки ЗАПИСИ (`_valid_slots`). Остаток в теле
#: ищем НЕ им, а точными метками (`_left_over`): текст вида `sfslot-<hex32>` бизнес может написать
#: сам, и поиск шаблоном выключал бы кэш общей страницы (план §6.1 п.13)
SLOT_RE = re.compile(rb"sfslot-[0-9a-f]{32}")
#: метки процесса: случайные (их нельзя угадать и вписать в текст бизнеса), одной длины, разные.
#: У другого воркера они другие — поэтому подстановка идёт по меткам ИЗ ЗАПИСИ, а не отсюда.
CSRF_SLOT = "sfslot-" + secrets.token_hex(16)
NONCE_SLOT = "sfslot-" + secrets.token_hex(16)
_SLOT_LABELS = {"csrf": CSRF_SLOT, "nonce": NONCE_SLOT}
#: что рисуется меткой: страницы — токен и nonce; 404 — только nonce (форм и CSRF-куки там нет)
_PAGE_SLOTS = ("csrf", "nonce")
_NOT_FOUND_SLOTS = ("nonce",)
_MISSING = object()


class _NonceSlot:
    """Подмена `request.csp_nonce` на время рендера промаха: в шаблоне выводится меткой.
    Обычный объект — истинный в `{% if %}`, не вызываемый (шаблон не позовёт его сам)."""

    __slots__ = ()

    def __str__(self):
        return NONCE_SLOT


_NONCE_SLOT_OBJECT = _NonceSlot()


def _page_log_due(op: str) -> bool:
    """Пора ли писать в журнал о сбое операции страничного кэша (окно на процесс и операцию)."""
    now = time.monotonic()
    last = _page_warned_at.get(op)
    if last is not None and now - last < PAGE_WARN_EVERY:
        return False
    _page_warned_at[op] = now
    return True


def _warn_page_cache(op: str, exc: Exception) -> None:
    if _page_log_due(op):
        logger.warning(
            "page cache %s failed, page rendered: %s", op, type(exc).__name__, exc_info=exc
        )


def _cache_get(key: str):
    """Чтение записи страницы; недоступный кэш — промах и WARNING (fail-open)."""
    try:
        return cache.get(key)
    except Exception as exc:  # noqa: BLE001
        _warn_page_cache("get", exc)
        return None


def _cache_set(key: str, record: tuple, ttl: int) -> None:
    try:
        cache.set(key, record, ttl)
    except Exception as exc:  # noqa: BLE001
        _warn_page_cache("set", exc)


def _shared_cookies_only(request) -> bool:
    """SE-5a.1: у запроса нет кук, кроме CSRF и языка (имена — из настроек в момент вызова).

    Любая другая кука — сессия (и пустая), `messages`, подписанные `rueckruf`/купон/переписка,
    будущие — может менять тело: такой запрос кэш не читает и не пишет. Пустое имя — чужая."""
    allowed = {name for name in (settings.CSRF_COOKIE_NAME, settings.LANGUAGE_COOKIE_NAME) if name}
    return all(name in allowed for name in (getattr(request, "COOKIES", None) or {}))


def _render_marked(request, kinds: tuple, render):
    """Промах: `render()` в режиме метки. Возвращает ответ и использованные метки.

    Режим и подмена nonce снимаются в `finally` — и при `Http404` из вьюхи; ленивый
    `TemplateResponse` рисуется позже, уже вне режима, настоящим токеном (и не кэшируется).
    Вложенный вызов (кэшированная вьюха зовёт кэшированную) возвращает режим внешнего."""
    previous = getattr(request, "_pagecache_slots", _MISSING)
    request._pagecache_slots = kinds
    original = getattr(request, "csp_nonce", _MISSING)
    swap = "nonce" in kinds and original is not _MISSING
    if swap:
        request.csp_nonce = _NONCE_SLOT_OBJECT
    try:
        response = render()
    finally:
        if previous is _MISSING:
            del request._pagecache_slots
        else:
            request._pagecache_slots = previous
        if swap:
            request.csp_nonce = original
    return response, _used_slots(response, kinds)


def _used_slots(response, kinds: tuple) -> tuple:
    """Метки, попавшие в тело, — по самому телу, а не по флагам рендера."""
    if getattr(response, "streaming", False) or not getattr(response, "is_rendered", True):
        return ()
    content = response.content
    return tuple(
        (kind, _SLOT_LABELS[kind]) for kind in kinds if _SLOT_LABELS[kind].encode() in content
    )


def _valid_slots(slots) -> bool:
    """Метки записи — кортеж пар (вид, полная метка). Пустая или чужая строка вместо метки в
    `bytes.replace` вписала бы токен куда попало — такая запись считается промахом."""
    return isinstance(slots, tuple) and all(
        isinstance(slot, tuple)
        and len(slot) == 2
        and slot[0] in _SLOT_LABELS
        and isinstance(slot[1], str)
        and SLOT_RE.fullmatch(slot[1].encode()) is not None
        for slot in slots
    )


def _left_over(content: bytes, slots: tuple) -> bool:
    """Осталась ли в теле СВОЯ метка: метка записи или метка этого процесса (план §6.1 п.13).
    Прочий `sfslot-<hex32>` — текст бизнеса, не сбой."""
    labels = {label for _kind, label in slots} | set(_SLOT_LABELS.values())
    return any(label.encode() in content for label in labels)


def _fill(request, response, slots: tuple) -> bool:
    """SE-5a.1: подстановка личного в тело — одна на хит и на все пути промаха.

    Токен — `get_token` один раз на ответ и заново на каждый ответ (маска BREACH; он же ставит
    флаг, по которому `CsrfViewMiddleware` выдаст куку); nonce — `str()` ИСХОДНОГО объекта
    запроса (так middleware CSP узнаёт, что nonce выведен), нет его — пустая строка. Ответ с
    подстановкой — `Cache-Control: private`, чужой `Content-Length` снят (длина изменилась,
    `CommonMiddleware` посчитает заново). False — в теле осталась своя метка (`_left_over`)."""
    content = response.content
    if slots:
        values: dict[str, bytes] = {}
        for kind, label in slots:
            if kind not in values:
                if kind == "csrf":
                    values[kind] = get_token(request).encode()
                else:
                    nonce = getattr(request, "csp_nonce", None)
                    values[kind] = b"" if nonce is None else str(nonce).encode()
            content = content.replace(label.encode(), values[kind])
        response.content = content
        if "Content-Length" in response:
            del response["Content-Length"]
        patch_cache_control(response, private=True)
    return not _left_over(content, slots)


def _deliver(
    request, response, slots: tuple, key: str, render, *, hit: bool, not_found: bool = False
):
    """Ответ посетителю: подстановка по меткам и проверка, что метки в теле не осталось.

    Промах без меток не проверяется (свои метки он нести не может, а ленивый или потоковый
    ответ тела ещё не имеет); хит проверяется всегда. Остаток своей метки или исключение в
    подстановке — ERROR, запись удаляется, страница рисуется заново БЕЗ режима метки: посетитель
    не должен получить метку вместо токена. Окно ERROR на процесс — своё у причины и у слоя
    (страницы / 404); в сообщении — ключ записи (хост и схема: путь главной у всех `/`)."""
    layer = "404" if not_found else "page"
    where = (key[:_LOG_KEY_MAX], (getattr(request, "path", "") or "")[:200])
    try:
        if (not slots and not hit) or _fill(request, response, slots):
            return response
    except Exception:  # noqa: BLE001 — сбой слоя не роняет страницу
        if _page_log_due(f"fill-exc:{layer}"):
            logger.exception(
                "page cache slot fill raised for record %r (path %r), "
                "record dropped, page rendered uncached",
                *where,
            )
    else:
        if _page_log_due(f"fill-left:{layer}"):
            logger.error(
                "page cache slot left in body of record %r (path %r), "
                "record dropped, page rendered uncached",
                *where,
            )
    try:
        cache.delete(key)
    except Exception as failure:  # noqa: BLE001
        if not_found:
            _warn_not_found_cache("delete", failure)
        else:
            _warn_page_cache("delete", failure)
    return render()


#: FB-33 29c: попыток `add`+`incr` в `bump_storefront_cache` (одна повторная — ключ вытеснен между ними).
SF_BUMP_ATTEMPTS = 2


def _sf_version(schema: str) -> int:
    """SE-5a: текущая версия кэша витрины тенанта (часть ключа). Недоступный Redis → 0."""
    try:
        return cache.get(f"sfver:{schema}") or 0
    except Exception:  # noqa: BLE001
        # FB-33 29c (`28-C-review-low` (2)): не молча — окно журнала на процесс. INFO, не WARNING:
        # тот же сбой Redis следом громко пишет `get`/`set` страницы (одна запись на операцию за окно)
        if _page_log_due("sfver-read"):
            logger.info("storefront cache version read failed for %s", schema, exc_info=True)
        return 0


def bump_storefront_cache(schema: str) -> bool:
    """SE-5a: сброс кэша витрины тенанта при публикации — инкремент версии в ключе.
    Старые ключи осиротевают и истекают по TTL (без delete_pattern). Fail-open: сбой —
    в лог (со схемой) и `False`, запрос не падает (E8c ревью 1: раньше сбой был не виден)."""
    key = f"sfver:{schema}"
    try:
        # FB-33 28h: атомарно — `add` заводит ключ, если его нет, `incr` у Redis один шаг; get+set
        # двух параллельных вызовов давал одну версию (старый конфиг под новым ключом).
        # FB-33 29c (`28-C-review-low` (1), решение владельца §3 п.6): начальная версия — от времени:
        # после вытеснения ключа версия больше любой прежней (`INCR` TTL не продлевает, с 0 новая
        # версия совпала бы со старыми страницами `…:vN`). Ключ вытеснен между `add` и `incr`
        # (`incr` пропавшего ключа — ValueError) — ОДНА повторная попытка, затем лог.
        for attempt in range(SF_BUMP_ATTEMPTS):
            cache.add(key, int(time.time()), None)
            try:
                cache.incr(key)
            except ValueError:
                if attempt + 1 < SF_BUMP_ATTEMPTS:
                    continue
                raise
            break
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

    FB-33 K (9.10): промах GET греет один запрос — держатель замка (`cache.add`,
    `NOT_FOUND_LOCK_TTL`), после `add` он перечитывает кэш (запись могла появиться между промахом
    и замком). Остальные НЕ ждут — сон занял бы синхронный воркер, общий для всех витрин: рисуют
    сами и не пишут. HEAD замок не берёт (запись он не пишет).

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
    cached = _read_not_found(key)
    if cached is not None:
        return _deliver(request, *cached, key, render, hit=True, not_found=True)
    if request.method != "GET":
        return render()
    lock = f"{key}:lock"
    if not _take_not_found_lock(lock):
        # FB-33 K (9.10): запись греет другой запрос — не ждём, рисуем сами без записи
        return render()
    try:
        cached = _read_not_found(key)
        if cached is not None:
            return _deliver(request, *cached, key, render, hit=True, not_found=True)
        # SE-5a.1: режим метки — только вокруг рендера, который пишет запись; на 404 метка
        # одна — nonce (форм и CSRF-куки здесь нет: `{% csrf_token %}` дал бы настоящий токен
        # и запись не легла бы)
        response, slots = _render_marked(request, _NOT_FOUND_SLOTS, render)
        try:
            if _cacheable(request, response, status=404):
                cache.set(key, _pack(response, slots), not_found_ttl())
        except Exception as exc:  # noqa: BLE001
            _warn_not_found_cache("set", exc)
    finally:
        _release_not_found_lock(lock)
    return _deliver(request, response, slots, key, render, hit=False, not_found=True)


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


def _read_not_found(key: str) -> tuple[HttpResponse, tuple] | None:
    """Запись 404 из кэша — ответ и его метки; нет её или сбой кэша — None (сбой — WARNING)."""
    try:
        hit = cache.get(key)
        return _unpack(hit, status=404) if hit is not None else None
    except Exception as exc:  # noqa: BLE001
        _warn_not_found_cache("get", exc)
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
    SE-5a.1: страницы с `{% csrf_token %}` снова кэшируются — на промахе шаблон выводит
    метку, а не токен (режим метки, см. докстринг модуля), `get_token` не зовётся и флага
    нет; токен подставляется на выдаче ПОСЛЕ этой проверки и записи. Правило ниже прежнее и
    держит всё остальное: токен, взятый мимо метки (прямой `get_token` во вьюхе, ленивый
    рендер вне режима), — флаг стоит, ответ в кэш не идёт.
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


def _pack(response, slots: tuple = ()) -> tuple:
    # Vary из вьюхи (напр. Accept-Language) обязан пережить хит: без него
    # промежуточные кэши склеили бы варианты. Vary от middleware (Locale,
    # Session на промахе) ложится на хит-ответ позже сама.
    # SE-5a.1: четвёртый элемент — метки тела, пары (вид, метка); тело хранится С метками.
    return (
        response.content,
        response.get("Content-Type", "text/html"),
        response.get("Vary", ""),
        tuple(slots),
    )


def _unpack(hit, status: int = 200) -> tuple[HttpResponse, tuple] | None:
    # Формат записи — кортеж из четырёх (SE-5a.1: + метки). Запись из трёх — до SE-5a.1 —
    # читается как «без меток» (префиксы ключей те же, записи доживают TTL после выката);
    # старый код запись из четырёх считает промахом — откат безопасен. Чужой формат и
    # негодные метки — честный промах.
    if not (isinstance(hit, tuple) and len(hit) in (3, 4)):
        return None
    slots = hit[3] if len(hit) == 4 else ()
    if not _valid_slots(slots):
        return None
    content, content_type, vary = hit[:3]
    response = HttpResponse(content, content_type=content_type, status=status)
    if vary:
        response["Vary"] = vary
    # Ключ кэша ключуется сессией (непустая — мимо кэша), но на хите сессию
    # никто не читает и SessionMiddleware `Vary: Cookie` не ставит — говорим
    # это промежуточным кэшам сами, симметрично промаху.
    patch_vary_headers(response, ("Cookie",))
    return response, slots


def _cached_page(request, key: str, ttl: int, render):
    """Общий ход обоих страничных декораторов: хит → подстановка; промах → рендер в режиме
    метки → `_cacheable` → запись (тело с метками) → подстановка. Порядок существен:
    подстановка до записи положила бы в кэш токен первого посетителя."""
    hit = _cache_get(key)
    cached = _unpack(hit) if hit is not None else None
    if cached is not None:
        return _deliver(request, *cached, key, render, hit=True)
    response, slots = _render_marked(request, _PAGE_SLOTS, render)
    if _cacheable(request, response):
        _cache_set(key, _pack(response, slots), ttl)
    return _deliver(request, response, slots, key, render, hit=False)


def cache_storefront_page(view):
    """SE-5a: кэш HTML витрины тенанта. Как `cache_public_page`, но ключ включает
    версию `site_config` тенанта → публикация (bump_storefront_cache) мгновенно
    инвалидирует выдачу, а не только по TTL. Мимо кэша: непустая сессия (владелец
    залогинен / есть корзина), любая кука, кроме CSRF и языка (SE-5a.1,
    `_shared_cookies_only`), query-параметры (?preview=1, ?tisch=N), не-GET, и — P0-1 —
    ответ с Set-Cookie или с токеном, взятым мимо метки (см. `_cacheable`). Форма с
    `{% csrf_token %}` кэшу не мешает: в записи — метка, токен и nonce CSP подставляются
    каждому посетителю свои на выдаче (SE-5a.1, докстринг модуля)."""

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
            or not _shared_cookies_only(request)
        ):
            return view(request, *args, **kwargs)

        lang = getattr(request, "LANGUAGE_CODE", "de")
        key = _sf_key(request, schema, lang, host)
        return _cached_page(request, key, ttl, lambda: view(request, *args, **kwargs))

    return wrapped


def cache_public_page(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        ttl = getattr(settings, "PUBLIC_PAGE_CACHE_TTL", 0)
        # Непустая сессия = персонализированная страница (вход клиента портала,
        # P2.3) — мимо кэша; анонимы и краулеры сессии не имеют.
        has_session = hasattr(request, "session") and not request.session.is_empty()
        host = _cache_host(request)
        if (
            not ttl
            or request.method != "GET"
            or request.GET
            or has_session
            or not host
            or not _shared_cookies_only(request)
        ):
            return view(request, *args, **kwargs)

        lang = getattr(request, "LANGUAGE_CODE", "de")
        key = _pub_key(request, lang, host)
        return _cached_page(request, key, ttl, lambda: view(request, *args, **kwargs))

    return wrapped

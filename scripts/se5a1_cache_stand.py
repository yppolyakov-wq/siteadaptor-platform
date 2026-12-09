"""SE-5a.1 срез B: стенд кэша главной витрины и портала — токен CSRF и nonce CSP на каждой выдаче.

Что проверяет (план `docs/se5a1-csrf-cache-plan-2026-12-08.md` §6.1 п.11): главная витрины
(`pagecache.cache_storefront_page`) и портала (`cache_public_page`) лежат в кэше с метками
`sfslot-<hex32>` вместо токена CSRF и nonce CSP, а посетитель получает СВОИ значения. Нормализаторы
эталонов (`_HEX32`, `_CSRF`, `_NONCE`) утёкшую метку скрыли бы — поэтому стенд ищет `sfslot-` в
СЫРОМ теле ответа браузера. Без JS (`java_script_enabled=False`): работает только то, что даёт HTML.

Ход на каждом бизнесе (shop, friseur, retreat, hotel, restaurant-demo, портал Solingen, платформа):
контексты Chromium A и B без JS. `GET` A1 — первый ответ прогона; после него стенд ПЕРЕПИСЫВАЕТ
запись кэша тем же ключом, вставив в тело сторож `<!--stand-hit-<uuid>-->` (кэш Redis общий у
сервера и стенда — `config/settings/stand.py`, база /2). Дальше A2, A3 (контекст A) и B1 (контекст
B) обязаны быть ХИТАМИ: сторож в теле. Колонки итога:

- «кэш до» — что лежало по ключу ДО первого GET прогона: «есть» / «нет» (наблюдение, не проверка;
  стенд ключ заранее не удаляет — «есть» во втором прогоне подряд значит, что стенд и сервер
  смотрят в один Redis);
- «кэш после» — после четырёх GET запись есть и это запись со сторожем (хит её не переписал), в ней
  метки, и нет ни токена, ни nonce ни одного ответа;
- «хит» — сторож есть в A2, A3, B1, на странице каждого приёмника POST и в сыром GET без кук;
- «токены» — токен каждого контекста после снятия маски (`_unmask_cipher_token`) равен секрету
  CSRF-куки СВОЕГО контекста, секреты A и B разные; «кука» — CSRF-кука выдана в каждом ответе;
- «BREACH» — маски токена двух ХИТОВ одного контекста (A2 и A3) разные, оба токена свои;
- «POST» — настоящие приёмники из тела хита отправкой формы в браузере: сердечко (Merkzettel),
  корзина, подписка (newsletter), на платформе — «В подборку»; ответ не 403. Формы на странице нет —
  «нет формы»; форма есть, а поля, кнопки или ответа нет — ✗;
- «без токена» — POST без токена с CSRF-кукой контекста на адрес POST-формы из тела хита — 403;
  нет куки или формы — «нет формы»;
- «nonce» — `nonce="…"` в теле == nonce в `Content-Security-Policy-Report-Only` и свой у каждого
  ответа; «sfslot» — ответы 200 и метки в сыром теле нет; «длина» — сырой запрос без сжатия:
  статус 200, `Content-Length` есть и равен длине тела (хит и промах);
- «детерминизм» — два промаха (ключ удалён, сторожа в теле нет) со статусом 200 дают равные тела
  после замены токена и nonce на X; расходится только `data-sf-section` — пометка `≈`.

«Нет формы» задачу не закрывает — ПОКРЫТИЕ (полный прогон, без `--only`): каждый приёмник и каждая
из колонок токены, кука, BREACH, POST, без токена, nonce — ✓ хотя бы в одной строке, иначе ✗.
Любой ответ 5xx прерывает проверки бизнеса с ✗; запросы — только на свой хост (чужой адрес формы —
✗, браузеру чужие хосты закрыты). Падение одного бизнеса — его ✗, остальные доигрывают.

Запуск (стенд-БД и киты — один раз; сервер — с `DB_CONN_MAX_AGE=0`, иначе потоки runserver держат
соединения и второй прогон подряд упирается в `too many clients`; `DB_NAME=…_stand`, иначе выход):

    CREATE DATABASE platform_se5a1_stand;
    DB_NAME=platform_se5a1_stand uv run python manage.py migrate_schemas --shared --settings=config.settings.stand
    DB_NAME=platform_se5a1_stand uv run python manage.py seed_demo_tenants \\
        --kit shop friseur retreat hotel restaurant klingenbrot --settings=config.settings.stand
    DB_NAME=platform_se5a1_stand uv run --with playwright python scripts/se5a1_cache_stand.py --prepare
    DB_NAME=platform_se5a1_stand DB_CONN_MAX_AGE=0 uv run python manage.py runserver 0.0.0.0:8051 \\
        --settings=config.settings.stand --noreload
    DB_NAME=platform_se5a1_stand uv run --with playwright python scripts/se5a1_cache_stand.py \\
        --out <папка> [--only shop,hotel]

`--prepare` (идемпотентно, печатает `READY`, без него — код 1): у китов на главной нет блока
подписки, поэтому шаг ставит блок «Newsletter» на главную `shop` штатным писателем схемы страницы
(`apps/core/site_schema.py::apply`, `add` блока `newsletter`) и сбрасывает версию кэша витрины
(`pagecache.bump_storefront_cache`). Блок уже стоит — только сброс версии.

Порт — `STAND_PORT` (8051). Итог — таблица в консоль и `<папка>/report.md`; ✗ → код выхода 1.
Не входит в CI (там нет браузера). `playwright install` не запускать.
"""

from __future__ import annotations

import argparse
import http.client
import os
import re
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import standlib as sl  # noqa: E402

PORT = int(os.environ.get("STAND_PORT", "8051"))
ROOT = f"http://{{host}}:{PORT}"
OK, BAD, NOFORM, KNOWN = "✓", "✗", "нет формы", "≈"
HAS, EMPTY = "есть", "нет"
#: срок записи со сторожем: дольше обхода одного бизнеса (иначе хит истёк бы посреди проверок)
HIT_TTL = 600
#: кит, которому `--prepare` ставит блок подписки на главную
PREPARE_HOST = f"shop.{sl.BASE_DOMAIN}"

#: бизнесы стенда: (подпись, хост без порта, кэш `cache_public_page` ли, путь страницы). «В подборку»
#: (`aggregator-shortlist-toggle`) есть только на главном домене платформы (`/entdecken/<город>/`, `city_listing`), не на
#: портале города (`shortlist_enabled` там False) — поэтому последняя строка
BUSINESSES = (
    ("shop", f"shop.{sl.BASE_DOMAIN}", False, "/"),
    ("friseur", f"friseur.{sl.BASE_DOMAIN}", False, "/"),
    ("retreat", f"retreat.{sl.BASE_DOMAIN}", False, "/"),
    ("hotel", f"hotel.{sl.BASE_DOMAIN}", False, "/"),
    ("restaurant", f"restaurant-demo.{sl.BASE_DOMAIN}", False, "/"),
    ("portal Solingen", f"solingen.{sl.BASE_DOMAIN}", True, "/"),
    ("платформа /entdecken/Solingen/", sl.BASE_DOMAIN, True, "/entdecken/Solingen/"),
)
COLUMNS = (
    "кэш до",
    "кэш после",
    "хит",
    "токены",
    "кука",
    "BREACH",
    "POST",
    "без токена",
    "nonce",
    "sfslot",
    "длина",
    "детерминизм",
)
#: колонки, которые «нет формы» закрыть не может: ✓ хотя бы в одной строке полного прогона
COVERED = ("токены", "кука", "BREACH", "POST", "без токена", "nonce")
#: приёмники: подпись → (CSS-селектор формы — точный адрес или data-атрибут, поле-заполнитель или None)
RECEIVERS = (
    ("сердечко", "form[data-wish-form]", None),
    ("корзина", 'form[action$="/warenkorb/add/"]', None),
    ("подписка", 'form[method="post"][action="/newsletter/"]', "email"),
    ("В подборку", 'form[action$="/merkliste/toggle/"]', None),
)
_TOKEN = re.compile(r'name="csrfmiddlewaretoken"\s+value="([^"]+)"')
_NONCE_ATTR = re.compile(r'\bnonce="([^"]*)"')
_NONCE_HDR = re.compile(r"'nonce-([^']+)'")
_SECTION = re.compile(r'data-sf-section="[^"]*"')
_FORM = re.compile(r"<form\b[^>]*>", re.I)
_ATTR = re.compile(r'\b(method|action)="([^"]*)"', re.I)


class Abort(Exception):
    """Ответ 5xx или нет ответа: проверки бизнеса прерываются с ✗ (с отладочной страницы 500
    стенд иначе брал бы «формы» и слал POST по чужим адресам)."""


# --- чистые функции -------------------------------------------------------------------------


def tokens_of(body: str) -> list[str]:
    return _TOKEN.findall(body)


def nonces_of(body: str) -> set[str]:
    return set(_NONCE_ATTR.findall(body))


def header_nonce(csp: str) -> str:
    m = _NONCE_HDR.search(csp or "")
    return m.group(1) if m else ""


def normalized(body: str, tokens, nonces) -> str:
    """Тело без значений, которые обязаны отличаться у каждого ответа."""
    for value in sorted({*tokens, *nonces} - {""}, key=len, reverse=True):
        body = body.replace(value, "X")
    return body


def determinism(a: str, b: str) -> tuple[str, str]:
    """('ok' | 'section' | 'diff', пояснение): тела двух промахов после замены токена и nonce."""
    if a == b:
        return "ok", ""
    if _SECTION.sub("X", a) == _SECTION.sub("X", b):
        return "section", "расходится только data-sf-section"
    la, lb = a.splitlines(), b.splitlines()
    for i, (x, y) in enumerate(zip(la, lb, strict=False)):
        if x != y:
            return "diff", f"строка {i + 1}: {x.strip()[:90]!r} != {y.strip()[:90]!r}"
    return "diff", f"длина {len(la)} != {len(lb)} строк"


def cell(ok: bool | None, none=NOFORM) -> str:
    return none if ok is None else (OK if ok else BAD)


def own_path(host: str, target: str | None) -> str | None:
    """Путь адреса на СВОЁМ хосте стенда либо None: чужой хост, другая схема, пусто."""
    parts = urlsplit(target or "")
    if parts.scheme not in ("", "http") or parts.netloc not in ("", f"{host}:{PORT}"):
        return None
    if not parts.path.startswith("/"):
        return None
    return parts.path + (f"?{parts.query}" if parts.query else "")


def post_action(body: str, host: str) -> str | None:
    """Адрес первой POST-формы тела на своём хосте (форма без `action` или с чужим — мимо)."""
    for tag in _FORM.findall(body):
        attrs = {k.lower(): v for k, v in _ATTR.findall(tag)}
        if attrs.get("method", "").lower() != "post":
            continue
        path = own_path(host, attrs.get("action"))
        if path:
            return path
    return None


def secret_of(value: str) -> str:
    """Секрет CSRF из токена тела или значения куки: маска снимается, голый секрет — как есть."""
    from django.middleware.csrf import CSRF_TOKEN_LENGTH, _unmask_cipher_token

    return _unmask_cipher_token(value) if len(value) == CSRF_TOKEN_LENGTH else value


def tokens_own(tokens, secret: str) -> bool:
    """Токены тела есть, и каждый после снятия маски равен секрету куки своего контекста."""
    try:
        return bool(tokens and secret) and all(secret_of(t) == secret for t in tokens)
    except Exception:  # noqa: BLE001 — негодный токен (не алфавит CSRF) = не свой
        return False


def coverage(results) -> list[str]:
    """Чего полный прогон не доказал ни в одной строке: колонки `COVERED` и приёмники POST."""

    def value(res, column):
        return res["cells"].get("_post_summary" if column == "POST" else column)

    missing = [c for c in COVERED if not any(value(r, c) == OK for r in results)]
    for name, _selector, _fill in RECEIVERS:
        if not any(r["cells"]["POST"].get(name) == OK for r in results):
            missing.append(f"POST «{name}»")
    return missing


# --- доступ к кэшу и данным стенда ------------------------------------------------------------


def django_setup():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.stand")
    import django

    django.setup()


def cache_key(host: str, portal: bool, path: str = "/", lang: str = "de") -> tuple[str, str]:
    """Ключ записи кэша главной (тем же выражением, что у декораторов) и подпись схемы."""
    from apps.core import pagecache
    from apps.tenants.models import Domain

    req = SimpleNamespace(path=path)
    if portal:
        return pagecache._pub_key(req, lang, host), "public"
    domain = Domain.objects.select_related("tenant").get(domain=host)
    schema = domain.tenant.schema_name
    return pagecache._sf_key(req, schema, lang, host), schema


def cache_record(key: str):
    from django.core.cache import cache

    return cache.get(key)


def cache_drop(key: str) -> None:
    from django.core.cache import cache

    cache.delete(key)


def plant(key: str) -> str | None:
    """Сторож хита: запись кэша переписывается тем же ключом, в тело (перед `</body>`) вставлен
    `<!--stand-hit-<uuid>-->`; остальное в кортеже записи — как есть. None — записи нет или её
    формат `pagecache._unpack` не читает (тогда и сервер считал бы её промахом)."""
    from django.core.cache import cache

    from apps.core import pagecache

    rec = cache.get(key)
    if rec is None or pagecache._unpack(rec) is None or not isinstance(rec[0], bytes):
        return None
    mark = f"<!--stand-hit-{uuid.uuid4().hex}-->"
    body, at = rec[0], rec[0].rfind(b"</body>")
    body = body + mark.encode() if at < 0 else body[:at] + mark.encode() + body[at:]
    cache.set(key, (body, *rec[1:]), HIT_TTL)
    return mark


def raw_get(host: str, path: str = "/"):
    """Запрос без браузера и без кук — как первый посетитель; без сжатия (длина тела проверяема)."""
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
    try:
        conn.request("GET", path, headers={"Host": f"{host}:{PORT}", "Accept-Encoding": "identity"})
        resp = conn.getresponse()
        body = resp.read()
        if resp.status >= 500:
            raise Abort(f"сырой GET {path} — {resp.status}")
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, body
    finally:
        conn.close()


#: хост+путь → ключ кэша страницы; собирается ДО запуска браузера (ORM нельзя звать из цикла Playwright)
KEYS: dict[str, str] = {}


def collect_keys(businesses) -> None:
    for _label, host, portal, path in businesses:
        try:
            KEYS[host + path] = cache_key(host, portal, path)[0]
        except Exception as exc:  # noqa: BLE001 — нет домена: бизнес получит ✗ «ключ не собран»
            print(f"  ключ {host}: {type(exc).__name__}: {exc}")


def raw_post(host: str, path: str, cookie: str) -> int:
    """POST без токена, но с кукой контекста — статус ответа (браузерный `request` резолвит DNS сам).
    Адрес — только путь на своём хосте (`own_path`): соединение всегда с 127.0.0.1 стенда."""
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
    try:
        conn.request(
            "POST",
            path,
            body="x=1",
            headers={
                "Host": f"{host}:{PORT}",
                "Cookie": cookie,
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": f"http://{host}:{PORT}",
            },
        )
        status = conn.getresponse().status
    finally:
        conn.close()
    if status >= 500:
        raise Abort(f"POST {path} без токена — {status}")
    return status


def prepare() -> None:
    """`--prepare`: блок подписки на главной `shop` (штатный писатель схемы) и сброс версии кэша."""
    from django_tenants.utils import schema_context

    from apps.core import site_schema
    from apps.core.pagecache import bump_storefront_cache
    from apps.tenants import siteconfig
    from apps.tenants.models import Domain

    def shown(tenant) -> bool:
        sections = siteconfig.normalize(tenant.site_config).get("sections") or []
        return any(s.get("key") == "newsletter" and s.get("enabled") for s in sections)

    tenant = Domain.objects.select_related("tenant").get(domain=PREPARE_HOST).tenant
    state = "уже стоит"
    if not shown(tenant):
        with schema_context(tenant.schema_name):
            ref = site_schema.apply(tenant, "home", "add", block_type="newsletter")
        tenant.refresh_from_db()
        state = f"добавлен ({ref})"
    if not shown(tenant):
        sys.exit(f"блок подписки на главной {PREPARE_HOST} не включился")
    if not bump_storefront_cache(tenant.schema_name):
        sys.exit("версия кэша витрины не сброшена (Redis стенда недоступен)")
    print(f"READY newsletter на главной {PREPARE_HOST}: {state}; версия кэша сброшена")


# --- проход по одному бизнесу -----------------------------------------------------------------


def new_context(browser):
    """Контекст без JS; запросы — только на хосты стенда (чужой адрес формы или ресурса — отказ)."""
    ctx = browser.new_context(java_script_enabled=False, locale="de-DE")

    def only_stand(route):
        name = urlsplit(route.request.url).hostname or ""
        if name == sl.BASE_DOMAIN or name.endswith("." + sl.BASE_DOMAIN):
            route.continue_()
        else:
            route.abort()

    ctx.route("**/*", only_stand)
    return ctx


def visit(ctx, name: str, url: str, path: str = "/") -> dict:
    """GET страницы в контексте: имя, статус, тело, заголовки в нижнем регистре, set-cookie."""
    page = ctx.new_page()
    try:
        resp = page.goto(url + path)
        if resp is None:
            raise Abort(f"{name}: нет ответа")
        if resp.status >= 500:
            raise Abort(f"{name}: ответ {resp.status}")
        return {
            "name": name,
            "status": resp.status,
            "body": resp.body().decode("utf-8", "replace"),
            "headers": {k.lower(): v for k, v in resp.all_headers().items()},
            "cookies": list(resp.header_values("set-cookie")),
        }
    finally:
        page.close()


def post_receiver(browser, host: str, selector: str, fill: str | None, path: str, mark: str):
    """Форма из тела хита, отправка кнопкой в браузере без JS → (итог, хит ли страница).
    Итог None — формы на странице нет; False — у формы нет поля или кнопки, адрес чужой, ответ
    403/4xx или ответа нет («нет данных»). 5xx — `Abort`."""
    ctx = new_context(browser)
    try:
        page = ctx.new_page()
        resp = page.goto(ROOT.format(host=host) + path)
        if resp is None or resp.status >= 500:
            raise Abort(f"страница приёмника {selector} — {resp.status if resp else 'нет ответа'}")
        hit = mark in resp.body().decode("utf-8", "replace")
        form = page.locator(selector).first
        if form.count() == 0:
            return None, hit
        if own_path(host, form.get_attribute("action") or path) is None:
            print(f"    POST {selector}: адрес формы не на своём хосте")
            return False, hit
        if fill:
            field = form.locator(f'input[name="{fill}"]').first
            if field.count() == 0:
                print(f"    POST {selector}: у формы нет поля {fill}")
                return False, hit
            field.fill(f"stand-{uuid.uuid4().hex[:8]}@example.com")
        seen = []
        page.on("response", lambda r: seen.append(r) if r.request.method == "POST" else None)
        button = form.locator(
            'button[type="submit"], input[type="submit"], button:not([type])'
        ).first
        if button.count() == 0:
            print(f"    POST {selector}: у формы нет кнопки отправки")
            return False, hit
        with page.expect_navigation(timeout=15000):
            button.click()
        if any(r.status >= 500 for r in seen):
            raise Abort(f"POST {selector} — {[r.status for r in seen]}")
        return bool(seen) and all(r.status < 400 for r in seen), hit
    except Abort:
        raise
    except Exception as exc:  # noqa: BLE001 — «нет данных» = ✗, причина — в консоль
        print(f"    POST {selector}: {type(exc).__name__}: {str(exc)[:140]}")
        return False, False
    finally:
        ctx.close()


def receivers_for(portal: bool, path: str) -> list[tuple]:
    """Приёмники, которые к странице относятся (прочие в таблице — `—`)."""
    out = []
    for name, selector, fill in RECEIVERS:
        if portal and name in ("сердечко", "корзина"):
            continue
        if name == "В подборку" and not path.startswith("/entdecken/"):
            continue
        if name == "подписка" and path.startswith("/entdecken/"):
            continue
        out.append((name, selector, fill))
    return out


def run_business(rep: sl.Report, browser, label: str, host: str, portal: bool, path: str) -> dict:
    """Обход одного бизнеса. 5xx (`Abort`) и любое падение — ✗ этому бизнесу; недоигранные ячейки
    остаются ✗, контексты закрываются, прогон идёт дальше."""
    row = dict.fromkeys(COLUMNS, BAD)
    row["POST"] = {}
    notes: list[str] = []
    contexts: list = []
    try:
        _check_business(rep, browser, label, host, portal, path, row, notes, contexts)
    except Abort as exc:
        notes.append(f"прервано: {exc}")
        rep.check(False, f"{label}: ответ 5xx — проверки бизнеса прерваны ({exc})", code="abort")
    except Exception as exc:  # noqa: BLE001 — падение одного бизнеса не рушит прогон
        notes.append(f"падение: {type(exc).__name__}: {str(exc)[:160]}")
        rep.check(
            False, f"{label}: падение стенда {type(exc).__name__}: {str(exc)[:160]}", code="crash"
        )
    finally:
        for ctx in contexts:
            try:
                ctx.close()
            except Exception as exc:  # noqa: BLE001 — браузер уже закрыт; причина — в консоль
                print(f"    закрытие контекста: {type(exc).__name__}")
    for name, _selector, _fill in receivers_for(portal, path):
        row["POST"].setdefault(name, BAD)  # не доиграл — «нет данных» = ✗
    states = set(row["POST"].values())
    row["_post_summary"] = BAD if BAD in states else (OK if OK in states else NOFORM)
    return {"label": label, "cells": row, "notes": notes}


def _check_business(rep, browser, label, host, portal, path, row, notes, contexts) -> None:
    url = ROOT.format(host=host)
    tag = label
    key = KEYS.get(host + path)
    if key is None:
        rep.check(False, f"{tag}: ключ кэша не собран (нет домена {host} в стенд-БД)", code="setup")
        notes.append("ключ кэша не собран")
        return

    # 1. кэш до — что лежит по ключу ДО первого GET прогона (наблюдение; ключ стенд не трогает)
    row["кэш до"] = HAS if cache_record(key) is not None else EMPTY
    rep.note(f"{tag}: кэш до первого GET — запись {row['кэш до']}")

    ctx_a, ctx_b = new_context(browser), new_context(browser)
    contexts += [ctx_a, ctx_b]
    first = visit(ctx_a, "A1", url, path)
    # 1a. сторож хита: запись после первого GET переписана тем же ключом
    mark = plant(key)
    rep.check(
        mark is not None,
        f"{tag}: после первого GET запись в кэше есть и читается — сторож хита вписан",
        code="plant",
    )
    if mark is None:
        notes.append("после первого GET записи в кэше нет — хит доказать нечем")
        return
    hits = [
        visit(ctx_a, "A2 хит", url, path),
        visit(ctx_a, "A3 хит", url, path),
        visit(ctx_b, "B1 хит", url, path),
    ]
    responses = [first, *hits]
    by_name = {r["name"]: r for r in responses}
    ok_status = all(r["status"] == 200 for r in responses)
    rep.check(ok_status, f"{tag}: ответы 200 ({[r['status'] for r in responses]})", code="status")
    missed = [r["name"] for r in hits if mark not in r["body"]]
    rep.check(
        not missed, f"{tag}: A2, A3, B1 — хиты (сторож в теле; без него: {missed})", code="hit"
    )
    hit_ok = not missed

    # 1b. кэш после — запись со сторожем на месте, метки в ней, токена и nonce ответов в ней нет
    all_tokens = {t for r in responses for t in tokens_of(r["body"])}
    all_nonces = {n for r in responses for n in nonces_of(r["body"])} | {
        header_nonce(r["headers"].get("content-security-policy-report-only", "")) for r in responses
    }
    all_nonces.discard("")
    carries = bool(all_tokens or all_nonces)
    rec = cache_record(key)
    in_cache = isinstance(rec, tuple) and len(rec) >= 1 and isinstance(rec[0], bytes)
    kept = in_cache and mark.encode() in rec[0]
    labelled = in_cache and b"sfslot-" in rec[0]
    leaked = in_cache and any(v.encode() in rec[0] for v in all_tokens | all_nonces)
    row["кэш после"] = cell(bool(kept and (labelled or not carries) and not leaked and ok_status))
    rep.check(
        row["кэш после"] == OK,
        f"{tag}: кэш после — запись со сторожем на месте, метки в ней, токена и nonce ответов нет "
        f"(запись={in_cache}, сторож={kept}, метки={labelled}, нужны={carries}, утечка={leaked})",
        code="cache-after",
    )

    # 2. токены: после снятия маски == секрет куки СВОЕГО контекста, секреты A и B разные;
    # кука выдана в каждом ответе; токена нет ни в одном теле — «нет формы» (покрытие — в итоге)
    csrf_name = _csrf_cookie_name()
    t2, t3, tb = (tokens_of(by_name[n]["body"]) for n in ("A2 хит", "A3 хит", "B1 хит"))
    if not all_tokens:
        notes.append(
            "в теле страницы нет ни одного токена CSRF (форм с токеном нет) — токены, кука, BREACH не проверить"
        )
        rep.note(f"{tag}: нет формы с токеном на странице — колонки токены/кука/BREACH «нет формы»")
        row["токены"] = row["кука"] = row["BREACH"] = NOFORM
        secret_a = ""
    else:
        secret_a, secret_b = (
            next((secret_of(c["value"]) for c in ctx.cookies() if c["name"] == csrf_name), "")
            for ctx in (ctx_a, ctx_b)
        )
        own_a, own_b = tokens_own(t2, secret_a), tokens_own(tb, secret_b)
        row["токены"] = cell(own_a and own_b and secret_a != secret_b)
        rep.check(
            row["токены"] == OK,
            f"{tag}: токен хита == секрет куки своего контекста (A={own_a}, B={own_b}), "
            f"секреты A и B разные ({secret_a != secret_b})",
            code="tokens",
        )
        issued = [any(c.startswith(csrf_name + "=") for c in r["cookies"]) for r in responses]
        row["кука"] = cell(all(issued))
        rep.check(
            all(issued),
            f"{tag}: CSRF-кука `{csrf_name}` выдана в каждом ответе ({issued})",
            code="cookie",
        )
        # 3. BREACH: маски двух ХИТОВ одного контекста разные, оба токена — свои
        fresh = bool(t2 and t3 and not set(t2) & set(t3))
        row["BREACH"] = cell(fresh and own_a and tokens_own(t3, secret_a))
        rep.check(
            row["BREACH"] == OK,
            f"{tag}: маски токена хитов A2 и A3 разные ({fresh}), оба токена свои",
            code="breach",
        )

    # 4. POST из тела хита: настоящие приёмники; страница приёмника — тоже хит (сторож)
    for name, selector, fill in receivers_for(portal, path):
        res, page_hit = post_receiver(browser, host, selector, fill, path, mark)
        if not page_hit:
            hit_ok = False
            res = False if res is not None else None
        rep.check(page_hit, f"{tag}: страница приёмника «{name}» — хит (сторож в теле)", code="hit")
        row["POST"][name] = cell(res)
        if res is not None:
            rep.check(res, f"{tag}: POST «{name}» из тела хита — не 403", code="post")
        else:
            rep.note(f"{tag}: нет формы «{name}» (на этой странице блока нет)")

    # 5. POST без токена: только с CSRF-кукой контекста и на адрес POST-формы из тела хита
    action = post_action(by_name["A2 хит"]["body"], host)
    if not secret_a or action is None:
        row["без токена"] = NOFORM
        rep.note(
            f"{tag}: «без токена» не проверить — нет CSRF-куки контекста или POST-формы в теле"
        )
    else:
        cookie_header = "; ".join(f"{c['name']}={c['value']}" for c in ctx_a.cookies())
        status = raw_post(host, action, cookie_header)
        row["без токена"] = cell(status == 403)
        rep.check(
            status == 403,
            f"{tag}: POST {action} без токена, с кукой контекста — {status} (нужен 403)",
            code="no-token",
        )

    # 6. nonce тела == nonce заголовка CSP; у каждого ответа свой. У портала шаблон nonce не выводит —
    # «нет формы» (витрина обязана: `_base.html`); покрытие колонки — в итоге прогона
    nonce_ok, seen_nonces, any_body_nonce = True, [], False
    for r in responses:
        csp = r["headers"].get("content-security-policy-report-only", "")
        hn, bn = header_nonce(csp), nonces_of(r["body"])
        bn.discard("")
        any_body_nonce = any_body_nonce or bool(bn)
        if hn:
            seen_nonces.append(hn)
        if not csp or bn != ({hn} if hn else set()):
            nonce_ok = False
            notes.append(
                f"{r['name']}: nonce тела {sorted(bn)[:2]} != заголовка {hn!r} (CSP {'есть' if csp else 'нет'})"
            )
    if portal and not any_body_nonce and not seen_nonces and nonce_ok:
        row["nonce"] = NOFORM
        notes.append(
            "портал не выводит nonce в тело и заголовок (инлайн-скриптов с nonce нет) — сверять нечего"
        )
        rep.note(f"{tag}: nonce в теле и заголовке нет (портал) — колонка «нет формы»")
    else:
        distinct = len(set(seen_nonces)) == len(seen_nonces) == len(responses)
        if not distinct:
            notes.append(f"nonce не у каждого ответа свой или не у каждого есть: {seen_nonces}")
        row["nonce"] = cell(nonce_ok and distinct and ok_status)
        rep.check(
            row["nonce"] == OK,
            f"{tag}: nonce тела == nonce заголовка, у каждого ответа свой",
            code="nonce",
        )

    # 7. sfslot- в сыром теле каждого ответа (и только у ответов 200)
    clean = ok_status and all("sfslot-" not in r["body"] for r in responses)
    row["sfslot"] = cell(clean)
    rep.check(clean, f"{tag}: ответы 200, в сыром теле нет `sfslot-`", code="sfslot")

    # 8. Content-Length == длина тела (сырой запрос без сжатия): хит без кук (сторож) и промах
    cl_ok = True
    for drop in (False, True):
        kind = "промах" if drop else "хит"
        if drop:
            cache_drop(key)
        status, headers, body = raw_get(host, path)
        if status != 200:
            cl_ok = False
            notes.append(f"сырой GET ({kind}): статус {status}")
        if "content-length" not in headers:
            cl_ok = False
            notes.append(f"сырой GET ({kind}): нет Content-Length")
        elif int(headers["content-length"]) != len(body):
            cl_ok = False
            notes.append(
                f"сырой GET ({kind}): Content-Length {headers['content-length']} != {len(body)}"
            )
        if b"sfslot-" in body:
            cl_ok = False
            notes.append(f"сырой GET ({kind}): sfslot- в теле")
        if not drop:
            raw_hit = mark.encode() in body
            hit_ok = hit_ok and raw_hit
            rep.check(raw_hit, f"{tag}: сырой GET без кук — хит (сторож в теле)", code="hit")
    row["длина"] = cell(cl_ok)
    rep.check(cl_ok, f"{tag}: статус 200, Content-Length есть и равен длине тела", code="length")
    row["хит"] = cell(hit_ok)

    # 9. детерминизм: два промаха (ключ удалён — сторожа в теле нет), статус 200, токен подставлен
    bodies, sound = [], True
    for _ in range(2):
        cache_drop(key)
        status, headers, body = raw_get(host, path)
        text = body.decode("utf-8", "replace")
        if (
            status != 200
            or not text.strip()
            or mark in text
            or (all_tokens and not tokens_of(text))
        ):
            sound = False
            notes.append(
                f"промах детерминизма: статус {status}, длина {len(text)}, сторож {mark in text}, "
                f"токенов {len(tokens_of(text))}"
            )
        bodies.append(
            normalized(
                text,
                tokens_of(text),
                nonces_of(text)
                | {header_nonce(headers.get("content-security-policy-report-only", ""))},
            )
        )
    kind, why = determinism(*bodies)
    row["детерминизм"] = BAD if not sound or kind == "diff" else (OK if kind == "ok" else KNOWN)
    if kind == "section":
        rep.note(
            f"{tag}: два промаха расходятся только в data-sf-section (известная находка, не секрет)"
        )
    rep.check(
        row["детерминизм"] != BAD,
        f"{tag}: два промаха — 200, без сторожа, с токеном — равны после замены токена и nonce ({why})",
        code="determinism",
    )


def _csrf_cookie_name() -> str:
    from django.conf import settings

    return settings.CSRF_COOKIE_NAME


# --- итог -------------------------------------------------------------------------------------


def table(results, tail: list[str]) -> str:
    receivers = [r[0] for r in RECEIVERS]
    head = ["бизнес", *COLUMNS]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for res in results:
        c = res["cells"]
        values = [c[k] if k != "POST" else c.get("_post_summary", BAD) for k in COLUMNS]
        lines.append("| " + " | ".join([res["label"], *values]) + " |")
    lines += [
        "",
        "POST по приёмникам (✓ — не 403; «нет формы» — блока на странице нет, это не ✓ и не ✗):",
        "",
    ]
    lines += ["| бизнес | " + " | ".join(receivers) + " |", "|" + "---|" * (len(receivers) + 1)]
    for res in results:
        post = res["cells"]["POST"]
        lines.append(
            "| " + " | ".join([res["label"], *[post.get(r, "—") for r in receivers]]) + " |"
        )
    lines += [
        "",
        f"`{OK}` — проверка пройдена; `{BAD}` — нет; `{KNOWN}` — тела двух промахов расходятся только в"
        " `data-sf-section` у раздела без id (известная находка, не секрет); «нет формы» — на странице нет"
        " такого блока (ячейка `—` — приёмник к бизнесу не относится); «кэш до» — «есть» / «нет»: что"
        " лежало по ключу до первого GET прогона (наблюдение).",
        "",
        *tail,
    ]
    notes = [f"- {r['label']}: {n}" for r in results for n in r["notes"]]
    if notes:
        lines += ["", "Пометки:", *notes]
    return "\n".join(lines)


def parse_args(argv: list[str]):
    parser = argparse.ArgumentParser(description="SE-5a.1 B: стенд кэша главной и портала")
    parser.add_argument("--out", help="папка отчёта report.md (обязательна для прогона)")
    parser.add_argument("--only", default="", help="бизнесы через запятую: подпись или поддомен")
    parser.add_argument("--prepare", action="store_true", help="блок подписки на главной shop")
    args = parser.parse_args(argv)
    if not args.prepare and not args.out:
        parser.error("нужна папка отчёта: --out <папка> (или шаг подготовки --prepare)")
    return args


def select(only: str) -> list[tuple]:
    """Бизнесы прогона; неизвестное имя в `--only` — ошибка (пустой прогон был бы «зелёным»)."""
    if not only:
        return list(BUSINESSES)
    names = [n.strip() for n in only.split(",") if n.strip()]
    known = {b[0]: b for b in BUSINESSES} | {b[1].split(".")[0]: b for b in BUSINESSES}
    unknown = [n for n in names if n not in known]
    if unknown or not names:
        sys.exit(f"--only: неизвестный бизнес {unknown}; есть: {sorted(known)}")
    return [b for b in BUSINESSES if any(known[n] is b for n in names)]


def main(argv: list[str]) -> None:
    args = parse_args(argv)
    if not os.environ.get("DB_NAME", "").endswith("_stand"):
        sys.exit("стенд читает кэш и БД стенда: DB_NAME=…_stand (см. шапку файла)")
    chosen = select(args.only)
    django_setup()
    if args.prepare:
        prepare()
        return
    from django.conf import settings

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rep = sl.Report()
    rep.check(
        settings.PUBLIC_PAGE_CACHE_TTL > 0,
        "кэш страниц включён (PUBLIC_PAGE_CACHE_TTL > 0)",
        code="setup",
    )
    rep.check(
        bool(settings.CSP_REPORT_ONLY), "CSP Report-Only включён в настройках стенда", code="setup"
    )
    results = []
    collect_keys(chosen)
    # правило каркаса `*.siteadaptor.de` не покрывает сам главный домен платформы; контексты — свои
    # (`new_context`), а не `sl.open_page`: нужны несколько GET в одном контексте и контекст без куки языка
    rules = f"MAP *.{sl.BASE_DOMAIN} 127.0.0.1, MAP {sl.BASE_DOMAIN} 127.0.0.1"
    with sl.launch(args=[f"--host-resolver-rules={rules}"]) as browser:
        for label, host, portal, path in chosen:
            print(f"== {label}")
            results.append(run_business(rep, browser, label, host, portal, path))
    rep.check(bool(results), "прогнан хотя бы один бизнес", code="setup")
    if args.only:
        tail = [f"Покрытие не проверялось: прогон частичный (`--only {args.only}`)."]
        rep.note("покрытие приёмников и колонок не проверяется при --only — нужен полный прогон")
    else:
        missing = coverage(results)
        rep.check(
            not missing,
            f"покрытие: каждый приёмник и колонки {', '.join(COVERED)} — ✓ хотя бы в одной строке "
            f"(не покрыто: {missing or 'нет'})",
            code="coverage",
        )
        tail = [
            "Покрытие: "
            + (f"{BAD} не покрыто ни одной строкой — {', '.join(missing)}" if missing else f"{OK}")
            + " (каждый приёмник и колонки токены, кука, BREACH, POST, без токена, nonce — ✓ хотя бы в одной строке)."
        ]
    text = table(results, tail)
    print("\n" + text + "\n")
    (out / "report.md").write_text(text + "\n", encoding="utf-8")
    rep.finish("SE-5a.1 B")


if __name__ == "__main__":
    main(sys.argv[1:])

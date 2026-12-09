"""SE-5a.1 срез B: стенд кэша главной витрины и портала — токен CSRF и nonce CSP на каждой выдаче.

Что проверяет (план `docs/se5a1-csrf-cache-plan-2026-12-08.md` §6.1 п.11): главная витрины
(`pagecache.cache_storefront_page`) и портала (`cache_public_page`) лежат в кэше с метками
`sfslot-<hex32>` вместо токена CSRF и nonce CSP, а посетитель получает СВОИ значения. Нормализаторы
эталонов (`_HEX32`, `_CSRF`, `_NONCE`) утёкшую метку скрыли бы — поэтому стенд ищет `sfslot-` в
СЫРОМ теле ответа браузера. Без JS (`java_script_enabled=False`): работает только то, что даёт HTML.

На каждом бизнесе (shop, friseur, retreat, hotel, restaurant-demo, портал Solingen) два контекста
Chromium без JS, `GET /` ×2 (первый — промах, второй — хит), и по колонкам итога:

- «кэш до» — записи кэша нет до первого GET (стенд сам удаляет ключ `pagecache._sf_key` /
  `_pub_key`: кэш Redis общий у процесса сервера и стенда — `config/settings/stand.py`, база /2);
- «кэш после» — после двух GET запись есть, и в ней метки, а не токен (метки лежат в записи);
- «токены» — токены двух контекстов разные; «кука» — в каждом ответе выдана CSRF-кука;
- «BREACH» — маски токена у двух хитов одного контекста разные;
- «POST» — настоящие приёмники из тела хита отправкой формы в браузере: сердечко (Merkzettel),
  корзина, подписка (newsletter), на портале — «В подборку»; ответ не 403. Формы нет — «нет формы»
  (не ✓ и не ✗: у кита нет такого блока; «нет данных» = ✗, он значит, что форма найдена, а ответа нет);
- «без токена» — POST без токена с кукой — 403;
- «nonce» — `nonce="…"` в теле == nonce в `Content-Security-Policy-Report-Only` и свой у каждого
  ответа; «sfslot» — метки в сыром теле нет ни в одном ответе; «длина» — `Content-Length` == длина
  тела (сырой запрос без сжатия);
- «детерминизм» — два промаха (кэш сброшен) дают равные тела после замены токена и nonce на X;
  расходится только `data-sf-section` — отдельная пометка `≈` (известная находка, не секрет).

Запуск (стенд-БД и киты — один раз, сервер — на порту стенда; `DB_NAME=…_stand`, иначе выход):

    CREATE DATABASE platform_se5a1_stand;
    DB_NAME=platform_se5a1_stand uv run python manage.py migrate_schemas --shared --settings=config.settings.stand
    DB_NAME=platform_se5a1_stand uv run python manage.py seed_demo_tenants \\
        --kit shop friseur retreat hotel restaurant klingenbrot --settings=config.settings.stand
    DB_NAME=platform_se5a1_stand uv run python manage.py runserver 0.0.0.0:8051 \\
        --settings=config.settings.stand --noreload
    DB_NAME=platform_se5a1_stand uv run --with playwright python scripts/se5a1_cache_stand.py <папка> \\
        [--only shop,hotel]

Порт — `STAND_PORT` (8051). Итог — таблица в консоль и `<папка>/report.md`; ✗ → код выхода 1.
Не входит в CI (там нет браузера). `playwright install` не запускать.
"""

from __future__ import annotations

import http.client
import os
import re
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import standlib as sl  # noqa: E402

PORT = int(os.environ.get("STAND_PORT", "8051"))
ROOT = f"http://{{host}}:{PORT}"
OK, BAD, NOFORM, KNOWN = "✓", "✗", "нет формы", "≈"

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
#: приёмники: подпись → (CSS-селектор формы, поле-заполнитель или None)
RECEIVERS = (
    ("сердечко", "form[data-wish-form]", None),
    ("корзина", 'form[action$="/warenkorb/add/"]', None),
    ("подписка", 'form[action*="newsletter"]', "email"),
    ("В подборку", 'form[action$="/merkliste/toggle/"]', None),
)
_TOKEN = re.compile(r'name="csrfmiddlewaretoken"\s+value="([^"]+)"')
_NONCE_ATTR = re.compile(r'\bnonce="([^"]*)"')
_NONCE_HDR = re.compile(r"'nonce-([^']+)'")
_SECTION = re.compile(r'data-sf-section="[^"]*"')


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


def raw_get(host: str, path: str = "/", headers: dict | None = None):
    """Запрос без браузера и без кук — как первый посетитель; без сжатия (длина тела проверяема)."""
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
    conn.request(
        "GET",
        path,
        headers={"Host": f"{host}:{PORT}", "Accept-Encoding": "identity", **(headers or {})},
    )
    resp = conn.getresponse()
    body = resp.read()
    out = (resp.status, {k.lower(): v for k, v in resp.getheaders()}, body)
    conn.close()
    return out


#: хост → ключ кэша главной; собирается ДО запуска браузера (ORM нельзя звать из цикла Playwright)
KEYS: dict[str, str] = {}


def collect_keys(businesses) -> None:
    for _label, host, portal, path in businesses:
        try:
            KEYS[host + path] = cache_key(host, portal, path)[0]
        except Exception as exc:  # noqa: BLE001 — нет домена: бизнес получит ✗ «ключ не собран»
            print(f"  ключ {host}: {type(exc).__name__}: {exc}")


def raw_post(host: str, path: str, cookie: str) -> int:
    """POST без токена, но с кукой контекста — статус ответа (браузерный `request` резолвит DNS сам)."""
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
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
    conn.close()
    return status


# --- проход по одному бизнесу -----------------------------------------------------------------


def visit(ctx, url: str, path: str = "/"):
    """GET главной в контексте: (ответ, тело, заголовки в нижнем регистре, set-cookie)."""
    page = ctx.new_page()
    resp = page.goto(url + path)
    body = resp.body().decode("utf-8", "replace")
    headers = {k.lower(): v for k, v in resp.all_headers().items()}
    cookies = [v for v in resp.header_values("set-cookie")]
    page.close()
    return resp, body, headers, cookies


def post_receiver(
    browser, url: str, selector: str, fill: str | None, path: str = "/"
) -> bool | None:
    """Форма из тела хита, отправка кнопкой в браузере без JS. None — формы нет; False — ответ
    403/5xx или нет ответа («нет данных»)."""
    ctx = browser.new_context(java_script_enabled=False, locale="de-DE")
    try:
        page = ctx.new_page()
        page.goto(url + path)
        form = page.locator(selector).first
        if form.count() == 0:
            return None
        if fill:
            field = form.locator(f'input[name="{fill}"], input[type="{fill}"]').first
            if field.count() == 0:
                return None
            field.fill(f"stand-{uuid.uuid4().hex[:8]}@example.com")
        seen = []
        page.on("response", lambda r: seen.append(r) if r.request.method == "POST" else None)
        button = form.locator(
            'button[type="submit"], input[type="submit"], button:not([type])'
        ).first
        if button.count() == 0:
            return None
        with page.expect_navigation(timeout=15000):
            button.click()
        return bool(seen) and all(r.status < 400 for r in seen)
    except Exception as exc:  # noqa: BLE001 — «нет данных» = ✗, причина — в консоль
        print(f"    POST {selector}: {type(exc).__name__}: {str(exc)[:140]}")
        return False
    finally:
        ctx.close()


def first_action(body: str) -> str | None:
    m = re.search(r'<form[^>]*method="post"[^>]*action="([^"]+)"', body, re.I) or re.search(
        r'<form[^>]*action="([^"]+)"[^>]*method="post"', body, re.I
    )
    return m.group(1) if m else None


def run_business(rep: sl.Report, browser, label: str, host: str, portal: bool, path: str) -> dict:
    url = ROOT.format(host=host)
    row = dict.fromkeys(COLUMNS, BAD)
    row["POST"] = {}
    notes: list[str] = []
    tag = label
    key = KEYS.get(host + path)
    if key is None:
        rep.check(False, f"{tag}: ключ кэша не собран (нет домена {host} в стенд-БД)", code="setup")
        row["POST"] = {r[0]: BAD for r in RECEIVERS}
        return {"label": label, "cells": row, "notes": ["ключ кэша не собран"]}

    # 1. кэш до — записи нет (стенд сбрасывает её сам: кэш общий, запись могла лежать с прошлого прогона)
    cache_drop(key)
    row["кэш до"] = cell(cache_record(key) is None)
    rep.check(row["кэш до"] == OK, f"{tag}: кэш до — записи нет", code="cache-before")

    ctx_a = browser.new_context(java_script_enabled=False, locale="de-DE")
    ctx_b = browser.new_context(java_script_enabled=False, locale="de-DE")
    responses = []  # (имя, status, body, headers, set-cookie)
    for name, ctx in (("A1 промах", ctx_a), ("A2 хит", ctx_a), ("B1 хит", ctx_b)):
        resp, body, headers, cookies = visit(ctx, url, path)
        responses.append((name, resp.status, body, headers, cookies))
    names = {r[0]: r for r in responses}
    ok_status = all(r[1] == 200 for r in responses)
    rep.check(ok_status, f"{tag}: ответы 200 ({[r[1] for r in responses]})", code="status")

    # 1b. кэш после — запись есть; метки в ней, если страница несёт токен или nonce (токена в записи нет)
    served = names["A1 промах"][2]
    carries = bool(tokens_of(served) or nonces_of(served))
    rec = cache_record(key)
    in_cache = isinstance(rec, tuple) and len(rec) >= 1
    labelled = in_cache and b"sfslot-" in rec[0]
    leaked = in_cache and any(t.encode() in rec[0] for t in tokens_of(served))
    row["кэш после"] = cell(
        bool(in_cache and (labelled or not carries) and not leaked and ok_status)
    )
    rep.check(
        row["кэш после"] == OK,
        f"{tag}: кэш после — запись есть, метки в ней, токена нет "
        f"(запись={in_cache}, метки={labelled}, нужны={carries}, токен в записи={leaked})",
        code="cache-after",
    )

    # 2. токены контекстов разные, кука выдана в каждом ответе; нет токена ни в одном теле — «нет формы»
    ta = tokens_of(names["A2 хит"][2])
    tb = tokens_of(names["B1 хит"][2])
    t1 = tokens_of(names["A1 промах"][2])
    form_free = not any(tokens_of(r[2]) for r in responses)
    csrf_name = _csrf_cookie_name()
    cookie_ok = all(any(c.startswith(csrf_name + "=") for c in r[4]) for r in responses)
    if form_free:
        notes.append(
            "в теле главной нет ни одного токена CSRF (форм с токеном нет) — токены, кука, BREACH не проверить"
        )
        rep.note(f"{tag}: нет формы с токеном на главной — колонки токены/кука/BREACH «нет формы»")
        row["токены"] = row["кука"] = row["BREACH"] = NOFORM
    else:
        row["токены"] = cell(bool(ta and tb and not set(ta) & set(tb)))
        rep.check(
            row["токены"] == OK,
            f"{tag}: токены контекстов A и B разные (A={len(ta)} шт., B={len(tb)} шт.)",
            code="tokens",
        )
        row["кука"] = cell(cookie_ok)
        rep.check(
            cookie_ok,
            f"{tag}: CSRF-кука `{csrf_name}` выдана в каждом ответе "
            f"({[any(c.startswith(csrf_name + '=') for c in r[4]) for r in responses]})",
            code="cookie",
        )
        # 3. BREACH: маски ответов одного контекста разные (A1 — промах: свой токен тоже свежий)
        row["BREACH"] = cell(bool(t1 and ta and not set(t1) & set(ta)))
        rep.check(
            row["BREACH"] == OK,
            f"{tag}: маски токена двух ответов одного контекста разные",
            code="breach",
        )

    # 4. POST из тела: настоящие приёмники
    for name, selector, fill in RECEIVERS:
        if portal and name in ("сердечко", "корзина"):
            continue
        if name == "В подборку" and not path.startswith("/entdecken/"):
            continue
        if name == "подписка" and path.startswith("/entdecken/"):
            continue
        res = post_receiver(browser, url, selector, fill, path)
        row["POST"][name] = cell(res)
        if res is not None:
            rep.check(res, f"{tag}: POST «{name}» из тела хита — не 403", code="post")
        else:
            rep.note(f"{tag}: нет формы «{name}» (на этом бизнесе блока нет)")
    states = set(row["POST"].values())
    row["_post_summary"] = BAD if BAD in states else (OK if OK in states else NOFORM)

    # 5. POST без токена, но с кукой — 403
    action = first_action(names["A2 хит"][2]) or ("/konto/folgen/" if portal else "/warenkorb/add/")
    cookie_header = "; ".join(f"{c['name']}={c['value']}" for c in ctx_a.cookies())
    status = raw_post(host, action, cookie_header)
    row["без токена"] = cell(status == 403)
    rep.check(
        status == 403,
        f"{tag}: POST {action} без токена, с кукой ({'есть' if cookie_header else 'нет'}) — {status} (нужен 403)",
        code="no-token",
    )

    # 6. nonce тела == nonce заголовка CSP; у каждого ответа свой. У портала шаблон nonce не выводит —
    # «нет в теле» (витрина обязана: `_base.html`)
    nonce_ok, seen_nonces, any_body_nonce = True, [], False
    for name, _status, body, headers, _ in responses:
        csp = headers.get("content-security-policy-report-only", "")
        hn, bn = header_nonce(csp), nonces_of(body)
        bn.discard("")
        any_body_nonce = any_body_nonce or bool(bn)
        if hn:
            seen_nonces.append(hn)
        if not csp or bn != ({hn} if hn else set()):
            nonce_ok = False
            notes.append(
                f"{name}: nonce тела {sorted(bn)[:2]} != заголовка {hn!r} (CSP {'есть' if csp else 'нет'})"
            )
    if portal and not any_body_nonce and nonce_ok:
        row["nonce"] = NOFORM
        notes.append(
            "портал не выводит nonce в тело и заголовок (инлайн-скриптов с nonce нет) — сверять нечего"
        )
        rep.note(f"{tag}: nonce в теле и заголовке нет (портал) — колонка «нет формы»")
    else:
        distinct = len(set(seen_nonces)) == len(seen_nonces) and len(seen_nonces) == len(responses)
        if not distinct:
            notes.append(f"nonce не у каждого ответа свой или не у каждого есть: {seen_nonces}")
        row["nonce"] = cell(nonce_ok and distinct)
        rep.check(
            row["nonce"] == OK,
            f"{tag}: nonce тела == nonce заголовка, у каждого ответа свой",
            code="nonce",
        )

    # 7. sfslot- в сыром теле каждого ответа
    clean = all("sfslot-" not in r[2] for r in responses)
    row["sfslot"] = cell(clean)
    rep.check(clean, f"{tag}: в сыром теле нет `sfslot-`", code="sfslot")

    # 8. Content-Length == длина тела (сырой запрос без сжатия, хит без кук и промах после сброса)
    cl_ok = True
    for drop in (False, True):
        if drop:
            cache_drop(key)
        status, headers, body = raw_get(host, path)
        if "content-length" in headers and int(headers["content-length"]) != len(body):
            cl_ok = False
            notes.append(f"Content-Length {headers['content-length']} != {len(body)}")
        if b"sfslot-" in body:
            cl_ok = False
            notes.append("sfslot- в теле сырого запроса")
    row["длина"] = cell(cl_ok)
    rep.check(cl_ok, f"{tag}: Content-Length == длина тела", code="length")

    # 9. детерминизм: два промаха
    bodies = []
    for _ in range(2):
        cache_drop(key)
        status, headers, body = raw_get(host, path)
        text = body.decode("utf-8", "replace")
        bodies.append(
            normalized(
                text,
                tokens_of(text),
                nonces_of(text)
                | {header_nonce(headers.get("content-security-policy-report-only", ""))},
            )
        )
    kind, why = determinism(*bodies)
    row["детерминизм"] = OK if kind == "ok" else (KNOWN if kind == "section" else BAD)
    if kind == "section":
        rep.note(
            f"{tag}: два промаха расходятся только в data-sf-section (известная находка, не секрет)"
        )
    rep.check(
        kind != "diff",
        f"{tag}: два промаха равны после замены токена и nonce ({why})",
        code="determinism",
    )

    ctx_a.close()
    ctx_b.close()
    return {"label": label, "cells": row, "notes": notes}


def _csrf_cookie_name() -> str:
    from django.conf import settings

    return settings.CSRF_COOKIE_NAME


# --- итог -------------------------------------------------------------------------------------


def table(results) -> str:
    receivers = [r[0] for r in RECEIVERS]
    head = ["бизнес", *COLUMNS]
    lines = ["| " + " · ".join(head).replace(" · ", " | ") + " |", "|" + "---|" * len(head)]
    for res in results:
        c = res["cells"]
        values = [c[k] if k != "POST" else c.get("_post_summary", BAD) for k in COLUMNS]
        lines.append("| " + " | ".join([res["label"], *values]) + " |")
    lines += [
        "",
        "POST по приёмникам (✓ — не 403; «нет формы» — блока на ките нет, это не ✓ и не ✗):",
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
        " `data-sf-section` у раздела без id (известная находка, не секрет); «нет формы» — на ките нет такого"
        " блока (ячейка `—` — приёмник к бизнесу не относится).",
    ]
    notes = [f"- {r['label']}: {n}" for r in results for n in r["notes"]]
    if notes:
        lines += ["", "Пометки:", *notes]
    return "\n".join(lines)


def main(argv: list[str]) -> None:
    if not os.environ.get("DB_NAME", "").endswith("_stand"):
        sys.exit("стенд читает кэш и БД стенда: DB_NAME=…_stand (см. шапку файла)")
    out = Path(next((a for a in argv if not a.startswith("--")), "."))
    out.mkdir(parents=True, exist_ok=True)
    only = None
    if "--only" in argv:
        only = set(argv[argv.index("--only") + 1].split(","))
    django_setup()
    from django.conf import settings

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
    collect_keys([b for b in BUSINESSES if not only or b[1].split(".")[0] in only or b[0] in only])
    # правило каркаса `*.siteadaptor.de` не покрывает сам главный домен платформы
    rules = f"MAP *.{sl.BASE_DOMAIN} 127.0.0.1, MAP {sl.BASE_DOMAIN} 127.0.0.1"
    with sl.launch(args=[f"--host-resolver-rules={rules}"]) as browser:
        for label, host, portal, path in BUSINESSES:
            if only and host.split(".")[0] not in only and label not in only:
                continue
            print(f"== {label}")
            results.append(run_business(rep, browser, label, host, portal, path))
    text = table(results)
    print("\n" + text + "\n")
    (out / "report.md").write_text(text + "\n", encoding="utf-8")
    rep.finish("SE-5a.1 B")


if __name__ == "__main__":
    main(sys.argv[1:])

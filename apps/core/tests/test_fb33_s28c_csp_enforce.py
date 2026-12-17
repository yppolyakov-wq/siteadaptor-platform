"""FB-33 стопка 28, срез 28c: блокирующий CSP витрины под флагом `CSP_ENFORCE_STOREFRONT` (решение 2 — A).

План `docs/fb33-stack28-plan-2026-12-14.md` §1.2, §6:
- флаг выключен (по умолчанию) — заголовок байт-в-байт прежний (Report-Only);
- флаг включён — блокирующий `Content-Security-Policy` только при nonce выведен ∧ схема бизнеса ∧ путь витрины
  ∧ не превью; кабинет, `/accounts/`, токен-входы, Mini App, превью Студии, public — Report-Only;
- `'unsafe-inline'` снят только из `script-src*` (29f: и `-elem`/`-attr`), `report-uri` сохраняется;
- MEDIUM ревью 28a: автоотправка токен-входа (`account/tg_start.html`, `account/owner_start.html`) — с nonce.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.http import HttpResponse
from django.template import Context, Template
from django.test import RequestFactory

from apps.core import middleware
from apps.core.middleware import CSPReportOnlyMiddleware

ROOT = Path(__file__).resolve().parents[3]
POLICY = "default-src 'self'; script-src 'self' 'unsafe-inline' https://js.stripe.com; style-src 'self' 'unsafe-inline'"
RO = "Content-Security-Policy-Report-Only"
CSP = "Content-Security-Policy"
NONCE_TPL = (
    '<script{% if request.csp_nonce %} nonce="{{ request.csp_nonce }}"{% endif %}>1</script>'
)


@pytest.fixture
def _csp(monkeypatch, settings):
    monkeypatch.setattr(middleware, "CSP_NONCE_IN_HEADER", True)
    settings.CSP_REPORT_ONLY = POLICY
    settings.CSP_REPORT_URI = ""
    settings.CSP_ENFORCE_STOREFRONT = False
    return settings


def _call(path="/", *, schema="shop", source=NONCE_TPL, preset=None):
    tpl = Template(source)

    def view(request):
        resp = HttpResponse(tpl.render(Context({"request": request})), content_type="text/html")
        if preset:
            resp[CSP] = preset
        return resp

    request = RequestFactory().get(path)
    if schema is not None:
        request.tenant = SimpleNamespace(schema_name=schema)
    return CSPReportOnlyMiddleware(view)(request)


def test_flag_is_off_by_default():
    from config.settings import base

    assert base.CSP_ENFORCE_STOREFRONT is False


def test_flag_off_keeps_report_only_header(_csp):
    resp = _call("/sortiment/")
    assert CSP not in resp
    nonce = re.search(r"'nonce-([^']+)'", resp[RO]).group(1)
    assert resp[RO] == (
        "default-src 'self'; script-src 'self' 'unsafe-inline' https://js.stripe.com 'nonce-"
        + nonce
        + "'; style-src 'self' 'unsafe-inline'"
    )


def test_flag_on_storefront_is_blocking_without_unsafe_inline_in_script_src(_csp):
    _csp.CSP_ENFORCE_STOREFRONT = True
    _csp.CSP_REPORT_URI = "https://sentry.example/csp"
    resp = _call("/sortiment/")
    assert RO not in resp
    header = resp[CSP]
    script_src = next(p for p in header.split(";") if p.strip().startswith("script-src"))
    assert "'unsafe-inline'" not in script_src
    assert "'nonce-" in script_src and "https://js.stripe.com" in script_src
    assert "style-src 'self' 'unsafe-inline'" in header
    assert header.endswith("; report-uri https://sentry.example/csp")


@pytest.mark.parametrize(
    "path",
    [
        "/dashboard/",
        "/catalog/",
        "/promotions/redeem/",
        "/imports/",
        "/crm/",
        "/accounts/login/",
        "/start/abc/",
        "/tg/start/abc/",
        "/tg/nur-in-der-app/",
        "/team/beitreten/abc/",
        "/vorschau/abc/",
        "/design-testen/",
        "/anmelden/link/",
        "/?preview=1",
        "/?tpl=grid",
        "/?look=warm",
        "/leistung/x/?preview=1",
    ],
)
def test_flag_on_cabinet_login_and_preview_stay_report_only(_csp, path):
    _csp.CSP_ENFORCE_STOREFRONT = True
    resp = _call(path)
    assert CSP not in resp
    assert "'unsafe-inline'" in resp[RO]


def test_flag_on_public_schema_and_no_tenant_stay_report_only(_csp):
    _csp.CSP_ENFORCE_STOREFRONT = True
    assert CSP not in _call("/", schema="public")
    assert CSP not in _call("/", schema=None)


def test_flag_on_page_without_nonce_stays_report_only(_csp):
    _csp.CSP_ENFORCE_STOREFRONT = True
    resp = _call("/sortiment/", source="<p>ohne Skript</p>")
    assert CSP not in resp and RO in resp


def test_flag_on_does_not_override_view_own_csp(_csp):
    _csp.CSP_ENFORCE_STOREFRONT = True
    resp = _call("/sortiment/", preset="frame-ancestors https://web.telegram.org")
    assert resp[CSP] == "frame-ancestors https://web.telegram.org"


def test_konto_is_storefront_and_enforced(_csp):
    _csp.CSP_ENFORCE_STOREFRONT = True
    assert CSP in _call("/konto/")


def test_skip_prefixes_cover_cabinet_prefixes():
    from apps.core.i18n_cabinet import CABINET_PREFIXES

    assert set(CABINET_PREFIXES) <= set(middleware.CSP_ENFORCE_SKIP_PREFIXES)
    assert set(middleware.StorefrontFrameOptionsMiddleware._BLOCK_PREFIXES) <= set(
        middleware.CSP_ENFORCE_SKIP_PREFIXES
    )


@pytest.mark.parametrize(
    "name,path",
    [("account/tg_start.html", "/tg/start/abc/"), ("account/owner_start.html", "/start/abc/")],
)
def test_token_login_autosubmit_script_carries_nonce(_csp, name, path):
    """29f (2): рендером через middleware — каждый инлайн-`<script>` страницы токен-входа несёт nonce заголовка
    (текстовая проверка шаблона не видела скриптов из `base_auth.html` и инклюдов)."""
    from django.template.loader import render_to_string

    def view(request):
        return HttpResponse(render_to_string(name, {}, request=request), content_type="text/html")

    request = RequestFactory().get(path)
    from apps.tenants.models import Tenant

    # без записи: только поля для рендера
    request.tenant = Tenant(schema_name="shop", name="Shop", slug="shop")
    resp = CSPReportOnlyMiddleware(view)(request)
    nonce = re.search(r"'nonce-([^']+)'", resp[RO]).group(1)
    body = resp.content.decode()
    inline = [tag for tag in re.findall(r"<script\b[^>]*>", body) if " src=" not in tag]
    assert inline, "автоотправка входа — инлайн-скрипт"
    for tag in inline:
        assert f'nonce="{nonce}"' in tag, tag


POLICY_ELEM = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; script-src-elem 'self' 'unsafe-inline' "
    "https://js.stripe.com; script-src-attr 'unsafe-inline'; style-src 'self' 'unsafe-inline'"
)


def _directive(header, name):
    return next(p.strip() for p in header.split(";") if p.split() and p.split()[0] == name)


def test_flag_on_strips_unsafe_inline_from_all_script_directives(_csp):
    """29f (1): политика из env с `script-src-elem`/`-attr` — блокирующий режим снимает `'unsafe-inline'` из всех
    трёх, `style-src` не трогает."""
    _csp.CSP_ENFORCE_STOREFRONT = True
    _csp.CSP_REPORT_ONLY = POLICY_ELEM
    header = _call("/sortiment/")[CSP]
    for name in ("script-src", "script-src-elem", "script-src-attr"):
        assert "'unsafe-inline'" not in _directive(header, name), name
    assert _directive(header, "style-src") == "style-src 'self' 'unsafe-inline'"
    assert "https://js.stripe.com" in _directive(header, "script-src-elem")


@pytest.mark.parametrize("flag", [False, True])
def test_nonce_goes_into_script_src_and_script_src_elem(_csp, flag):
    """29f (1): `script-src-elem` сильнее `script-src` для `<script>` — nonce и туда, иначе блокирующий режим режет
    все инлайн-скрипты витрины; `script-src-attr` nonce не принимает — туда не пишем."""
    _csp.CSP_ENFORCE_STOREFRONT = flag
    _csp.CSP_REPORT_ONLY = POLICY_ELEM
    resp = _call("/sortiment/")
    header = resp[CSP if flag else RO]
    nonce = re.search(r"'nonce-([^']+)'", header).group(1)
    assert f"'nonce-{nonce}'" in _directive(header, "script-src")
    assert f"'nonce-{nonce}'" in _directive(header, "script-src-elem")
    assert "'nonce-" not in _directive(header, "script-src-attr")


def test_policy_with_only_script_src_elem_gets_nonce(_csp):
    _csp.CSP_ENFORCE_STOREFRONT = True
    _csp.CSP_REPORT_ONLY = "default-src 'self'; script-src-elem 'self' 'unsafe-inline'"
    header = _call("/sortiment/")[CSP]
    elem = _directive(header, "script-src-elem")
    assert "'nonce-" in elem and "'unsafe-inline'" not in elem


def test_flag_on_without_nonce_in_header_stays_report_only(_csp, monkeypatch):
    """Откат E1 (`CSP_NONCE_IN_HEADER = False`) — блокирующий режим не включается (ревью 28c)."""
    _csp.CSP_ENFORCE_STOREFRONT = True
    monkeypatch.setattr(middleware, "CSP_NONCE_IN_HEADER", False)
    resp = _call("/sortiment/")
    assert CSP not in resp and "'unsafe-inline'" in resp[RO]


def test_flag_on_embed_widget_stays_report_only(_csp):
    """G10 (`?embed=1`, `xframe_options_exempt`) кадрируется чужими сайтами — блокирующий `frame-ancestors 'self'`
    его сломал бы (ревью security 28c, HIGH-1)."""
    _csp.CSP_ENFORCE_STOREFRONT = True
    assert CSP not in _call("/termin/x/?embed=1")
    tpl = Template(NONCE_TPL)

    def view(request):
        resp = HttpResponse(tpl.render(Context({"request": request})), content_type="text/html")
        resp.xframe_options_exempt = True
        return resp

    request = RequestFactory().post("/termin/x/buchen/")
    request.tenant = SimpleNamespace(schema_name="shop")
    resp = CSPReportOnlyMiddleware(view)(request)
    assert CSP not in resp and RO in resp


def test_flag_on_policy_without_script_src_stays_report_only(_csp):
    """Политика из env без `script-src`: nonce некуда поставить — блокирующий `default-src` резал бы скрипты."""
    _csp.CSP_ENFORCE_STOREFRONT = True
    _csp.CSP_REPORT_ONLY = "default-src 'self'"
    assert CSP not in _call("/sortiment/")


# --- 29-DR (ревью security, LOW → дёшево): разбор директив как в браузере — пробелы любые, регистр не важен ---
def test_policy_tokens_any_whitespace_and_case():
    """Таб между именем и источниками и `SCRIPT-SRC-ELEM` / `'Unsafe-Inline'` (CSP регистронезависим): nonce
    дописывается туда же, откуда снимается `'unsafe-inline'` — иначе блокирующий режим режет инлайн-скрипты
    или оставляет `'unsafe-inline'` при «включённой» защите."""
    policy = "default-src 'self'; script-src-elem\t'self' 'unsafe-inline'; SCRIPT-SRC 'self' 'Unsafe-Inline'"
    with_nonce = middleware._policy_with_nonce(policy, "N")
    parts = [p.strip() for p in with_nonce.split(";")]
    assert parts[1].endswith("'nonce-N'") and parts[2].endswith("'nonce-N'")
    stripped = middleware._strip_unsafe_inline_script(with_nonce)
    assert "unsafe-inline" not in stripped.lower()
    assert "'nonce-N'" in stripped.split(";")[1] and "'nonce-N'" in stripped.split(";")[2]

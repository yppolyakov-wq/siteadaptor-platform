"""FB-33 стопка 28, срез 28c: блокирующий CSP витрины под флагом `CSP_ENFORCE_STOREFRONT` (решение 2 — A).

План `docs/fb33-stack28-plan-2026-12-14.md` §1.2, §6:
- флаг выключен (по умолчанию) — заголовок байт-в-байт прежний (Report-Only);
- флаг включён — блокирующий `Content-Security-Policy` только при nonce выведен ∧ схема бизнеса ∧ путь витрины
  ∧ не превью; кабинет, `/accounts/`, токен-входы, Mini App, превью Студии, public — Report-Only;
- `'unsafe-inline'` снят только из `script-src`, `report-uri` сохраняется;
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


@pytest.mark.parametrize("name", ["account/tg_start.html", "account/owner_start.html"])
def test_token_login_autosubmit_script_carries_nonce(name):
    text = (ROOT / "templates" / name).read_text(encoding="utf-8")
    assert '<script{% if request.csp_nonce %} nonce="{{ request.csp_nonce }}"{% endif %}>' in text
    assert "<script>" not in text

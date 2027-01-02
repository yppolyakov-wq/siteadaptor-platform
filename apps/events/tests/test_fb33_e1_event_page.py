"""FB-33 стопка 20, срез E1: страница события — CSP-nonce, подписи полей, якорь, ранние отказы,
месяц календаря.

- S13-csp: инлайн-скрипты страницы события несут nonce запроса; в заголовок CSP он идёт
  только с `CSP_NONCE_IN_HEADER` (включён срезом A1b, 20-e1-csp);
- S13-event-form: имя, e-mail, телефон брони и листа ожидания — с подписью и `maxlength`;
- S13-event-anchor: отказ брони без JS возвращает к форме (`#buchen`);
- S13-event-early: ранний отказ (имя, 429, нет мест, промокод) не теряет введённое;
- 18d-3: месяц календаря событий — на языке страницы.
"""

import pathlib
import re
from datetime import timedelta
from unittest import mock

import pytest
from django.conf import settings
from django.http import HttpResponse
from django.template import Context, Template
from django.test import RequestFactory
from django.utils import timezone, translation

from apps.core import middleware
from apps.core.middleware import CSPReportOnlyMiddleware
from apps.events import public_views
from apps.events.models import Event, Ticket
from apps.events.tests.test_calendar_ical import _req as _get_req
from apps.events.tests.test_fb33_d6_select_only import _book, _detail, _event, _form, _req

pytestmark = pytest.mark.django_db

TEMPLATE = pathlib.Path("templates/storefront/event_detail.html")
CONTACT = {"name": "Anna Gast", "email": "anna@gast.de", "phone": "0170 123", "quantity": "2"}


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


# --- S13-csp ------------------------------------------------------------------------
def _nonce_of(header):
    found = re.search(r"'nonce-([^']+)'", header)
    return found.group(1) if found else None


def test_event_page_inline_scripts_carry_request_nonce(monkeypatch):
    """Код для A1 готов: при включённом `CSP_NONCE_IN_HEADER` скрипты страницы события и
    заголовок несут один nonce (по умолчанию выключен — `test_fb33_e1_review_fixes`)."""
    monkeypatch.setattr(middleware, "CSP_NONCE_IN_HEADER", True)
    event = _event()
    request = _req("get")
    resp = CSPReportOnlyMiddleware(lambda r: public_views.veranstaltung_detail(r, pk=event.pk))(
        request
    )
    nonce = _nonce_of(resp["Content-Security-Policy-Report-Only"])
    assert nonce, "в заголовке CSP нет nonce"
    script_src = next(
        d for d in resp["Content-Security-Policy-Report-Only"].split(";") if "script-src" in d
    )
    assert f"'nonce-{nonce}'" in script_src
    html = resp.content.decode()
    rv1 = re.findall(r"<script([^>]*)>\s*\(function \(\) \{\s*document\.querySelectorAll", html)
    assert rv1 and all(f'nonce="{nonce}"' in attrs for attrs in rv1)


def test_event_template_every_inline_script_has_nonce():
    text = TEMPLATE.read_text() + (TEMPLATE.parent / "_event_book.html").read_text()
    tags = re.findall(r"<script[^>]*>", text)
    assert tags and all('nonce="{{ request.csp_nonce }}"' in t for t in tags)


def test_nonce_fresh_per_request_and_absent_when_unused(monkeypatch):
    monkeypatch.setattr(middleware, "CSP_NONCE_IN_HEADER", True)
    tpl = Template('<script nonce="{{ request.csp_nonce }}">1</script>')

    def view(request):
        return HttpResponse(tpl.render(Context({"request": request})), content_type="text/html")

    one = CSPReportOnlyMiddleware(view)(RequestFactory().get("/"))
    two = CSPReportOnlyMiddleware(view)(RequestFactory().get("/"))
    n1 = _nonce_of(one["Content-Security-Policy-Report-Only"])
    n2 = _nonce_of(two["Content-Security-Policy-Report-Only"])
    assert n1 and n2 and n1 != n2
    assert f'nonce="{n1}"' in one.content.decode()
    plain = CSPReportOnlyMiddleware(lambda r: HttpResponse("x", content_type="text/html"))(
        RequestFactory().get("/")
    )
    # шаблон nonce не вывел — политика прежняя ('unsafe-inline' остаётся в силе)
    assert "'nonce-" not in plain["Content-Security-Policy-Report-Only"]


# --- S13-event-form -----------------------------------------------------------------
LIMITS = {"name": "200", "email": "254", "phone": "40"}


def _labelled(form_html, name):
    labels = re.findall(r"<label\b.*?</label>", form_html, re.S)
    return any(re.search(rf'<input[^>]*\bname="{name}"', lab) for lab in labels)


def _input(form_html, name):
    found = re.search(rf'<input[^>]*\bname="{name}"[^>]*>', form_html)
    assert found, name
    return found.group(0)


@pytest.mark.parametrize("field", ["name", "email", "phone"])
def test_booking_contact_fields_labelled_and_capped(field):
    _resp, html = _detail(_event())
    form = _form(html)
    assert _labelled(form, field), f"{field} без подписи"
    assert f'maxlength="{LIMITS[field]}"' in _input(form, field)


@pytest.mark.parametrize("field", ["name", "email", "phone"])
def test_waitlist_contact_fields_labelled_and_capped(field):
    event = _event(capacity=1)
    _book(event, {**CONTACT, "quantity": "1"})
    event.refresh_from_db()
    _resp, html = _detail(event)
    found = re.search(r'<form method="post" action="[^"]*/warteliste/".*?</form>', html, re.S)
    assert found, "нет формы листа ожидания"
    form = found.group(0)
    assert _labelled(form, field), f"{field} без подписи"
    assert f'maxlength="{LIMITS[field]}"' in _input(form, field)


# --- S13-event-anchor + S13-event-early ---------------------------------------------
def _refused(case):
    event = _event(capacity=1) if case == "soldout" else _event()
    data = dict(CONTACT)
    if case == "name":
        data["name"] = ""
    if case == "voucher":
        data["voucher_code"] = "GS-NOPE00"
    if case == "429":
        # гость с сессией: без cookie сверх лимита ввод не хранится (ревью E1, п. 3)
        request = _req("post", data)
        request.session.save()  # настоящая сессия (мусорный cookie — как без cookie, круг 2)
        request.COOKIES[settings.SESSION_COOKIE_NAME] = request.session.session_key
        with mock.patch.object(public_views.ratelimit, "hit", return_value=True):
            resp = public_views.veranstaltung_book(request, pk=event.pk)
    else:
        request, resp = _book(event, data)
    return event, request, resp


REFUSALS = ["name", "429", "soldout", "voucher"]


@pytest.mark.parametrize("case", REFUSALS)
def test_refusal_returns_to_form_anchor(case):
    event, _request, resp = _refused(case)
    assert resp.status_code == 302
    assert resp.url.endswith("#buchen"), resp.url
    assert not Ticket.objects.filter(event=event).exists()


@pytest.mark.parametrize("case", REFUSALS)
def test_early_refusal_keeps_input(case):
    event, request, _resp = _refused(case)
    _r, html = _detail(event, session_from=request)
    form = _form(html)
    assert 'value="anna@gast.de"' in form and 'value="0170 123"' in form
    if case != "name":
        assert 'value="Anna Gast"' in form


def test_get_redirect_without_anchor():
    event = _event()
    resp = public_views.veranstaltung_book(_req("get"), pk=event.pk)
    assert not resp.url.endswith("#buchen")


# --- 18d-3 --------------------------------------------------------------------------
GERMAN = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August"]
GERMAN += ["September", "Oktober", "November", "Dezember"]


def test_calendar_month_in_page_language_ru():
    start = timezone.now() + timedelta(days=10)
    Event.objects.create(
        title="RuMonat", starts_at=start, status=Event.STATUS_PUBLISHED, capacity=5
    )
    with translation.override("ru"):
        body = public_views.veranstaltung_calendar(_get_req("/veranstaltung/kalender/"))
    html = body.content.decode()
    assert re.search(rf"[А-Яа-яЁё]+ {start.year}", html), "месяц не по-русски"
    assert not any(f"{m} {start.year}" in html for m in GERMAN)


def test_calendar_month_german_unchanged():
    start = timezone.now() + timedelta(days=10)
    Event.objects.create(
        title="DeMonat", starts_at=start, status=Event.STATUS_PUBLISHED, capacity=5
    )
    with translation.override("de"):
        body = public_views.veranstaltung_calendar(_get_req("/veranstaltung/kalender/"))
    assert f"{GERMAN[start.month - 1]} {start.year}" in body.content.decode()

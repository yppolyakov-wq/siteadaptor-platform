"""FB-33 стопка 20, срез E1 — правки ревью (круг 1).

1. Текст отказа брони — в карточке брони (`<section id="buchen">` перед `<form>`), один раз;
2. поле-причина отказа помечено `aria-invalid` + `aria-describedby` на блок ошибки;
3. сверх лимита без cookie сессии — ни записи сессии, ни запросов к БД;
4. CSP: nonce в заголовке и во всех инлайн-скриптах страницы (срез A1b);
5. слишком длинные контакты — отказ, а не 500;
6. sold-out (`available=0`) — форма листа ожидания с введённым;
7. слот с PII не живёт дольше своего TTL, если сессию создал отказ;
8. лист ожидания: 429 и «нет e-mail» — возврат к `#buchen` с сообщением;
9. `maxlength` у промокода, `autocomplete="name"` у подписи.
"""

import re
from importlib import import_module
from unittest import mock

import pytest
from django.conf import settings
from django.contrib.messages import get_messages
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import translation
from django.utils.translation import gettext

from apps.core.middleware import CSPReportOnlyMiddleware
from apps.core.tests.test_fb33_s28a_csp_nonce import DATA_BLOCK_RE
from apps.events import public_views
from apps.events.models import Ticket
from apps.events.tests.test_fb33_d6_select_only import _detail, _event, _form, _req
from apps.events.tests.test_fb33_e1_event_page import CONTACT, REFUSALS, _input
from apps.promotions.models import Customer

pytestmark = pytest.mark.django_db

ERRORS = {
    "name": "Please tell us your name.",
    "429": "Zu viele Versuche. Bitte später erneut.",
    "soldout": "Sorry, only %(n)s seats left.",
    "voucher": "This voucher code is not valid.",
}


def _text(msgid):
    """Текст сообщения так, как его видит гость (язык брони — `LANGUAGE_CODE`)."""
    with translation.override(settings.LANGUAGE_CODE):
        text = gettext(msgid)
    return text % {"n": 1} if "%(n)s" in msgid else text


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _with_cookie(request):
    """Гость с настоящей сессией: она есть в хранилище, браузер шлёт её cookie."""
    request.session.save()
    request.COOKIES[settings.SESSION_COOKIE_NAME] = request.session.session_key
    return request


def _post(event, data, cookie=False, limited=False):
    request = _req("post", data)
    if cookie:
        _with_cookie(request)
    with mock.patch.object(public_views.ratelimit, "hit", return_value=limited):
        resp = public_views.veranstaltung_book(request, pk=event.pk)
    return request, resp


def _refused(case):
    event = _event(capacity=1) if case == "soldout" else _event()
    data = dict(CONTACT)
    if case == "name":
        data["name"] = ""
    if case == "voucher":
        data["voucher_code"] = "GS-NOPE00"
    # гость с сессией (у 429 без cookie ввод не хранится — п. 3)
    request, resp = _post(event, data, cookie=True, limited=case == "429")
    return event, request, resp


def _section(html):
    found = re.search(r'<section id="buchen".*?</section>', html, re.S)
    assert found, "нет карточки брони"
    return found.group(0)


# --- 1 -------------------------------------------------------------------------------
@pytest.mark.parametrize("case", REFUSALS)
def test_refusal_message_inside_booking_section_once(case):
    event, request, _resp = _refused(case)
    _r, html = _detail(event, session_from=request)
    text = _text(ERRORS[case])
    assert html.count(text) == 1, "сообщение отказа не один раз на странице"
    section = _section(html)
    assert text in section.split("<form", 1)[0], "текст отказа не перед формой в #buchen"
    block = re.search(r'<[^>]*id="buchen-error"[^>]*>', section)
    assert block and 'role="alert"' in block.group(0) and 'tabindex="-1"' in block.group(0)


# --- 2 -------------------------------------------------------------------------------
def _describes(html, tag):
    ref = re.search(r'aria-describedby="([^"]+)"', tag)
    assert ref, "нет aria-describedby"
    for ident in ref.group(1).split():
        found = re.search(rf'id="{ident}"[^>]*>(.*?)</', html, re.S)
        assert found and found.group(1).strip(), ident


@pytest.mark.parametrize(
    "field,data,kw",
    [
        ("name", {"name": ""}, {}),
        ("voucher_code", {"voucher_code": "GS-NOPE00"}, {}),
        ("waiver_name", {}, {"waiver_required": True}),
    ],
)
def test_refusal_field_marked_invalid(field, data, kw):
    event = _event(**kw)
    request, _resp = _post(event, {**CONTACT, **data}, cookie=True)
    _r, html = _detail(event, session_from=request)
    tag = _input(_form(html), field)
    assert 'aria-invalid="true"' in tag
    _describes(html, tag)


# --- 3 -------------------------------------------------------------------------------
def test_ratelimited_refusal_without_session_cookie_writes_no_session():
    event = _event()
    request = _req("post", dict(CONTACT))
    with (
        mock.patch.object(public_views.ratelimit, "hit", return_value=True),
        CaptureQueriesContext(connection) as queries,
    ):
        resp = public_views.veranstaltung_book(request, pk=event.pk)
    assert resp.status_code == 302 and resp.url.endswith("#buchen")
    assert request.session.modified is False
    assert len(queries) <= 1, [q["sql"] for q in queries]  # только само событие
    assert [str(m) for m in get_messages(request)] == [_text(ERRORS["429"])]


# --- 4 -------------------------------------------------------------------------------
def _page(event):
    request = _req("get")
    return CSPReportOnlyMiddleware(lambda r: public_views.veranstaltung_detail(r, pk=event.pk))(
        request
    )


def test_event_page_csp_header_carries_nonce():
    resp = _page(_event())
    assert "'nonce-" in resp["Content-Security-Policy-Report-Only"]


def test_event_page_rendered_inline_scripts_all_carry_nonce():
    resp = _page(_event())
    found = re.search(r"'nonce-([^']+)'", resp["Content-Security-Policy-Report-Only"])
    assert found
    tags = re.findall(r"<script\b([^>]*)>", resp.content.decode())
    # блоки данных (`ld+json`, `json_script` — `#sf-cd-plural` 29e) браузер не исполняет: CSP script-src к ним
    # не применяется, nonce им не нужен (29-DR)
    # правило блока данных — одно с сторожем s28a (точный атрибут `type`, 29-FX)
    inline = [t for t in tags if "src=" not in t and not DATA_BLOCK_RE.search(t)]
    assert inline and all(f'nonce="{found.group(1)}"' in t for t in inline)


NONCE_ATTR = 'nonce="{{ request.csp_nonce }}"'
#: тег целиком: `>` внутри `{% … %}` / `{{ … }}` тег не закрывает
SCRIPT_TAG = re.compile(r"<script\b(?:\{%.*?%\}|\{\{.*?\}\}|[^>{])*>", re.S)
DJANGO_COMMENT = re.compile(r"\{% comment %\}.*?\{% endcomment %\}|\{#.*?#\}", re.S)


@pytest.mark.parametrize(
    "name",
    [
        "_base",
        "_media_gallery",
        "_point_map",
        "_action_bar",
        "_grid_view_script",
        "_option_picker_script",
        "_slider_script",
    ],
)
def test_storefront_inline_scripts_in_source_carry_nonce(name):
    """A1b: каждый инлайн-`<script` шаблонов, которые выводит страница события, несёт точный
    атрибут `nonce="{{ request.csp_nonce }}"` (20-e1-csp); скрипты с `src=` — вне проверки,
    `<script>` в тексте комментария шаблона — не тег."""
    source = (settings.BASE_DIR / "templates" / "storefront" / f"{name}.html").read_text()
    tags = SCRIPT_TAG.findall(DJANGO_COMMENT.sub("", source))
    bare = [t for t in tags if "src=" not in t and NONCE_ATTR not in t]
    assert tags and not bare, bare


# --- 5 -------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "field,size",
    [
        ("name", Customer._meta.get_field("name").max_length + 1),
        ("phone", Customer._meta.get_field("phone").max_length + 1),
        ("email", Customer._meta.get_field("email").max_length + 1),
    ],
)
def test_book_overlong_contact_refused_not_500(field, size):
    event = _event()
    value = "x" * size
    if field == "email":
        value = "a" * (size - len("@gast.de")) + "@gast.de"
    _request, resp = _post(event, {**CONTACT, field: value})
    assert resp.status_code == 302 and resp.url.endswith("#buchen")
    assert not Ticket.objects.filter(event=event).exists()


# --- 6 -------------------------------------------------------------------------------
def test_soldout_zero_prefills_waitlist_form():
    event = _event(capacity=1)
    _post(event, {**CONTACT, "name": "Erst", "email": "erst@gast.de", "quantity": "1"})
    request, _resp = _post(event, dict(CONTACT), cookie=True)
    event.refresh_from_db()
    _r, html = _detail(event, session_from=request)
    found = re.search(r'<form method="post" action="[^"]*/warteliste/".*?</form>', html, re.S)
    assert found, "нет формы листа ожидания"
    form = found.group(0)
    for value in ("Anna Gast", "anna@gast.de", "0170 123"):
        assert f'value="{value}"' in form, value


# --- 7 -------------------------------------------------------------------------------
def test_refusal_session_expiry_bounded_by_slot_ttl():
    event = _event()
    request, _resp = _post(event, {**CONTACT, "name": ""})
    assert public_views.EVENT_INPUT_KEY in request.session
    assert request.session.get_expiry_age() <= public_views.EVENT_INPUT_TTL


# --- 8 -------------------------------------------------------------------------------
def _waitlist(event, data, limited=False):
    request = _req("post", data)
    with mock.patch.object(public_views.ratelimit, "hit", return_value=limited):
        resp = public_views.veranstaltung_waitlist(request, pk=event.pk)
    return request, resp


@pytest.mark.parametrize(
    "case,text",
    [("429", ERRORS["429"]), ("no_email", "Please enter a valid email.")],
)
def test_waitlist_refusal_returns_to_anchor_with_message(case, text):
    event = _event(capacity=1)
    data = {"name": "Anna", "email": "" if case == "no_email" else "anna@gast.de"}
    request, resp = _waitlist(event, data, limited=case == "429")
    assert resp.status_code == 302 and resp.url.endswith("#buchen"), resp
    assert [str(m) for m in get_messages(request)] == [_text(text)]
    assert request.session.modified is False


# --- 9 -------------------------------------------------------------------------------
def test_voucher_maxlength_and_waiver_autocomplete():
    _r, html = _detail(_event(waiver_required=True))
    form = _form(html)
    cap = Ticket._meta.get_field("voucher_code").max_length
    assert f'maxlength="{cap}"' in _input(form, "voucher_code")
    assert 'autocomplete="name"' in _input(form, "waiver_name")


# --- круг 2 ------------------------------------------------------------------------------
JUNK = "junk" * 4


def _junk_cookie(request):
    """Браузер шлёт cookie сессии, которой в хранилище нет (мусор или протухшая)."""
    request.session = import_module(settings.SESSION_ENGINE).SessionStore(JUNK)
    request.COOKIES[settings.SESSION_COOKIE_NAME] = JUNK
    return request


def test_ratelimited_refusal_with_unknown_session_cookie_writes_no_session():
    event = _event()
    request = _junk_cookie(_req("post", dict(CONTACT)))
    with mock.patch.object(public_views.ratelimit, "hit", return_value=True):
        resp = public_views.veranstaltung_book(request, pk=event.pk)
    assert resp.status_code == 302 and resp.url.endswith("#buchen")
    assert request.session.modified is False
    assert [str(m) for m in get_messages(request)] == [_text(ERRORS["429"])]


def test_refusal_with_unknown_session_cookie_expiry_bounded_by_slot_ttl():
    event = _event()
    request = _junk_cookie(_req("post", {**CONTACT, "name": ""}))
    with mock.patch.object(public_views.ratelimit, "hit", return_value=False):
        public_views.veranstaltung_book(request, pk=event.pk)
    assert public_views.EVENT_INPUT_KEY in request.session
    assert request.session.get_expiry_age() <= public_views.EVENT_INPUT_TTL


def test_refusal_falls_back_to_message_when_session_unwritable():
    event = _event()
    request = _req("post", {**CONTACT, "name": ""})
    with (
        mock.patch.object(type(request.session), "__setitem__", side_effect=RuntimeError("down")),
        mock.patch.object(public_views.ratelimit, "hit", return_value=False),
    ):
        resp = public_views.veranstaltung_book(request, pk=event.pk)
    assert resp.status_code == 302 and resp.url.endswith("#buchen")
    assert [str(m) for m in get_messages(request)] == [_text(ERRORS["name"])]


def test_take_slot_restores_default_expiry():
    event = _event()
    request, _resp = _post(event, {**CONTACT, "name": ""})
    assert request.session.get_expiry_age() <= public_views.EVENT_INPUT_TTL
    _detail(event, session_from=request)
    assert public_views.EVENT_INPUT_KEY not in request.session
    assert request.session.get_expiry_age() == settings.SESSION_COOKIE_AGE


def test_soldout_refusal_focuses_error_block():
    event = _event(capacity=1)
    _post(event, {**CONTACT, "name": "Erst", "email": "erst@gast.de", "quantity": "1"})
    request, _resp = _post(event, dict(CONTACT), cookie=True)
    event.refresh_from_db()
    _r, html = _detail(event, session_from=request)
    assert 'id="buchen-error"' in html
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script>", html, re.S)
    assert any("getElementById('buchen-error')" in s and ".focus(" in s for s in scripts)


@pytest.mark.parametrize(
    "field,data,kw",
    [
        ("name", {"name": ""}, {}),
        ("phone", {"phone": "1" * (Customer._meta.get_field("phone").max_length + 1)}, {}),
        ("voucher_code", {"voucher_code": "GS-NOPE00"}, {}),
        ("waiver_name", {}, {"waiver_required": True}),
    ],
)
def test_refusal_field_visibly_marked(field, data, kw):
    event = _event(**kw)
    request, _resp = _post(event, {**CONTACT, **data}, cookie=True)
    _r, html = _detail(event, session_from=request)
    tag = _input(_form(html), field)
    assert 'aria-invalid="true"' in tag
    assert "border-red-600" in tag and "border-gray-300" not in tag


def test_waiver_name_maxlength():
    _r, html = _detail(_event(waiver_required=True))
    assert 'maxlength="200"' in _input(_form(html), "waiver_name")


# --- A1b: сообщения листа ожидания — в карточке брони (20-e1-msgs) -------------------------
@pytest.mark.parametrize(
    "case,text",
    [("429", ERRORS["429"]), ("no_email", "Please enter a valid email.")],
)
def test_waitlist_refusal_message_rendered_inside_booking_section_once(case, text):
    event = _event(capacity=1)
    data = {"name": "Anna", "email": "" if case == "no_email" else "anna@gast.de"}
    request, _resp = _waitlist(event, data, limited=case == "429")
    _r, html = _detail(event, session_from=request)
    msg = _text(text)
    assert html.count(msg) == 1, "сообщение не один раз на странице"
    assert msg in _section(html), "сообщение не в карточке #buchen"


def test_waitlist_success_message_inside_booking_section():
    event = _event(capacity=1)
    request, resp = _waitlist(event, {"name": "Anna", "email": "anna@gast.de"})
    assert resp.status_code == 302 and resp.url.endswith("#buchen")
    _r, html = _detail(event, session_from=request)
    msg = _text("We'll let you know as soon as a spot opens up.")
    assert html.count(msg) == 1 and msg in _section(html)


def test_waitlist_overlong_email_refused_not_500():
    from apps.events.models import EventWaitlistEntry

    event = _event(capacity=1)
    cap = EventWaitlistEntry._meta.get_field("email").max_length
    email = "a" * (cap - len("@gast.de") + 1) + "@gast.de"
    request, resp = _waitlist(event, {"name": "Anna", "email": email})
    assert resp.status_code == 302 and resp.url.endswith("#buchen")
    assert not EventWaitlistEntry.objects.filter(event=event).exists()
    assert [str(m) for m in get_messages(request)] == [_text("Please enter a valid email.")]


# --- A1b, правки ревью (a11y M1/M2/L2/L4, django LOW-4/LOW-5) ------------------------------
def _waitlist_refused(case="no_email"):
    event = _event(capacity=1)
    data = {"name": "Anna", "email": "" if case == "no_email" else "anna@gast.de"}
    request, _resp = _waitlist(event, data, limited=case == "429")
    _r, html = _detail(event, session_from=request)
    return html


def _msg_tag(section, text):
    found = re.search(rf"<p\b[^>]*>\s*{re.escape(text)}\s*</p>", section)
    assert found, f"нет сообщения «{text}» в #buchen"
    return found.group(0)


@pytest.mark.parametrize("case", ["429", "no_email"])
def test_waitlist_refusal_message_focusable_and_focused(case):
    html = _waitlist_refused(case)
    section = _section(html)
    text = _text(ERRORS["429"] if case == "429" else "Please enter a valid email.")
    tag = _msg_tag(section, text)
    assert "data-buchen-msg" in tag and 'tabindex="-1"' in tag
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script>", section, re.S)
    assert any("[data-buchen-msg]" in s and ".focus(" in s and "reduce" in s for s in scripts)


def test_booking_section_offset_under_sticky_header():
    """20-a1b-scroll (решение владельца 2026-12-06): липкая шапка не закрывает #buchen."""
    _r, html = _detail(_event())
    tag = re.search(r'<section id="buchen"[^>]*>', html).group(0)
    assert re.search(r"\bscroll-mt-\d+\b", tag), tag


def test_scroll_margin_class_in_built_css():
    css = (settings.BASE_DIR / "static" / "css" / "app.css").read_text()
    assert ".scroll-mt-24" in css


@pytest.mark.parametrize("case", ["429", "no_email"])
def test_waitlist_refusal_message_has_alert_role(case):
    section = _section(_waitlist_refused(case))
    text = _text(ERRORS["429"] if case == "429" else "Please enter a valid email.")
    assert 'role="alert"' in _msg_tag(section, text)


def test_waitlist_success_message_has_status_role():
    event = _event(capacity=1)
    request, _resp = _waitlist(event, {"name": "Anna", "email": "anna@gast.de"})
    _r, html = _detail(event, session_from=request)
    tag = _msg_tag(_section(html), _text("We'll let you know as soon as a spot opens up."))
    assert 'role="status"' in tag and "data-buchen-msg" not in tag


@pytest.mark.parametrize("level", ["warning", "info"])
def test_warning_and_info_messages_not_green(level):
    from django.contrib import messages as dj_messages

    event = _event()
    source = _req("get")
    getattr(dj_messages, level)(source, f"Hinweis {level}")
    _r, html = _detail(event, session_from=source)
    tag = _msg_tag(_section(html), f"Hinweis {level}")
    assert "green" not in tag and 'role="status"' in tag
    if level == "warning":
        assert "amber" in tag


def test_waitlist_email_lowercased_before_length_check():
    """«İ».lower() — два символа: проверка длины после приведения, иначе DataError → 500."""
    from apps.events.models import EventWaitlistEntry

    event = _event(capacity=1)
    cap = EventWaitlistEntry._meta.get_field("email").max_length
    email = "İ" + "a" * (cap - 1 - len("@gast.de")) + "@gast.de"
    assert len(email) == cap and len(email.lower()) > cap
    request, resp = _waitlist(event, {"name": "Anna", "email": email})
    assert resp.status_code == 302 and resp.url.endswith("#buchen")
    assert not EventWaitlistEntry.objects.filter(event=event).exists()
    assert [str(m) for m in get_messages(request)] == [_text("Please enter a valid email.")]


def test_join_waitlist_overlong_raises_own_exception():
    from apps.events import services

    event = _event(capacity=1)
    with pytest.raises(services.WaitlistEmailTooLong):
        services.join_waitlist(event, email="a" * 300 + "@gast.de")
    assert issubclass(services.WaitlistEmailTooLong, ValueError)


def test_waitlist_view_does_not_swallow_other_value_errors():
    event = _event(capacity=1)
    with (
        mock.patch.object(public_views.services, "join_waitlist", side_effect=ValueError("x")),
        pytest.raises(ValueError, match="x"),
    ):
        _waitlist(event, {"name": "Anna", "email": "anna@gast.de"})

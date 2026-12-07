"""FB-33 стопка 21, срез 21i — прошедшее событие на витрине не бронируется (ответы 4 и 19).

Давний дефект §10.1: прямой POST на `/veranstaltung/<pk>/buchen/` создавал билет (и вёл к
оплате) на событие, которое уже прошло; лист ожидания и «Jetzt bezahlen» — так же.

Правило одно (`services.is_over`): «прошло» — конец события (`ends_at`, без него —
`starts_at`) раньше «сейчас». Проверка — только для канала витрины: ручная запись в кабинете
(касса на входе), сидер демо и стенды бронируют как раньше. Оплата, начатая до конца события,
доходит (вебхук Stripe не трогаем).
"""

import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from unittest import mock

import pytest
import stripe
from django.conf import settings
from django.contrib import messages
from django.contrib.messages import get_messages
from django.utils import timezone, translation
from django.utils.translation import gettext

from apps.events import payments, public_views, services, views
from apps.events.models import Event, EventWaitlistEntry, Ticket
from apps.events.tests.test_fb33_d6_select_only import _detail, _req
from apps.events.tests.test_logistics import _cab
from apps.notifications.models import Notification
from apps.promotions.models import Customer

pytestmark = pytest.mark.django_db

TITLE = "Veranstaltung ist vorbei"
TEXT = "Diese Veranstaltung hat bereits stattgefunden. Eine Buchung ist nicht mehr möglich."
CONTACT = {"name": "Anna Gast", "email": "anna@gast.de", "phone": "0170 123", "quantity": "2"}
BOOK_FORM = re.compile(r'<form method="post" action="[^"]*/buchen/"')
WAIT_FORM = re.compile(r'<form method="post" action="[^"]*/warteliste/"')


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _event(**kw):
    data = {
        "title": "Konzert",
        "starts_at": timezone.now() + timedelta(days=20),
        "status": Event.STATUS_PUBLISHED,
        "price_cents": 0,
        "capacity": 20,
    }
    data.update(kw)
    return Event.objects.create(**data)


def _past(**kw):
    """Прошло: начало и конец — в прошлом."""
    now = timezone.now()
    kw.setdefault("starts_at", now - timedelta(hours=5))
    kw.setdefault("ends_at", now - timedelta(hours=2))
    return _event(**kw)


def _running(**kw):
    """Идёт сейчас: началось, но не кончилось."""
    now = timezone.now()
    return _event(starts_at=now - timedelta(hours=1), ends_at=now + timedelta(hours=1), **kw)


def _de(msgid):
    with translation.override(settings.LANGUAGE_CODE):
        return gettext(msgid)


def _messages(request):
    return [str(m) for m in get_messages(request)]


def _book(event, data=None):
    request = _req("post", dict(CONTACT) if data is None else data)
    with mock.patch.object(public_views.ratelimit, "hit", return_value=False):
        resp = public_views.veranstaltung_book(request, pk=event.pk)
    return request, resp


def _waitlist(event):
    request = _req("post", {"email": "anna@gast.de", "name": "Anna", "quantity": "1"})
    with mock.patch.object(public_views.ratelimit, "hit", return_value=False):
        resp = public_views.veranstaltung_waitlist(request, pk=event.pk)
    return request, resp


def _nothing_written():
    assert Ticket.objects.count() == 0
    assert Customer.objects.count() == 0
    assert Notification.objects.count() == 0


def _pending_paid_ticket(event):
    """Платный билет, оплата начата и не закончена (как после ухода со страницы Stripe)."""
    ticket = services.book_ticket(event, name="Anna", email="anna@gast.de")
    ticket.payment_state = Ticket.PAYMENT_PENDING
    ticket.save(update_fields=["payment_state"])
    return ticket


def _pay(ticket):
    """GET «Jetzt bezahlen»; возвращает (ответ, мок создания Stripe Checkout)."""
    request = _req("get")
    request.tenant.payments_enabled = True
    with (
        mock.patch.object(public_views.ratelimit, "hit", return_value=False),
        mock.patch.object(public_views.connect, "is_connect_configured", return_value=True),
        mock.patch.object(
            public_views.payments, "ticket_checkout_url", return_value="https://stripe.test/c"
        ) as checkout,
    ):
        resp = public_views.ticket_pay(request, code=ticket.reference_code)
    return resp, checkout


def _confirmation(ticket):
    request = _req("get")
    with mock.patch.object(public_views.ratelimit, "hit", return_value=False):
        resp = public_views.veranstaltung_confirmation(request, code=ticket.reference_code)
    return resp.content.decode()


def _move_to_past(event):
    now = timezone.now()
    Event.objects.filter(pk=event.pk).update(
        starts_at=now - timedelta(hours=5), ends_at=now - timedelta(hours=2)
    )


# ── правило «прошло» ─────────────────────────────────────────────────────────

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
MICRO = timedelta(microseconds=1)


@pytest.mark.parametrize(
    ("starts", "ends", "over"),
    [
        (NOW + timedelta(days=1), None, False),  # впереди
        (NOW - timedelta(hours=1), None, True),  # без конца: началось — прошло
        (NOW - timedelta(hours=1), NOW + timedelta(hours=1), False),  # идёт сейчас
        (NOW - timedelta(hours=3), NOW - timedelta(hours=1), True),  # кончилось
        (NOW, None, False),  # граница: ровно «сейчас» — ещё не прошло
        (NOW - MICRO, None, True),
        (NOW - timedelta(hours=1), NOW, False),  # конец ровно «сейчас»
        (NOW - timedelta(hours=1), NOW - MICRO, True),
        # конец раньше начала (битая запись): решает конец — как и везде
        (NOW + timedelta(days=1), NOW - timedelta(hours=1), True),
    ],
)
def test_is_over_rule(starts, ends, over):
    event = Event(title="X", starts_at=starts, ends_at=ends)
    assert services.is_over(event, now=NOW) is over


def test_is_over_compares_instants_not_wall_clock_on_dst_switch():
    """25.10.2026 в Берлине час 02:00–03:00 идёт дважды. Конец — 02:30 первого прохода (CEST),
    «сейчас» — 02:10 второго (CET): по часам на стене «ещё не кончилось», по времени — прошло."""
    ends = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # 02:30 CEST
    event = Event(title="X", starts_at=ends - timedelta(hours=2), ends_at=ends)
    assert (
        services.is_over(event, now=datetime(2026, 10, 25, 1, 10, tzinfo=UTC)) is True
    )  # 02:10 CET
    assert services.is_over(event, now=datetime(2026, 10, 25, 0, 10, tzinfo=UTC)) is False
    # весной (29.03.2026, 02:00 → 03:00): конец 03:30 CEST, «сейчас» 01:59 CET — впереди
    ends = datetime(2026, 3, 29, 1, 30, tzinfo=UTC)
    event = Event(title="X", starts_at=ends - timedelta(hours=2), ends_at=ends)
    assert services.is_over(event, now=datetime(2026, 3, 29, 0, 59, tzinfo=UTC)) is False
    assert services.is_over(event, now=datetime(2026, 3, 29, 1, 31, tzinfo=UTC)) is True


def test_is_over_defaults_to_current_time():
    assert services.is_over(_past()) is True
    assert services.is_over(_running()) is False
    assert services.is_over(_event()) is False


# ── сервис: только канал витрины ─────────────────────────────────────────────


def test_storefront_channel_refuses_past_event_without_any_write():
    event = _past()
    with pytest.raises(services.EventOver):
        services.book_ticket(event, name="Anna", email="anna@gast.de", channel="storefront")
    _nothing_written()
    assert event.seats_sold == 0


def test_event_over_is_a_kind_of_not_bookable():
    """Кто ловит общее «недоступно» (кабинет, чужой код), не получит необработанное исключение."""
    assert issubclass(services.EventOver, services.EventNotBookable)


def test_cabinet_channel_still_books_past_event():
    """Касса на входе, сидер демо, стенды: без `channel` — как раньше."""
    ticket = services.book_ticket(_past(), name="Abendkasse", auto_confirm=True)
    assert ticket.status == Ticket.STATUS_CONFIRMED


def test_cabinet_manual_attendee_on_past_event():
    event = _past()
    views.ticket_add(_cab("post", {"name": "Abendkasse", "quantity": "2"}), pk=event.pk)
    ticket = Ticket.objects.get()
    assert (ticket.quantity, ticket.status) == (2, Ticket.STATUS_CONFIRMED)


def test_storefront_channel_books_running_event():
    ticket = services.book_ticket(_running(), name="Anna", channel="storefront")
    assert ticket.pk


def test_storefront_channel_past_event_without_end():
    event = _event(starts_at=timezone.now() - timedelta(minutes=1), ends_at=None)
    with pytest.raises(services.EventOver):
        services.book_ticket(event, name="Anna", channel="storefront")
    _nothing_written()


def test_series_only_the_passed_date_is_refused():
    series = uuid.uuid4()
    gone = _past(series_id=series)
    ahead = _event(series_id=series)
    with pytest.raises(services.EventOver):
        services.book_ticket(gone, name="Anna", channel="storefront")
    assert services.book_ticket(ahead, name="Anna", channel="storefront").event_id == ahead.pk
    assert Ticket.objects.filter(event=gone).count() == 0


def test_unpublished_past_event_stays_plain_not_bookable():
    """Неопубликованное — прежний отказ, а не «прошло» (порядок проверок не раскрывает лишнего)."""
    event = _past(status=Event.STATUS_DRAFT)
    with pytest.raises(services.EventNotBookable) as caught:
        services.book_ticket(event, name="Anna", channel="storefront")
    assert not isinstance(caught.value, services.EventOver)


# ── витрина: бронь ───────────────────────────────────────────────────────────


def test_direct_post_on_past_event_creates_nothing_and_says_why():
    event = _past()
    request, resp = _book(event)
    assert resp.status_code == 302
    assert resp.url.endswith(f"/veranstaltung/{event.pk}/#buchen")
    _nothing_written()
    assert _messages(request) == [_de(TEXT)]


def test_repeated_post_on_past_event_stays_refused():
    event = _past(capacity=3)
    for _ in range(3):
        _book(event)
    _nothing_written()
    event.refresh_from_db()
    assert event.seats_left == 3


def test_post_on_past_event_with_empty_form_is_still_event_over():
    """Отказ «прошло» — раньше разбора ввода: гостю не предлагают «назвать имя»."""
    request, _resp = _book(_past(), data={})
    assert _messages(request) == [_de(TEXT)]


def test_post_on_past_event_keeps_no_input_in_session():
    """Формы на странице прошедшего события нет — введённое (PII) в сессию не кладём."""
    request, _resp = _book(_past())
    assert not [k for k in request.session.keys() if not k.startswith("_")]


def test_event_ending_between_page_and_service_gets_its_own_text():
    """Ветка `except`: событие кончилось между проверкой вьюхи и блокировкой строки в сервисе."""
    event = _event()
    with mock.patch.object(public_views.services, "book_ticket", side_effect=services.EventOver()):
        request, resp = _book(event)
    assert resp.url.endswith("#buchen")
    assert _messages(request) == [_de(TEXT)]
    _nothing_written()


def test_post_on_running_event_books():
    event = _running()
    _request, resp = _book(event)
    ticket = Ticket.objects.get()
    assert ticket.event_id == event.pk
    assert resp.url.endswith(f"/e/{ticket.reference_code}/")


def test_post_on_future_event_books():
    _book(_event())
    assert Ticket.objects.count() == 1


# ── витрина: лист ожидания ───────────────────────────────────────────────────


def test_waitlist_post_on_past_event_writes_no_entry():
    event = _past(capacity=1)
    services.book_ticket(event, name="Voll", auto_confirm=True)  # распродано — форма была бы
    request, resp = _waitlist(event)
    assert resp.url.endswith("#buchen")
    assert EventWaitlistEntry.objects.count() == 0
    assert _messages(request) == [_de(TEXT)]


def test_waitlist_post_on_future_sold_out_event_still_works():
    event = _event(capacity=1)
    services.book_ticket(event, name="Voll", auto_confirm=True)
    _waitlist(event)
    assert EventWaitlistEntry.objects.filter(event=event).count() == 1


# ── витрина: оплата pending-билета (ответ 19) ────────────────────────────────


def test_pay_after_event_does_not_call_stripe_and_leaves_ticket_unpaid():
    event = _event(price_cents=2500)
    ticket = _pending_paid_ticket(event)
    _move_to_past(event)
    resp, checkout = _pay(ticket)
    checkout.assert_not_called()
    assert resp.url.endswith(f"/e/{ticket.reference_code}/")
    ticket.refresh_from_db()
    assert (ticket.status, ticket.payment_state) == (Ticket.STATUS_PENDING, Ticket.PAYMENT_PENDING)


def test_pay_before_event_goes_to_stripe():
    ticket = _pending_paid_ticket(_event(price_cents=2500))
    resp, checkout = _pay(ticket)
    checkout.assert_called_once()
    assert resp.url == "https://stripe.test/c"


def test_pay_during_running_event_goes_to_stripe():
    """Идёт сейчас — ещё не прошло: правило одно для брони и для оплаты."""
    event = _event(price_cents=2500)
    ticket = _pending_paid_ticket(event)
    now = timezone.now()
    Event.objects.filter(pk=event.pk).update(
        starts_at=now - timedelta(hours=1), ends_at=now + timedelta(hours=1)
    )
    _resp, checkout = _pay(ticket)
    checkout.assert_called_once()


def test_confirmation_of_past_event_has_no_pay_button():
    event = _event(price_cents=2500)
    ticket = _pending_paid_ticket(event)
    assert f"/e/{ticket.reference_code}/bezahlen/" in _confirmation(ticket)
    _move_to_past(event)
    html = _confirmation(ticket)
    assert f"/e/{ticket.reference_code}/bezahlen/" not in html
    assert _de(TITLE) in html


def test_webhook_for_payment_started_before_the_end_still_lands():
    """Оплата начата до конца события, деньги пришли после: билет оплачен и подтверждён."""
    event = _event(price_cents=2500)
    ticket = _pending_paid_ticket(event)
    _move_to_past(event)
    assert payments.mark_ticket_paid(tenant_schema="public", ticket_id=str(ticket.id)) is True
    ticket.refresh_from_db()
    assert (ticket.status, ticket.payment_state) == (Ticket.STATUS_CONFIRMED, Ticket.PAYMENT_PAID)


# ── витрина: деталь ──────────────────────────────────────────────────────────


def _buchen(html):
    found = re.search(r'<section id="buchen".*?</section>', html, re.S)
    assert found, "нет раздела #buchen"
    return found.group(0)


def test_detail_of_past_event_hides_form_and_buybar():
    _resp, html = _detail(_past(price_cents=2500))
    assert not BOOK_FORM.search(html)
    assert not WAIT_FORM.search(html)
    assert "data-buybar" not in html
    assert 'href="#buchen"' not in html  # ни кнопки «Reserve a spot», ни «Join waitlist»
    section = _buchen(html)
    assert f">{_de(TITLE)}</h2>" in section
    assert section.count(_de(TEXT)) == 1


def test_detail_of_past_sold_out_event_has_no_waitlist_form():
    event = _past(capacity=1)
    services.book_ticket(event, name="Voll", auto_confirm=True)
    _resp, html = _detail(event)
    assert not WAIT_FORM.search(html)
    assert "data-buybar" not in html
    assert _de(TITLE) in html


def test_detail_of_past_event_without_end():
    _resp, html = _detail(_event(starts_at=timezone.now() - timedelta(minutes=5)))
    assert not BOOK_FORM.search(html)


@pytest.mark.parametrize("make", [_event, _running])
def test_detail_of_bookable_event_keeps_form_and_buybar(make):
    _resp, html = _detail(make())
    assert BOOK_FORM.search(html)
    assert "data-buybar" in html
    assert _de(TITLE) not in html
    assert "data-event-over" not in html


def test_refusal_text_is_shown_once_after_redirect():
    """После отказа POST текст — сообщением с `role="alert"` (фокус берёт скрипт страницы), и
    не дублируется постоянной строкой раздела."""
    event = _past()
    request, _resp = _book(event)
    _resp, html = _detail(event, session_from=request)
    section = _buchen(html)
    assert section.count(_de(TEXT)) == 1
    assert re.search(
        r'<p role="alert" tabindex="-1" data-buchen-msg[^>]*>' + re.escape(_de(TEXT)), section
    )


@pytest.mark.parametrize("lang", ["de", "en", "tr", "ru", "uk"])
def test_past_event_texts_are_translated(lang):
    _resp, html = _detail(_past(), lang=lang)
    with translation.override(lang):
        title, text = gettext(TITLE), gettext(TEXT)
    assert title in html and text in html
    if lang != "de":
        assert (title, text) != (TITLE, TEXT)


def test_refusal_focus_is_restored_after_the_anchor_jump():
    """Адрес отказа кончается на `#buchen`: переход к якорю после загрузки снимает фокус,
    поставленный скриптом при разборе страницы (стенд 21i: фокус на `body`). Скрипт ставит
    его ещё раз после `load` — на тот же текст отказа."""
    event = _past()
    request, _resp = _book(event)
    _resp, html = _detail(event, session_from=request)
    script = _buchen(html).rsplit("<script", 1)[1]
    assert "data-buchen-msg" in script
    assert "location.hash" in script and "addEventListener('load'" in script


# ── ревью 21i: правки MEDIUM/LOW ─────────────────────────────────────────────


def test_refusal_script_refocuses_only_if_focus_is_still_free():
    """Повтор `go()` после `load` не крадёт фокус у гостя, уже вставшего в поле."""
    event = _past()
    request, _resp = _book(event)
    _resp, html = _detail(event, session_from=request)
    script = _buchen(html).rsplit("<script", 1)[1]
    after_load = script.split("addEventListener('load'", 1)[1]
    assert "document.activeElement" in after_load
    assert "document.body" in after_load


def test_other_message_does_not_hide_the_permanent_over_line():
    """Пояснение прячет только сам отказ «прошло» (тег `event-over`); любое другое сообщение
    (429, лист ожидания) пояснение не убирает."""
    event = _past()
    request = _req("get")
    messages.warning(request, "Zu viele Anfragen")
    _resp, html = _detail(event, session_from=request)
    section = _buchen(html)
    assert "Zu viele Anfragen" in section
    assert section.count(_de(TEXT)) == 1
    assert "data-event-over" in section


def test_over_refusal_carries_the_event_over_tag():
    request, _resp = _book(_past())
    assert [m.extra_tags for m in get_messages(request)] == ["event-over"]


def test_pending_ticket_of_past_event_does_not_promise_a_confirmation():
    event = _event(price_cents=2500)
    ticket = _pending_paid_ticket(event)
    assert _de("We'll confirm your spot shortly.") in _confirmation(ticket)
    _move_to_past(event)
    html = _confirmation(ticket)
    assert _de("We'll confirm your spot shortly.") not in html
    assert _de(TITLE) in html


def test_free_pending_ticket_of_past_event_does_not_promise_a_confirmation():
    event = _event()
    ticket = services.book_ticket(event, name="Anna", email="anna@gast.de")
    assert ticket.status == Ticket.STATUS_PENDING
    _move_to_past(event)
    assert _de("We'll confirm your spot shortly.") not in _confirmation(ticket)


def _entry(event):
    return EventWaitlistEntry.objects.create(event=event, email="warte@gast.de", name="Warte")


def test_notify_waitlist_of_past_event_sends_nothing():
    event = _past()
    entry = _entry(event)
    assert services.notify_event_waitlist(event) == 0
    entry.refresh_from_db()
    assert entry.notified is False
    assert Notification.objects.count() == 0


def test_notify_waitlist_of_future_event_still_sends():
    event = _event()
    _entry(event)
    assert services.notify_event_waitlist(event) == 1


def test_cabinet_waitlist_button_on_past_event_says_event_is_over():
    event = _past()
    _entry(event)
    request = _cab("post")
    views.waitlist_notify(request, pk=event.pk)
    assert _messages(request) == [_de(TITLE)]


def test_cabinet_waitlist_button_keeps_its_text_when_nobody_to_notify():
    event = _event()
    request = _cab("post")
    views.waitlist_notify(request, pk=event.pk)
    assert _messages(request) == [_de("No one to notify (no free spots or empty waitlist).")]


def test_ticket_pay_stripe_failure_is_logged_without_personal_data(caplog):
    event = _event(price_cents=2500)
    ticket = _pending_paid_ticket(event)
    request = _req("get")
    request.tenant.payments_enabled = True
    with (
        caplog.at_level(logging.WARNING, logger=public_views.logger.name),
        mock.patch.object(public_views.ratelimit, "hit", return_value=False),
        mock.patch.object(public_views.connect, "is_connect_configured", return_value=True),
        mock.patch.object(
            public_views.payments, "ticket_checkout_url", side_effect=stripe.error.APIError("x")
        ),
    ):
        public_views.ticket_pay(request, code=ticket.reference_code)
    logged = [r for r in caplog.records if "ticket checkout failed" in r.getMessage()]
    assert len(logged) == 1
    assert ticket.reference_code in logged[0].getMessage()
    assert "anna@gast.de" not in logged[0].getMessage()


def test_book_stripe_failure_is_logged(caplog):
    event = _event(price_cents=2500)
    request = _req("post", dict(CONTACT))
    request.tenant.payments_enabled = True
    with (
        caplog.at_level(logging.WARNING, logger=public_views.logger.name),
        mock.patch.object(public_views.ratelimit, "hit", return_value=False),
        mock.patch.object(public_views.connect, "is_connect_configured", return_value=True),
        mock.patch.object(
            public_views.payments, "ticket_checkout_url", side_effect=stripe.error.APIError("x")
        ),
    ):
        resp = public_views.veranstaltung_book(request, pk=event.pk)
    assert resp.status_code == 302
    assert any("ticket checkout failed" in r.getMessage() for r in caplog.records)


def test_book_ticket_checks_the_locked_row_not_the_stale_object():
    """Объект события в памяти ещё «будущий», в БД событие уже прошло: решает строка под
    блокировкой."""
    event = _event()
    _move_to_past(event)
    assert not services.is_over(event)  # устаревший объект
    with pytest.raises(services.EventOver):
        services.book_ticket(event, name="Anna", email="anna@gast.de", channel="storefront")
    assert Ticket.objects.count() == 0

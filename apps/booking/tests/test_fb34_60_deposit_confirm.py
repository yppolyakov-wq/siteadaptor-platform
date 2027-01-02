"""FB-34.60.23: задаток за стол — только тот, который гость видел до отправки (§ 312j BGB).

Решение владельца (2027-01-02): сумма после проверки другая (правило неявок; выбранный стол заняли, а
у следующего свой задаток) — брони нет, та же страница с набранным и новой суммой, подтверждение ещё
раз. Раньше бронь записывалась, а сумму гость видел только на странице Stripe."""

import re
import uuid
from datetime import datetime, time, timedelta

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache.backends.locmem import LocMemCache
from django.test import RequestFactory
from django.utils import timezone, translation

from apps.booking import no_show_rule, public_views, services
from apps.booking.models import AvailabilityRule, Booking, Pass, Resource
from apps.crm.models import Customer
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

LAYOUTS = ["", "speisekarte", "abend", "familie"]
RULE = {"no_show_deposit": {"after": 2, "days": 365, "cents": 1500}}
STRIPE = "https://stripe.test/dep"
PAID = "Zahlungspflichtig buchen"


@pytest.fixture(autouse=True)
def charged(settings, monkeypatch):
    """Суммы, с которыми гость ушёл на Stripe."""
    from apps.billing import connect
    from apps.core import ratelimit

    settings.ROOT_URLCONF = "config.urls_tenant"
    monkeypatch.setattr(ratelimit, "cache", LocMemCache(f"rl-{uuid.uuid4()}", {}))
    monkeypatch.setattr(connect, "is_connect_configured", lambda: True)
    sums = []
    monkeypatch.setattr(
        public_views.payments,
        "deposit_checkout_url",
        lambda b, t, **kw: sums.append(b.deposit_cents) or STRIPE,
    )
    with translation.override("de"):
        yield sums


def _day():
    return timezone.localdate() + timedelta(days=7)


def _at(hour):
    return datetime.combine(_day(), time(hour), tzinfo=timezone.get_current_timezone())


def _table(seats, deposit=0):
    table = Resource.objects.create(
        name=f"Tisch {seats}",
        type=Resource.TYPE_TABLE,
        capacity=1,
        seats=seats,
        deposit_cents=deposit,
    )
    AvailabilityRule.objects.create(
        resource=table,
        weekday=_day().weekday(),
        start_time=time(18),
        end_time=time(20),
        slot_minutes=120,
    )
    return table


def _tenant(layout="", rule=False):
    config = {"design": {"layout": layout}} if layout else {}
    if rule:
        config["booking"] = RULE
    return TenantFactory.build(
        business_type="restaurant",
        site_config=config,
        payments_enabled=True,
        stripe_connect_id="acct_1",
        contact_phone="0212 1",
    )


def _ask(tenant, method="get", view=public_views.tisch_slots, data=None, **kw):
    request = getattr(RequestFactory(), method)("/termin/tisch/", data or {})
    request.tenant = tenant
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    return view(request, **kw)


def _form(**data):
    return {
        "start": _at(18).isoformat(),
        "end": _at(20).isoformat(),
        "party_size": "2",
        "name": "Ada Vogt",
        "email": "ada@web.de",
        "phone": "0212 77",
        "note": "Fensterplatz bitte",
        **data,
    }


def _seen(html):
    found = re.search(r'name="deposit_seen" value="(\d+)"', html)
    return found and found.group(1)


def _no_shows(email="ada@web.de"):
    hall = Resource.objects.create(name="Alt", type="room", capacity=9, bookable_online=False)
    for n in range(2):
        start = timezone.now() - timedelta(days=30 + n)
        past = services.book(
            hall, start=start, end=start + timedelta(hours=1), name="X", email=email
        )
        Booking.objects.filter(pk=past.pk).update(status="no_show")


def _made():
    return Booking.objects.filter(start=_at(18)).exclude(customer__name="Erste")


def _asks_again(response, sum_text, cents):
    html = response.content.decode()
    assert response.status_code == 200
    assert not _made().exists()
    assert f"Anzahlung von {sum_text} €" in html and "bestätigen Sie noch einmal" in html
    assert PAID in html and _seen(html) == str(cents)
    for kept in ('value="Ada Vogt"', 'value="ada@web.de"', 'value="0212 77"', "Fensterplatz bitte"):
        assert kept in html, kept
    return html


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("view", [public_views.tisch_slots, public_views.tisch_book])
def test_taken_table_with_deposit_behind_it_asks_first(layout, view, charged):
    small, _big = _table(2), _table(4, deposit=2000)
    tenant = _tenant(layout)
    services.book(small, start=_at(18), end=_at(20), name="Erste")
    _asks_again(_ask(tenant, "post", view, _form()), "20,00", 2000)
    assert charged == []
    assert _ask(tenant, "post", view, _form(deposit_seen="2000")).url == STRIPE
    assert charged == [2000] and _made().count() == 1


@pytest.mark.parametrize("layout", LAYOUTS)
def test_no_show_rule_names_the_sum_before_booking(layout, charged):
    _table(2)
    _no_shows()
    tenant = _tenant(layout, rule=True)
    _asks_again(_ask(tenant, "post", data=_form()), "15,00", 1500)
    assert _ask(tenant, "post", data=_form(deposit_seen="1500")).url == STRIPE
    assert charged == [1500]


def test_other_sum_than_shown_asks_again():
    _table(2, deposit=2500)
    _asks_again(_ask(_tenant(), "post", data=_form(deposit_seen="1000")), "25,00", 2500)


def test_table_lost_during_booking_asks_for_the_next_one(monkeypatch):
    """Стол ушёл уже внутри записи (SlotTaken) — у следующего задаток, его гость не видел."""
    small, _big = _table(2), _table(4, deposit=2000)
    real = services.book

    def book(resource, **kw):
        if resource.pk == small.pk:
            raise services.SlotTaken
        return real(resource, **kw)

    monkeypatch.setattr(services, "book", book)
    response = _ask(_tenant(), "post", data=_form())
    _asks_again(response, "20,00", 2000)


def test_without_any_sum_it_is_booked_at_once(charged):
    _table(2)
    response = _ask(_tenant(rule=True), "post", data=_form())
    assert response.status_code == 302 and "stripe" not in response.url
    assert _made().count() == 1 and charged == []


def test_shown_deposit_goes_straight_to_payment(charged):
    """Обычный путь: страница показала сумму, форма вернула её — лишнего шага нет."""
    _table(2, deposit=1000)
    tenant = _tenant()
    html = _ask(tenant, data={"tag": _day().isoformat(), "gaeste": 2, "slot": _at(18).isoformat()})
    seen = _seen(html.content.decode())
    assert seen == "1000"
    assert _ask(tenant, "post", data=_form(deposit_seen=seen)).url == STRIPE
    assert charged == [1000]


def test_page_without_deposit_carries_no_extra_field():
    _table(2)
    page = _ask(_tenant(), data={"tag": _day().isoformat(), "slot": _at(18).isoformat()})
    assert "deposit_seen" not in page.content.decode()


def test_nothing_to_pay_does_not_ask(charged):
    """Карта покрывает визит — задатка нет, спрашивать не о чем."""
    _table(2, deposit=1000)
    guest = Customer.objects.create(name="Ada")
    Pass.objects.create(customer=guest, label="5er", code="K-ADA123", credits_total=5)
    response = _ask(_tenant(), "post", data=_form(pass_code="K-ADA123"))
    assert response.status_code == 302 and charged == [] and _made().count() == 1


def test_card_gone_meanwhile_releases_the_table(monkeypatch, charged):
    """Карта сгорела между сверкой и записью: сумму по правилу гость не видел — брони нет."""
    _table(2)
    _no_shows()
    monkeypatch.setattr(no_show_rule, "pass_covers", lambda *a, **k: True)
    html = _ask(_tenant(rule=True), "post", data=_form(pass_code="K-GONE00")).content.decode()
    assert "Anzahlung von 15,00 €" in html and charged == []
    assert not _made().exclude(status="cancelled").exists()


def test_single_table_page_asks_too(charged):
    """`/termin/<id>/` — выбранный гостем стол: то же правило."""
    table = _table(2)
    _no_shows()
    tenant = _tenant(rule=True)
    _asks_again(_ask(tenant, "post", public_views.termin_book, _form(), pk=table.pk), "15,00", 1500)
    done = _ask(tenant, "post", public_views.termin_book, _form(deposit_seen="1500"), pk=table.pk)
    assert done.url == STRIPE and charged == [1500]


def test_links_of_the_returned_page_keep_the_choice():
    """Страница сверки стоит на адресе отправки: «?tag=…» с неё ведёт на выбор, а не на сброс."""
    table = _table(2)
    data = {"tag": _day().isoformat(), "gaeste": "2"}
    assert "tag=" in _ask(_tenant(), "get", public_views.tisch_book, data).url
    assert "tag=" in _ask(_tenant(), "get", public_views.termin_book, data, pk=table.pk).url


def test_wrong_card_code_is_not_asked_for_money(charged):
    """С кодом карты денег не берут даже при опечатке — и не называют сумму, которой не будет."""
    _table(2, deposit=1000)
    response = _ask(_tenant(), "post", data=_form(pass_code="K-NIX000"))
    assert response.status_code == 302 and charged == [] and _made().count() == 1


def test_card_of_a_service_does_not_cover_a_table(charged):
    from apps.booking.models import Service

    _table(2)
    _no_shows()
    guest = Customer.objects.create(name="Ada")
    cut = Service.objects.create(name="Schnitt", duration_minutes=30)
    Pass.objects.create(customer=guest, label="5er", code="K-CUT", credits_total=5, service=cut)
    response = _ask(_tenant(rule=True), "post", data=_form(pass_code="K-CUT"))
    _asks_again(response, "15,00", 1500)


def test_group_request_with_a_card_still_follows_the_rule(monkeypatch, charged):
    from apps.booking import table_rules

    _table(4)
    _no_shows()
    monkeypatch.setattr(no_show_rule, "pass_covers", lambda *a, **k: True)
    monkeypatch.setattr(table_rules, "decide", lambda *a, **k: table_rules.REQUEST)
    tenant = _tenant(rule=True)
    _asks_again(_ask(tenant, "post", data=_form(pass_code="K-1")), "15,00", 1500)


@pytest.mark.parametrize("layout", LAYOUTS)
def test_too_many_attempts_keep_what_was_typed(layout, monkeypatch):
    from apps.core import ratelimit

    _table(2)
    monkeypatch.setattr(ratelimit, "hit", lambda scope, *a, **k: scope == "termin")
    response = _ask(_tenant(layout), "post", data=_form())
    assert response.status_code == 429
    assert "Fensterplatz bitte" in response.content.decode() and not _made().exists()


def test_guessing_many_addresses_is_stopped():
    _table(2)
    tenant = _tenant(rule=True)
    for n in range(no_show_rule.RL_NET_LIMIT + 1):
        request = RequestFactory().post("/", {"email": f"gast{n}@web.de"})
        request.tenant = tenant
        SessionMiddleware(lambda r: None).process_request(request)
        MessageMiddleware(lambda r: None).process_request(request)
        _rule, _email, early = public_views._no_show_gate(
            request, tenant, base_deposit=0, estimate=None, slots=1, offline=False
        )
    assert early == "back"


def test_same_form_after_the_question_books_once(charged):
    """Токен формы: вопрос о сумме его не сжигает, двойное подтверждение второй брони не даёт."""
    _table(2, deposit=2000)
    _table(4, deposit=2000)
    tenant = _tenant()
    token = {"form_token": uuid.uuid4().hex}
    _asks_again(_ask(tenant, "post", data=_form(**token)), "20,00", 2000)
    for _n in range(2):
        _ask(tenant, "post", data=_form(deposit_seen="2000", **token))
    assert _made().count() == 1


def test_choices_come_back_with_the_question():
    _table(4, deposit=2000)
    form = _form(party_size="3", marketing="on", wunsch="hund")
    html = _ask(_tenant("speisekarte"), "post", data=form).content.decode()
    assert re.search(r'name="marketing" value="on" checked', html)
    assert re.search(r'name="party_size" value="3"', html)

"""FB-34.90.0: три ошибки брони номера на работающих сайтах.

(а) акция кончилась между чтением цены и списанием лимита — страница ошибки вместо ответа;
(б) «назад» из оплаты вело на пустой номер, хотя бронь уже держит комнату, — вторая бронь;
(в) отказ стирал набранное, а повтор брал один номер вместо двух и первый тариф.
"""

import re
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.messages import get_messages
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache.backends.locmem import LocMemCache
from django.test import RequestFactory

from apps.core import ratelimit, readiness, submit_once
from apps.core.models import Extra
from apps.core.tests.dates import future_month_start
from apps.promotions import price_layer
from apps.promotions.models import Customer, Promotion
from apps.promotions.tests.factories import PromotionFactory
from apps.stays import booking_input, payments, public_views, services
from apps.stays.models import RatePlan, StayBooking, StayUnit
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

stay_promo = price_layer.stay_promo  # настоящая: фикстура её подменяет

D0 = future_month_start(2)


@pytest.fixture(autouse=True)
def _setup(settings, monkeypatch):
    settings.ROOT_URLCONF = "config.urls_tenant"
    # лимит попыток — свой у каждого теста: общий счётчик в Redis ронял бы соседей
    monkeypatch.setattr(ratelimit, "cache", LocMemCache(f"rl-stay-{uuid.uuid4()}", {}))


@pytest.fixture
def session():
    request = RequestFactory().get("/")
    SessionMiddleware(lambda r: None).process_request(request)
    return request.session


def _request(session, method, path, data=None, tenant=None):
    request = getattr(RequestFactory(), method)(path, data or {})
    request.session = session
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = tenant or TenantFactory.build(disabled_modules=[])
    return request


def _unit(**kw):
    kw.setdefault("price_cents", 10000)
    kw.setdefault("quantity", 3)
    kw.setdefault("max_guests", 2)
    return StayUnit.objects.create(name=f"Zimmer {uuid.uuid4().hex[:6]}", **kw)


def _data(**kw):
    data = {
        "von": D0.isoformat(),
        "bis": (D0 + timedelta(days=2)).isoformat(),
        "erw": "2",
        "kinder": "0",
        "rooms": "1",
        "name": "Miriam Kessler",
        "email": "miriam@beispiel.de",
        "phone": "0151 5550387",
        "note": "Bitte ein ruhiges Zimmer",
    }
    data.update(kw)
    return data


def _book(session, unit, tenant=None, **kw):
    request = _request(session, "post", f"/unterkunft/{unit.pk}/buchen/", _data(**kw), tenant)
    return request, public_views.unterkunft_book(request, pk=unit.pk)


def _follow(session, response, unit):
    """Страница, на которую гостя вернул отказ (адрес — из ответа)."""
    url = response.url
    assert url.startswith(f"/unterkunft/{unit.pk}/"), url
    request = RequestFactory().get(url)
    request.session = session
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = TenantFactory.build(disabled_modules=[])
    return public_views.unterkunft_unit(request, pk=unit.pk).content.decode()


def _said(request):
    return [str(m) for m in get_messages(request)]


def _token(body):
    return re.search(r'name="form_token" value="([0-9a-f]{32})"', body).group(1)


# --- (а) акция кончилась в последний момент ---------------------------------------------


@pytest.fixture
def last_deal(monkeypatch):
    """Акция на номер с последней штукой: её забирают в `/p/…/` сразу после чтения цены."""
    unit = _unit()
    promo = PromotionFactory(
        status="active",
        stay_unit=unit,
        discount_percent=20,
        target_rules={},
        available_quantity=1,
    )
    real = price_layer.stay_promo

    def read_then_lose(*args, **kwargs):
        hit = real(*args, **kwargs)
        Promotion.objects.filter(pk=promo.pk).update(available_quantity=0)
        return hit

    monkeypatch.setattr(price_layer, "stay_promo", read_then_lose)
    return unit, promo


def test_sold_out_deal_is_an_answer_not_a_crash(session, last_deal):
    unit, _promo = last_deal
    request, response = _book(session, unit)
    assert response.status_code == 302 and f"/unterkunft/{unit.pk}/" in response.url
    assert any("ausverkauft" in text for text in _said(request))
    assert not StayBooking.objects.exists()  # ни брони, ни лимита «в минус»
    assert not Customer.objects.filter(email="miriam@beispiel.de").exists()


def test_after_sold_out_the_next_try_books_at_the_plain_price(session, last_deal, monkeypatch):
    unit, promo = last_deal
    _book(session, unit)
    # соседняя бронь акции теперь записана на самом деле
    monkeypatch.setattr(price_layer, "stay_promo", stay_promo)
    Promotion.objects.filter(pk=promo.pk).update(available_quantity=0)
    _request_2, response = _book(session, unit)
    booking = StayBooking.objects.get()
    assert booking.reference_code in response.url
    assert (booking.auto_discount_cents, booking.total_cents) == (0, 20000)


# --- (б) «назад» из оплаты ---------------------------------------------------------------


@pytest.fixture
def stripe_on(monkeypatch):
    seen = SimpleNamespace(cancel=[])

    def checkout(booking, tenant, *, success_url, cancel_url):
        seen.cancel.append(cancel_url)
        return "https://checkout.stripe.test/s"

    monkeypatch.setattr(public_views.connect, "is_connect_configured", lambda: True)
    monkeypatch.setattr(payments, "stay_deposit_checkout_url", checkout)
    return seen


def _paying():
    return TenantFactory.build(disabled_modules=[], payments_enabled=True)


@pytest.mark.parametrize("embed", ["", "1"])
def test_back_from_payment_leads_to_the_booking(session, stripe_on, embed):
    unit = _unit(deposit_cents=5000)
    _request_1, response = _book(
        session, unit, tenant=_paying(), **({"embed": "1"} if embed else {})
    )
    assert response.url == "https://checkout.stripe.test/s"
    booking = StayBooking.objects.get()
    (cancel,) = stripe_on.cancel
    assert f"/s/{booking.reference_code}/" in cancel
    assert ("embed=1" in cancel) is bool(embed)


def test_browser_back_and_send_again_is_the_same_booking(session, stripe_on):
    unit = _unit(deposit_cents=5000)
    token = uuid.uuid4().hex
    _book(session, unit, tenant=_paying(), form_token=token)
    request, response = _book(session, unit, tenant=_paying(), form_token=token)
    booking = StayBooking.objects.get()  # одна
    assert booking.reference_code in response.url
    assert _said(request)  # гостю сказано, почему он здесь


def test_changed_wish_is_still_the_same_stay(session):
    unit = _unit()
    token = uuid.uuid4().hex
    _book(session, unit, form_token=token)
    _book(session, unit, form_token=token, note="Doch lieber mit Balkon")
    assert StayBooking.objects.count() == 1


def test_other_dates_or_a_fresh_page_are_a_new_booking(session):
    unit = _unit()
    token = uuid.uuid4().hex
    _book(session, unit, form_token=token)
    _book(session, unit, form_token=token, bis=(D0 + timedelta(days=3)).isoformat())
    _book(session, unit, form_token=uuid.uuid4().hex)
    assert StayBooking.objects.count() == 3


def test_repeat_after_a_cancelled_booking_books_again(session):
    unit = _unit()
    token = uuid.uuid4().hex
    _book(session, unit, form_token=token)
    StayBooking.objects.update(status=StayBooking.STATUS_CANCELLED)
    _book(session, unit, form_token=token)
    assert StayBooking.objects.count() == 2


def test_refused_form_can_be_sent_again(session, monkeypatch):
    unit = _unit()
    token = uuid.uuid4().hex
    _book(session, unit, form_token=token, voucher_code="FALSCH")
    assert not StayBooking.objects.exists()
    _book(session, unit, form_token=token)
    assert StayBooking.objects.count() == 1


def test_page_gives_a_new_token_each_time(session):
    unit = _unit()
    path, dates = f"/unterkunft/{unit.pk}/", {k: _data()[k] for k in ("von", "bis", "erw")}

    def page():
        request = _request(session, "get", path, dates)
        return public_views.unterkunft_unit(request, pk=unit.pk).content.decode()

    assert _token(page()) != _token(page())


# --- (в) отказ не стирает набранное ------------------------------------------------------


@pytest.fixture
def full_form():
    unit = _unit()
    RatePlan.objects.create(name="Flexibel", sort_order=1)
    breakfast = RatePlan.objects.create(name="Mit Frühstück", sort_order=2, surcharge_cents=1000)
    bike = Extra.objects.create(label="Fahrrad", price_cents=1500, scope="stays")
    return unit, {
        "rooms": "2",
        "rate_plan": str(breakfast.pk),
        "extra": str(bike.pk),
        "marketing": "on",
        "voucher_code": "FALSCH",
    }


def _checked(body, name, value):
    tag = re.search(rf'<input[^>]*name="{name}"[^>]*value="{re.escape(value)}"[^>]*>', body)
    return bool(tag) and "checked" in tag.group(0)


def test_refusal_keeps_everything_the_guest_entered(session, full_form):
    unit, fields = full_form
    _req, response = _book(session, unit, **fields)
    body = _follow(session, response, unit)
    for value in ("Miriam Kessler", "miriam@beispiel.de", "0151 5550387", "FALSCH"):
        assert f'value="{value}"' in body, value
    assert "Bitte ein ruhiges Zimmer" in body
    assert 'name="rooms" value="2"' in body
    assert _checked(body, "rate_plan", fields["rate_plan"])
    assert _checked(body, "extra", fields["extra"])
    assert _checked(body, "marketing", "on")
    assert len(re.findall(r'name="rate_plan"[^>]*checked', body)) == 1


def test_resending_the_returned_form_books_what_was_chosen(session, full_form):
    unit, fields = full_form
    _req, response = _book(session, unit, **fields)
    _follow(session, response, unit)
    _book(session, unit, **{**fields, "voucher_code": ""})
    booking = StayBooking.objects.get()
    assert booking.rooms == 2 and booking.rate_snapshot["name"] == "Mit Frühstück"


def test_nothing_personal_in_the_address(session, full_form):
    unit, fields = full_form
    _req, response = _book(session, unit, **fields)
    for secret in ("Miriam", "beispiel", "5550387", "ruhiges"):
        assert secret not in response.url


def test_taken_dates_keep_the_contacts_for_other_dates(session):
    unit = _unit(quantity=1)
    end = D0 + timedelta(days=2)
    services.book_stay(unit, arrival=D0, departure=end, name="Erster", adults=1)
    _req, response = _book(session, unit)
    _follow(session, response, unit)  # свободных ночей нет — формы на этой странице нет
    later = {"von": end.isoformat(), "bis": (end + timedelta(days=2)).isoformat(), "buybox": "1"}
    request = _request(session, "get", f"/unterkunft/{unit.pk}/", later)
    body = public_views.unterkunft_unit(request, pk=unit.pk).content.decode()
    assert 'value="Miriam Kessler"' in body


def test_choice_of_one_room_is_not_carried_to_another(session, full_form):
    unit, fields = full_form
    _book(session, unit, **fields)
    other = _unit()
    request = _request(
        session, "get", f"/unterkunft/{other.pk}/", {k: _data()[k] for k in ("von", "bis")}
    )
    body = public_views.unterkunft_unit(request, pk=other.pk).content.decode()
    assert 'value="Miriam Kessler"' in body  # кто едет — тот же
    assert 'value="FALSCH"' not in body
    assert not _checked(body, "extra", fields["extra"])


def test_input_is_forgotten_after_booking_and_with_time(session, full_form, monkeypatch):
    unit, fields = full_form
    dates = {k: _data()[k] for k in ("von", "bis")}

    def page():
        request = _request(session, "get", f"/unterkunft/{unit.pk}/", dates)
        body = public_views.unterkunft_unit(request, pk=unit.pk).content.decode()
        assert 'name="name"' in body
        return body

    _book(session, unit, **fields)
    assert "Miriam" not in str(dict(session.items()))  # сессия живёт дольше получаса
    assert "Miriam" in page()
    _book(session, unit, **{**fields, "voucher_code": ""})
    assert "Miriam" not in page()
    monkeypatch.setattr(booking_input, "TTL", 1)
    _book(session, unit, **fields)
    time.sleep(1.2)
    assert "Miriam" not in page()


def test_sold_out_option_is_unticked(session, full_form, monkeypatch):
    unit, fields = full_form
    from apps.core import option_trackers

    extra = Extra.objects.get(pk=fields["extra"])
    monkeypatch.setattr(
        option_trackers,
        "commit_options",
        lambda *a, **k: (_ for _ in ()).throw(option_trackers.PoolFull(extra.label)),
    )
    _req, response = _book(session, unit, **{**fields, "voucher_code": ""})
    body = _follow(session, response, unit)
    assert not _checked(body, "extra", fields["extra"])
    assert 'value="Miriam Kessler"' in body


def test_closed_till_keeps_the_input_too(session, monkeypatch):
    def blocked(*args, **kwargs):
        raise readiness.SellBlocked([])

    monkeypatch.setattr(readiness, "require_sell", blocked)
    unit = _unit()
    _req, response = _book(session, unit)
    assert 'value="Miriam Kessler"' in _follow(session, response, unit)


def test_input_is_escaped_and_bounded(session):
    unit = _unit()
    _req, response = _book(
        session, unit, name='"><script>x</script>', note="n" * 5000, voucher_code="FALSCH"
    )
    body = _follow(session, response, unit)
    assert "<script>x</script>" not in body and "&lt;script&gt;x" in body
    assert "n" * 2001 not in body


# --- сбой после записи брони, стойка отеля ------------------------------------------------


def test_crash_after_the_booking_does_not_double_it(session, stripe_on, monkeypatch):
    """Бронь записана, а следующий шаг упал: та же форма ведёт к ней, а не пишет вторую."""
    unit = _unit(deposit_cents=5000)
    token = uuid.uuid4().hex

    def broken(*args, **kwargs):
        raise RuntimeError("checkout")

    monkeypatch.setattr(payments, "stay_deposit_checkout_url", broken)
    with pytest.raises(RuntimeError):
        _book(session, unit, tenant=_paying(), form_token=token)
    _request_2, response = _book(session, unit, tenant=_paying(), form_token=token)
    assert StayBooking.objects.get().reference_code in response.url


def test_second_press_while_stripe_is_slow_finds_the_booking(session, monkeypatch):
    """Бронь записана, Stripe ещё думает: вторая отправка ведёт к ней, а не к новой форме."""
    unit = _unit(deposit_cents=5000)
    token = uuid.uuid4().hex
    seen = []

    def slow(booking, tenant, **urls):
        if not seen:
            seen.append("first")
            seen.append(_book(session, unit, tenant=_paying(), form_token=token)[1].url)
        return "https://checkout.stripe.test/s"

    monkeypatch.setattr(public_views.connect, "is_connect_configured", lambda: True)
    monkeypatch.setattr(payments, "stay_deposit_checkout_url", slow)
    _book(session, unit, tenant=_paying(), form_token=token)
    assert StayBooking.objects.get().reference_code in seen[1]


def test_busy_form_keeps_its_token(session, monkeypatch):
    """Первая отправка ещё пишет: форма возвращается с тем же токеном — третья не станет новой."""
    unit = _unit()
    token = uuid.uuid4().hex
    with monkeypatch.context() as patch:
        patch.setattr(submit_once, "PAUSE", 0)
        patch.setattr(submit_once.cache, "add", lambda *a, **k: False)
        request, response = _book(session, unit, form_token=token)
    assert not StayBooking.objects.exists() and _said(request)
    body = _follow(session, response, unit)
    assert 'value="Miriam Kessler"' in body and _token(body) == token


def test_cache_down_still_books(session, monkeypatch):
    def down(*args, **kwargs):
        raise ConnectionError("redis")

    monkeypatch.setattr(submit_once.cache, "add", down)
    request, _response = _book(session, _unit(), form_token=uuid.uuid4().hex)
    assert StayBooking.objects.count() == 1


def test_cache_down_still_answers_a_refusal(session, monkeypatch):
    def down(*args, **kwargs):
        raise ConnectionError("redis")

    unit = _unit()
    with monkeypatch.context() as patch:
        for name in ("set", "get", "delete"):
            patch.setattr(booking_input.cache, name, down)
        request, response = _book(session, unit, voucher_code="FALSCH")
    assert response.status_code == 302 and _said(request)


def test_failure_on_commit_does_not_double_the_booking(session, monkeypatch):
    """Бронь записана, а выход из транзакции упал (брокер лежит): повтор ведёт к ней."""
    unit = _unit()
    token = uuid.uuid4().hex

    class Exit:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            if exc[0] is None:
                raise ConnectionError("broker")

    with monkeypatch.context() as patch:
        patch.setattr(public_views, "transaction", SimpleNamespace(atomic=Exit))
        with pytest.raises(ConnectionError):
            _book(session, unit, form_token=token)
    _request_2, response = _book(session, unit, form_token=token)
    assert StayBooking.objects.get().reference_code in response.url


def test_rolled_back_booking_can_be_sent_again(session, monkeypatch):
    unit = _unit()
    token = uuid.uuid4().hex

    def broken(*args, **kwargs):
        raise RuntimeError("db")

    with monkeypatch.context() as patch:
        patch.setattr(public_views, "_await_payment", broken)
        with pytest.raises(RuntimeError):
            _book(session, unit, form_token=token)
    _book(session, unit, form_token=token)
    assert StayBooking.objects.count() == 1


def test_booking_and_its_prepayment_are_written_together(session, stripe_on, monkeypatch):
    """Сбой при записи «ждём оплату» не оставляет бронь без предоплаты."""

    def broken(*args, **kwargs):
        raise RuntimeError("db")

    monkeypatch.setattr(public_views, "_await_payment", broken)
    with pytest.raises(RuntimeError):
        _book(session, _unit(deposit_cents=5000), tenant=_paying())
    assert not StayBooking.objects.exists()


def _dialog_open(body):
    return "hidden" not in re.search(r'<div id="buybox-modal" class="([^"]*)"', body).group(1)


def test_changed_price_is_shown_before_the_buy_button(session, last_deal):
    """Акция кончилась: окно покупки не открывается само — новая цена и причина на странице."""
    unit, _promo = last_deal
    request, response = _book(session, unit)
    body = _page_with_messages(session, response, unit, request)
    assert "ausverkauft" in body and not _dialog_open(body)


def test_other_refusals_still_open_the_dialog(session, full_form):
    unit, fields = full_form
    request, response = _book(session, unit, **fields)  # неверный промокод
    assert _dialog_open(_page_with_messages(session, response, unit, request))


def _page_with_messages(session, response, unit, refused):
    request = RequestFactory().get(response.url)
    request.session = session
    request._messages = refused._messages
    request.tenant = TenantFactory.build(disabled_modules=[])
    return public_views.unterkunft_unit(request, pk=unit.pk).content.decode()


def test_withdrawn_rate_is_not_replaced_silently(session, full_form):
    unit, fields = full_form
    RatePlan.objects.filter(pk=fields["rate_plan"]).update(is_active=False)
    _req, response = _book(session, unit, **{**fields, "voucher_code": ""})
    assert not StayBooking.objects.exists()
    body = _follow(session, response, unit)
    (radio,) = re.findall(r'<input[^>]*name="rate_plan"[^>]*>', body)
    assert "checked" not in radio and "required" in radio
    assert "reportValidity" in body  # кнопка «Buchen» ведёт к выбору тарифа, а не в окно


def test_personal_page_is_not_stored(session):
    unit = _unit()

    def header():
        request = _request(
            session, "get", f"/unterkunft/{unit.pk}/", {k: _data()[k] for k in ("von", "bis")}
        )
        return public_views.unterkunft_unit(request, pk=unit.pk).get("Cache-Control", "")

    assert "no-store" not in header()
    _book(session, unit, voucher_code="FALSCH")
    assert "no-store" in header()


@pytest.mark.parametrize("field", ["name", "phone"])
def test_too_long_contact_is_an_answer(session, field):
    unit = _unit()
    request, response = _book(session, unit, **{field: "9" * 250})
    assert not StayBooking.objects.exists() and "Zeichen" in _said(request)[0]
    assert response.status_code == 302


def test_too_many_attempts_keep_the_input(session):
    unit = _unit()
    for _ in range(public_views.RL_LIMIT + 1):
        request, response = _book(session, unit, voucher_code="FALSCH")
    assert "Versuche" in _said(request)[-1]
    assert 'value="Miriam Kessler"' in _follow(session, response, unit)
    _book(session, unit)
    assert not StayBooking.objects.exists()


def test_repeats_are_limited_too(session):
    unit = _unit()
    token = uuid.uuid4().hex
    answers = {
        _book(session, unit, form_token=token)[1].status_code
        for _ in range(public_views.RL_SENDS + 1)
    }
    assert answers == {302, 429} and StayBooking.objects.count() == 1


@pytest.mark.parametrize("lost", ["deal", "pool", "stock"])
def test_front_desk_gets_an_answer_too(session, monkeypatch, django_user_model, lost):
    """Тот же класс у стойки: пропавшая акция или опция — фраза в форме, а не страница ошибки."""
    from apps.core import option_trackers
    from apps.promotions.services import OutOfStock
    from apps.stays import views

    error = {
        "deal": OutOfStock(),
        "pool": option_trackers.PoolFull("Fahrrad"),
        "stock": option_trackers.OptionOutOfStock("Fahrrad"),
    }[lost]

    def refuse(*args, **kwargs):
        raise error

    monkeypatch.setattr(views.services, "book_stay", refuse)
    unit = _unit()
    data = {
        "unit": str(unit.pk),
        "arrival": D0.isoformat(),
        "departure": (D0 + timedelta(days=2)).isoformat(),
        "name": "Gast",
        "erw": "1",
    }
    request = _request(session, "post", "/dashboard/stays/neu/", data)
    request.user = django_user_model.objects.create_user(f"d{uuid.uuid4().hex[:6]}", password="x")
    views.stay_create(request)
    text = " ".join(_said(request))
    assert ("ausverkauft" if lost == "deal" else "Fahrrad") in text


# --- § 312j BGB: подпись кнопки ---------------------------------------------------------


@pytest.mark.parametrize("paid", ["", "extra", "rate"])
def test_free_room_with_paid_choice_says_it_binds_to_pay(session, paid):
    """Номер за 0 €: платная доплата или тариф тоже обязывают платить — кнопка говорит об этом."""
    unit = _unit(price_cents=0)
    Extra.objects.create(label="Handtuch", price_cents=0, scope="all")
    if paid == "extra":
        Extra.objects.create(label="Frühstück", price_cents=900, scope="all")
    RatePlan.objects.create(name="Basis")
    if paid == "rate":
        RatePlan.objects.create(name="Mit Frühstück", surcharge_cents=900)
    request = _request(
        session, "get", f"/unterkunft/{unit.pk}/", {k: _data()[k] for k in ("von", "bis")}
    )
    body = public_views.unterkunft_unit(request, pk=unit.pk).content.decode()
    assert ("Zahlungspflichtig buchen" in body) is bool(paid)

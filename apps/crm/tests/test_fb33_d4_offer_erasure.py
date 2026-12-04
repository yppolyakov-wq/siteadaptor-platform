"""FB-33 D4 (S13-D5-offer): Art. 17 стирает предложение (`orders.Offer`) без FK на клиента.

Предложение из анонимного треда или до связывания с карточкой хранит адресата только
снимком (`customer_name`, `customer_email`, `note`). `ERASURE_POLICY` идёт по FK — такие
предложения раньше переживали удаление клиента. Теперь их ПДн-поля стираются по адресу
(как копии `_email_linked`), а суммы, позиции, статус и сроки остаются (как у предложения
по FK — правило `clear` в `ERASURE_POLICY`).
"""

import datetime
import uuid
from decimal import Decimal
from importlib import import_module

import pytest
from django.conf import settings as dj_settings
from django.test import RequestFactory

from apps.crm import dsgvo
from apps.orders.models import Offer, OfferLine, Order
from apps.promotions.models import Customer
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

#: ПДн-поля модели `Offer` (адресат и личное сообщение). Остальные поля — служебные
#: (token, статус, даты, валюта) или ссылки (conversation, customer, order).
PII_FIELDS = ("customer_name", "customer_email", "note")

_RED = pytest.mark.xfail(strict=True, reason="FB-33 D4: Offer по адресу ещё не стирается")


@pytest.fixture(autouse=True)
def _tenant_urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _customer(**kw):
    kw.setdefault("name", "Erika Muster")
    kw.setdefault("email", "erika@example.com")
    kw.setdefault("phone", "0170 1")
    return Customer.objects.create(**kw)


def _offer(email="erika@example.com", name="Erika Muster", status="declined", **kw):
    offer = Offer.objects.create(
        customer_name=name,
        customer_email=email,
        note="Hallo Erika, Lieferung an Musterweg 1, Tel. 0170 1",
        status=status,
        valid_until=datetime.date(2030, 1, 1),
        **kw,
    )
    OfferLine.objects.create(offer=offer, title="Sonderanfertigung", unit_price=Decimal("45.00"))
    return offer


def _assert_erased(offer):
    offer.refresh_from_db()
    for field in PII_FIELDS:
        assert getattr(offer, field) == "", field


def _assert_intact(offer):
    offer.refresh_from_db()
    assert offer.customer_name and offer.customer_email and offer.note


@_RED
def test_email_only_offer_loses_personal_data_and_keeps_money():
    customer = _customer()
    offer = _offer()
    stats = dsgvo.erase_customer(customer)
    _assert_erased(offer)
    # для учёта остаются позиции, суммы, статус, срок и токен (как у предложения по FK)
    assert offer.status == "declined"
    assert offer.valid_until == datetime.date(2030, 1, 1)
    assert offer.total == Decimal("45.00")
    assert offer.lines.get().title == "Sonderanfertigung"
    # счётчик стёртого (идёт в аудит-лог вьюхи) видит предложения по адресу
    assert stats[dsgvo.OFFER_BY_EMAIL_STAT] == 1


@_RED
def test_email_match_ignores_case_and_spaces():
    customer = _customer(email=" Erika@Example.COM ")
    offer = _offer(email="erika@example.com")
    dsgvo.erase_customer(customer)
    _assert_erased(offer)


def test_other_addresses_and_empty_addresses_stay():
    customer = _customer()
    other = _offer(email="max@example.com", name="Max")
    blank = _offer(email="", name="Kim")
    dsgvo.erase_customer(customer)
    _assert_intact(other)
    blank.refresh_from_db()
    assert blank.customer_name == "Kim" and blank.note


@_RED
def test_customer_without_email_does_not_touch_blank_offers():
    """Клиент без адреса: пустой адрес НЕ совпадает с предложениями без адреса."""
    customer = _customer(email="")
    blank = _offer(email="", name="Kim")
    stats = dsgvo.erase_customer(customer)
    blank.refresh_from_db()
    assert blank.customer_name == "Kim" and blank.note
    assert stats.get(dsgvo.OFFER_BY_EMAIL_STAT, 0) == 0


def test_offer_linked_to_another_customer_with_same_email_stays():
    """Две карточки с одним адресом: предложение второй карточки — её данные; их
    стирает запрос по второй карточке (правило `ERASURE_POLICY` по FK)."""
    customer = _customer()
    twin = _customer(name="Erika M.")
    theirs = _offer(customer=twin)
    dsgvo.erase_customer(customer)
    _assert_intact(theirs)


@_RED
def test_accepted_offer_and_its_order_are_both_cleared():
    customer = _customer()
    order = Order.objects.create(
        customer=customer,
        reference_code=f"O-{uuid.uuid4().hex[:6]}",
        status="picked_up",
        payment_state="paid",
        total=Decimal("45.00"),
        note="Angebot 1234",
        shipping_address="Musterweg 1",
    )
    offer = _offer(status="accepted", order=order)
    dsgvo.erase_customer(customer)
    _assert_erased(offer)
    order.refresh_from_db()
    assert order.shipping_address == "" and order.total == Decimal("45.00")
    assert offer.order_id == order.pk


@_RED
def test_open_email_only_offer_is_cleared_too():
    """Блокер Art. 17 (3) b смотрит сделки по FK; предложение по адресу его не держит —
    поведение блокера срез не меняет, адресат стирается как у копий по адресу."""
    customer = _customer()
    offer = _offer(status="open")
    dsgvo.erase_customer(customer)
    _assert_erased(offer)
    assert offer.status == "open"


@_RED
def test_public_offer_page_shows_no_personal_data_after_erasure():
    from django.contrib.messages.middleware import MessageMiddleware

    from apps.orders import public_views

    customer = _customer()
    offer = _offer(status="declined")
    dsgvo.erase_customer(customer)
    request = RequestFactory().get("/o/x/")
    request.session = import_module(dj_settings.SESSION_ENGINE).SessionStore()
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = TenantFactory.build(name="Laden")
    html = public_views.offer_page(request, token=offer.token).content.decode()
    assert "Sonderanfertigung" in html
    for leaked in ("Erika", "erika@example.com", "Musterweg"):
        assert leaked not in html


@_RED
def test_repeat_erasure_is_noop():
    customer = _customer()
    offer = _offer()
    dsgvo.erase_customer(customer)
    stats = dsgvo.erase_customer(customer)  # карточка уже без адреса
    _assert_erased(offer)
    assert stats.get(dsgvo.OFFER_BY_EMAIL_STAT, 0) == 0


@_RED
def test_cli_email_without_customer_card_clears_offers():
    """CLI `dsgvo_customer --delete` по адресу без карточки — тот же путь по адресу."""
    offer = _offer()
    stats = dsgvo._erase_email_linked("Erika@example.com", [])
    _assert_erased(offer)
    assert stats[dsgvo.OFFER_BY_EMAIL_STAT] == 1


def test_offer_fields_with_personal_data_are_all_in_policy():
    """Сторож: ПДн-поля предложения = поля правила `clear` (по FK и по адресу)."""
    action, fields = dsgvo.ERASURE_POLICY["orders.Offer"]
    assert action == "clear" and set(fields) == set(PII_FIELDS)
    text_fields = {
        f.name
        for f in Offer._meta.concrete_fields
        if f.get_internal_type() in ("CharField", "TextField", "EmailField", "JSONField")
    }
    # остальное — служебное: статус и валюта
    assert text_fields - set(PII_FIELDS) == {"status", "currency"}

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

_RED = pytest.mark.xfail(strict=True, reason="FB-33 D4 блокер: ещё не сделано")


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


def _mail(key, recipient="owner@example.com"):
    from apps.notifications.models import Notification

    return Notification.objects.create(
        dedupe_key=key,
        type="offer",
        recipient=recipient,
        subject="Angebot — Erika Muster",
        payload={"name": "Erika Muster", "note": "Musterweg 1"},
        status="sent",
    )


def _mail_wiped(key) -> bool:
    from apps.notifications.models import Notification

    n = Notification.objects.get(dedupe_key=key)
    return n.payload == {} and n.subject == ""


def _anonymous_offer(status_open=True, note="Hallo Erika, Lieferung an Musterweg 1"):
    """Живой путь: тред без адреса → `send_offer` (имя/адрес пусты, ПДн — в note)."""
    from apps.inbox.services import start_conversation
    from apps.orders import offers

    conv = start_conversation(subject="Frage", body="Hi")
    assert conv.customer_id is None
    offer = offers.send_offer(
        conv,
        lines=[{"title": "Sonderanfertigung", "unit_price": "45.00", "qty": 1}],
        note=note,
    )
    assert offer.customer_id is None and offer.customer_email == ""
    return offer


def _accept_closed(offer, **kw):
    """Принять предложение и закрыть заказ (живой заказ блокирует стирание)."""
    from apps.orders import offers

    order = offers.accept_offer(offer, **kw)
    Order.objects.filter(pk=order.pk).update(status="picked_up", payment_state="paid")
    offer.refresh_from_db()
    return order


def _page(offer) -> str:
    from django.contrib.messages.middleware import MessageMiddleware

    from apps.orders import public_views

    request = RequestFactory().get("/o/x/")
    request.session = import_module(dj_settings.SESSION_ENGINE).SessionStore()
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = TenantFactory.build(name="Laden")
    return public_views.offer_page(request, token=offer.token).content.decode()


def _assert_erased(offer):
    offer.refresh_from_db()
    for field in PII_FIELDS:
        assert getattr(offer, field) == "", field


def _assert_intact(offer):
    offer.refresh_from_db()
    assert offer.customer_name and offer.customer_email and offer.note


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


def test_email_match_ignores_case_and_spaces():
    customer = _customer(email=" Erika@Example.COM ")
    offer = _offer(email="erika@example.com")
    _mail(f"offer:{offer.pk}:sent:customer", recipient="erika@example.com")
    _mail(f"offer:{offer.pk}:accepted:owner")
    dsgvo.erase_customer(customer)
    _assert_erased(offer)
    assert _mail_wiped(f"offer:{offer.pk}:sent:customer")
    assert _mail_wiped(f"offer:{offer.pk}:accepted:owner")


def test_other_addresses_and_empty_addresses_stay():
    customer = _customer()
    other = _offer(email="max@example.com", name="Max")
    blank = _offer(email="", name="Kim")
    dsgvo.erase_customer(customer)
    _assert_intact(other)
    blank.refresh_from_db()
    assert blank.customer_name == "Kim" and blank.note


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


def test_expired_open_email_only_offer_is_cleared():
    """Открытое, но истёкшее предложение по адресу клиента не держит (как по FK) —
    адресат стирается."""
    customer = _customer()
    offer = _offer(status="open", valid_until=datetime.date(2020, 1, 1))
    dsgvo.erase_customer(customer)
    _assert_erased(offer)
    assert offer.status == "open"


def _thread_linked_open_offer(customer):
    offer = _anonymous_offer()
    offer.conversation.customer = customer
    offer.conversation.save(update_fields=["customer"])
    return offer


@_RED
@pytest.mark.parametrize("link", ["email", "thread"])
def test_open_unlinked_offer_blocks_erasure(link):
    """Решение владельца «блокировать так же»: открытое предложение без FK, которое правило
    `_unlinked_offers` относит к клиенту, держит стирание, как открытое предложение по FK
    (Art. 17 (3) b). Ничего не стёрто."""
    from apps.inbox.models import Conversation

    customer = _customer()
    offer = _offer(status="open") if link == "email" else _thread_linked_open_offer(customer)
    note = offer.note
    assert dsgvo.erasure_blockers(customer)
    with pytest.raises(dsgvo.ErasureBlocked) as exc:
        dsgvo.erase_customer(customer)
    assert "offenes Angebot" in str(exc.value)
    customer.refresh_from_db()
    offer.refresh_from_db()
    assert customer.name == "Erika Muster" and customer.email == "erika@example.com"
    assert offer.note == note
    if link == "thread":
        assert Conversation.objects.filter(pk=offer.conversation_id).exists()


@pytest.mark.parametrize("status", ["accepted", "declined", "cancelled"])
def test_closed_unlinked_offer_does_not_block(status):
    customer = _customer()
    offer = _offer(status=status)
    assert dsgvo.erasure_blockers(customer) == []
    dsgvo.erase_customer(customer)
    _assert_erased(offer)


@_RED
def test_cli_email_without_card_open_offer_blocks():
    """CLI по адресу без карточки: открытое предложение по адресу — тот же блокер."""
    from django.core.management.base import CommandError

    offer = _offer(status="open")
    with pytest.raises(CommandError, match="offenes Angebot"):
        _cli("--email", "erika@example.com", "--delete")
    offer.refresh_from_db()
    assert offer.customer_name == "Erika Muster" and offer.note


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


def test_repeat_erasure_is_noop():
    customer = _customer()
    offer = _offer()
    dsgvo.erase_customer(customer)
    stats = dsgvo.erase_customer(customer)  # карточка уже без адреса
    _assert_erased(offer)
    assert stats.get(dsgvo.OFFER_BY_EMAIL_STAT, 0) == 0


def test_cli_email_without_customer_card_clears_offers():
    """CLI `dsgvo_customer --delete` по адресу без карточки: за адресом только предложение
    без FK — это данные, команда не падает «не найдено» и стирает их."""
    from io import StringIO

    from django.core.management import call_command

    TenantFactory(schema_name="public")  # тестовые настройки держат данные в public
    offer = _offer()
    _mail(f"offer:{offer.pk}:accepted:owner")
    out = StringIO()
    call_command(
        "dsgvo_customer",
        "--schema",
        "public",
        "--email",
        "Erika@example.com",
        "--delete",
        stdout=out,
    )
    _assert_erased(offer)
    assert dsgvo.OFFER_BY_EMAIL_STAT in out.getvalue()
    assert _mail_wiped(f"offer:{offer.pk}:accepted:owner")


def _cli(*extra) -> str:
    from io import StringIO

    from django.core.management import call_command

    TenantFactory(schema_name="public")  # тестовые настройки держат данные в public
    out = StringIO()
    call_command("dsgvo_customer", "--schema", "public", *extra, stdout=out)
    return out.getvalue()


def test_cli_export_email_without_customer_card_includes_offer():
    """Art. 15 через CLI по адресу без карточки: в выгрузке те же предложения, что стирает
    `--delete` (`_unlinked_offers`), с позициями."""
    import json

    offer = _offer()
    payload = json.loads(_cli("--email", "erika@example.com"))
    ids = [pk for pks in dsgvo._unlinked_offers("erika@example.com").values() for pk in pks]
    rows = payload["offers"]
    assert [row["id"] for row in rows] == [str(pk) for pk in ids] == [str(offer.pk)]
    assert rows[0]["lines"][0]["title"] == "Sonderanfertigung"


def test_cli_export_twins_offer_once():
    """Две карточки с одним адресом: предложение по адресу — в выгрузке один раз."""
    import json

    _customer()
    _customer(name="Erika M.")
    offer = _offer()
    payload = json.loads(_cli("--email", "erika@example.com"))
    seen = [row["id"] for row in payload["offers"]]
    for full in payload["full"]:
        seen += [row["id"] for row in full["data"].get("orders.Offer", [])]
    assert seen.count(str(offer.pk)) == 1


def test_cli_email_only_review_is_found():
    """За адресом только отзыв (копия по адресу) — CLI находит и стирает его."""
    from apps.reviews.models import Review

    review = Review.objects.create(
        entity_kind="product",
        entity_id=uuid.uuid4(),
        author_name="Erika",
        email="erika@example.com",
        rating=5,
    )
    out = _cli("--email", "erika@example.com", "--delete")
    assert "reviews.Review" in out
    review.refresh_from_db()
    assert review.email == ""


def test_spaced_card_email_still_erases_copies_written_with_same_spaces():
    """Адрес карточки с пробелами: копии, записанные тем же адресом, по-прежнему стираются."""
    from apps.notifications.models import Notification

    spaced = " Erika@Example.COM "
    customer = _customer(email=spaced)
    n = Notification.objects.create(
        dedupe_key="resv:x:confirmed:customer",
        type="reservation",
        recipient=spaced,
        subject="Ihre Reservierung, Erika Muster",
        status="sent",
    )
    dsgvo.erase_customer(customer)
    n.refresh_from_db()
    assert n.subject == "" and n.recipient == ""


def test_linked_offer_customer_mail_to_snapshot_address_wiped():
    """Предложение найдено по связи, а снимок адреса — старый: письмо клиенту о нём (на
    старый адрес) тоже стирается."""
    customer = _customer()
    order = Order.objects.create(
        customer=customer,
        reference_code=f"O-{uuid.uuid4().hex[:6]}",
        status="picked_up",
        payment_state="paid",
        total=Decimal("45.00"),
    )
    offer = _offer(email="old@example.com", status="accepted", order=order)
    _mail(f"offer:{offer.pk}:sent:customer", recipient="old@example.com")
    dsgvo.erase_customer(customer)
    _assert_erased(offer)
    assert _mail_wiped(f"offer:{offer.pk}:sent:customer")


def _review(email="erika@example.com"):
    from apps.reviews.models import Review

    return Review.objects.create(
        entity_kind="product",
        entity_id=uuid.uuid4(),
        author_name="Erika",
        email=email,
        rating=5,
    )


def test_cli_export_email_only_review_includes_review():
    """CLI-выгрузка по адресу без карточки показывает копии по адресу, которые `--delete`
    стирает (здесь — отзыв)."""
    import json

    review = _review()
    payload = json.loads(_cli("--email", "erika@example.com"))
    rows = payload["email_linked"]["reviews.Review"]
    assert [row["id"] for row in rows] == [str(review.pk)]


def test_fk_offer_customer_mail_to_old_address_wiped():
    """Предложение с FK отправлено на старый адрес, карточка сменила адрес: письмо клиенту о
    нём (на старый адрес) стирается по ключу."""
    customer = _customer(email="new@example.com")
    offer = _offer(email="old@example.com", customer=customer)
    _mail(f"offer:{offer.pk}:sent:customer", recipient="old@example.com")
    dsgvo.erase_customer(customer)
    assert _mail_wiped(f"offer:{offer.pk}:sent:customer")


def test_neighbour_offer_customer_mail_stays():
    """Граница префикса: ключ `offer:<pk>:` не задевает ключ с pk, начинающимся так же."""
    customer = _customer()
    offer = _offer()
    _mail(f"offer:{offer.pk}:sent:customer", recipient="erika@example.com")
    _mail(f"offer:{offer.pk}0:sent:customer", recipient="max@example.com")
    dsgvo.erase_customer(customer)
    assert _mail_wiped(f"offer:{offer.pk}:sent:customer")
    assert not _mail_wiped(f"offer:{offer.pk}0:sent:customer")


def test_cli_trimmed_email_finds_spaced_card_and_copies():
    """CLI с обрезанным адресом находит карточку и копии, записанные адресом с пробелами."""
    from apps.notifications.models import Notification

    spaced = " Erika@Example.COM "
    customer = _customer(email=spaced)
    review = _review(email=spaced)
    n = Notification.objects.create(
        dedupe_key="resv:y:confirmed:customer",
        type="reservation",
        recipient=spaced,
        subject="Ihre Reservierung, Erika Muster",
        status="sent",
    )
    _cli("--email", "erika@example.com", "--delete")
    customer.refresh_from_db()
    review.refresh_from_db()
    n.refresh_from_db()
    assert customer.name == dsgvo.ANONYMIZED_NAME
    assert review.email == "" and n.subject == ""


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


def test_anonymous_offer_accepted_note_erased_via_order_customer():
    """Анонимное предложение принято: имя и адрес ушли в заказ (`Order.customer`), в самом
    предложении — только note. Связь с человеком — `offer.order.customer`."""

    offer = _anonymous_offer()
    order = _accept_closed(offer, name="Erika Muster", email="erika@example.com")
    assert offer.customer_id is None and order.customer_id
    stats = dsgvo.erase_customer(order.customer)
    offer.refresh_from_db()
    assert offer.note == ""
    assert offer.order_id == order.pk and offer.status == "accepted"
    assert stats[dsgvo.OFFER_LINKED_STAT] == 1
    html = _page(offer)
    assert "Sonderanfertigung" in html and "Musterweg" not in html


def test_anonymous_declined_offer_erased_via_conversation_customer():
    """Тред анонимный при отправке, позже привязан к карточке: связь — через тред
    (тред удаляется стиранием, связь читается ДО удаления). Открытое такое предложение
    стирание держит (`test_open_unlinked_offer_blocks_erasure`), отклонённое — стирается."""
    customer = _customer()
    offer = _thread_linked_open_offer(customer)
    Offer.objects.filter(pk=offer.pk).update(status="declined")
    dsgvo.erase_customer(customer)
    offer.refresh_from_db()
    assert offer.note == "" and offer.status == "declined"
    html = _page(offer)
    assert "Sonderanfertigung" in html
    assert "Musterweg" not in html and "Erika" not in html


def test_public_expired_offer_shows_no_name_or_email_after_erasure():
    """Открытое живое предложение стирание держит; истёкшее — стирается, страница без ПДн."""
    customer = _customer()
    offer = _offer(status="open", valid_until=datetime.date(2020, 1, 1))
    dsgvo.erase_customer(customer)
    html = _page(offer)
    assert "Sonderanfertigung" in html
    for leaked in ("Erika", "erika@example.com", "Musterweg"):
        assert leaked not in html


def test_unrelated_anonymous_offer_stays():
    other = _anonymous_offer(note="Hallo Max")
    customer = _customer()
    dsgvo.erase_customer(customer)
    other.refresh_from_db()
    assert other.note == "Hallo Max"


def test_owner_mail_of_twin_customer_offer_stays():
    """Двойник с тем же адресом: письма владельцу о ЕГО предложении не трогаем."""
    customer = _customer()
    twin = _customer(name="Erika M.")
    theirs = _offer(customer=twin)
    _mail(f"offer:{theirs.pk}:accepted:owner")
    dsgvo.erase_customer(customer)
    assert not _mail_wiped(f"offer:{theirs.pk}:accepted:owner")


def test_owner_mail_and_offer_by_email_use_same_match():
    """Предложение стёрто ⇔ письма владельцу о нём стёрты — одно правило совпадения."""

    customer = _customer()
    twin = _customer(name="Erika M.")
    by_email = _offer()
    own = _offer(customer=customer)
    theirs = _offer(customer=twin)
    stranger = _offer(email="max@example.com", name="Max")
    anon = _anonymous_offer()
    order = _accept_closed(anon, name="Erika Muster", email="erika@example.com")
    linked_customer = order.customer
    rows = (by_email, own, theirs, stranger, anon)
    for offer in rows:
        _mail(f"offer:{offer.pk}:accepted:owner")
    dsgvo.erase_customer(customer)
    assert linked_customer.pk == customer.pk  # заказ нашёл карточку по адресу
    for offer in rows:
        offer.refresh_from_db()
        erased = offer.note == ""
        assert erased == _mail_wiped(f"offer:{offer.pk}:accepted:owner"), offer.pk
    assert [o.note == "" for o in rows] == [True, True, False, False, True]


def test_export_includes_offer_linked_by_order_or_email():
    """Art. 15: выгрузка показывает те же предложения, что стирает Art. 17 — без дублей."""

    customer = _customer()
    by_email = _offer()
    own = _offer(customer=customer)
    _offer(email="max@example.com", name="Max")
    anon = _anonymous_offer()
    order = _accept_closed(anon, name="Erika Muster", email="erika@example.com")
    assert order.customer_id == customer.pk  # заказ нашёл карточку по адресу
    rows = dsgvo.export_customer(customer)["data"]["orders.Offer"]
    ids = [row["id"] for row in rows]
    assert sorted(ids) == sorted(str(o.pk) for o in (by_email, own, anon))
    assert all("lines" in row for row in rows)

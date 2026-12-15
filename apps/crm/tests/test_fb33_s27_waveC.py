"""FB-33 27g (`20-dsgvo-deadlock`): причина блокера стирания по открытому предложению без FK.

План — `docs/fb33-stack27-plan-2026-12-14.md` §2 27g, ответ владельца на вопрос 5 — A: у
`orders.Offer` нет номера и страницы кабинета, поэтому причина называет дату и сумму
предложения и ведёт в переписку (если тред жив и сотруднику можно в «Nachrichten»).
Публичный `token` предложения (ссылка клиента `/angebot/<token>/`) в причине не светится.
"""

import datetime
import uuid
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from apps.crm import dsgvo, views
from apps.orders.models import Offer, OfferLine
from apps.promotions.models import Customer

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _tenant_urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _customer():
    return Customer.objects.create(name="Erika Muster", email="erika@example.com", phone="0170 1")


def _offer(valid_until=datetime.date(2030, 1, 1), conversation=None):
    offer = Offer.objects.create(
        customer_email="erika@example.com",
        customer_name="Erika Muster",
        status="open",
        valid_until=valid_until,
        conversation=conversation,
    )
    OfferLine.objects.create(offer=offer, title="Sonderanfertigung", unit_price=Decimal("45.00"))
    return offer


def _req():
    from apps.core.models import Membership

    request = RequestFactory().get("/crm/")
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    user = get_user_model().objects.create_user(
        username=f"u{uuid.uuid4().hex[:10]}", password="pw12345678"
    )
    Membership.objects.create(user=user, role=Membership.ROLE_OWNER)
    request.user = user
    return request


def test_blocker_names_offer_date_and_amount_not_token():
    customer = _customer()
    offer = _offer()
    reasons = [str(r) for r in dsgvo.erasure_blockers(customer)]
    assert len(reasons) == 1
    text = reasons[0]
    assert "45,00" in text and "EUR" in text
    # дата в сообщении — местная (`dsgvo` форматирует `timezone.localtime`); UTC расходится с 23:00 до 24:00
    assert timezone.localtime(offer.created_at).strftime("%d.%m.%Y") in text
    assert str(offer.token) not in text and str(offer.token)[:8] not in text
    assert "kein Ablaufdatum" not in text


def test_blocker_offer_date_is_local_not_utc():
    """Плавающий по времени суток тест (CI 065fbcf, 23:02 UTC): смета 14.12. 23:30 UTC — в Берлине уже 15.12."""
    customer = _customer()
    offer = _offer()
    type(offer).objects.filter(pk=offer.pk).update(
        created_at=datetime.datetime(2026, 12, 14, 23, 30, tzinfo=datetime.UTC)
    )
    (reason,) = dsgvo.erasure_blockers(customer)
    assert "15.12.2026" in str(reason) and "14.12.2026" not in str(reason)


def test_offer_without_expiry_gets_hint():
    customer = _customer()
    _offer(valid_until=None)
    (reason,) = dsgvo.erasure_blockers(customer)
    assert "kein Ablaufdatum" in str(reason)


def test_blocker_links_to_live_thread():
    from apps.inbox.services import start_conversation

    customer = _customer()
    conv = start_conversation(subject="Frage", body="Hi")
    _offer(conversation=conv)
    (reason,) = dsgvo.erasure_blockers(customer)
    assert reason.url == reverse("inbox:thread", args=[conv.pk])


def test_blocker_without_thread_has_no_link():
    customer = _customer()
    _offer()
    (reason,) = dsgvo.erasure_blockers(customer)
    assert not reason.url


def test_cli_text_is_plain_reason():
    """CLI (`dsgvo_customer --email`) собирает `str(b)` — та же причина с датой и суммой."""
    _offer()
    (reason,) = dsgvo.email_erasure_blockers("erika@example.com")
    assert "45,00" in str(reason)


def test_screen_shows_thread_link_only_with_inbox_right(monkeypatch):
    from apps.core import view_perms
    from apps.inbox.services import start_conversation

    customer = _customer()
    conv = start_conversation(subject="Frage", body="Hi")
    _offer(conversation=conv)
    url = reverse("inbox:thread", args=[conv.pk])
    body = views.customer_dsgvo(_req(), pk=customer.pk).content.decode()
    assert f'href="{url}"' in body
    monkeypatch.setattr(view_perms, "allowed_quiet", lambda *a, **k: False)
    body = views.customer_dsgvo(_req(), pk=customer.pk).content.decode()
    assert url not in body
    assert "45,00" in body

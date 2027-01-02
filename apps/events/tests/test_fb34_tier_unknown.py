"""FB-34.47.8 (деньги): витрина не продаёт билет без известного вида, если у события виды есть —
иначе цена события (часто 0) вместо цены вида, и платный билет подтверждался даром."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.events import public_views, services
from apps.events.models import Event, Ticket
from apps.events.tests.test_fb33_s21i_event_over import _book, _urlconf  # noqa: F401 — фикстура

pytestmark = pytest.mark.django_db

KINDS = [
    {"label": "Erwachsene", "price_cents": 2500, "capacity": 0},
    {"label": "Kinder", "price_cents": 0, "capacity": 0},
]


def _event(tiers=KINDS, **kw):
    return Event.objects.create(
        title="Konzert",
        starts_at=timezone.now() + timedelta(days=20),
        status=Event.STATUS_PUBLISHED,
        capacity=20,
        tiers=tiers,
        **kw,
    )


@pytest.mark.parametrize("price", [0, 1900])
@pytest.mark.parametrize("sent", [{}, {"tier": ""}, {"tier": "VIP"}, {"tier": "erwachsene"}])
def test_page_refuses_a_ticket_without_a_known_kind(price, sent, monkeypatch):
    refused = []
    real = public_views._refuse

    def refuse(request, event, message, errors=(), keep=True):
        refused.append((str(message), tuple(errors)))
        return real(request, event, message, errors, keep)

    monkeypatch.setattr(public_views, "_refuse", refuse)
    event = _event(price_cents=price)
    _book(event, {"name": "Ruth", "email": "ruth@example.com", "quantity": "2", **sent})
    assert refused == [("Die Karten haben sich geändert. Bitte wählen Sie neu.", ("tier",))]
    assert not Ticket.objects.exists()


@pytest.mark.parametrize("label", ["", "VIP"])
def test_storefront_channel_writes_nothing(label):
    with pytest.raises(services.TierUnknown):
        services.book_ticket(
            _event(), name="A", email="a@t.de", tier_label=label, channel="storefront"
        )
    assert not Ticket.objects.exists()


@pytest.mark.parametrize(
    "label,cents,status", [("Erwachsene", 2500, "pending"), ("Kinder", 0, "confirmed")]
)
def test_known_kind_is_sold_as_before(label, cents, status):
    _book(_event(), {"name": "Ruth", "email": "ruth@example.com", "tier": label})
    ticket = Ticket.objects.get()
    assert (ticket.tier_label, ticket.price_cents, ticket.status) == (label, cents, status)


@pytest.mark.parametrize("cents,status", [(1900, "pending"), (0, "confirmed")])
def test_event_without_kinds_is_sold_as_before(cents, status):
    _book(_event([], price_cents=cents), {"name": "Ruth", "email": "ruth@example.com"})
    ticket = Ticket.objects.get()
    assert (ticket.price_cents, ticket.status) == (cents, status)


def test_cabinet_may_still_write_a_ticket_without_a_kind():
    assert services.book_ticket(_event(price_cents=1900), name="A").price_cents == 1900


def _raced(monkeypatch, change):
    """Между оценкой вьюхи и блокировкой события случилось `change`."""
    real = services.book_ticket

    def late(*args, **kwargs):
        change()
        return real(*args, **kwargs)

    monkeypatch.setattr(public_views.services, "book_ticket", late)


def test_price_set_while_the_guest_pays_nothing_is_not_confirmed(monkeypatch):
    event = _event([], price_cents=0)
    _raced(monkeypatch, lambda: Event.objects.filter(pk=event.pk).update(price_cents=2500))
    _book(event, {"name": "Ruth", "email": "ruth@example.com"})
    ticket = Ticket.objects.get()
    assert (ticket.status, ticket.payable_cents) == ("pending", 2500)


def test_gift_card_spent_by_another_order_does_not_confirm_the_rest(monkeypatch):
    from apps.loyalty.models import Voucher

    card = Voucher.objects.create(code="GS-50", label="50 €", balance_cents=5000, max_uses=0)
    event = _event([], price_cents=5000)
    _raced(monkeypatch, lambda: Voucher.objects.filter(pk=card.pk).update(balance_cents=100))
    _book(event, {"name": "Ruth", "email": "ruth@example.com", "voucher_code": "GS-50"})
    ticket = Ticket.objects.get()
    assert (ticket.status, ticket.payable_cents) == ("pending", 4900)

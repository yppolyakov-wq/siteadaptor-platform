"""FB-34.70.21: несколько видов билета в одном заказе — одна сумма во всех местах."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.core import deal_lines, vat
from apps.events import installments, listing, services, ticket_lines
from apps.events.models import Event, Ticket

pytestmark = pytest.mark.django_db
TIERS = [
    {"label": "Erwachsene", "price_cents": 1800, "capacity": 5},
    {"label": "Ermäßigt", "price_cents": 1200, "capacity": 2},
    {"label": "Kinder", "price_cents": 0},
]
FAMILY = [("Erwachsene", 2), ("Ermäßigt", 1)]
TOTAL = 4800


def _event(**kw):
    start = timezone.now() + timedelta(days=30)
    kw = {"title": "Duo", "starts_at": start, "tiers": TIERS, "capacity": 20, **kw}
    return Event.objects.create(status=Event.STATUS_PUBLISHED, price_cents=2500, **kw)


def _book(event, kinds=FAMILY, **kw):
    kw = {"name": "Henrike", "email": "henrike@example.com", **kw}
    return services.book_ticket(event, tiers=kinds, **kw)


# ── сумма и её читатели ──


def test_family_ticket_keeps_every_kind_with_its_price():
    ticket = Ticket.objects.get(pk=_book(_event()).pk)
    assert ticket.total_cents == ticket.payable_cents == TOTAL
    assert ticket.quantity == 3 and ticket.tier_label == "2× Erwachsene + 1× Ermäßigt"
    assert ticket_lines.rows(ticket) == [
        {"label": "Erwachsene", "price_cents": 1800, "quantity": 2},
        {"label": "Ermäßigt", "price_cents": 1200, "quantity": 1},
    ]


def test_all_readers_of_the_amount_agree():
    from apps.finance import services as finance

    ticket = _book(_event(), extras=[{"label": "Programmheft", "price_cents": 300}])
    expected = Decimal(TOTAL + 300) / 100
    assert vat.deal_vat("ticket", ticket)["gross"] == expected
    lines = deal_lines.deal_lines("ticket", ticket)
    assert sum(r["total"] for r in lines) == expected
    assert [(r["label"], r["qty"]) for r in lines][:2] == [("Erwachsene", 2), ("Ermäßigt", 1)]
    invoice = finance.invoice_from_ticket(ticket)
    assert invoice.gross == expected
    words = " ".join(str(line) for line in invoice.lines)
    assert "Duo · Erwachsene" in words and "Duo · Ermäßigt" in words


def test_invoice_in_cents_that_do_not_divide():
    """Ставка 7 %, по 9,99 € и 0,01 €: итог счёта равен итогу билета до цента."""
    from apps.finance import services as finance

    tiers = [{"label": "A", "price_cents": 999}, {"label": "B", "price_cents": 1}]
    event = _event(tiers=tiers, vat_rate=Decimal("7.00"))
    ticket = _book(event, [("A", 3), ("B", 1)])
    invoice = finance.invoice_from_ticket(ticket)
    assert invoice.gross == Decimal("29.98") == vat.deal_vat("ticket", ticket)["gross"]


def test_voucher_deposit_and_installments_count_from_the_whole():
    from apps.loyalty.models import Voucher

    Voucher.objects.create(code="ZEHN", label="−10 %", discount_percent=10)
    ticket = _book(_event(deposit_percent=50), voucher_code="ZEHN")
    assert ticket.discount_cents == 480 and ticket.deposit_cents == (TOTAL - 480) // 2
    event = _event(allow_installments=True, installment_count=2)
    today = timezone.localdate()
    plan = installments.build_schedule(
        event, _book(event).payable_cents, today, today + timedelta(days=60)
    )
    assert len(plan) == 2 and sum(p["amount_cents"] for p in plan) == TOTAL


# ── прежние билеты ──


@pytest.mark.parametrize("kinds", [None, [("Erwachsene", 2)]])
def test_one_kind_is_stored_as_before(kinds):
    event = _event()
    kw = {"tier_label": "Erwachsene", "quantity": 2} if kinds is None else {}
    ticket = _book(event, kinds, **kw)
    assert (ticket.lines, ticket.tier_label, ticket.price_cents, ticket.quantity) == (
        [],
        "Erwachsene",
        1800,
        2,
    )
    assert ticket.total_cents == 3600


def test_ticket_without_kinds_reads_as_before():
    ticket = services.book_ticket(_event(tiers=[]), name="A", quantity=2)
    assert ticket_lines.rows(ticket) == [{"label": "", "price_cents": 2500, "quantity": 2}]
    assert ticket.total_cents == 5000


# ── места ──


def test_places_of_a_kind_count_mixed_and_plain_tickets():
    event = _event()
    _book(event)
    _book(event, None, tier_label="Erwachsene", quantity=1)
    _book(event)
    assert event.tier_sold_map() == {"Erwachsene": 5, "Ermäßigt": 2}
    with pytest.raises(services.SoldOut) as refused:
        _book(event, [("Kinder", 1), ("Ermäßigt", 1)])
    assert refused.value.available == 0 and refused.value.label == "Ermäßigt"
    with pytest.raises(services.SoldOut):
        _book(event, None, tier_label="Erwachsene", quantity=1)
    assert Ticket.objects.count() == 3


def test_cancelled_mixed_ticket_gives_places_back():
    from apps.events.state_machine import TicketSM

    event = _event()
    TicketSM().apply(_book(event), Ticket.STATUS_CANCELLED)
    assert event.tier_sold_map() == {}


def test_house_limit_counts_all_people_of_the_order():
    with pytest.raises(services.SoldOut) as refused:
        _book(_event(capacity=2))
    assert refused.value.available == 2 and refused.value.label == ""


def test_listing_hint_equals_the_card_and_stays_one_query():
    events = [_event(title=f"E{i}") for i in range(3)]
    for event in events:
        _book(event)
        _book(event, [("Kinder", 4), ("Erwachsene", 1)])
    with CaptureQueriesContext(
        connection,
    ) as seen:
        listing.attach_seat_counts(events)
    assert len(seen) == 1
    assert events[0]._tier_sold_hint == {"Erwachsene": 3, "Ermäßigt": 1, "Kinder": 4}
    assert events[0]._seats_sold_hint == 8
    assert Event.objects.get(pk=events[0].pk).tier_sold_map() == events[0]._tier_sold_hint


# ── отказы писателя ──


@pytest.mark.parametrize(
    "kinds",
    [[], [("Erwachsene", 0)], [("Erwachsene", -1), ("Ermäßigt", 2)], [("Unbekannt", 1)]],
)
def test_nonsense_is_refused_not_guessed(kinds):
    with pytest.raises(ValueError):
        _book(_event(), kinds)
    assert not Ticket.objects.exists()


def test_same_kind_twice_is_one_line():
    ticket = _book(_event(), [("Ermäßigt", 1), ("Erwachsene", 1), ("Ermäßigt", 1)])
    assert ticket.total_cents == 4200
    assert [(r["label"], r["quantity"]) for r in ticket.lines] == [
        ("Erwachsene", 1),
        ("Ermäßigt", 2),
    ]


def test_closed_early_price_refuses_the_whole_order():
    past = (timezone.localdate() - timedelta(days=1)).isoformat()
    tiers = [{"label": "Früh", "price_cents": 900, "until": past}, *TIERS]
    with pytest.raises(services.TierClosed):
        _book(_event(tiers=tiers), [("Früh", 1), ("Kinder", 1)])


# ── перенос ──


def _series(**kw):
    first = _event(**kw)
    second = _event(title=first.title, starts_at=first.starts_at + timedelta(days=7))
    return first, second


def test_transfer_checks_every_kind(monkeypatch):
    first, second = _series()
    monkeypatch.setattr(services, "transfer_targets", lambda t: Event.objects.filter(pk=second.pk))
    ticket = _book(first)
    Event.objects.filter(pk=second.pk).update(
        tiers=[{"label": "Erwachsene", "price_cents": 2000}, {**TIERS[1], "capacity": 1}]
    )
    _book(Event.objects.get(pk=second.pk), None, tier_label="Ermäßigt", quantity=1)
    with pytest.raises(services.TransferRefused) as refused:
        services.transfer_ticket(ticket, second.pk)
    assert refused.value.reason == "full"
    Event.objects.filter(pk=second.pk).update(tiers=[TIERS[0]])
    with pytest.raises(services.TransferRefused) as refused:
        services.transfer_ticket(ticket, second.pk)
    assert refused.value.reason == "tier"
    Event.objects.filter(pk=second.pk).update(
        tiers=[{"label": "Erwachsene", "price_cents": 2000}, {**TIERS[1], "capacity": 9}]
    )
    moved = services.transfer_ticket(ticket, second.pk)
    assert moved["price_diff_cents"] == 400  # двое взрослых по +2 €
    ticket.refresh_from_db()
    assert ticket.event_id == second.pk and ticket.total_cents == TOTAL


# ── замок ──


def test_nobody_multiplies_the_ticket_price_again():
    """Сумму мест билета считает `ticket_lines`; новая формула `price_cents × quantity` у билета
    посчитала бы смешанный заказ бесплатным (`price_cents` у него 0)."""
    import re

    found = []
    for path in Path("apps").rglob("*.py"):
        if "tests" in path.parts or "migrations" in path.parts or path.name == "ticket_lines.py":
            continue
        text = path.read_text()
        for hit in re.finditer(
            r"\b(?:ticket|locked)\.price_cents\b|price_cents \* self\.quantity", text
        ):
            if path.parts[1] != "support":  # там `ticket` — обращение в поддержку
                found.append(f"{path}:{text.count(chr(10), 0, hit.start()) + 1}")
    assert not found, found


def test_same_named_kinds_cost_what_the_page_says():
    """«K» до прошедшей даты и «K» потом: продаётся второй, по его цене — и на странице, и в записи."""
    from apps.events.public_views import _kind_rows

    past = {"label": "K", "price_cents": 900, "until": "2020-01-01"}
    event = _event(tiers=[past, {"label": "K", "price_cents": 1200}, TIERS[0]])
    assert [(r["label"], r["price_cents"]) for r in _kind_rows(event)] == [
        ("K", 1200),
        ("Erwachsene", 1800),
    ]
    assert event.price_for_tier("K") == 1200
    assert _book(event, [("K", 1), ("Erwachsene", 1)]).total_cents == 3000
    assert _book(event, [("K", 2)]).total_cents == 2400


def test_event_form_refuses_two_kinds_with_one_name():
    from apps.events.forms import EventForm

    form = EventForm(data={"tiers_text": "K | 18 | 0\nK | 12 | 0"})
    assert "tiers_text" in form.errors and "K" in str(form.errors["tiers_text"])
    assert "tiers_text" not in EventForm(data={"tiers_text": "K | 18 | 0\nL | 12 | 0"}).errors


@pytest.mark.django_db(transaction=True)
def test_parallel_orders_never_oversell_a_kind():
    """Места вида считаем под блокировкой события: без неё пять покупателей взяли бы больше."""
    import threading

    from django.db import connections

    event = _event(capacity=9)
    gate, sold_out = threading.Barrier(8), []

    def buy():
        try:
            gate.wait(20)
            _book(event, [("Erwachsene", 1), ("Kinder", 1)])
        except services.SoldOut:
            sold_out.append(1)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=buy) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    fresh = Event.objects.get(pk=event.pk)
    assert fresh.tier_sold_map() == {"Erwachsene": 4, "Kinder": 4}  # пятому не хватает места в зале
    assert fresh.seats_sold == 8 and len(sold_out) == 4

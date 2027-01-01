"""FB-34.70.0 (в): цена события на портале, когда она задана только видами билета.

Снимок брал `price_cents`: при платных видах билета портал показывал событие без цены (или с
основной ценой, по которой билет не продаётся)."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.template.loader import render_to_string
from django.utils import timezone, translation

from apps.aggregator import tasks
from apps.aggregator.models import AggregatorListing
from apps.events.models import Event
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


def _listing(**kw) -> AggregatorListing:
    TenantFactory(schema_name="public", slug="kurse", name="Kurse")
    event = Event.objects.create(
        title="Töpferkurs",
        starts_at=timezone.now() + timedelta(days=5),
        status=Event.STATUS_PUBLISHED,
        **kw,
    )
    assert tasks.sync_event_listing("public", str(event.id)) == "upserted"
    return AggregatorListing.objects.get(listing_kind=AggregatorListing.KIND_EVENT)


def _tier(label, cents, **kw):
    return {"label": label, "price_cents": cents, **kw}


def _card(listing) -> str:
    with translation.override("de"):
        return " ".join(render_to_string("aggregator/_cards.html", {"items": [listing]}).split())


def test_plain_price_stays_exact():
    row = _listing(price_cents=1800)
    assert (row.new_price, row.price_is_from) == (Decimal("18.00"), False)


def test_one_ticket_kind_gives_exact_price():
    row = _listing(price_cents=0, tiers=[_tier("Ticket", 2400)])
    assert (row.new_price, row.price_is_from) == (Decimal("24.00"), False)


def test_different_kinds_give_from_price():
    """PAngV: меньшая из разных цен — только со словом «ab»."""
    row = _listing(price_cents=0, tiers=[_tier("Kind", 900), _tier("Erwachsen", 2400)])
    assert (row.new_price, row.price_is_from) == (Decimal("9.00"), True)
    assert row.price_condition_label == ""  # не условие скидки — бейджа нет


def test_kinds_beat_the_main_price():
    row = _listing(price_cents=500, tiers=[_tier("Ticket", 2400)])
    assert row.new_price == Decimal("24.00")


def test_closed_early_price_is_not_advertised():
    row = _listing(tiers=[_tier("Früh", 900, until="2020-01-01"), _tier("Normal", 2400)])
    assert (row.new_price, row.price_is_from) == (Decimal("24.00"), False)


def test_free_event_has_no_price():
    assert _listing(price_cents=0, tiers=[_tier("Frei", 0)]).new_price is None


def test_price_from_marker_goes_away_with_the_kinds():
    row = _listing(tiers=[_tier("Kind", 900), _tier("Erwachsen", 2400)])
    Event.objects.update(tiers=[_tier("Ticket", 2400)])
    tasks.sync_event_listing("public", row.source_ref)
    row.refresh_from_db()
    assert (row.new_price, row.price_is_from) == (Decimal("24.00"), False)


def test_portal_card_says_ab():
    row = _listing(tiers=[_tier("Kind", 900), _tier("Erwachsen", 2400)])
    assert "ab 9" in _card(row)


def test_bot_says_ab():
    from apps.aggregator import portal_bot

    row = _listing(tiers=[_tier("Kind", 900), _tier("Erwachsen", 2400)])
    with translation.override("de"):
        assert portal_bot._price(row) == "ab 9,00 €"

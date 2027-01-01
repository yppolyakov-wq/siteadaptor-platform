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


def test_free_kind_does_not_hide_the_paid_one():
    """«Kind 0 €, Erwachsen 25 €»: цена не пропадает, «kostenlos» в тексте законно."""
    from apps.aggregator import moderation

    row = _listing(price_cents=2500, tiers=[_tier("Kind", 0), _tier("Erwachsen", 2500)])
    assert (row.new_price, row.price_is_from) == (Decimal("25.00"), True)
    assert moderation.input_from_listing(row).price_condition


def test_sold_out_kind_is_not_a_bait():
    from apps.events.services import book_ticket

    TenantFactory(schema_name="public", slug="kurse", name="Kurse")
    event = Event.objects.create(
        title="Kurs",
        starts_at=timezone.now() + timedelta(days=5),
        status=Event.STATUS_PUBLISHED,
        tiers=[_tier("Früh", 900, capacity=1), _tier("Normal", 2400)],
    )
    book_ticket(event, name="Ada", email="ada@test.de", quantity=1, tier_label="Früh")
    tasks.sync_event_listing("public", str(event.id))
    row = AggregatorListing.objects.get(listing_kind=AggregatorListing.KIND_EVENT)
    assert (row.new_price, row.price_is_from) == (Decimal("24.00"), False)


def test_group_price_covers_all_future_dates():
    import uuid

    TenantFactory(schema_name="public", slug="kurse", name="Kurse")
    series = uuid.uuid4()
    for days, cents in ((5, 5000), (12, 1000), (19, 5000)):
        Event.objects.create(
            title="Kurs",
            starts_at=timezone.now() + timedelta(days=days),
            status=Event.STATUS_PUBLISHED,
            series_id=series,
            price_cents=cents,
            capacity=5,
        )
    tasks.sync_event_group_listing("public", f"series:{series}")
    row = AggregatorListing.objects.get(listing_kind=AggregatorListing.KIND_EVENT)
    assert (row.new_price, row.price_is_from, row.availability) == (Decimal("10.00"), True, "")


def test_from_price_is_not_a_deal_condition_for_moderation():
    from apps.aggregator import ai_moderation, moderation
    from apps.core import text_check

    row = _listing(
        description="Der Eintritt ist kostenlos! Erwachsene zahlen 24 €.",
        tiers=[_tier("Kind", 900), _tier("Erwachsen", 2400)],
    )
    given = moderation.input_from_listing(row)
    assert given.price_condition is None and given.price_from
    assert text_check._free(given) and not text_check._price_conflict(given)
    prompt = ai_moderation.build_prompt(row, marker="x")
    assert "price: from 9.00 EUR" in prompt and "price condition: no" in prompt


def test_feed_names_the_from_price(settings):
    from django.test import RequestFactory

    from apps.aggregator import open_feed

    settings.ROOT_URLCONF = "config.urls_portal"
    row = _listing(tiers=[_tier("Kind", 900), _tier("Erwachsen", 2400)])
    item = open_feed.feed_item(row, request=RequestFactory().get("/"), preview=False)
    ext = item["_siteadaptor"]
    assert (ext["price"], ext["price_from"], ext["price_condition"]) == ("9.00", True, None)

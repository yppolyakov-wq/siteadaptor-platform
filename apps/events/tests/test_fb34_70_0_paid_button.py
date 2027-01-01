"""FB-34.70.0 (а): § 312j Abs. 3 BGB — кнопка говорит об оплате, когда платить можно за что угодно.

Раньше кнопка события смотрела только на основную цену: платный вид билета, номер или допуслуга
при цене «0» оставляли «Registrieren», а заказ при этом стоил денег. Условная обязанность платить
тоже требует надписи (EuGH C-400/22). Здесь же — тот же класс у стола, услуги и номера."""

import uuid
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.utils import timezone, translation

from apps.core.models import Extra
from apps.events import public_views
from apps.events.models import Event
from apps.events.tests.test_mx6_series_categories import _get

pytestmark = pytest.mark.django_db

PAID = "Zahlungspflichtig buchen"


@pytest.fixture(autouse=True)
def _german(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    with translation.override("de"):
        yield


def _event(**kw):
    start = timezone.now() + timedelta(days=10)
    fields = {
        "title": "Abendkurs",
        "starts_at": start,
        "status": Event.STATUS_PUBLISHED,
        "capacity": 10,
        "price_cents": 0,
        **kw,
    }
    return Event.objects.create(**fields)


def _page(event) -> str:
    return public_views.veranstaltung_detail(
        _get(f"/veranstaltung/{event.pk}/"), pk=event.pk
    ).content.decode()


def test_free_event_keeps_its_button():
    assert PAID not in _page(_event())


def test_priced_event_says_so():
    assert PAID in _page(_event(price_cents=1500))


def test_paid_ticket_kind_binds():
    tiers = [{"label": "Kind", "price_cents": 0}, {"label": "Erwachsen", "price_cents": 2400}]
    assert PAID in _page(_event(tiers=tiers))


def test_only_free_or_gone_ticket_kinds_do_not_bind():
    tiers = [
        {"label": "Frei", "price_cents": 0},
        {"label": "Früh", "price_cents": 900, "until": "2020-01-01"},
    ]
    event = _event(tiers=tiers)
    assert any(t["sold_out"] for t in event.tiers_display)  # ранняя цена закрыта
    assert PAID not in _page(event)


def test_old_main_price_does_not_count_when_kinds_are_free():
    assert PAID not in _page(_event(price_cents=900, tiers=[{"label": "Frei", "price_cents": 0}]))


def test_price_section_shows_the_price_of_the_ticket_kinds():
    """Основная цена при видах билета не продаётся — страница печатает цену вида, как и портал."""
    event = _event(price_cents=500, tiers=[{"label": "Ticket", "price_cents": 2400}])
    event.details = {"price_includes": ["Material"]}
    event.save()
    body = _page(event)
    assert "24,00 €" in body and "5,00 €" not in body


def test_paid_extra_binds_and_free_extra_does_not():
    extra = Extra.objects.create(label="Leihrad", price_cents=0, scope=Extra.SCOPE_ALL)
    event = _event()
    assert PAID not in _page(event)
    extra.price_cents = 1200
    extra.save()
    assert PAID in _page(event)


def test_paid_accommodation_binds():
    from apps.stays.models import StayUnit

    start = timezone.now() + timedelta(days=30)
    event = _event(starts_at=start, ends_at=start + timedelta(days=2), offers_accommodation=True)
    event.accommodation_units.set(
        [StayUnit.objects.create(name="DZ", price_cents=7000, quantity=1, max_guests=2)]
    )
    assert PAID in _page(event)


# --- тот же класс у остальных видов брони --------------------------------------------------

EXTRA = SimpleNamespace(pk=uuid.uuid4(), label_localized="Blumen", price_cents=1500, price_eur=15)
GIFT = SimpleNamespace(pk=uuid.uuid4(), label_localized="Kerze", price_cents=0, price_eur=0)


def _render(name, **ctx):
    return render_to_string(name, ctx, request=RequestFactory().get("/"))


def _slots(**ctx):
    start = datetime(2026, 11, 2, 12, 0)
    return _render(
        "storefront/_booking_slots_box.html",
        resource=SimpleNamespace(pk=uuid.uuid4()),
        selected=(start, start + timedelta(hours=1)),
        **ctx,
    )


def _service(**ctx):
    service = SimpleNamespace(price_cents=0, pricing_mode="", name_localized="Beratung")
    return _render(
        "storefront/_buybox_service_form.html",
        sellable=SimpleNamespace(submit_url="/x/"),
        service=service,
        day=date(2026, 11, 2),
        **ctx,
    )


def _stay(**ctx):
    quote = SimpleNamespace(
        total_eur=0,
        nightly_eur=0,
        accommodation_eur=0,
        nights=1,
        von=date.today(),
        bis=date.today(),
    )
    return _render(
        "storefront/_buybox_stay_form.html",
        sellable=SimpleNamespace(submit_url="/x/"),
        quote=quote,
        rooms=1,
        **ctx,
    )


@pytest.mark.parametrize("form", [_slots, _service, _stay])
def test_paid_extra_binds_every_booking_form(form):
    assert PAID not in form(extras=[])
    assert PAID not in form(extras=[GIFT])
    assert PAID in form(extras=[GIFT, EXTRA])


def test_service_with_priced_day_or_variant_binds():
    """Услуга «0 €» с доплатой варианта или сезонной ценой: платит выбранный день."""
    assert PAID not in _service(day_price_eur=0)
    assert PAID in _service(day_price_eur=12.0)


def test_stay_rate_with_surcharge_binds():
    rate = {"total_eur": 20, "plan": SimpleNamespace(pk=1)}
    assert PAID in _stay(rate_options=[rate])


@pytest.mark.parametrize("look", ["speisekarte", "abend", "familie"])
def test_table_boxes_bind_with_paid_extra(look):
    start = datetime(2026, 11, 2, 18, 0)
    chosen = {"start": start, "end": start + timedelta(hours=2), "table": SimpleNamespace(seats=2)}
    ctx = {
        "table_mode": True,
        "party": 2,
        "party_choices": [1, 2],
        "day": start.date(),
        "selected": (start, chosen["end"]),
        "slots": [(start, chosen["end"], 1)],
        "evening": {"chosen": chosen, "times": [], "strip": [], "party": 2},
        "book_url": "/tisch/",
    }
    name = f"storefront/{look}/_tisch_box.html"
    assert PAID not in _render(name, extras=[GIFT], **ctx)
    assert PAID in _render(name, extras=[EXTRA], **ctx)

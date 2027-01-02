"""Ревью слияния 2027-01-02: повтор формы стола после отмены, сбоя кэша и отказа Stripe."""

import pytest
import stripe
from django.core.cache import cache

from apps.booking import no_show_rule, public_views
from apps.booking.models import Booking
from apps.booking.tests.test_fb34_breakfast_table import (  # noqa: F401 — _setup, food — фикстуры
    TOKEN,
    _cafe,
    _req,
    _setup,
    _start,
    _table,
    food,
)
from apps.booking.tests.test_fb34_breakfast_table import _send as _send_laid
from apps.core import submit_once

pytestmark = pytest.mark.django_db
BOTH = pytest.mark.parametrize("bundle", ["speisekarte", "fruehstueck"])


def _send(tenant, bundle, **data):
    if bundle == "fruehstueck":
        return _send_laid(tenant, **data)
    body = {
        "start": _start(9).isoformat(),
        "end": _start(11).isoformat(),
        "party_size": "2",
        "name": "Vogt",
        "email": "vogt@example.com",
        "form_token": TOKEN,
        **data,
    }
    return public_views.tisch_slots(_req("/termin/tisch/", tenant, "post", body))


def _active():
    return list(Booking.objects.exclude(status="cancelled"))


def _stripe(monkeypatch, answer):
    def checkout(*args, **kwargs):
        if isinstance(answer, Exception):
            raise answer
        return answer() if callable(answer) else answer

    monkeypatch.setattr(public_views.payments, "deposit_checkout_url", checkout)


def _gate(monkeypatch, decision):
    monkeypatch.setattr(
        public_views, "_no_show_gate", lambda *a, **kw: (decision, "gast@web.de", None)
    )


def _forced(monkeypatch):
    _gate(monkeypatch, public_views.no_show_rule_decision_deposit())


DOWN = stripe.error.APIConnectionError("x")


@BOTH
def test_cancelled_booking_is_not_thanked_for_again(food, bundle):  # noqa: F811
    tenant = _cafe(bundle)
    _table()
    _send(tenant, bundle)
    old = Booking.objects.get()
    Booking.objects.update(status="cancelled")
    response = _send(tenant, bundle)
    (fresh,) = _active()
    assert fresh.pk != old.pk and fresh.reference_code in response["Location"]
    assert fresh.reference_code in _send(tenant, bundle)["Location"]
    assert Booking.objects.count() == 2


def test_card_race_taken_back_by_stripe_is_a_new_try(food, monkeypatch):  # noqa: F811
    """Карта не погасила визит, Stripe отказал, бронь снята — код уже был отдан."""
    tenant = _cafe("speisekarte")
    _table(deposit_cents=1000)
    _gate(monkeypatch, no_show_rule.Decision("pass"))
    monkeypatch.setattr(public_views, "_redeem_pass_if_code", lambda *a: True)
    _stripe(monkeypatch, DOWN)
    _send(tenant, "speisekarte")
    assert Booking.objects.count() == 1 and not _active()
    assert _send(tenant, "speisekarte").status_code == 200
    assert Booking.objects.count() == 2 and not _active()


@BOTH
def test_cache_blip_after_booking_does_not_cost_a_second_table(food, monkeypatch, bundle):  # noqa: F811
    tenant = _cafe(bundle)
    _table(), _table()
    real, lost = cache.set, []

    def blip(key, *args, **kwargs):
        if key.startswith("tisch_once") and not lost:
            lost.append(key)
            raise ConnectionError
        return real(key, *args, **kwargs)

    monkeypatch.setattr(submit_once.cache, "set", blip)
    monkeypatch.setattr(submit_once, "PAUSE", 0)
    _send(tenant, bundle)
    (booking,) = _active()
    assert lost and booking.reference_code in _send(tenant, bundle)["Location"]


def test_changed_plate_sent_while_the_first_still_runs_is_said(food, monkeypatch):  # noqa: F811
    tenant = _cafe("fruehstueck")
    _table(), _table()
    real, ran = public_views._once, []

    def once(*args, **kwargs):
        if not ran:  # метки ещё не было, а первая отправка успела записать бронь
            ran.append(1)
            _send(tenant, "fruehstueck", t1=food["egg"].pk)
        return real(*args, **kwargs)

    monkeypatch.setattr(public_views, "_once", once)
    # «форма занята» к этому мигу уже снята, а её проверка метки прошла раньше
    monkeypatch.setattr(public_views, "_one_form_at_a_time", lambda r, e, back, go: go())
    said = _send(tenant, "fruehstueck", t1=food["waffle"].pk).said
    assert len(_active()) == 1
    assert any("nicht angekommen" in text for text in said)


@BOTH
def test_booking_that_could_not_be_taken_back_keeps_the_form(food, monkeypatch, bundle):  # noqa: F811
    tenant = _cafe(bundle)
    _table(deposit_cents=1000), _table(deposit_cents=1000)
    _forced(monkeypatch)
    _stripe(monkeypatch, DOWN)

    def broken(*args, **kwargs):
        raise RuntimeError

    monkeypatch.setattr(public_views.BookingSM, "apply", broken)
    _send(tenant, bundle)
    (booking,) = _active()
    assert booking.reference_code in _send(tenant, bundle)["Location"]
    assert len(_active()) == 1


@BOTH
def test_forced_deposit_refused_then_tried_again(food, monkeypatch, bundle):  # noqa: F811
    tenant = _cafe(bundle)
    _table(deposit_cents=1000)
    _forced(monkeypatch)
    _stripe(monkeypatch, DOWN)
    assert _send(tenant, bundle).status_code == 200 and not _active()
    _stripe(monkeypatch, "https://pay.example/x")
    assert _send(tenant, bundle)["Location"] == "https://pay.example/x"
    (booking,) = _active()
    assert booking.reference_code in _send(tenant, bundle)["Location"]


def test_laid_table_is_marked_before_stripe_answers(food, monkeypatch):  # noqa: F811
    """Воркер убит посреди Stripe: бронь уже есть, та же форма не должна взять второй стол."""
    tenant = _cafe("fruehstueck")
    _table(deposit_cents=1000)
    _forced(monkeypatch)
    marks = []

    def answer():
        marks.append(cache.get(f"tisch_laid:{tenant.schema_name}:{TOKEN}"))
        return "https://pay.example/x"

    _stripe(monkeypatch, answer)
    _send(tenant, "fruehstueck")
    assert marks[0] and marks[0][0] == Booking.objects.get().reference_code

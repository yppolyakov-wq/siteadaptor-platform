"""FB-34.70.21: выбор нескольких видов билета на странице вечера — ничего не угадываем."""

import re
from unittest import mock

import pytest

from apps.events import public_views
from apps.events.models import Ticket
from apps.events.services import book_ticket
from apps.events.tests.test_fb34_70_2_schedule import _at, _event, house  # noqa: F401
from apps.events.tests.test_fb34_70_3_pages import _evening, _main
from apps.orders.tests.test_fb34_theke_checkout import _call

pytestmark = pytest.mark.django_db
TIERS = [
    {"label": "Erwachsene", "price_cents": 1800},
    {"label": "Ermäßigt", "price_cents": 1200, "capacity": 2},
]


def _numbers(html):
    return re.findall(r'name="kind_qty"[^>]* value="(\d+)"', html)


def _post(tenant, event, kinds, numbers, **extra):
    """→ (ответ, страница вечера после отказа)."""
    post = {"name": "Henrike", "email": "h@example.com", "kind": kinds, "kind_qty": numbers}
    req, resp = _call(public_views.veranstaltung_book, tenant, post={**post, **extra}, pk=event.pk)
    kept = dict(req.session.items())

    def page():
        def view(request, pk):
            request.COOKIES["sessionid"] = "x"
            return public_views.veranstaltung_detail(request, pk=pk)

        return _main(_call(view, tenant, session=kept, pk=event.pk)[1].content.decode())

    return resp, page


def test_page_offers_a_number_for_every_kind(house):  # noqa: F811
    html = _main(_evening(house, _event("Duo", _at(3, 12), tiers=TIERS)))
    assert _numbers(html) == ["1", "0"] and '<input type="radio" name="tier"' not in html
    assert 'name="quantity"' not in html and "Zahlungspflichtig buchen" in html


def test_one_kind_left_keeps_the_plain_form(house):  # noqa: F811
    event = _event("Duo", _at(3, 12), tiers=TIERS)
    book_ticket(event, name="A", quantity=2, tier_label="Ermäßigt")
    html = _main(_evening(house, event))
    assert (
        not _numbers(html)
        and '<input type="radio" name="tier"' in html
        and 'name="quantity"' in html
    )


def test_other_designs_keep_the_plain_form(house):  # noqa: F811
    event = _event("Duo", _at(3, 12), tiers=TIERS)
    with mock.patch.object(public_views, "_schedule_config", return_value=None):
        html = _main(_evening(house, event))
    assert not _numbers(html) and '<input type="radio" name="tier"' in html


def test_family_books_one_ticket(house):  # noqa: F811
    event = _event("Duo", _at(3, 12), tiers=TIERS)
    resp, _page = _post(house, event, ["Erwachsene", "Ermäßigt"], ["2", "1"])
    ticket = Ticket.objects.get()
    assert resp.status_code == 302 and ticket.reference_code in resp["Location"]
    assert ticket.total_cents == 4800 and ticket.status == Ticket.STATUS_PENDING
    view = public_views.veranstaltung_confirmation
    html = _main(_call(view, house, code=ticket.reference_code)[1].content.decode())
    assert "2 × Erwachsene" in html and "1 × Ermäßigt" in html and "3 Personen" in html


@pytest.mark.parametrize(
    "kinds, numbers, words",
    [
        (["Erwachsene", "Ermäßigt"], ["0", "0"], "mindestens eine Karte"),
        (["Erwachsene", "Ermäßigt"], ["", ""], "mindestens eine Karte"),
        (["Erwachsene", "Ermäßigt"], ["zwei", "1"], "als Zahl"),
        (["Erwachsene", "Ermäßigt"], ["-1", "1"], "als Zahl"),
        (["Erwachsene", "Ermäßigt"], ["²", "1"], "als Zahl"),
        (["Erwachsene", "Ermäßigt"], ["51", "0"], "Höchstens 50"),
        (["Erwachsene"], ["1", "1"], "haben sich geändert"),
        (["Erwachsene", "Umsonst"], ["1", "1"], "haben sich geändert"),
        (["Erwachsene", "Ermäßigt"], ["1", "3"], "„Ermäßigt“: nur noch 2 frei"),
    ],
)
def test_unclear_choice_books_nothing(house, kinds, numbers, words):  # noqa: F811
    event = _event("Duo", _at(3, 12), tiers=TIERS)
    _resp, page = _post(house, event, kinds, numbers)
    assert not Ticket.objects.exists()
    assert words in page()


def test_refusal_keeps_the_chosen_numbers(house):  # noqa: F811
    event = _event("Duo", _at(3, 12), tiers=TIERS)
    _resp, page = _post(house, event, ["Erwachsene", "Ermäßigt"], ["3", "1"], name=" ")
    assert _numbers(page()) == ["3", "1"]


def test_free_kinds_together_are_confirmed_at_once(house):  # noqa: F811
    free = [{"label": "Kinder", "price_cents": 0}, {"label": "Begleitung", "price_cents": 0}]
    _post(house, _event("Fest", _at(3, 12), tiers=free), ["Kinder", "Begleitung"], ["1", "1"])
    assert Ticket.objects.get().status == Ticket.STATUS_CONFIRMED


def test_one_paid_kind_is_never_confirmed_for_free(house):  # noqa: F811
    tiers = [{"label": "Kinder", "price_cents": 0}, {"label": "Erwachsene", "price_cents": 900}]
    _post(house, _event("Fest", _at(3, 12), tiers=tiers), ["Kinder", "Erwachsene"], ["3", "1"])
    ticket = Ticket.objects.get()
    assert ticket.status == Ticket.STATUS_PENDING and ticket.total_cents == 900


@pytest.mark.parametrize("price", [0, 2500])
@pytest.mark.parametrize("extra", [{}, {"tier": "Quatsch"}])
def test_order_without_a_known_kind_is_refused(house, price, extra):  # noqa: F811
    """Раньше бралась цена события (часто 0): платный билет даром и мимо мест вида."""
    event = _event("Duo", _at(3, 12), price_cents=price, tiers=TIERS)
    post = {"name": "G", "quantity": "3", **extra}
    request, response = _call(public_views.veranstaltung_book, house, post=post, pk=event.pk)
    assert not Ticket.objects.exists() and response.status_code == 302
    assert "Die Karten haben sich geändert" in str(dict(request.session.items())) + " ".join(
        str(m) for m in request._messages
    )


def test_cabinet_may_still_book_without_a_kind(house):  # noqa: F811
    event = _event("Duo", _at(3, 12), price_cents=2500, tiers=TIERS)
    assert book_ticket(event, name="A", quantity=1).total_cents == 2500


def test_price_raised_meanwhile_is_not_confirmed_for_free(house):  # noqa: F811
    """Оценка вьюхи — до блокировки: «бесплатно» решает сумма самого билета."""
    event = _event("Duo", _at(3, 12), price_cents=0)
    type(event).objects.filter(pk=event.pk).update(price_cents=900)
    with mock.patch("apps.core.readiness.require_sell"):
        ticket = book_ticket(event, name="A", channel="storefront", auto_confirm=True)
    assert ticket.total_cents == 900 and ticket.status == Ticket.STATUS_PENDING


def test_last_open_kind_after_a_refusal_keeps_the_numbers(house):  # noqa: F811
    tiers = [{"label": "A", "price_cents": 900, "capacity": 1}, {"label": "B", "price_cents": 500}]
    event = _event("Duo", _at(3, 12), tiers=tiers)
    book_ticket(event, name="A", quantity=1, tier_label="A")
    rows = public_views._kind_rows(event, {"kinds": {"A": 1, "B": 3}})
    assert [(row["label"], row["number"]) for row in rows] == [("A", 0), ("B", 3)]
    assert public_views._kind_rows(event) == []


def test_letters_and_confirmation_name_the_kinds(house):  # noqa: F811
    from django.template.loader import render_to_string

    event = _event("Duo", _at(3, 12), tiers=TIERS)
    family = book_ticket(event, name="A", tiers=[(t["label"], 1) for t in TIERS[:2]])
    plain = book_ticket(event, name="B", quantity=2, tier_label=TIERS[0]["label"])
    for name in ("created", "confirmed", "owner", "reminder", "payment_reminder"):
        for ticket, named in ((family, True), (plain, False)):
            context = {"ticket": ticket, "event": event, "customer": ticket.customer}
            text = render_to_string(f"emails/ticket_{name}.txt", context)
            assert (f"2 (1× {TIERS[0]['label']}" in text) is named, name


def test_page_sum_equals_the_ticket_and_cuts_are_said(house):  # noqa: F811
    event = _event("Duo", _at(3, 12), tiers=TIERS)
    _resp, page = _post(house, event, ["Erwachsene", "Ermäßigt"], ["2", "5"])
    html = page()
    assert "Sie wollten 5, jetzt eingetragen: 2" in html  # не молча
    prices = [int(p) for p in re.findall(r'data-sp-qty data-price="(\d+)"', html)]
    total = sum(p * int(n) for p, n in zip(prices, _numbers(html), strict=True))
    _post(house, event, ["Erwachsene", "Ermäßigt"], _numbers(html))
    assert Ticket.objects.get().total_cents == total == 6000


def test_cash_desk_door_and_memo_name_the_kinds(house):  # noqa: F811
    from apps.events import memo, payments, ticket_lines

    event = _event("Duo" * 60, _at(3, 12), tiers=TIERS)
    family = book_ticket(event, name="A", tiers=[(t["label"], 1) for t in TIERS])
    name = payments._product_name(family, " (Rate 1)")
    assert len(name) <= 250 and name.endswith(" (Rate 1)") and "1× Ermäßigt" in name
    assert payments._product_name(book_ticket(event, name="B", tier_label="Erwachsene")) == (
        event.title + " ×1"
    )
    with mock.patch.object(memo, "_wrap", side_effect=lambda c, text, x, y, **kw: y) as wrap:
        builder = [f for n, f in vars(memo).items() if n.startswith(("build", "render", "event_"))][
            0
        ]
        builder(family, house)
    assert any("1 × Ermäßigt" in call.args[1] for call in wrap.call_args_list)
    long = [{"label": "x" * 100, "price_cents": 0, "quantity": 1}] * 3
    assert ticket_lines.words(long, None).count("x") == 300 and len(ticket_lines.words(long)) == 120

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

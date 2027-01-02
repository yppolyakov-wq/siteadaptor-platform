"""FB-34.70.3: страницы «Spielplan» — главная, вечер, билет, меню; прежние страницы не меняются."""

import re
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

import pytest

from apps.events import public_views
from apps.events.models import Event
from apps.events.services import book_ticket
from apps.events.tests.test_fb34_70_2_schedule import (  # noqa: F401
    NOW,
    PHOTO,
    _at,
    _event,
    house,
)
from apps.orders.tests.test_fb34_theke_checkout import _call
from apps.promotions import public_views as shop

pytestmark = pytest.mark.django_db
TIERS = [
    {"label": "Erwachsene", "price_cents": 1800},
    {"label": "Ermäßigt", "price_cents": 1200},
]
PAID = "Zahlungspflichtig buchen"


def _evening(tenant, event):
    return _call(public_views.veranstaltung_detail, tenant, pk=event.pk)[1].content.decode()


def _main(html):
    return html.split("<main", 1)[1].split("</main>")[0]


def _home(tenant):
    return _call(shop.storefront_home, tenant)[1].content.decode()


def _fields(html):
    form = html.split("<form", 1)[1].split("</form>")[0] if "<form" in html else ""
    return sorted(set(re.findall(r'name="([a-z_0-9]+)"', form)))


def test_home_prints_numbers_and_a_row_of_one_genre(house):  # noqa: F811
    _event("Duo", _at(3, 12), images=PHOTO, tiers=TIERS)
    _event("Lesung", _at(3, 10), category="Wort", price_cents=0)
    html = _main(_home(house))
    assert "In den nächsten sieben Tagen" in html
    assert 'class="sp-strong g-blau"' in html and 'class="sp-row g-grau"' in html
    assert "ab 12 €" in html and "Eintritt frei" in html
    assert html.count('class="sp-mini g-') == 1  # полоса «Musik»
    assert "?monat=2027-03" in html


def test_home_without_evenings_stays_whole(house):  # noqa: F811
    html = _main(_home(house))
    assert "Gerade steht kein Abend im Spielplan" in html and "sp-chips" not in html


@pytest.mark.parametrize("bare", [True, False])
def test_evening_page_with_and_without_details(house, bare):  # noqa: F811
    extra = (
        {}
        if bare
        else {
            "images": PHOTO,
            "program": ["19:00 — Einlass: Kasse öffnet"],
            "details": {"hosts": [{"name": "Piet", "role": "Gitarre"}], "promise": "Nebel"},
            "capacity": 40,
            "tiers": TIERS,
        }
    )
    event = _event("Duo", _at(3, 12), **({"category": ""} if bare else {}), **extra)
    html = _main(_evening(house, event))
    assert PAID in html and 'id="buchen"' in html
    assert ("Auf der Bühne" in html) is not bare
    assert ("So läuft der Abend" in html) is not bare
    assert ("Noch 40 von 40" in html) is not bare
    assert html.count("<h1") == 1


def test_form_posts_the_same_fields_as_before(house):  # noqa: F811
    """Один путь брони: имена полей совпадают с общей страницей."""
    event = _event("Duo", _at(3, 12), tiers=TIERS, capacity=9)
    mine = _fields(_main(_evening(house, event)))
    with mock.patch.object(public_views, "_schedule_config", return_value=None):
        common = _fields(_main(_evening(house, event)))
    assert mine == common and {"name", "email", "quantity", "tier"} <= set(mine)


def test_sold_out_and_past_evenings(house):  # noqa: F811
    event = _event("Duo", _at(3, 12), capacity=1)
    book_ticket(event, name="A", email="a@example.com", quantity=1, auto_confirm=True)
    html = _main(_evening(house, event))
    assert "Warteliste" in html and PAID not in html and "sp-sum" not in html.split("<script")[0]
    past = _event("gestern", _at(3, 8))
    html = _main(_evening(house, past))
    assert PAID not in html and "sp-prices" not in html


def test_prices_for_the_sum_come_from_the_server(house):  # noqa: F811
    event = _event("Duo", _at(3, 12), tiers=TIERS, capacity=3)
    html = _evening(house, event)
    data = html.split('id="sp-prices" type="application/json">', 1)[1].split("</script>")[0]
    assert '"max": 3' in data and '"Erwachsene": 1800' in data.encode().decode("unicode_escape")


def test_ticket_page_shows_code_and_state(house):  # noqa: F811
    event = _event("Duo", _at(3, 12), images=PHOTO)
    ticket = book_ticket(event, name="A", email="a@example.com", quantity=3, auto_confirm=True)

    def page():
        view = public_views.veranstaltung_confirmation
        return _main(_call(view, house, code=ticket.reference_code)[1].content.decode())

    html = page()
    assert "Bis Freitag!" in html and "3 Personen" in html and ticket.reference_code in html
    assert "Ein Code für alle" in html and html.count("<h1") == 1
    type(ticket).objects.filter(pk=ticket.pk).update(status="pending")
    html = page()
    assert "Ihre Anfrage ist da" in html and "Ein Code für alle" not in html
    type(ticket).objects.filter(pk=ticket.pk).update(status="cancelled")
    html = page()
    assert "Diese Buchung ist storniert" in html and "ticket-qr" not in html
    assert "Ein Code für alle" not in html
    type(ticket).objects.filter(pk=ticket.pk).update(status="confirmed")
    later = datetime(2027, 4, 1, 12, 0, tzinfo=ZoneInfo("Europe/Berlin"))
    with mock.patch("django.utils.timezone.now", return_value=later):
        assert "Bis Freitag" not in page()


def test_menu_lists_the_next_evenings(house):  # noqa: F811
    type(house).objects.filter(pk=house.pk).update(
        site_config={
            **house.site_config,
            "menus": {
                "top": {
                    "style": "panel",
                    "items": [{"label": "Spielplan", "type": "archetype", "target": "events"}],
                }
            },
        }
    )
    house.refresh_from_db()
    for day in range(10, 20):
        _event(f"Abend {day}", _at(3, day))
    html = _home(house)
    menu = html.split('class="sp-menu"', 1)[1].split("</ul>")[0]
    assert menu.count("<li") == 6 and "Abend 10" in menu


def test_other_designs_keep_their_pages(house):  # noqa: F811
    from apps.tenants import sitetemplates

    sitetemplates.apply_bundle(house, "fokus_programm")
    house.refresh_from_db()
    event = _event("Duo", _at(3, 12))
    assert "sp-page" not in _evening(house, event)
    index = _call(public_views.veranstaltung_index, house)[1].content.decode()
    assert "sp-page" not in index and "sp-strong" not in _home(house)
    assert Event.objects.filter(starts_at__gt=NOW).exists()

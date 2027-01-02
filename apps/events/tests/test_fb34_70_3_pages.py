"""FB-34.70.3: страницы «Spielplan» — главная, вечер, билет, меню; прежние страницы не меняются."""

import re
from datetime import datetime
from unittest import mock
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pytest
from django.http import QueryDict
from django.utils import translation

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
    # FB-34.70.21: вместо одного вида и числа — число у каждого вида
    assert set(common) - set(mine) == {"tier", "quantity"}
    assert set(mine) - set(common) == {"kind", "kind_qty"}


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


# ── находки ревью 2027-01-02 ──


def _month(tenant, **query):
    def view(request):
        request.GET = QueryDict(urlencode(query))
        request.path = "/veranstaltung/"
        return public_views.veranstaltung_index(request)

    return _call(view, tenant)[1].content.decode()


def test_search_in_the_header_finds_evenings(house):  # noqa: F811
    _event("Duo am Kai", _at(3, 12))
    _event("Lesung", _at(3, 13))
    html = _main(_month(house, q="Kai"))
    assert "Duo am Kai" in html and "Lesung" not in html and "sp-sheet" not in html


def test_month_page_is_its_own_address_for_search_engines(house):  # noqa: F811
    _event("Duo", _at(3, 12))
    _event("Sommer", datetime(2027, 6, 5, 20, tzinfo=ZoneInfo("Europe/Berlin")))

    def canonical(**query):
        return re.search(r'rel="canonical" href="([^"]+)"', _month(house, **query)).group(1)

    assert canonical(monat="2027-06").endswith("/veranstaltung/?monat=2027-06")
    assert canonical(monat="2027-06", cat="Musik").endswith("?monat=2027-06")
    for query in ({}, {"monat": "2027-03"}, {"monat": "2027-05"}, {"monat": "Unsinn"}):
        assert canonical(**query).endswith("/veranstaltung/")  # обычный, пустой и чужой месяц


def test_evening_keeps_the_owners_blocks(house):  # noqa: F811
    """Свой блок, поставленный между разделами страницы события, виден и в этом дизайне."""
    event = _event("Duo", _at(3, 12), program=["19:00 — Einlass"])
    flow = [{"section": "program"}, {"part": "ids:abc"}]
    with mock.patch("apps.core.detail_parts.flow", return_value=flow):
        html = _main(_evening(house, event))
    assert html.count("data-ed-section=") == 1 and "So läuft der Abend" in html


def test_evening_says_the_year_and_the_last_day(house):  # noqa: F811
    event = _event("Werkwoche", _at(3, 12), ends_at=_at(3, 14))
    html = _evening(house, event)
    assert "<title>Werkwoche, 12. März 2027 — " in html
    assert 'datetime="2027-03-12T20:00:00+01:00"' in _main(html) and "bis 14. März" in _main(html)
    html = _main(_evening(house, _event("Duo", _at(3, 12), ends_at=_at(3, 12, 23))))
    assert "bis 12. März" not in html


def test_date_is_read_in_order_and_hidden_people_stay_hidden(house):  # noqa: F811
    event = _event("Duo", _at(3, 12), details={"hosts": [{"name": "Piet"}]})
    html = _main(_evening(house, event))
    assert '<span class="sr-only">Freitag, 12. März 2027, </span>' in html
    with mock.patch("apps.core.object_structure.effective_hidden", return_value={"hosts"}):
        assert "Auf der Bühne" not in _main(_evening(house, event))


def test_title_without_translation_names_its_language(house):  # noqa: F811
    _event("Duo", _at(3, 12))
    _event("Lesung", _at(3, 11), title_i18n={"en": "Reading"})
    with translation.override("en"):
        html = _main(_month(house))
    assert '<b lang="de">Duo</b>' in html and "<b>Reading</b>" in html


def test_genre_is_a_word_not_only_a_colour(house):  # noqa: F811
    _event("Duo", _at(3, 12))
    sheet = _main(_month(house)).split("<table", 1)[1].split("</table>")[0]
    assert '<span class="sp-ev-genre">Musik</span>' in sheet


def test_home_does_not_preload_a_photo_it_never_shows(house):  # noqa: F811
    config = {**house.site_config, "hero_image": "/static/x.webp"}
    type(house).objects.filter(pk=house.pk).update(site_config=config)
    house.refresh_from_db()
    assert 'rel="preload" as="image"' not in _home(house)


def test_failed_reading_is_not_called_an_empty_programme(house, caplog):  # noqa: F811
    _event("Duo", _at(3, 12))
    with mock.patch("apps.events.schedule.week", side_effect=RuntimeError("x")):
        html = _main(_home(house))
    assert "Gerade steht kein Abend" not in html and "Zum Spielplan" in html
    assert "events.schedule.week" in caplog.text


def test_evenings_do_not_vanish_with_another_first_screen(house):  # noqa: F811
    _event("Lesung", _at(3, 12), category="Wort")
    config = {**house.site_config, "hero_style": "classic"}
    type(house).objects.filter(pk=house.pk).update(site_config=config)
    house.refresh_from_db()
    assert "Lesung" in _main(_home(house))


def test_genre_without_evenings_is_said_not_ignored(house):  # noqa: F811
    _event("Duo", _at(3, 12))
    html = _main(_month(house, cat="Film"))
    assert "In diesem Monat passt kein Abend zu Ihrer Auswahl" in html and "sp-pale" in html


def test_price_stands_without_scripts(house):  # noqa: F811
    html = _main(_evening(house, _event("Duo", _at(3, 12), price_cents=1800)))
    assert "Preis pro Karte: <b>18 €</b>" in html


def test_sum_never_shows_more_tickets_than_one_order_takes(house):  # noqa: F811
    html = _evening(house, _event("Duo", _at(3, 12), capacity=120))
    assert '"max": 50' in html


def test_one_price_from_on_the_whole_page(house):  # noqa: F811
    """Раскупленный вид за 9 € не стоит в нижней панели, когда афиша пишет «ab 12 €»."""
    event = _event(
        "Duo", _at(3, 12), tiers=[{"label": "Früh", "price_cents": 900, "capacity": 1}, *TIERS]
    )
    book_ticket(event, name="A", quantity=1, tier_label="Früh")
    html = _evening(house, event)
    assert "ab 12,00 €" in html and "ab 9,00 €" not in html

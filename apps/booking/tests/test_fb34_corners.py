"""FB-34.47.3 · «Wohnzimmer»: гость бронирует выбранный уголок — его, а не похожий стол."""

import re
from datetime import timedelta
from html import unescape

import pytest
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.template.loader import render_to_string
from django.utils import timezone, translation

from apps.booking import corner_page, public_views, services
from apps.booking.models import Booking, ClosedDate, Resource
from apps.booking.tests.test_fb34_breakfast_table import TOKEN, _day, _start, _table
from apps.tenants import siteconfig, sitetemplates
from apps.tenants.tests.factories import TenantFactory
from apps.tenants.tests.test_fb34_20_layout import _req

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _setup(settings, monkeypatch):
    settings.ROOT_URLCONF = "config.urls_tenant"
    cache.clear()
    monkeypatch.setattr("apps.core.ratelimit.hit", lambda *a, **kw: False)


def _cafe(bundle="wohnzimmer"):
    tenant = TenantFactory(business_type="cafe")
    sitetemplates.apply_bundle(tenant, bundle)
    tenant.refresh_from_db()
    return tenant


def _get(tenant, **query):
    return public_views.tisch_slots(_req("/termin/tisch/", tenant, data=query))


def _html(tenant, **query):
    return unescape(_get(tenant, **query).content.decode())


def _shown(html):
    """Поля показанной формы — как их отправит браузер."""
    out = {"gesehen": re.search(r'name="gesehen" value="([^"]*)"', html)[1]}
    for name in ("gaeste", "tag", "ecke"):
        box = re.search(rf'<select name="{name}".*?</select>', html, re.S)[0]
        out[name] = re.search(r'value="([^"]*)" selected', box)[1]
    return out


def _times(html):
    return re.findall(
        r'name="zeit" value="([^"]*)" id="[^"]*" required( checked)?( disabled)?', html
    )


def _form(tenant, hour=11, **entry):
    entry.setdefault("tag", _day().isoformat())
    html = _html(tenant, **entry)
    want = _start(hour).isoformat()
    zeit = next((v for v, _c, off in _times(html) if v.startswith(want) and not off), "")
    return {**_shown(html), "zeit": zeit, "name": "Ruth", "form_token": TOKEN}


def _post(tenant, data):
    req = _req("/termin/tisch/", tenant, data=data, method="post")
    response = public_views.tisch_slots(req)
    return response, " ".join(str(m) for m in get_messages(req))


def _booked():
    return list(Booking.objects.values_list("resource__name", "party_size"))


# --- показ ---


def test_page_lists_corners_and_the_default_is_any():
    tenant = _cafe()
    sofa = _table(5, "Das Sofa", zone="Drinnen", bio="<p>Für Kinder</p>", sort_order=1)
    _table(2, "Am Fenster", zone="Hof", sort_order=2)
    html = _html(tenant)
    assert _shown(html)["ecke"] == "" and "Das Sofa" in html and "Für Kinder" in html
    assert html.index("Das Sofa") < html.index("Am Fenster") and f'href="#ecke-{sofa.pk}"' in html
    assert "keine maßstäbliche Zeichnung" in html and "Grundriss" not in html


def test_address_opens_one_corner_and_never_fills_the_contact():
    tenant = _cafe()
    sofa = _table(5, "Das Sofa")
    html = _html(tenant, ecke=str(sofa.pk), gaeste="4", name="Fremd", marketing="on")
    shown = _shown(html)
    assert shown["ecke"] == str(sofa.pk) and shown["gaeste"] == "4"
    assert 'value="Fremd"' not in html and not re.search(r'name="marketing"[^>]*checked', html)


@pytest.mark.parametrize(
    "junk", ["x", "0", "00000000-0000-0000-0000-000000000000", "a\x00b", "weg"]
)
def test_unknown_corner_is_said_and_no_table_is_picked(junk):
    tenant = _cafe()
    _table(4, "Das Sofa")
    html = _html(tenant, ecke=junk, gaeste="abc", tag="2027-99-99", slot="nie")
    assert "nicht mehr online buchbar" in html and _shown(html)["ecke"] == "weg"
    assert not _times(html)


def test_company_that_does_not_fit_hears_why_and_what_would():
    tenant = _cafe()
    small = _table(4, "Am Fenster")
    _table(12, "Der große Tisch")
    html = _html(tenant, ecke=str(small.pk), gaeste="8")
    assert "„Am Fenster“ hat 4 Plätze, Sie sind 8." in html and not _times(html)
    offer = re.findall(r'value="ecke:[^"]*" class="wz-chip">([^<]*)', html)
    assert offer == ["Der große Tisch"]


def test_too_many_guests_are_said_not_cut_silently():
    tenant = _cafe()
    _table(14, "Die Terrasse")
    html = _html(tenant, gaeste="14")
    assert _shown(html)["gaeste"] == "14"  # прежнего потолка 12 нет
    assert "bis 14 Personen" in _html(tenant, gaeste="30")


def test_season_closed_corner_stays_visible_without_a_button():
    tenant = _cafe()
    _table(4, "Das Sofa")
    _table(20, "Der Garten", bookable_online=False, bio="<p>Offen ab 1. April</p>")
    _table(3, "Lager", bookable_online=False)
    html = _html(tenant)
    assert "Der Garten" in html and "Zurzeit nicht online buchbar" in html and "Lager" not in html
    assert html.count("Diese Ecke reservieren") == 1
    assert "Der Garten" not in re.search(r'<select name="ecke".*?</select>', html, re.S)[0]


def test_corner_without_a_free_day_says_so():
    tenant = _cafe()
    sofa = _table(4, "Das Sofa")
    _table(4, "Die Nische")
    for n in range(0, 62):
        ClosedDate.objects.create(resource=sofa, date=timezone.localdate() + timedelta(days=n))
    html = _html(tenant)
    assert "In den nächsten Wochen online nicht frei" in html
    assert html.count("Diese Ecke reservieren") == 1


def test_own_word_of_the_owner_keeps_its_language(settings):
    _table(4, "Das Sofa", zone="Stübchen")
    _table(4, "Die Bank", zone="Draußen")
    own, usual = (corner_page.area(Resource.objects.get(zone=z)) for z in ("Stübchen", "Draußen"))
    assert own["name"] == "Stübchen" and usual["lang"] == ""
    with translation.override("en"):
        own, usual = (
            corner_page.area(Resource.objects.get(zone=z)) for z in ("Stübchen", "Draußen")
        )
    assert own["lang"] == "de" and usual["lang"] == ""


def test_numbers_give_way_to_numbers_in_names():
    tenant = _cafe()
    _table(4, "Tisch 4")
    assert 'class="wz-n"' not in _html(tenant)


def test_more_tables_cost_no_more_queries():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    tenant = _cafe()
    counts = []
    for n in range(9):
        _table(4, f"Ecke {'abcdefghi'[n]}", bio="<p>x</p>", sort_order=n)
        if n in (2, 8):
            _get(tenant)
            with CaptureQueriesContext(
                connection,
            ) as seen:
                _get(tenant)
            counts.append(len(seen))
    assert counts[0] == counts[1], counts


# --- бронь ---


def test_the_chosen_corner_is_booked_even_when_a_smaller_one_is_free():
    tenant = _cafe()
    _table(2, "Am Fenster")
    sofa = _table(5, "Das Sofa")
    response, _said = _post(tenant, _form(tenant, ecke=str(sofa.pk)))
    assert response.status_code == 302 and _booked() == [("Das Sofa", 2)]


def test_any_corner_takes_the_smallest_as_before():
    tenant = _cafe()
    _table(5, "Das Sofa")
    _table(2, "Am Fenster")
    _post(tenant, _form(tenant))
    assert _booked() == [("Am Fenster", 2)]


@pytest.mark.parametrize("bundle", ["speisekarte", "fruehstueck", "fokus_cafe"])
def test_design_changed_while_typing_still_books_that_corner_or_none(bundle):
    tenant = _cafe()
    _table(2, "Am Fenster")
    sofa = _table(5, "Das Sofa")
    data = _form(tenant, ecke=str(sofa.pk))
    if bundle in {b["key"] for b in sitetemplates.BUNDLES}:
        sitetemplates.apply_bundle(tenant, bundle)
    else:
        tenant.site_config = siteconfig.normalize({})
        tenant.save()
    _post(tenant, data)
    assert _booked() == [("Das Sofa", 2)]


def test_taken_corner_is_refused_and_a_second_try_takes_no_other():
    tenant = _cafe()
    _table(2, "Am Fenster")
    sofa = _table(5, "Das Sofa")
    data = _form(tenant, ecke=str(sofa.pk))
    services.book(sofa, start=_start(11), end=_start(13), name="Erste", party_size=2)
    response, said = _post(tenant, {**data, "phone": "0421 1", "wunsch": "hund", "note": "Ofen"})
    html = unescape(response.content.decode())
    assert response.status_code == 200 and said and len(_booked()) == 1
    assert _shown(html)["ecke"] == str(sofa.pk)
    for kept in ('value="Ruth"', 'value="0421 1"', ">Ofen<"):
        assert kept in html
    assert re.search(r'value="hund"[^>]*checked', html)
    assert "Am Fenster" in re.search(r'class="wz-others".*?</div>', html, re.S)[0]
    _post(tenant, {**data, **_shown(html)})
    assert len(_booked()) == 1


def test_corner_switched_off_meanwhile_refuses_twice():
    tenant = _cafe()
    _table(2, "Am Fenster")
    sofa = _table(5, "Das Sofa")
    data = _form(tenant, ecke=str(sofa.pk))
    Resource.objects.filter(pk=sofa.pk).update(bookable_online=False)
    response, said = _post(tenant, data)
    assert "nicht mehr online buchbar" in said and _booked() == []
    again = {**data, **_shown(unescape(response.content.decode()))}
    assert again["ecke"] == "weg"
    _post(tenant, again)
    assert _booked() == []


@pytest.mark.parametrize(
    "change", [{"gaeste": "4"}, {"ecke": ""}, {"tag": "2030-01-01"}, {"gesehen": ""}]
)
def test_choice_changed_after_the_times_were_shown_is_not_booked(change):
    """Без скрипта список сменили и сразу нажали «Reservieren»: показаны времена прежнего выбора."""
    tenant = _cafe()
    sofa = _table(5, "Das Sofa")
    response, said = _post(tenant, {**_form(tenant, ecke=str(sofa.pk)), **change})
    assert "hat sich geändert" in said and _booked() == [] and response.status_code == 200


@pytest.mark.parametrize("zeit", ["", "x", "a|b|c|d", "|||", "2027-01-01T10:00"])
def test_no_or_broken_time_never_books_and_never_breaks(zeit):
    tenant = _cafe()
    _table(4, "Das Sofa")
    response, said = _post(tenant, {**_form(tenant), "zeit": zeit})
    assert response.status_code == 200 and said and _booked() == []


def test_deposit_is_the_one_shown():
    tenant = _cafe()
    sofa = _table(5, "Das Sofa", deposit_cents=500)
    type(tenant).objects.filter(pk=tenant.pk).update(stripe_connect_id="")
    data = _form(tenant, ecke=str(sofa.pk))
    assert data["zeit"].split("|")[2] == "500"
    Resource.objects.filter(pk=sofa.pk).update(deposit_cents=900)
    _response, said = _post(tenant, data)
    assert "Anzahlung" in said and _booked() == []


def test_back_button_and_another_corner_do_not_take_a_second_table():
    tenant = _cafe()
    nook = _table(4, "Die Nische")
    sofa = _table(5, "Das Sofa")
    first = _form(tenant, ecke=str(sofa.pk))
    other = _form(tenant, ecke=str(nook.pk))
    _post(tenant, first)
    _response, said = _post(tenant, other)
    assert "Änderung ist nicht angekommen" in said and _booked() == [("Das Sofa", 2)]
    response, _said = _post(tenant, {**first, "setze": "", "name": ""})
    assert "Diese Reservierung haben Sie schon abgeschickt." in unescape(response.content.decode())
    Booking.objects.update(status="cancelled")
    _post(tenant, other)
    assert ("Die Nische", 2) in _booked()


def test_table_deleted_in_the_same_second_is_a_refusal_not_a_crash(monkeypatch):
    tenant = _cafe()
    sofa = _table(5, "Das Sofa")
    data = _form(tenant, ecke=str(sofa.pk))

    def gone(*args, **kwargs):
        raise Resource.DoesNotExist

    monkeypatch.setattr(services, "book", gone)
    response, said = _post(tenant, data)
    assert response.status_code == 200 and said


def test_set_button_changes_the_corner_and_keeps_what_was_typed():
    tenant = _cafe()
    nook = _table(4, "Die Nische")
    _table(5, "Das Sofa")
    data = {**_form(tenant), "setze": f"ecke:{nook.pk}", "email": "r@beispiel.de"}
    html = unescape(_post(tenant, data)[0].content.decode())
    assert _shown(html)["ecke"] == str(nook.pk) and 'value="r@beispiel.de"' in html
    assert _booked() == []


def test_box_answer_is_only_the_choice():
    tenant = _cafe()
    _table(4, "Das Sofa")
    html = _post(tenant, {**_form(tenant), "setze": "", "box": "1"})[0].content.decode()
    assert 'name="gesehen"' in html and 'name="name"' not in html and "<html" not in html


def test_other_designs_do_not_read_the_corner_from_the_address():
    tenant = _cafe("speisekarte")
    sofa = _table(5, "Das Sofa")
    assert "wz-" not in _html(tenant, ecke=str(sofa.pk))


def test_button_names_the_payment_when_a_time_costs(monkeypatch):
    html = render_to_string("storefront/wohnzimmer/_kontakt.html", {"wz_pays": True})
    assert ">Zahlungspflichtig buchen</button>" in html


# --- главная, «Heute», карта, вечера, меню ---


def _home(tenant):
    from apps.promotions import public_views as home_views

    return unescape(home_views.storefront_home(_req("/", tenant)).content.decode())


def _today(tenant):
    response = public_views.tisch_heute(_req("/termin/tisch/heute/", tenant))
    return unescape(response.content.decode())


def _event(title="Plattenabend", days=3, **fields):
    from apps.events.models import Event

    return Event.objects.create(
        title=title,
        status=Event.STATUS_PUBLISHED,
        starts_at=timezone.now() + timedelta(days=days),
        **fields,
    )


def test_home_asks_where_to_sit_and_lists_the_corners():
    tenant = _cafe()
    sofa = _table(5, "Das Sofa", zone="Drinnen", bio="<p>Für Kinder.</p><p>Zweite Zeile</p>")
    html = _home(tenant)
    assert "Wo möchten Sie sitzen?" in html and "Für Kinder." in html
    assert "Zweite Zeile" not in html
    assert f"?ecke={sofa.pk}#reservieren" in html and "data-wz-heute=" in html


def test_home_without_online_tables_stays_as_it_was():
    html = _home(_cafe())
    assert "Wo möchten Sie sitzen?" not in html and "data-wz-heute=" not in html


def test_home_and_menu_cost_the_same_with_more_tables():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    tenant = _cafe()
    counts = []
    for n in range(9):
        _table(4, f"Ecke {'abcdefghi'[n]}", bio="<p>x</p>", sort_order=n)
        if n in (2, 8):
            _home(tenant)
            with CaptureQueriesContext(connection) as seen:
                _home(tenant)
            counts.append(len(seen))
    assert counts[0] == counts[1], counts


def test_free_entry_is_not_claimed_for_ticket_kinds():
    html = render_to_string(
        "storefront/wohnzimmer/_eintritt.html",
        {"e": {"has_tiers": True, "price_cents": 0, "from_price_eur": 6}},
    )
    assert "frei" not in html and "ab 6,00 €" in html
    assert "Eintritt frei" in render_to_string("storefront/wohnzimmer/_eintritt.html", {"e": {}})


def test_today_says_closed_full_and_holidays_differently(monkeypatch):
    from apps.tenants import openinghours
    from apps.tenants.models import Tenant

    tenant = _cafe()
    table = _table(4, "Das Sofa")
    tomorrow = openinghours.weekday_abbr((timezone.localdate().weekday() + 1) % 7)
    say = {"open": False, "until": None, "next": (tomorrow, "09:00")}
    monkeypatch.setattr(Tenant, "open_status", lambda self: say)
    monkeypatch.setattr("apps.booking.availability.free_slots_many", lambda t, d: {d: {}})
    assert f"wieder offen: {tomorrow}, 09:00" in _today(
        tenant
    ) and "nichts mehr frei" not in _today(tenant)
    say.update(open=True, until="20:00", next=None)
    assert "Offen bis 20:00 Uhr." in _today(tenant) and "nichts mehr frei" in _today(tenant)
    say.update(open=False, until=None, holiday=True, holiday_until=timezone.localdate())
    assert "Betriebsferien bis" in _today(tenant) and "nichts mehr frei" not in _today(tenant)
    monkeypatch.setattr("apps.core.readiness.sell_allowed", lambda *a: False)
    assert not _today(tenant).strip()
    assert table.pk


def test_today_counts_corners_by_hour_without_joined_tables(monkeypatch):
    tenant = _cafe()
    one, two = _table(4, "Das Sofa"), _table(4, "Die Nische")
    both = _table(8, "Zusammen")
    both.parts.set([one, two])
    start = _start(11)
    slots = {t.pk: [(start, start + timedelta(hours=2))] for t in (one, two, both)}

    def free(tables, day):
        return {day: {t.pk: slots[t.pk] for t in tables}}

    monkeypatch.setattr("apps.booking.availability.free_slots_many", free)
    html = _today(tenant)
    assert "2 frei" in html and "3 frei" not in html


def test_menu_card_is_one_sheet_with_allergens_in_words():
    from apps.catalog.models import Category, Product
    from apps.promotions import public_views as shop

    tenant = _cafe()
    cat = Category.objects.create(name={"de": "Kuchen"}, slug="kuchen")
    for name, allergens in (("Bienenstich", ["milch"]), ("Tee", [])):
        Product.objects.create(
            name={"de": name}, category=cat, base_price=4, is_active=True, allergens=allergens
        )
    html = unescape(shop.product_list(_req("/sortiment/", tenant)).content.decode())
    assert 'class="wz-sheet"' in html and "enthält Milch" in html
    assert "Allergene: bitte im Café erfragen" in html


def test_evenings_show_the_next_one_big_and_say_when_it_is_full():
    from apps.events import public_views as events

    tenant = _cafe()
    _event("Spieleabend", 5)
    _event("Plattenabend", 3, capacity=0)
    html = unescape(events.veranstaltung_index(_req("/veranstaltungen/", tenant)).content.decode())
    assert html.index("Plattenabend") < html.index("Und danach") < html.index("Spieleabend")
    assert "Eintritt frei" in html
    _table(4, "Das Sofa")
    assert "Plattenabend" in _home(tenant)


def test_evenings_of_other_designs_stay_as_they_were():
    from apps.events import public_views as events

    _event()
    request = _req("/veranstaltungen/", _cafe("speisekarte"))
    assert "wz-" not in events.veranstaltung_index(request).content.decode()


# --- ревью диффа -------------------------------------------------------------------------


def test_last_table_gone_while_typing_keeps_what_was_typed():
    tenant = _cafe()
    sofa = _table(4, "Das Sofa")
    data = {**_form(tenant, ecke=str(sofa.pk)), "note": "Bitte ruhig"}
    Resource.objects.update(bookable_online=False)
    response, said = _post(tenant, data)
    html = unescape(response.content.decode())
    assert response.status_code == 200 and "nicht mehr online buchbar" in said + html
    assert 'value="Ruth"' in html and "Bitte ruhig" in html and not _booked()


def test_closed_till_offers_no_times(monkeypatch):
    tenant = _cafe()
    _table(4, "Das Sofa")
    monkeypatch.setattr("apps.core.readiness.sell_allowed", lambda *a: False)
    html = _html(tenant)
    assert "noch nicht möglich" in html and not _times(html)
    assert "Diese Ecke reservieren" not in html


def test_time_comes_back_after_a_corner_that_was_too_small():
    tenant = _cafe()
    small, big = _table(2, "Die Nische"), _table(8, "Der große Tisch")
    data = _form(tenant, ecke=str(small.pk))
    html = unescape(_post(tenant, {**data, "gaeste": "6", "setze": ""})[0].content.decode())
    before = re.search(r'name="vorher" value="([^"]*)"', html)[1]
    assert before == _start(11).isoformat()
    again = {**_shown(html), "vorher": before, "setze": f"ecke:{big.pk}", "name": "Ruth"}
    html = unescape(_post(tenant, again)[0].content.decode())
    assert [v for v, on, _off in _times(html) if on][0].startswith(before)


def test_enter_without_script_says_it_is_not_booked_yet():
    tenant = _cafe()
    _table(4, "Das Sofa")
    html = unescape(_post(tenant, {**_form(tenant), "setze": "enter"})[0].content.decode())
    assert "Noch nicht reserviert" in html and not _booked()


def test_another_corner_sent_while_the_first_still_runs_is_not_swallowed(monkeypatch):
    tenant = _cafe()
    one, two = _table(4, "Die Nische"), _table(4, "Das Sofa")
    first, second = _form(tenant, ecke=str(one.pk)), _form(tenant, ecke=str(two.pk))
    real, ran = public_views._once, []

    def once(*args, **kw):
        if not ran:
            ran.append(1)
            _post(tenant, first)
        return real(*args, **kw)

    monkeypatch.setattr(public_views, "_once", once)
    _response, said = _post(tenant, second)
    assert _booked() == [("Die Nische", 2)] and said


def test_broken_cache_after_booking_does_not_break_the_answer(monkeypatch):
    tenant = _cafe()
    _table(4, "Das Sofa")
    data, real = _form(tenant), cache.set

    def broken(key, *args, **kw):
        if key.startswith("tisch_laid:"):
            raise ConnectionError
        return real(key, *args, **kw)

    monkeypatch.setattr(public_views.cache, "set", broken)
    response, _said = _post(tenant, data)
    assert response.status_code == 302 and len(_booked()) == 1


def test_too_many_tries_keep_the_contact(monkeypatch):
    tenant = _cafe()
    _table(4, "Das Sofa")
    data = _form(tenant)
    monkeypatch.setattr(
        "apps.core.ratelimit.hit", lambda scope, *a, **kw: scope == "tisch_abgeschickt"
    )
    response, said = _post(tenant, data)
    assert response.status_code == 429 and "Zu viele Versuche" in said
    assert 'value="Ruth"' in response.content.decode() and not _booked()


def test_today_counts_only_what_the_link_can_book(monkeypatch):
    tenant = _cafe()
    group, pair = _table(8, "Der große Tisch", min_seats=6), _table(2, "Die Nische")
    start = _start(11)
    slots = {
        group.pk: [(start, start + timedelta(hours=2))],
        pair.pk: [(start + timedelta(minutes=30), start + timedelta(hours=2))],
    }
    monkeypatch.setattr(
        "apps.booking.availability.free_slots_many",
        lambda tables, day: {day: {t.pk: slots[t.pk] for t in tables}},
    )
    html = _today(tenant)
    assert "11:30" in html and "11:00" not in html and "gaeste=2" in html
    pair.delete()
    assert "gaeste=6" in _today(tenant) and "für 6 Personen" in _today(tenant)


def test_today_full_before_opening_is_said(monkeypatch):
    from apps.tenants import openinghours
    from apps.tenants.models import Tenant

    tenant = _cafe()
    _table(4, "Das Sofa")
    say = {"open": False, "until": None, "next": None}
    monkeypatch.setattr(Tenant, "open_status", lambda self: say)
    monkeypatch.setattr("apps.booking.availability.free_slots_many", lambda t, d: {d: {}})
    assert "Zurzeit geschlossen." in _today(tenant)
    say["next"] = (openinghours.weekday_abbr(timezone.localdate().weekday()), "23:59")
    assert "nichts mehr frei" in _today(tenant)


def test_area_does_not_count_joined_tables_twice():
    _cafe()
    one, two = _table(4, "Eins", zone="Saal"), _table(4, "Zwei", zone="Saal")
    both = _table(8, "AB", zone="Saal", bio="<p>x</p>")
    both.parts.set([one, two])
    rows = corner_page._shown(list(corner_page.table_rules.online_tables()))
    assert corner_page.areas(rows)[0]["seats"] == 8

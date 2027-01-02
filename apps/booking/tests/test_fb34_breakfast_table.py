"""FB-34.46.1–.46.5 · «Frühstückstisch»: стол накрывают одной формой, тарелки — пожелание, не заказ."""

import re
from datetime import datetime, time, timedelta
from decimal import Decimal

import pytest
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.template.loader import render_to_string
from django.utils import timezone

from apps.booking import availability, public_views, table_plates, table_rules
from apps.booking.models import AvailabilityRule, Booking, Resource
from apps.catalog.models import ModifierGroup, ModifierOption
from apps.catalog.tests.test_fb34_20_menu_card import _category, _dish
from apps.promotions import public_views as shop_views
from apps.tenants import siteconfig, sitetemplates
from apps.tenants.tests.factories import TenantFactory
from apps.tenants.tests.test_fb34_20_layout import _req

pytestmark = pytest.mark.django_db

TOKEN = "ab" * 16


@pytest.fixture(autouse=True)
def _setup(settings, monkeypatch):
    settings.ROOT_URLCONF = "config.urls_tenant"
    cache.clear()
    monkeypatch.setattr("apps.core.ratelimit.hit", lambda *a, **kw: False)


def _day():
    return timezone.localdate() + timedelta(days=7)


def _start(hour=10, day=None):
    return datetime.combine(day or _day(), time(hour, 0), tzinfo=timezone.get_current_timezone())


def _cafe(bundle="fruehstueck"):
    tenant = TenantFactory(business_type="cafe")
    sitetemplates.apply_bundle(tenant, bundle)
    tenant.refresh_from_db()
    return tenant


def _table(seats=4, name="Tisch", opens=(9, 15), **kw):
    table = Resource.objects.create(
        name=name, type=Resource.TYPE_TABLE, capacity=1, seats=seats, **kw
    )
    AvailabilityRule.objects.create(
        resource=table,
        weekday=_day().weekday(),
        start_time=time(opens[0], 0),
        end_time=time(opens[1], 0),
        slot_minutes=120,
    )
    return table


@pytest.fixture
def food():
    cat = _category("Teller")
    egg = _dish("Eier", cat, "12.90", course="hauptgang", allergens=["eier"])
    bread = ModifierGroup.objects.create(product=egg, name="Brot", min_select=1, max_select=1)
    opts = [
        ModifierOption.objects.create(
            group=bread, label=label, price_delta=Decimal(delta), sort_order=at
        )
        for at, (label, delta) in enumerate((("Sauerteig", "0"), ("glutenfrei", "1.00")))
    ]
    return {
        "egg": egg,
        "group": bread,
        "sour": opts[0],
        "free": opts[1],
        "waffle": _dish("Waffel", cat, "9.20", course="hauptgang"),
        "honey": _dish("Honig", cat, "2.60", course="beilage"),
    }


def _form(**data):
    day = data.pop("day", _day())
    hour = data.pop("hour", 9)
    return {
        "gaeste": "2",
        "tag": day.isoformat(),
        "slot": _start(hour, day).isoformat(),
        "platz": "1",
        "schritt": "",
        "form_token": TOKEN,
        **{k: str(v) if not isinstance(v, list) else [str(x) for x in v] for k, v in data.items()},
    }


def _step(tenant, setze="", **data):
    request = _req("/termin/tisch/", tenant, "post", {**_form(**data), "setze": setze})
    return public_views.tisch_slots(request).content.decode()


def _send(tenant, **data):
    hour = data.get("hour", 9)
    form = _form(**data)
    body = {
        "start": form["slot"],
        "end": _start(hour + 2, data.get("day")).isoformat(),
        "party_size": form["gaeste"],
        "name": "Vogt",
        "email": "vogt@example.com",
        **form,
    }
    request = _req("/termin/tisch/", tenant, "post", body)
    response = public_views.tisch_slots(request)
    response.said = [str(m) for m in get_messages(request)]
    return response


def _hidden(html, name):
    return re.findall(rf'<input type="hidden" name="{name}" value="([^"]*)"', html)


# --- времена ---------------------------------------------------------------------------


def test_slots_many_keeps_free_slots_and_shows_the_full_ones():
    one, two = _table(name="A"), _table(name="B", opens=(10, 14))
    Booking.objects.create(
        resource=one, customer=_guest(), start=_start(9), end=_start(11), status="confirmed"
    )
    both = [one, two]
    day = _day()
    every = availability.slots_many(both, day)[day]
    free = availability.free_slots_many(both, day)[day]
    assert {pk: [(s, e) for s, e, ok in rows if ok] for pk, rows in every.items()} == free
    assert [ok for _s, _e, ok in every[one.pk]] == [False, True, True]
    times = table_rules.day_times(day, both)
    assert [timezone.localtime(t["start"]).hour for t in times] == [9, 10, 11, 12, 13]
    assert [t["free"] for t in times] == [False, True, True, True, True]
    assert table_rules.day_times(day, []) == []


def _guest():
    from apps.promotions.models import Customer

    return Customer.objects.create(name="Anna", email="anna@example.com")


# --- страница --------------------------------------------------------------------------


def test_everything_rides_in_one_form(food):
    tenant = _cafe()
    _table()
    html = _step(
        tenant,
        t1=food["egg"].pk,
        o1=food["free"].pk,
        n1="Mia",
        t2=food["waffle"].pk,
        mitte=[food["honey"].pk],
        phone="0251",
        note="Hund dabei",
        wunsch=["kinderstuhl"],
    )
    assert html.count("<form") - html.count('<form method="get"') >= 1
    assert _hidden(html, "t1") == [str(food["egg"].pk)] and _hidden(html, "n1") == ["Mia"]
    assert _hidden(html, "o1") == [str(food["free"].pk)]
    assert _hidden(html, "mitte") == [str(food["honey"].pk)]
    assert _hidden(html, "phone") == ["0251"] and _hidden(html, "note") == ["Hund dabei"]
    assert _hidden(html, "wunsch") == ["kinderstuhl"]
    assert "25,70" in html  # 12,90 + 1,00 + 9,20 + 2,60
    first = re.search(r"<button[^>]*>", html[html.index('id="fr-form"') :])[0]
    assert 'name="setze" value=""' in first  # Enter обновляет, а не бронирует


def test_a_set_button_never_books(food):
    tenant = _cafe()
    _table()
    for setze in ("", "ende", "gaeste:3", f"teller:{food['egg'].pk}", "quatsch:1", "platz:x"):
        request = _req(
            "/termin/tisch/",
            tenant,
            "post",
            {**_form(), "name": "Vogt", "setze": setze, "start": _start(9).isoformat()},
        )
        assert public_views.tisch_slots(request).status_code == 200
    assert not Booking.objects.exists()


def test_plate_lands_on_the_open_seat_and_moves_on(food):
    tenant = _cafe()
    _table()
    html = _step(tenant, f"teller:{food['waffle'].pk}")
    assert _hidden(html, "t1") == [str(food["waffle"].pk)] and _hidden(html, "platz") == ["2"]
    html = _step(tenant, f"teller:{food['egg'].pk}")  # есть замены — остаёмся у тарелки
    assert _hidden(html, "platz") == ["1"] and _hidden(html, "o1") == [str(food["sour"].pk)]
    assert f'name="mod-{food["group"].pk}"' in html


def test_exchange_is_kept_by_any_button(food):
    tenant = _cafe()
    _table()
    html = _step(
        tenant,
        "platz:2",
        t1=food["egg"].pk,
        o1=food["sour"].pk,
        anders="1",
        **{f"mod-{food['group'].pk}": food["free"].pk},
    )
    assert _hidden(html, "o1") == [str(food["free"].pk)]


def test_fewer_guests_keep_the_plate_and_say_so(food):
    tenant = _cafe()
    _table()
    html = _step(tenant, "gaeste:1", t1=food["egg"].pk, t2=food["waffle"].pk, n2="Ben")
    assert "Teller 2 (Waffel) ist bei 1 Personen nicht dabei." in html
    assert _hidden(html, "t2") == [str(food["waffle"].pk)] and _hidden(html, "n2") == ["Ben"]
    assert "22,10" not in html


def test_too_many_guests_and_odd_days_are_said_aloud(food):
    tenant = _cafe()
    _table()
    assert "Für mehr als 4 Personen" in _step(tenant, gaeste="9")
    assert "Diesen Tag gibt es nicht mehr" in _step(tenant, tag="2001-01-01", slot="")
    assert "So weit im Voraus" in _step(tenant, tag="2999-01-01", slot="")
    assert "Diesen Tag gibt es nicht mehr" in _step(tenant, tag="abc", slot="")


def test_named_day_stays_visible_and_full_time_is_said(food):
    tenant = _cafe()
    table = _table()
    far = _day() + timedelta(days=1)  # столов в этот день нет, но гость его назвал
    html = _step(tenant, tag=far.isoformat(), slot="")
    assert f'value="tag:{far.isoformat()}" aria-pressed="true"' in html
    Booking.objects.create(
        resource=table, customer=_guest(), start=_start(9), end=_start(11), status="confirmed"
    )
    html = _step(tenant)
    assert "Um 09:00 Uhr ist kein Tisch mehr frei" in html
    assert re.search(r'value="slot:[^"]*T09:00[^"]*" aria-pressed="false" disabled', html)


def test_plate_is_checked_against_the_booked_day(food):
    tenant = _cafe()
    _table()
    egg = food["egg"]
    egg.sold_out_until = timezone.localdate()  # сегодня нет, а через неделю — да
    egg.save()
    assert _hidden(_step(tenant, t1=egg.pk), "t1") == [str(egg.pk)]
    egg.sold_out_until = _day()
    egg.save()
    html = _step(tenant, t1=egg.pk)
    assert not _hidden(html, "t1") and "Teller 1: „Eier“ — ausverkauft." in html


def test_address_carries_only_the_entry(food):
    tenant = _cafe()
    _table()
    query = f"?gaeste=3&tag={_day()}&teller={food['waffle'].pk}&t2={food['egg'].pk}&n1=Mia"
    response = public_views.tisch_slots(_req(f"/termin/tisch/{query}", tenant))
    html = response.content.decode()
    assert _hidden(html, "t1") == [str(food["waffle"].pk)] and _hidden(html, "gaeste") == ["3"]
    assert not _hidden(html, "t2") and not _hidden(html, "n1")
    assert response["Cache-Control"] == "private, no-store"
    assert response["X-Robots-Tag"] == "noindex"


@pytest.mark.parametrize("junk", ["\x00", "9" * 400, "²", "-1", "<b>", "1;2"])
def test_junk_never_breaks_the_page(food, junk):
    tenant = _cafe()
    _table()
    keys = ("gaeste", "tag", "slot", "platz", "t1", "o1", "n1", "anders", "form_token")
    for key in keys:
        assert "data-fr-h1" in _step(tenant, **{key: junk}), key
    for what in ("gaeste", "tag", "slot", "platz", "teller", "mitte", "leer"):
        assert "data-fr-h1" in _step(tenant, f"{what}:{junk}"), what


def test_rows_do_not_cost_queries(food, django_assert_max_num_queries):
    tenant = _cafe()
    _table()
    cat = food["egg"].category
    for n in range(12):
        _dish(f"Teller {n}", cat, course="hauptgang")
    _step(tenant)
    with django_assert_max_num_queries(45):
        _step(tenant)


# --- бронь -----------------------------------------------------------------------------


def test_booking_sends_the_plates_as_a_wish(food):
    from apps.orders.models import Order

    tenant = _cafe()
    _table()
    response = _send(
        tenant,
        t1=food["egg"].pk,
        o1=food["free"].pk,
        n1="Mia",
        mitte=[food["honey"].pk],
        wunsch=["kinderstuhl"],
        note="Hund dabei\nund müde",
    )
    assert response.status_code == 302, response.said
    booking = Booking.objects.get()
    assert booking.note.splitlines() == [
        "Kinderstuhl",
        "Frühstück: 1 Teller, 1 in die Mitte",
        "Nachricht: Hund dabei",
        "  und müde",
        "Teller 1 (Mia): Eier (glutenfrei)",
        "Teller 2: noch offen",
        "Mitte: Honig",
    ]
    assert booking.party_size == 2 and not booking.price_cents and not Order.objects.exists()


def test_booking_without_plates_keeps_the_plain_note(food):
    tenant = _cafe()
    _table()
    assert _send(tenant, note="Hund dabei").status_code == 302
    assert Booking.objects.get().note == "Hund dabei"


def test_twelve_plates_always_fit_the_note():
    class Dish:
        def __str__(self):
            return "Sehr langes Frühstück " * 9

    seats = [table_plates.Seat(n, "N" * 40, Dish()) for n in range(1, 13)]
    table = table_plates.Table(seats, [], [Dish()] * 12, [])
    note = table_plates.note_text(table, "Kinderstuhl, Geburtstag", "x" * 500)
    assert len(note) <= table_plates.NOTE_MAX and note.count("\nTeller ") == 12 and "…" in note


def test_guest_page_names_no_plates_and_no_names(food):
    tenant = _cafe()
    _table()
    _send(tenant, t1=food["egg"].pk, n1="Mia")
    code = Booking.objects.get().reference_code
    page = public_views.termin_confirmation(_req(f"/t/{code}/", tenant), code).content.decode()
    assert "Ihre Auswahl haben wir dem Café mitgegeben" in page
    assert "Mia" not in page and "Eier" not in page


def test_price_or_plate_changed_meanwhile_is_said_and_nothing_is_booked(food):
    tenant = _cafe()
    _table()
    response = _send(tenant, t1=food["egg"].pk, n1="Mia", gesehen="1290", phone="0251")
    assert response.status_code == 302
    Booking.objects.all().delete()
    cache.clear()
    food["egg"].base_price = Decimal("14.00")
    food["egg"].save()
    response = _send(tenant, t1=food["egg"].pk, n1="Mia", gesehen="1290", phone="0251")
    html = response.content.decode()
    assert any("Ein Preis hat sich" in s for s in response.said) and not Booking.objects.exists()
    assert 'value="Mia"' in html and 'value="0251"' in html and "14,00" in html
    food["egg"].is_active = False
    food["egg"].save()
    response = _send(tenant, t1=food["egg"].pk)
    assert any("gibt es nicht mehr" in s for s in response.said) and not Booking.objects.exists()


def test_refusal_keeps_everything_typed(food):
    tenant = _cafe()
    _table()
    response = _send(tenant, t1=food["egg"].pk, n1="Mia", name="", phone="0251", note="Hund")
    html = response.content.decode()
    assert response.status_code == 200 and not Booking.objects.exists()
    assert 'aria-invalid="true"' in html
    for kept in ('value="Mia"', 'value="0251"', ">Hund<", str(food["egg"].pk)):
        assert kept in html, kept


def test_sending_again_says_whether_the_change_arrived(food):
    tenant = _cafe()
    _table()
    _table(name="B")
    first = _send(tenant, t1=food["egg"].pk)
    same = _send(tenant, t1=food["egg"].pk)
    assert same["Location"] == first["Location"] and not same.said
    changed = _send(tenant, t1=food["waffle"].pk)
    assert changed["Location"] == first["Location"] and Booking.objects.count() == 1
    assert any("die Änderung ist nicht angekommen" in s for s in changed.said)
    Booking.objects.update(status="cancelled")
    assert _send(tenant, t1=food["waffle"].pk).status_code == 302
    assert Booking.objects.exclude(status="cancelled").count() == 1


def test_only_tables_with_the_deposit_the_guest_saw(food):
    tenant = _cafe()
    table = _table(deposit_cents=1000)
    response = _send(tenant, t1=food["egg"].pk, kaution="0")
    assert not Booking.objects.exists() and any("Anzahlung" in s for s in response.said)
    Resource.objects.filter(pk=table.pk).update(deposit_cents=0)
    assert _send(tenant, t1=food["egg"].pk, kaution="0").status_code == 302


def test_plates_arrive_even_if_the_design_changed(food):
    tenant = _cafe()
    _table()
    tenant.site_config = siteconfig.normalize({})
    tenant.save()
    _send(tenant, t1=food["egg"].pk)
    assert "Teller 1: Eier" in Booking.objects.get().note


def test_embedded_window_keeps_the_common_page(food):
    tenant = _cafe()
    _table()
    html = public_views.tisch_slots(_req("/termin/tisch/?embed=1", tenant)).content.decode()
    assert "fr-form" not in html


def test_limit_answers_with_words(food, monkeypatch):
    tenant = _cafe()
    _table()
    monkeypatch.setattr("apps.core.ratelimit.hit", lambda *a, **kw: True)
    response = public_views.tisch_slots(
        _req("/termin/tisch/", tenant, "post", {**_form(), "setze": ""})
    )
    assert response.status_code == 429 and "Einen Moment bitte" in response.content.decode()


def test_owner_reads_the_list_line_by_line(food):
    tenant = _cafe()
    _table()
    _send(tenant, t1=food["egg"].pk, n1="Mia & Ben")
    booking = Booking.objects.get()
    ctx = {"booking": booking, "customer": booking.customer, "resource": booking.resource}
    mail = render_to_string("emails/booking_owner.txt", ctx)
    assert "Teller 1 (Mia & Ben): Eier (Sauerteig)" in mail or "Mia & Ben): Eier" in mail
    drawer = open("templates/booking/_booking_drawer.html").read()
    assert 'whitespace-pre-line">{{ b.note }}' in drawer


# --- главная, меню, страница завтрака --------------------------------------------------


def _home(tenant, query=""):
    return shop_views.storefront_home(_req("/" + query, tenant)).content.decode()


def test_home_asks_how_many_and_shows_plates(food):
    tenant = _cafe()
    _table()
    html = _home(tenant)
    assert "Für wie viele decken wir?" in html and 'name="gaeste" value="2"' in html
    assert "Jeder bekommt seinen Teller" in html and "In die Mitte kommt" in html
    assert 'action="/termin/tisch/"' in html and "data-fr-next" in html


def test_without_online_tables_home_is_the_old_one(food):
    tenant = _cafe()
    html = _home(tenant)
    assert "data-fr-pick" not in html and "/termin/tisch/" not in html
    product = shop_views.product_detail(_req("/", tenant), pk=food["egg"].pk)
    assert "/termin/tisch/" not in product.content.decode()


def test_times_piece_answers_party_and_day(food):
    tenant = _cafe()
    _table()
    request = _req(f"/termin/tisch/heute/?gaeste=2&tag={_day()}", tenant)
    response = public_views.tisch_heute(request)
    html = response.content.decode()
    assert f'value="{_day()}"' in html and ">09:00<" in html and "bis 11:00 Uhr" in html
    assert response["Cache-Control"] == "private, no-store"
    short = public_views.tisch_heute(_req("/termin/tisch/heute/?kurz=1", tenant))
    assert short.content.decode().count("<li>") == 3


def test_breakfast_page_offers_the_table(food):
    tenant = _cafe()
    _table()

    def page(product):
        return shop_views.product_detail(_req("/", tenant), pk=product.pk).content.decode()

    assert f"/termin/tisch/?teller={food['egg'].pk}" in page(food["egg"])
    assert "?teller=" not in page(food["honey"])


def test_other_designs_stay_as_they_were(food):
    tenant = _cafe("fokus")
    _table()
    html = public_views.tisch_slots(_req("/termin/tisch/", tenant)).content.decode()
    assert "fr-form" not in html and "data-fr-" not in _home(tenant)


# --- находки ревью 2027-01-02 ------------------------------------------------------------


def _book(table, hour):
    Booking.objects.create(
        resource=table,
        customer=_guest(),
        start=_start(hour),
        end=_start(hour + 2),
        status="confirmed",
    )


def _page(tenant, query=""):
    return public_views.tisch_slots(_req("/termin/tisch/" + query, tenant)).content.decode()


def test_time_is_never_chosen_for_the_guest_after_a_refusal(food):
    """«11:00 занято» → любая кнопка: времени всё ещё нет, а не молча 9:00."""
    tenant = _cafe()
    table = _table()
    _book(table, 11)
    html = _step(tenant, "", hour=11)
    assert "Um 11:00 Uhr ist kein Tisch mehr frei" in html and _hidden(html, "slot") == [""]
    html = _step(tenant, f"teller:{food['waffle'].pk}", slot="")
    assert _hidden(html, "slot") == [""] and "Wählen Sie noch eine Uhrzeit" in html
    assert 'name="start"' not in _step(tenant, "ende", slot="")
    assert _hidden(_page(tenant), "slot") != [""]  # вход: первое свободное — видно и можно менять


def test_address_never_fills_contact_consent_or_token(food):
    tenant = _cafe()
    _table()
    html = _page(tenant, f"?form_token={TOKEN}&marketing=on&name=Evil&fr_error=Evil&schritt=ende")
    html = html.split('id="fr-form"')[1].split("</form>")[0]
    assert TOKEN not in html and "Evil" not in html
    assert _hidden(html, "schritt") == [""] and not _hidden(html, "marketing")
    assert "Evil" not in _step(tenant, "", fr_error="Evil")


@pytest.mark.parametrize("raw", ["9999-12-31T23:59:00+00:00", "0001-01-01T00:00:00+14:00"])
def test_edge_of_the_calendar_is_not_a_crash(food, raw):
    tenant = _cafe()
    _table()
    _page(tenant, "?slot=" + raw.replace("+", "%2B"))
    _home_times = _req("/termin/tisch/heute/?slot=" + raw.replace("+", "%2B"), tenant)
    assert public_views.tisch_heute(_home_times).status_code == 200
    _step(tenant, "", slot=raw)
    _send(tenant, t1=food["egg"].pk, start=raw, end=raw)
    assert not Booking.objects.exists()


def test_same_form_is_one_booking_with_plates_or_without(food):
    tenant = _cafe()
    for name in "ABC":
        _table(name=name)
    first = _send(tenant, note="Hund")
    added = _send(tenant, note="Hund", t1=food["egg"].pk)
    later = _send(tenant, hour=12)
    assert added["Location"] == later["Location"] == first["Location"]
    assert Booking.objects.count() == 1
    assert all(any("nicht angekommen" in m for m in r.said) for r in (added, later))


def test_same_plate_again_keeps_the_exchange(food):
    tenant = _cafe()
    _table()
    html = _step(tenant, f"teller:{food['egg'].pk}", t1=food["egg"].pk, o1=food["free"].pk)
    assert _hidden(html, "o1") == [str(food["free"].pk)]


def test_plate_from_its_page_never_replaces_another(food):
    tenant = _cafe()
    _table()
    egg, waffle = food["egg"].pk, food["waffle"].pk
    html = _step(tenant, f"dazu:{waffle}", t1=egg, o1=food["free"].pk)
    assert _hidden(html, "t1") == [str(egg)] and _hidden(html, "t2") == [str(waffle)]
    html = _step(tenant, f"dazu:{waffle}", t1=egg, t2=egg)
    assert _hidden(html, "t1") == _hidden(html, "t2") == [str(egg)]
    assert "Alle Teller sind schon gedeckt" in html
    food["waffle"].is_active = False
    food["waffle"].save()
    for html in (_page(tenant, f"?teller={waffle}"), _step(tenant, f"teller:{waffle}")):
        assert "Dieses Gericht gibt es nicht mehr" in html


def test_other_day_typed_is_never_dropped(food):
    tenant = _cafe()
    _table()
    other = (_day() + timedelta(days=1)).isoformat()
    assert _hidden(_step(tenant, "platz:2", tag_frei=other), "tag") == [other]
    html = _step(tenant, "tagfrei", tag_frei="")
    assert _hidden(html, "tag") == [_day().isoformat()] and "erst einen Tag" in html
    response = _send(tenant, tag_frei=other)
    assert not Booking.objects.exists() and any("anderen Tag" in s for s in response.said)


def test_every_set_button_skips_the_browser_check(food):
    """С пустым именем на последнем шаге можно вернуться к тарелкам, дню и времени."""
    tenant = _cafe()
    _table()
    for html in (_step(tenant, "ende", t1=food["egg"].pk), _step(tenant, "", t1=food["egg"].pk)):
        buttons = re.findall(r"<button[^>]*name=\"setze\"[^>]*>", html)
        assert buttons and all("formnovalidate" in b for b in buttons)


def test_plates_only_beyond_the_party_are_not_told_as_sent(food):
    tenant = _cafe()
    _table()
    assert _send(tenant, t3=food["egg"].pk).status_code == 302
    assert Booking.objects.get().note == ""


def test_exchange_survives_the_shortest_note():
    class Dish:
        def __str__(self):
            return "Sehr langes Frühstück " * 9

    class Option:
        label = "glutenfreies Brot"

    seats = [table_plates.Seat(n, "N" * 40, Dish(), [Option()]) for n in range(1, 13)]
    note = table_plates.note_text(table_plates.Table(seats, [], [], []), "Kinderstuhl", "x" * 500)
    assert len(note) <= table_plates.NOTE_MAX and note.count("(glutenfreies Brot)") == 12


def test_guest_lines_are_not_mistaken_for_ours(food):
    tenant = _cafe()
    _table()
    _send(tenant, t1=food["egg"].pk, n1="Anna): Waffel, Teller 2 (Bob", note="a\nTeller 1: NICHTS")
    lines = Booking.objects.get().note.splitlines()
    assert (
        "  Teller 1: NICHTS" in lines
        and "Teller 1 (Anna Waffel, Teller 2 Bob): Eier" in "\n".join(lines)
    )


def test_changed_deposit_is_said_as_such(food):
    """Бесплатный стол ушёл, свободен стол с предоплатой: не «занято», а «сумма изменилась»."""
    tenant = _cafe()
    _book(_table(seats=2, name="A"), 9)
    _table(seats=4, name="B", deposit_cents=1000)
    response = _send(tenant, kaution="0")
    assert any("Die Anzahlung für diese Zeit hat sich geändert" in s for s in response.said)


def test_form_keeps_its_page_when_the_design_changes(food):
    tenant = _cafe()
    _table()
    tenant.site_config = siteconfig.normalize({})
    html = _step(tenant, "platz:2", t1=food["egg"].pk, box="1")
    assert html.lstrip().startswith("<") and "data-fr-h1" in html and "<html" not in html
    response = _send(tenant, t1=food["egg"].pk, name="")
    assert "data-fr-form" in response.content.decode()


def test_party_without_a_table_is_said_as_such(food):
    tenant = _cafe()
    _table(seats=2, name="A")
    _table(seats=8, name="B", min_seats=6)
    html = _step(tenant, "", gaeste=4)
    assert "Für 4 Personen haben wir online keinen passenden Tisch" in html
    assert "kein Tisch mehr frei" not in html and "another date" not in html


def test_six_or_more_asks_for_the_number(food):
    tenant = _cafe()
    _table(seats=10)
    html = _page(tenant, "?gaeste=6%2B")
    assert "Wie viele kommen genau" in html and " open data-fr-change" in html


def test_draft_is_cleared_after_any_table_booking(food):
    tenant = _cafe()
    _table()
    _send(tenant)
    code = Booking.objects.get().reference_code
    page = public_views.termin_confirmation(_req(f"/t/{code}/", tenant), code).content.decode()
    assert 'removeItem("fr-tisch")' in page and "dem Café mitgegeben" not in page


def test_portal_channel_rides_with_every_button(food):
    tenant = _cafe()
    _table()
    assert _hidden(_step(tenant, "platz:2", ch="portal"), "ch") == ["portal"]


def test_own_table_is_not_shown_as_taken_after_booking(food):
    """«Назад» после брони: единственный стол занят им самим — так и сказано, со ссылкой."""
    tenant = _cafe()
    _table()
    _send(tenant)
    html = _step(tenant, "")
    code = Booking.objects.get().reference_code
    assert "Diese Reservierung haben Sie schon abgeschickt." in html and f"/t/{code}/" in html
    assert "kein Tisch mehr frei" not in html
    Booking.objects.update(status="cancelled")
    assert "schon abgeschickt" not in _step(tenant, "")


def test_script_keeps_what_the_second_review_found():
    """Скрипт серверные тесты не исполняют; держим места, где гость терял выбор молча (проверено в
    браузере 1440/390): время с главной, замена чужой тарелки, снятое согласие, молчащая бронь."""
    html = render_to_string("storefront/fruehstueck/_tisch_script.html")
    assert "asked.getAll(k).filter(Boolean).pop()" in html  # `slot` приходит дважды
    assert 'SENT = ["start", "end", "party_size", "gesehen", "kaution"]' in html
    assert "if (twin) twin.remove()" in html  # снятая галка рассылки остаётся снятой
    assert "mine = swaps()" in html and "!same) return" in html
    assert "wait(by, sending && !running)" in html
    assert "data-fr-new" in html


def test_half_finished_booking_is_not_called_reserved(food):
    """Заявка большой компании ещё не бронь: «schon abgeschickt», а не «reserviert»."""
    tenant = _cafe()
    _table()
    _send(tenant)
    Booking.objects.update(status="pending", is_large_party=True)
    html = _step(tenant, "")
    assert "schon abgeschickt" in html and "schon reserviert" not in html


def test_second_send_while_the_first_still_talks_to_stripe_takes_no_second_table(food, monkeypatch):
    """Гость нажал «стоп», поправил телефон и отправил снова: бронь уже есть, хотя ответа не было."""
    tenant = _cafe()
    for _n in range(2):
        _table()
    from apps.aggregator import conversions

    calls = []

    def slow(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            _send(tenant, phone="0421 999")
            raise RuntimeError("обрыв после создания брони")

    monkeypatch.setattr(conversions, "count", slow)
    with pytest.raises(RuntimeError):
        _send(tenant)
    _send(tenant, phone="0421 111")
    assert Booking.objects.count() == 1


@pytest.mark.parametrize("day", ["9999-12-31", "0001-01-01"])
def test_edge_of_the_calendar_with_a_deposit_is_a_refusal(food, day):
    tenant = _cafe()
    _table()
    body = {"start": f"{day}T12:00:00+00:00", "end": f"{day}T14:00:00+00:00", "kaution": "0"}
    request = _req("/termin/tisch/", tenant, "post", {**_form(), **body, "name": "Vogt"})
    assert public_views.tisch_slots(request).status_code == 200
    assert not Booking.objects.exists()

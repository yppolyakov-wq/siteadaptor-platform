"""FB-34.20.4 · «Speisekarte»: страница блюда и бронь стола на одной странице."""

import re
import uuid
from datetime import datetime, time, timedelta
from urllib.parse import quote

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.http import Http404
from django.test import RequestFactory
from django.utils import timezone, translation

from apps.booking import public_views, table_wishes
from apps.booking.models import AvailabilityRule, Booking, Resource
from apps.catalog import menu_card
from apps.catalog.tests.test_fb34_20_menu_card import _category, _dish, _tenant
from apps.promotions import public_views as shop_views
from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory
from apps.tenants.tests.test_fb34_20_layout import _req

pytestmark = pytest.mark.django_db


def _day():
    return timezone.localdate() + timedelta(days=7)


@pytest.fixture(autouse=True)
def _setup(settings, monkeypatch):
    settings.ROOT_URLCONF = "config.urls_tenant"
    monkeypatch.setattr("apps.core.ratelimit.hit", lambda *a, **kw: False)


def _table(seats=8, name="Tisch", **kw):
    table = Resource.objects.create(
        name=name, type=Resource.TYPE_TABLE, capacity=1, seats=seats, **kw
    )
    AvailabilityRule.objects.create(
        resource=table,
        weekday=_day().weekday(),
        start_time=time(12, 0),
        end_time=time(20, 0),
        slot_minutes=120,
    )
    return table


#: видимая фраза «время заняли» (плашка сбоя сети — та же, но с `hidden`)
GONE = '<p class="sk-alert" role="alert">'


def _start(hour):
    return datetime.combine(_day(), time(hour, 0), tzinfo=timezone.get_current_timezone())


def _page(tenant, query=""):
    return public_views.tisch_slots(
        _req(f"/termin/tisch/?tag={_day().isoformat()}{query}", tenant)
    ).content.decode()


def _book(tenant, view=public_views.tisch_book, **data):
    request = RequestFactory().post(
        "/termin/tisch/buchen/",
        {
            "start": _start(18).isoformat(),
            "end": _start(20).isoformat(),
            "party_size": "4",
            "name": "Vogt",
            **data,
        },
    )
    request.tenant = tenant
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    return view(request)


def test_everything_is_on_one_page():
    tenant = _tenant()
    _table()
    html = _page(tenant, f"&gaeste=4&slot={_start(18).isoformat().replace('+', '%2B')}")
    assert "data-sk-book" in html and 'name="wunsch"' in html
    assert "Der Tisch gehört Ihnen bis 20:00 Uhr." in html
    assert re.search(r'<button type="submit" form="sk-book"', html)
    # те же поля, что у общей страницы брони
    for name in ("start", "end", "party_size", "name", "phone", "email", "note", "marketing"):
        assert f'name="{name}"' in html, name
    assert not re.search(r'name="marketing"[^>]*checked', html)


def test_times_are_split_into_lunch_and_evening():
    tenant = _tenant()
    _table()
    html = _page(tenant)
    assert (
        html.index("Mittags") < html.index(">12:00<") < html.index("Abends") < html.index(">18:00<")
    )
    assert 'id="sk-book"' not in html and "Wählen Sie noch eine Uhrzeit." in html


def test_day_strip_stands_still_and_marks_days_without_tables():
    tenant = _tenant()
    _table()
    html = _page(tenant)
    strip = html[html.index('class="sk-days"') : html.index('class="sk-daynav"')]
    assert strip.count("<li>") == public_views.STRIP_DAYS
    assert strip.count("nichts frei") == public_views.STRIP_DAYS - strip.count("<a ")
    assert timezone.localdate().strftime("%-d.") in strip  # начинается с сегодня


@pytest.mark.parametrize("raw", ["2000-01-01", "2999-01-01", "abc"])
def test_strip_survives_any_day(raw):
    tenant = _tenant()
    _table()
    response = public_views.tisch_slots(_req(f"/termin/tisch/?tag={raw}", tenant))
    assert response.status_code == 200


def test_box_answer_is_the_same_layout():
    tenant = _tenant()
    _table()
    html = _page(tenant, "&box=1")
    assert "sk-book-grid" in html and "<html" not in html


def test_other_sites_and_the_widget_keep_the_old_page():
    _table()
    plain = TenantFactory(business_type="restaurant")
    assert "sk-book" not in _page(plain) and "data-slots-calendar" in _page(plain)
    tenant = _tenant()
    assert "data-slots-calendar" in _page(tenant, "&embed=1")


def test_wishes_go_into_the_note_in_german():
    tenant = _tenant()
    _table()
    with translation.override("ru"):
        _book(tenant, wunsch=["geburtstag", "kinderstuhl", "<b>"], note="Fensterplatz")
    booking = Booking.objects.get()
    assert booking.note == "Kinderstuhl, Geburtstag\nFensterplatz"


def test_note_without_wishes_is_unchanged_and_limited():
    assert table_wishes.note_with_wishes([], " Hallo ") == "Hallo"
    assert table_wishes.note_with_wishes(["hund"], "") == "Hund kommt mit"
    assert len(table_wishes.note_with_wishes(["hund"], "x" * 5000)) == table_wishes.NOTE_MAX


@pytest.mark.parametrize("party,status", [("4", "confirmed"), ("6", "pending")])
def test_instant_limit_is_the_same(party, status):
    tenant = _tenant(booking={"tables": {"instant_max": 4, "online_max": 8}})
    assert siteconfig.normalize(tenant.site_config)["booking"]["tables"]["instant_max"] == 4
    _table()
    _book(tenant, party_size=party)
    assert Booking.objects.get().status == status


# ── страница блюда ───────────────────────────────────────────────────────────


def _detail(tenant, product):
    return shop_views.product_detail(
        _req(f"/sortiment/{product.pk}/", tenant), pk=product.pk
    ).content.decode()


def test_neighbours_follow_the_card():
    first, second = _category("Vorspeisen", 0), _category("Grill", 1)
    a, b = _dish("A", first), _dish("B", second)
    c = _dish("C", second)
    _dish("Weg", second, is_active=False)
    html = shop_views.product_list(_req("/sortiment/", _tenant())).content.decode()
    assert html.index(">A<") < html.index(">B<") < html.index(">C<")
    assert menu_card.neighbours(a) == (None, b)
    assert menu_card.neighbours(b) == (a, c)
    assert menu_card.neighbours(c) == (b, None)
    loose = _dish("Ohne", None)  # блюдо без раздела стоит на карте последним, в «Weitere»
    html = shop_views.product_list(_req("/sortiment/", _tenant())).content.decode()
    assert html.index(">C<") < html.index(">Ohne<")
    assert menu_card.neighbours(c) == (b, loose) and menu_card.neighbours(loose) == (c, None)


@pytest.mark.parametrize("sort", ["newest", "price_asc", "price_desc"])
def test_neighbours_match_the_card_when_sections_are_unsorted(sort):
    """Разделы без своего порядка: соседи сверяются с самой выдачей карты."""
    late, early = _category("Z"), _category("A")
    dishes = {
        name: _dish(name, category, price)
        for name, category, price in (
            ("Zett", late, "9.00"),
            ("Anna", early, "12.00"),
            ("Bernd", early, "7.00"),
            ("Yann", late, "11.00"),
        )
    }
    tenant = _tenant(catalog_sort=sort)
    html = shop_views.product_list(_req("/sortiment/", tenant)).content.decode()
    shown = sorted(dishes, key=lambda name: html.index(f">{name}<"))
    for at, name in enumerate(shown[:-1]):
        after = menu_card.neighbours(dishes[name], sort)[1]
        assert str(after) == shown[at + 1], shown


def test_dish_page_offers_a_table_and_the_next_dish():
    tenant = _tenant()
    grill = _category("Grill")
    dish = _dish("Kotelett", grill)
    _dish("Schnitzel", grill)
    html = _detail(tenant, dish)
    assert "Danach auf der Karte" in html and "sk-btn-ghost w-full" not in html
    _table()
    assert "sk-btn-ghost w-full" in _detail(tenant, dish)
    plain = TenantFactory(business_type="restaurant")
    assert "auf der Karte" not in _detail(plain, dish)


def test_header_button_leads_to_the_table():
    tenant = _tenant()
    dish = _dish("Kotelett", _category("Grill"))
    assert not re.search(r'href="/termin/tisch/"[^>]*data-nav-cta', _detail(tenant, dish))
    _table()
    assert re.search(r'href="/termin/tisch/"[^>]*data-nav-cta', _detail(tenant, dish))


def _send(tenant, **data):
    """Отправка формы «Speisekarte» — на адрес самой страницы."""
    return _book(tenant, view=public_views.tisch_slots, **data)


@pytest.mark.parametrize(
    ("bad", "field"),
    [
        ({"name": "  "}, "name"),
        ({"name": "x" * 201}, "name"),
        ({"phone": "0" * 41}, "phone"),
        ({"email": "eva@"}, "email"),
    ],
)
def test_refusal_keeps_everything_the_guest_typed(bad, field):
    _table()
    data = {"phone": "0212 555", "note": "Fenster & Nüsse", "wunsch": "hund", **bad}
    response = _send(_tenant(), **data)
    html = response.content.decode()
    assert response.status_code == 200 and not Booking.objects.exists()
    assert "data-sk-book" in html and "Fenster &amp; Nüsse" in html
    assert 'value="hund" checked' in html
    assert re.search(rf'name="{field}"[^>]*aria-invalid="true"', html)
    assert 'id="sk-error"' in html and 'id="sk-kept"' in html
    if field != "phone":
        assert 'value="0212 555"' in html


def test_taken_table_brings_the_page_back_with_the_wishes():
    tenant = _tenant()
    _table()
    first = _send(tenant)
    assert first.status_code == 302 and Booking.objects.count() == 1
    html = _send(tenant, wunsch="rollstuhl", note="Tür").content.decode()
    kept = html.split('id="sk-kept"')[1].split("</script>")[0]
    assert "wunsch|rollstuhl" in kept and "T\\u00fcr" in kept
    assert Booking.objects.count() == 1


def test_too_many_attempts_do_not_wipe_the_page(monkeypatch):
    _table()
    monkeypatch.setattr(public_views.ratelimit, "hit", lambda name, *_a, **_kw: name == "termin")
    response = _send(_tenant(), note="Bleibt")
    assert response.status_code == 429 and "Bleibt" in response.content.decode()


def test_stale_time_in_a_link_is_said_aloud():
    _table()
    query = f"?tag={_day():%Y-%m-%d}&gaeste=2&slot={_day():%Y-%m-%d}T03:00:00%2B01:00"
    html = public_views.tisch_slots(_req("/termin/tisch/" + query, _tenant())).content.decode()
    assert GONE in html
    assert GONE not in _page(_tenant())


def test_refusal_keeps_paid_extras_and_names_a_lost_time():
    from apps.core.models import Extra

    tenant = _tenant()
    _table()
    extra = Extra.objects.create(label="Blumen", price_cents=500, scope="all")
    html = _send(tenant, name=" ", extra=str(extra.pk)).content.decode()
    assert re.search(rf'value="{extra.pk}"[^>]* checked', html)
    assert GONE not in html
    lost = _send(tenant, name=" ", start=_start(3).isoformat(), end=_start(5).isoformat())
    # времени уже нет — сервер говорит о нём, а не о поле, которого не видно
    assert "nicht mehr verfügbar" in lost.content.decode() and not Booking.objects.exists()


def test_table_page_names_the_house_for_search():
    tenant = _tenant()
    tenant.city = "Hilden"
    _table()
    html = _page(tenant)
    title = re.search(r"<title>(.*?)</title>", html, re.S)[1]
    assert title == f"Tisch reservieren — {tenant.name}, Hilden"
    assert "online reservieren" in re.search(r'name="description" content="(.*?)"', html)[1]
    assert 'href="?tag' in html and not re.search(r'<a href="\?tag', html)


def test_sending_the_form_twice_books_one_table():
    tenant = _tenant()
    _table()
    _table(name="Zweiter")
    html = _page(tenant, "&gaeste=4&slot=" + quote(_start(18).isoformat()))
    token = re.search(r'name="form_token" value="([0-9a-f]{32})"', html)[1]
    first = _send(tenant, form_token=token)
    again = _send(tenant, form_token=token)
    assert first.status_code == again.status_code == 302 and first.url == again.url
    assert Booking.objects.count() == 1
    # другая компания и та же форма с другим именем — своя бронь
    assert _send(tenant, form_token=token, name="Klein").status_code == 302
    assert Booking.objects.count() == 2


def test_refused_form_can_be_sent_again_with_the_same_token(monkeypatch):
    tenant, token = _tenant(), uuid.uuid4().hex  # ключ живёт в Redis час: повторный прогон
    _table()
    with monkeypatch.context() as patch:
        patch.setattr(public_views.availability, "free_slots", lambda *_a: [])
        assert _send(tenant, form_token=token).status_code == 200
    assert _send(tenant, form_token=token).status_code == 302


def test_design_changed_while_typing_does_not_lose_the_booking():
    _table()
    response = _send(TenantFactory(business_type="restaurant"))
    assert response.status_code == 302 and Booking.objects.count() == 1


def test_nul_byte_is_refused_not_a_crash():
    _table()
    with pytest.raises(Http404):
        _send(_tenant(), note="a\x00b")


def test_repeat_waits_while_a_forced_deposit_is_undecided(monkeypatch):
    """Обязательный депозит ещё может снять бронь: повтор не слышит «принято» раньше исхода."""
    from apps.core import submit_once

    tenant, token = _tenant(), uuid.uuid4().hex
    _table()
    monkeypatch.setattr(submit_once, "PAUSE", 0)
    monkeypatch.setattr(
        public_views,
        "_no_show_gate",
        lambda *a, **k: (public_views.no_show_rule_decision_deposit(), "gast@web.de", None),
    )
    seen = []

    def stripe_thinks(request, *args, **kwargs):
        seen.append(_send(tenant, form_token=token))
        return "back"

    monkeypatch.setattr(public_views, "_forced_deposit", stripe_thinks)
    _send(tenant, form_token=token)
    assert len(seen) == 1 and "/t/" not in getattr(seen[0], "url", "")

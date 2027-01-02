"""FB-34.90.2: «Direkt buchen» — список свободных номеров с тарифами и суммой за поездку."""

import re
import uuid
from datetime import timedelta
from html import unescape

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone, translation

from apps.stays import hotel_direkt, public_views, services
from apps.stays.models import RatePlan, StaySettings, StayUnit, UnitBlock
from apps.stays.tests.test_public import _req
from apps.tenants import siteconfig, sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

KEY = "hotel_direkt"
D0 = timezone.localdate() + timedelta(days=40)


@pytest.fixture(autouse=True)
def _env(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    with translation.override("de"):
        yield


@pytest.fixture
def hotel():
    tenant = TenantFactory(business_type="hotel", name="Hotel Immergrün")
    sitetemplates.apply_bundle(tenant, KEY)
    tenant.save()
    return tenant


def _unit(name="", **kw):
    data = {"price_cents": 10000, "max_guests": 2, "quantity": 3, **kw}
    return StayUnit.objects.create(name=name or f"Zimmer {uuid.uuid4().hex[:6]}", **data)


def _page(tenant, nights=2, **data):
    if nights and StayUnit.objects.count() == 1:  # один номер на даты — сразу его страница
        _unit("Nebenzimmer", min_nights=20)
    query = {"von": D0.isoformat(), "bis": (D0 + timedelta(days=nights)).isoformat(), "erw": "2"}
    query = {**query, **data} if nights else data
    resp = public_views.unterkunft_index(_req(data=query, tenant=tenant))
    assert resp.status_code == 200
    return unescape(resp.content.decode())


def _text(html):
    main = html[html.index("<main") : html.index("</main>")]
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", main))


def _prices(html):
    return re.findall(r'class="hd-price">(?:ab )?([\d.,]+) €', html)


def test_bundle_turns_the_design_on(hotel):
    assert hotel.site_config["design"] == {"look": KEY, "bundle": KEY, "layout": KEY}
    once = siteconfig.normalize(hotel.site_config)
    assert once == siteconfig.normalize(once)
    assert 'data-sf-layout="hotel_direkt"' in _page(hotel, nights=0)


def test_other_hotels_keep_their_page():
    _unit(), _unit()
    body = _page(TenantFactory(business_type="hotel"))
    assert "hd-room" not in body and 'id="id_von"' in body


def test_every_tariff_names_the_sum_the_booking_writes(hotel):
    s = StaySettings.load()
    s.kurtaxe_cents = 250
    s.save()
    unit = _unit("Komfortzimmer")
    plans = [
        RatePlan.objects.create(name="Flexibel", free_cancel_days=2, sort_order=1),
        RatePlan.objects.create(
            name="Mit Frühstück", surcharge_cents=2800, meal_plan="breakfast", sort_order=2
        ),
        RatePlan.objects.create(
            name="Sparpreis", percent_adjust=-12, cancellation="non_refundable", sort_order=3
        ),
    ]
    body = _page(hotel)
    booked = []
    for plan in plans:
        b = services.book_stay(
            unit,
            arrival=D0,
            departure=D0 + timedelta(days=2),
            name="Gast",
            adults=2,
            rate_plan=plan,
            dynamic_pricing=True,
        )
        booked.append(b.total_cents)
        b.delete()
    shown = [round(float(p.replace(".", "").replace(",", ".")) * 100) for p in _prices(body)]
    assert shown == booked == [21000, 26600, 18600]
    text = _text(body)
    assert "Die Kurtaxe von 10 € ist enthalten" in text
    assert "2 Nächte, 2 Gäste" in text
    last = D0 - timedelta(days=2)
    assert f"bis {last.day}. " in text and "kostenlos stornierbar" in text
    assert "Nicht erstattbar" in text
    assert text.count("Frühstück") == 2  # имя и подпись кнопки: слово питания не повторяется


def test_choosing_a_tariff_leads_to_the_room_with_it(hotel):
    unit = _unit()
    _flex = RatePlan.objects.create(name="Flexibel", sort_order=1)
    spar = RatePlan.objects.create(name="Sparpreis", sort_order=2)
    body = _page(hotel, kinder="0", rooms="2", ch="stadt")
    href = next(h for h in re.findall(r'href="([^"]+)"', body) if f"tarif={spar.pk}" in h)
    assert href.startswith(f"/unterkunft/{unit.pk}/?von={D0}") and "rooms=2" in href
    assert "ch=stadt" in href
    from urllib.parse import parse_qsl, urlsplit

    room = public_views.unterkunft_unit(
        _req(data=dict(parse_qsl(urlsplit(href).query)), tenant=hotel), pk=unit.pk
    ).content.decode()
    picked = re.search(r"<input[^>]*name=\"rate_plan\"[^>]*checked[^>]*>", room).group(0)
    assert str(spar.pk) in picked


def test_foreign_tariff_in_the_address_changes_nothing(hotel):
    unit = _unit()
    flex = RatePlan.objects.create(name="Flexibel")
    dates = {"von": D0.isoformat(), "bis": (D0 + timedelta(days=2)).isoformat()}
    for bad in ("", "abc", str(uuid.uuid4())):
        room = public_views.unterkunft_unit(
            _req(data={**dates, "tarif": bad}, tenant=hotel), pk=unit.pk
        ).content.decode()
        picked = re.search(r"<input[^>]*name=\"rate_plan\"[^>]*checked[^>]*>", room).group(0)
        assert str(flex.pk) in picked


def test_free_count_is_the_tightest_night(hotel):
    unit = _unit(quantity=6)
    services.book_stay(
        unit, arrival=D0 + timedelta(days=1), departure=D0 + timedelta(days=4), name="A", rooms=2
    )
    UnitBlock.objects.create(unit=unit, start_date=D0, end_date=D0 + timedelta(days=1))
    text = _text(_page(hotel))
    assert "noch 3 frei" in text and "3 Zimmer sind frei" in text


@pytest.mark.parametrize(
    "change, data, why",
    [
        ({"min_nights": 5}, {}, "Mindestaufenthalt von 5 Nächten"),
        ({"max_guests": 2}, {"erw": "5"}, "bis zu 2 Gäste je Zimmer"),
        ({"quantity": 1}, {}, "An diesen Tagen belegt."),
    ],
)
def test_refused_room_stays_with_its_reason(hotel, change, data, why):
    unit = _unit("Kammer", **change)
    if "quantity" in change:
        UnitBlock.objects.create(unit=unit, start_date=D0, end_date=D0)
    body = _page(hotel, **data)
    assert "Für diese Tage ist kein Zimmer buchbar" in _text(body)
    assert why in _text(body).replace("  ", " ") and "Kammer" in body
    assert not _prices(body)


def test_without_dates_a_night_price_says_what_is_missing(hotel):
    s = StaySettings.load()
    s.kurtaxe_cents = 250
    s.save()
    _unit(weekend_price_cents=12000), _unit(price_cents=14000)
    text = _text(_page(hotel, nights=0))
    assert "ab 100 € pro Nacht, zzgl. Kurtaxe" in text
    assert "ab 140 €" in text and "frei " not in text.split("Unsere Zimmer")[1]


@pytest.mark.parametrize("bis", [D0.isoformat(), "quatsch"])
def test_wrong_dates_are_named(hotel, bis):
    _unit(), _unit()
    body = _page(hotel, nights=0, von=D0.isoformat(), bis=bis)
    assert 'id="hd-falsch" role="alert"' in body


@pytest.mark.parametrize("count", [1, 5, 50])
def test_house_of_any_size(hotel, count):
    for n in range(count):
        _unit(f"Zimmer {n}")
    with CaptureQueriesContext(connection) as seen:
        body = _page(hotel)
    assert body.count("<article") == count
    assert body.count("hd-compact") == max(0, count - hotel_direkt.LARGE_ROWS)
    assert len(seen) <= 60


def test_queries_do_not_grow_with_rooms(hotel):
    def count(n):
        StayUnit.objects.all().delete()
        for _ in range(n):
            _unit()
        _page(hotel)
        with CaptureQueriesContext(connection) as seen:
            _page(hotel)
        return len(seen)

    assert count(2) == count(20)


def test_embed_keeps_its_mark_and_opens_in_place(hotel):
    _unit(), _unit()
    body = _page(hotel, embed="1")
    assert 'name="embed" value="1"' in body
    hrefs = [h for h in re.findall(r'href="(/unterkunft/[^"]+)"', body)]
    assert hrefs and all("embed=1" in h for h in hrefs)


def test_online_payment_is_named_only_when_it_is_taken(hotel, monkeypatch):
    _unit()
    RatePlan.objects.create(name="Sparpreis", prepayment_percent=100, sort_order=1)
    RatePlan.objects.create(name="Flexibel", prepayment_percent=30, sort_order=2)
    assert "online" not in _text(_page(hotel))
    monkeypatch.setattr(public_views, "_payments_on", lambda tenant: True)
    text = _text(_page(hotel))
    assert "jetzt online zahlen" in text and "60,00 € jetzt online anzahlen" in text

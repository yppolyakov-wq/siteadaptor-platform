"""FB-34.20.5: демо `restaurant` — гастхаус «Zur Linde» на дизайне «Speisekarte»."""

from datetime import timedelta
from pathlib import Path

import pytest
from django.utils import timezone

from apps.booking import table_rules
from apps.booking.models import Booking, Resource
from apps.catalog import food, menu_card
from apps.catalog.models import Combo, Product
from apps.tenants import demo_i18n_measure, demo_kits, sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

KIT = demo_kits.KITS["restaurant"]


def _dishes():
    return [item for *_head, items, _image in KIT.categories for item in items]


@pytest.fixture
def linde():
    tenant = TenantFactory(schema_name="public", slug="linde", business_type="restaurant")
    assert demo_kits.apply_kit(tenant, "restaurant") is True
    return tenant


def test_kit_wears_the_menu_design(linde):
    assert KIT.label == "Gasthaus Zur Linde"
    assert sitetemplates.layout_of(linde.site_config) == "speisekarte"
    assert linde.site_config["menu_labels"] is True
    assert Combo.objects.count() == 2
    assert not Resource.objects.filter(type="table", zone="").exists()


def test_other_restaurants_keep_their_design():
    assert demo_kits.RESTAURANT.look != "speisekarte"
    assert demo_kits.KITS["pranasy"].look != "speisekarte"


def test_every_dish_has_a_photo_and_known_marks():
    folder = Path("static/demo/photos")
    for item in _dishes():
        assert (folder / f"{item['img']}.webp").exists(), item["name"]
        assert set(item["allergens"]) <= food.VALID_CODES, item["name"]
        assert set(item["additives"]) <= food.VALID_ADDITIVES, item["name"]


def test_marks_reach_the_card(linde):
    cola = Product.objects.get(name__de="Cola")
    assert cola.additives == ["farbstoff", "koffeinhaltig"]
    wine = Product.objects.get(name__de="Riesling, trocken")
    assert [str(v.content_amount).rstrip("0") for v in wine.variants.all()] == ["0.2", "0.75"]


def test_every_open_day_has_a_day_card(linde, monkeypatch):
    monday = timezone.localdate() + timedelta(days=(7 - timezone.localdate().weekday()) % 7)
    for shift in range(1, 7):
        day = monday + timedelta(days=shift)
        monkeypatch.setattr(timezone, "localdate", lambda *_a, _day=day, **_kw: _day)
        card = menu_card.today()
        assert str(card["dish"]["product"]) == "Kotelett vom Grill"
        assert 4 <= len(card["rows"]) <= menu_card.TODAY_ROWS, day


def test_tables_start_at_lunch_and_dinner(linde):
    tomorrow = timezone.localdate() + timedelta(days=1)
    day = tomorrow + timedelta(days=5)
    while day.weekday() == 0:
        day += timedelta(days=1)
    starts = {timezone.localtime(s).strftime("%H:%M") for s, *_x in table_rules.table_slots(day, 2)}
    assert {"11:30", "12:00", "17:30", "18:00", "19:30", "20:00"} <= starts
    assert table_rules.table_slots(day, 8)
    monday = day + timedelta(days=(7 - day.weekday()) % 7)
    assert not table_rules.table_slots(monday, 2)
    assert Booking.objects.filter(is_large_party=True).exists()


def test_demo_speaks_every_language():
    [row], _routed, gap, _skip = demo_i18n_measure.measure("restaurant")
    assert not gap
    assert {row[loc] for loc in ("en", "ru", "uk", "tr")} == {row["routed"]}


def test_menu_and_hours_follow_the_language(linde, rf):
    from django.template.loader import render_to_string
    from django.utils import translation

    from apps.tenants import menu

    request = rf.get("/")
    request.tenant = linde
    with translation.override("ru"):
        top = menu.resolve_menu(linde, "top")
        columns = menu.resolve_footer(linde)
        contact = render_to_string("storefront/sections/_contact.html", {"request": request})
    labels = {n["label"] for n in top} | {c["label"] for c in columns}
    assert labels.isdisjoint({"Menüs", "Feiern", "Gasthaus", "Bei uns"}), labels
    assert "Montag Ruhetag" not in contact and "понедельник" in contact


def test_day_off_has_a_banner_and_no_guests(linde, monkeypatch):
    """Засев в понедельник: брони уходят на рабочие дни, первый экран — баннер с кнопкой."""
    from apps.booking.models import Booking

    assert [h["button_url"] for h in KIT.heroes] == ["/termin/tisch/"] and not KIT.hero_widget
    Booking.objects.all().delete()
    today = timezone.localdate()
    monday = today + timedelta(days=7 - today.weekday())
    monkeypatch.setattr(timezone, "localdate", lambda *_a, **_kw: monday)
    demo_kits._seed_table_bookings(KIT)
    days = {timezone.localtime(b.start).date() for b in Booking.objects.all()}
    assert days == {monday + timedelta(days=1), monday + timedelta(days=2)}
    assert Booking.objects.count() == len(KIT.table_bookings)

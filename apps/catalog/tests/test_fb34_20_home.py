"""FB-34.20.3 · «Speisekarte»: главная от стола и карты, полоса столов, панель меню."""

import re
import uuid
from datetime import datetime, time, timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.http import Http404
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.booking import free_tables
from apps.booking import public_views as booking_views
from apps.booking.models import AvailabilityRule, Resource
from apps.catalog import menu_card
from apps.catalog.models import Combo, Product, ProductVariant
from apps.promotions import public_views
from apps.tenants import siteconfig
from apps.tenants.tests.test_fb34_20_layout import _req

from .test_fb34_20_menu_card import _category, _dish, _tenant

pytestmark = pytest.mark.django_db

TODAY = timezone.localdate


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture(autouse=True)
def _limits(monkeypatch):
    monkeypatch.setattr("apps.core.ratelimit.hit", lambda *a, **kw: False)


@pytest.fixture
def morning(monkeypatch):
    """Полдень сегодня: слоты вечера впереди в любой час прогона."""
    noon = datetime.combine(TODAY(), time(10, 0), tzinfo=timezone.get_current_timezone())
    monkeypatch.setattr("django.utils.timezone.now", lambda: noon)
    return noon


def _today_dish(name="Kotelett", category=None, **kw):
    kw.setdefault("badge", "tagesgericht")
    return _dish(name, category or _category("Vom Grill".replace(" ", "-")), **kw)


def _table(seats=4, start=time(18, 0), end=time(21, 0)):
    table = Resource.objects.create(
        name=f"Tisch {uuid.uuid4().hex[:4]}", type=Resource.TYPE_TABLE, capacity=1, seats=seats
    )
    AvailabilityRule.objects.create(
        resource=table,
        weekday=TODAY().weekday(),
        start_time=start,
        end_time=end,
        slot_minutes=60,
    )
    return table


def _home(tenant, query=""):
    return public_views.storefront_home(_req("/" + query, tenant)).content.decode()


def _strip(tenant, query=""):
    return booking_views.tisch_heute(_req("/termin/tisch/heute/" + query, tenant))


# ── блюдо дня ────────────────────────────────────────────────────────────────


def test_dish_of_the_day_becomes_the_headline():
    tenant = _tenant()
    _today_dish("Kotelett")
    html = _home(tenant)
    assert re.search(r"<h1[^>]*>Heute gibt es Kotelett</h1>", html)
    assert "Tageskarte" in html and html.count("<h1") == 1


def test_without_a_dish_the_owner_title_stays():
    tenant = _tenant(hero_title="Willkommen im Gasthaus")
    _dish("Kotelett", _category("Grill"))
    html = _home(tenant)
    assert "Heute gibt es" not in html and "Willkommen im Gasthaus" in html
    assert 'class="sk-sheet sk-day"' not in html and html.count("<h1") == 1


def test_day_card_takes_only_what_is_really_served():
    grill = _category("Grill")
    yesterday = (TODAY().weekday() - 1) % 7
    _today_dish("Heute", grill)
    _dish("Wochentag", grill, available_weekdays=[TODAY().weekday()])
    _dish("Immer", grill)
    _dish("Gestern", grill, available_weekdays=[yesterday])
    _today_dish("Badge-gestern", grill, available_weekdays=[yesterday])
    _today_dish("Aus", grill, sold_out_until=TODAY())
    _today_dish("Weg", grill, is_active=False)
    names = {str(r["product"]) for r in menu_card.today()["rows"]}
    assert names == {"Heute", "Wochentag"}


def test_lead_dish_is_always_on_the_sheet():
    grill = _category("Grill")
    for n in range(menu_card.TODAY_ROWS + 2):
        _dish(f"Tag {n}", grill, available_weekdays=[TODAY().weekday()])
    _today_dish("Tagesgericht", grill)
    card = menu_card.today()
    assert str(card["dish"]["product"]) == "Tagesgericht"
    assert len(card["rows"]) == menu_card.TODAY_ROWS
    assert "Tagesgericht" in [str(r["product"]) for r in card["rows"]]


def test_dishes_of_other_days_do_not_push_out_the_dish_of_today():
    """Срез берётся после отбора: 20 блюд других дней не прячут сегодняшнее."""
    grill, last = _category("Grill"), _category("Zuletzt", 9)
    tomorrow = (TODAY().weekday() + 1) % 7
    for n in range(20):
        _today_dish(f"Morgen {n}", grill, available_weekdays=[tomorrow])
        _dish(f"Heute {n}", grill, available_weekdays=[TODAY().weekday()])
    _today_dish("Tagesgericht", last)
    card = menu_card.today()
    assert str(card["dish"]["product"]) == "Tagesgericht"
    assert card["count"] == len(card["rows"]) == menu_card.TODAY_ROWS


def test_a_dish_of_all_seven_days_is_an_ordinary_dish():
    _dish("Immer", _category("Grill"), available_weekdays=list(range(7)))
    assert menu_card.today() is None


def test_no_day_card_on_the_closed_day():
    tenant = _tenant(hero_title="Willkommen")
    _today_dish("Kotelett")
    hours = {str(d): ["11:00", "22:00"] for d in range(7) if d != TODAY().weekday()}
    tenant.opening_hours_structured = hours
    tenant.save(update_fields=["opening_hours_structured"])
    assert "Heute gibt es" not in _home(tenant)


def test_panel_link_opens_the_day_card_itself():
    tenant = _tenant()
    grill = _category("Grill")
    _today_dish("Kotelett", grill)
    _dish("Immer", grill)
    html = _home(tenant)
    assert 'href="/#sk-day"' in html and 'id="sk-day"' in html
    assert "heute 1 Gericht<" in html and "?heute=1" not in html


def test_other_designs_keep_their_first_screen():
    tenant = _tenant()
    _today_dish()
    config = dict(tenant.site_config)
    config["design"] = {}
    tenant.site_config = siteconfig.normalize(config)
    tenant.save(update_fields=["site_config"])
    html = _home(tenant)
    assert "data-sk-start" not in html and "Heute gibt es" not in html


def test_set_of_the_day_is_on_the_sheet():
    tenant = _tenant()
    _today_dish()
    combo = Combo.objects.create(name="Mittags in drei Gängen", price=Decimal("24.50"))
    html = _home(tenant)
    assert "Mittags in drei Gängen" in html and f"/kombi/{combo.pk}/" in html


# ── указатель цен в панели ───────────────────────────────────────────────────


def test_lowest_price_counts_variants_and_skips_hidden_dishes():
    grill, wine = _category("Grill"), _category("Wein")
    _dish("Teuer", grill, "19.80")
    _dish("Billig", grill, "7.90")
    _dish("Versteckt", grill, "1.00", is_active=False)
    _dish("Gelöscht", grill, "2.00").delete()
    _dish("Ohne Preis", grill, "0")
    glass = _dish("Riesling", wine, "3.00")
    ProductVariant.objects.create(product=glass, label="0,2", price=Decimal("6.80"))
    ProductVariant.objects.create(product=glass, label="weg", price=Decimal("1"), is_active=False)
    assert menu_card.lowest_prices() == {"grill": Decimal("7.90"), "wein": Decimal("6.80")}


def test_lowest_price_of_a_section_includes_its_subsections():
    drinks = _category("Getraenke")
    _dish("Wasser", drinks, "4.00")
    _dish("Pils", _category("Bier", parent=drinks), "3.50")
    assert menu_card.lowest_prices() == {"getraenke": Decimal("3.50"), "bier": Decimal("3.50")}


def test_panel_index_keeps_subsections():
    from django.template import Context, Template

    children = [
        {
            "label": "Getränke",
            "url": "/g/",
            "slug": "g",
            "children": [{"label": "Bier", "url": "/bier/"}],
        }
    ]
    html = Template('{% include "storefront/speisekarte/_menue.html" %}').render(
        Context({"request": _req("/", _tenant()), "s": {"label": "Karte", "children": children}})
    )
    assert 'href="/bier/"' in html


@pytest.mark.parametrize(
    "broken",
    [
        "apps.booking.free_tables.party_choices",
        "apps.catalog.menu_card.today",
        "apps.catalog.menu_card.lowest_prices",
        "apps.catalog.menu_card.excerpt",
        "apps.catalog.combos.active_combos",
    ],
)
def test_a_broken_part_does_not_take_the_page_down(monkeypatch, caplog, broken):
    """Ошибка БД внутри транзакции: страница рисуется, причина — в журнале."""
    tenant = _tenant()
    if not broken.endswith("today"):
        _today_dish()
    _table()

    def boom(*_a, **_kw):
        with connection.cursor() as cursor:
            cursor.execute("select no_such_column")

    monkeypatch.setattr(broken, boom)
    assert "</html>" in _home(tenant)
    assert "menu card part failed" in caplog.text


def test_panel_cost_on_a_page_is_bounded():
    """Панель есть на каждой странице: лист дня, цены разделов и числа гостей — семь чтений."""
    from django.template import Context, Template

    tenant = _tenant()
    _today_dish("Eins")
    _table()
    children = [{"label": "Grill", "url": "/g/", "slug": "grill"}]
    page = Template('{% include "storefront/speisekarte/_menue.html" %}')
    context = Context({"request": _req("/", tenant), "s": {"label": "Karte", "children": children}})
    with CaptureQueriesContext(connection) as seen:
        page.render(context)
    assert len([q for q in seen if "SAVEPOINT" not in q["sql"]]) <= 7


def test_panel_cost_does_not_grow_with_the_card():
    tenant = _tenant()
    grill = _category("Grill")

    def cost():
        with CaptureQueriesContext(
            connection,
        ) as seen:
            menu_card.today()
            menu_card.lowest_prices()
        return len(seen)

    _today_dish("Eins", grill)
    first = cost()
    for n in range(12):
        _today_dish(f"Gericht {n}", grill)
    assert cost() == first
    assert tenant.pk


def test_panel_hides_prices_when_the_owner_hides_them(monkeypatch):
    tenant = _tenant(menu_show_prices=False)
    _today_dish("Kotelett", price="17.80")
    monkeypatch.setattr("apps.core.modules.is_module_active", lambda _t, key: key != "orders")
    html = _home(tenant)
    panel = html[html.index('id="sf-menu"') : html.index("</dialog>")]
    assert "17,80" not in panel


# ── «Tisch für heute» ────────────────────────────────────────────────────────


def test_strip_works_without_scripts():
    tenant = _tenant()
    _table(seats=4)
    html = _home(tenant)
    form = re.search(
        r'<form method="get" action="/termin/tisch/" class="sk-strip".*?</form>', html, re.S
    )
    assert form and 'name="gaeste"' in form[0] and form[0].count("<option") == 4
    # времена в кэшируемую главную не попадают
    assert 'sk-time"' not in html


def test_no_tables_no_strip():
    tenant = _tenant()
    assert "data-tisch-heute" not in _home(tenant)
    with pytest.raises(Http404):
        _strip(tenant)


def test_strip_shows_free_times_as_links(morning):
    tenant = _tenant()
    _table(seats=4)
    response = _strip(tenant, "?gaeste=3")
    html = response.content.decode()
    assert ">18:00<" in html and "gaeste=3" in html
    assert f"tag={TODAY().isoformat()}" in html
    assert response["Cache-Control"] == "private, no-store"


def test_taken_table_is_not_offered(morning):
    from apps.booking import services

    tenant = _tenant()
    table = _table(seats=2, start=time(18, 0), end=time(19, 0))
    start = datetime.combine(TODAY(), time(18, 0), tzinfo=timezone.get_current_timezone())
    assert ">18:00<" in _strip(tenant).content.decode()
    services.book(
        resource=table,
        start=start,
        end=start + timedelta(hours=1),
        name="A",
        email="a@example.com",
    )
    assert "Heute ist online kein Tisch mehr frei." in _strip(tenant).content.decode()


def test_strip_cost_does_not_grow_with_the_tables(morning):
    tenant = _tenant()

    def cost():
        with CaptureQueriesContext(connection) as seen:
            _strip(tenant)
        return len(seen)

    _table()
    cost()  # прогрев: разовые запросы процесса
    first = cost()
    for _n in range(12):
        _table()
    assert cost() == first


def test_home_stays_cached_and_the_strip_stays_fresh(settings, monkeypatch, morning):
    from django.contrib.sessions.backends.cache import SessionStore

    settings.PUBLIC_PAGE_CACHE_TTL = 60
    tenant = _tenant()
    dish = _today_dish("Kotelett")
    _table()

    def home():
        request = _req("/", tenant)
        request.session = SessionStore()  # гость без сессии — только он попадает в кэш
        request.META["HTTP_HOST"] = f"{tenant.slug}.siteadaptor.de"
        return public_views.storefront_home(request).content.decode()

    assert "Heute gibt es Kotelett" in home()
    Product.objects.filter(pk=dish.pk).update(name={"de": "Lachs"})
    html = home()
    assert "Heute gibt es Kotelett" in html and "18:00" not in html
    assert ">18:00<" in _strip(tenant).content.decode()
    AvailabilityRule.objects.all().delete()
    assert ">18:00<" not in _strip(tenant).content.decode()


def test_party_is_clamped(morning):
    tenant = _tenant()
    _table(seats=2)
    assert "gaeste=2" in _strip(tenant, "?gaeste=999").content.decode()
    assert _strip(tenant, "?gaeste=abc").status_code == 200


def test_times_keep_distance_and_limit(morning):
    _table(seats=4, start=time(12, 0), end=time(22, 0))
    from apps.booking import table_rules

    found = free_tables.today_times(2, list(table_rules.online_tables()))
    assert 0 < len(found) <= free_tables.MAX_TIMES
    assert all(b - a >= free_tables.STEP for a, b in zip(found, found[1:], strict=False))


def test_strip_has_its_own_limit(monkeypatch, morning):
    tenant = _tenant()
    _table()
    monkeypatch.setattr("apps.core.ratelimit.hit", lambda *a, **kw: True)
    assert _strip(tenant).status_code == 429


def test_excerpt_is_short_and_leads_to_the_card():
    tenant = _tenant()
    for n in range(4):
        cat = _category(f"Teil{n}", n)
        for i in range(6):
            _dish(f"G{n}-{i}", cat)
    html = _home(tenant)
    part = html[html.index("data-sk-excerpt") : html.index("Speisekarte öffnen")]
    assert part.count("sk-excerpt-title") == menu_card.EXCERPT_SECTIONS
    assert part.count('class="sk-row') <= menu_card.EXCERPT_SECTIONS * menu_card.EXCERPT_ROWS
    assert Product.objects.count() == 24


def test_first_screen_photo_is_the_dish_and_has_no_rival():
    tenant = _tenant(hero_image="/media/saal.webp")
    dish = _today_dish("Kotelett")
    Product.objects.filter(pk=dish.pk).update(images=[{"url": "/media/kotelett.webp"}])
    html = _home(tenant)
    assert 'src="/media/kotelett.webp" alt="Kotelett" fetchpriority="high"' in html
    assert 'rel="preload" as="image"' not in html

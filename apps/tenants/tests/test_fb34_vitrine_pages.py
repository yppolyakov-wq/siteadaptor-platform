"""FB-34.40–.44: дизайн «Tortenvitrine» — лента «Gäste» на главной, в списке и на странице торта;
чужие дизайны прежние."""

import re
from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.utils.formats import date_format

from apps.catalog import guest_marks, vitrine_page
from apps.catalog.models import (
    Category,
    Combo,
    ComboGroup,
    ComboOption,
    OptionType,
    OptionValue,
    ProductVariant,
    VariantOption,
)
from apps.catalog.tests.factories import ProductFactory
from apps.collections.models import Collection
from apps.orders import pickup_choice, pickup_slots
from apps.orders import public_views as orders_views
from apps.promotions import public_views
from apps.tenants import siteconfig, sitetemplates
from apps.tenants.tests.test_fb34_backplan_pages import _add, _post
from apps.tenants.tests.test_fb34_theke_pages import _get, _tenant

pytestmark = pytest.mark.django_db
SIZES = ((8, "20 cm", "38"), (12, "24 cm", "52"), (16, "28 cm", "68"), (20, "32 cm", "84"))


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _shop(**kw):
    tenant = _tenant(look="vitrine", **kw)
    tenant.site_config["design"]["layout"] = "vitrine"
    return tenant


def _day(offset):
    return timezone.localdate() + timedelta(days=offset)


def _cake(name="Blutorange", sizes=SIZES, own_price=True, **kw):
    category, _new = Category.objects.get_or_create(
        slug="torten", defaults={"name": {"de": "Torten"}}
    )
    kw.setdefault("base_price", Decimal("38"))
    cake = ProductFactory(name={"de": name}, category=category, **kw)
    for i, (n, size, price) in enumerate(sizes):
        ProductVariant.objects.create(
            product=cake,
            label=f"{n} Gäste · {size}" if isinstance(n, int) else n,
            size=size,
            price=Decimal(price) if own_price else None,
            sort_order=i,
        )
    return cake


def _home(tenant, **kw):
    return _get(public_views.storefront_home, tenant, **kw)[1]


def _list(tenant, query="", **kw):
    return _get(public_views.product_list, tenant, path=f"/sortiment/{query}", **kw)[1]


def _page(tenant, cake, query="", **kw):
    return _get(public_views.product_detail, tenant, f"/{query}", pk=cake.pk, **kw)[1]


def _h1(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", re.search(r"<h1.*?</h1>", html, re.S)[0]))


def _card(html, name):
    cards = re.findall(r'<li class="vt-card">.*?</li>', html, re.S)
    return next(c for c in cards if name in c)


def _checked(html, name):
    found = re.findall(rf'<input type="radio"[^>]*name="{name}"[^>]*>', html)
    return [re.search(r'value="([^"]*)"', i)[1] for i in found if " checked" in i]


# деления ленты


@pytest.mark.parametrize(
    ("label", "size", "found"),
    [
        ("12 Gäste", "", 12),
        ("12 Gäste · 24 cm", "24 cm", 12),
        ("12 Personen", "", 12),
        ("", "12 Personen", 12),
        ("für 12 Gäste", "", None),
        ("24 cm", "24 cm", None),
        ("12 Stück", "", None),
        ("12", "", None),
        ("10–12 Personen", "", None),
        ("0 Gäste", "", None),
        ("M", "M", None),
    ],
)
def test_guests_only_where_the_shop_says_so(label, size, found):
    cake = ProductFactory()
    variant = ProductVariant.objects.create(product=cake, label=label, size=size)
    assert guest_marks.guests_of(variant) == found


def test_own_option_of_the_shop_names_the_guests():
    kind = OptionType.objects.create(code="gaste", name="Gäste")
    cake = ProductFactory()
    for n in ("8", "12 Gäste"):
        variant = ProductVariant.objects.create(product=cake, label=f"v{n}", price=Decimal("5"))
        value = OptionValue.objects.create(option_type=kind, value=n)
        VariantOption.objects.create(variant=variant, option_type=kind, value=value)
    assert [m["n"] for m in guest_marks.marks_of(cake)] == [8, 12]


@pytest.mark.parametrize(
    "sizes",
    [
        ((8, "20 cm", "38"),),
        ((8, "20 cm", "38"), ("Blech", "40 cm", "52")),
        ((12, "Mango", "38"), (12, "Zitrone", "39")),
        tuple((n, f"{n} cm", "9") for n in range(4, 22, 2)),
    ],
)
def test_no_tape_without_clear_numbers(sizes):
    assert guest_marks.marks_of(_cake(sizes=sizes)) == []


def test_pick_is_exact_then_bigger_then_the_biggest():
    marks = guest_marks.marks_of(_cake())
    got = [
        (guest_marks.pick(marks, n)[0]["n"], guest_marks.pick(marks, n)[1]) for n in (12, 13, 99)
    ]
    assert got == [(12, ""), (16, "more"), (20, "less")]
    marks[2]["on"] = False
    assert guest_marks.pick(marks, 13)[0]["n"] == 20


@pytest.mark.parametrize("raw", ["", "abc", "-1", "0", "9999", "1e2", "١٢", None])
def test_garbage_is_not_a_number(raw):
    assert guest_marks.parse(raw) is None


# главная


def test_bundle_sets_the_layout():
    tenant = _tenant(look="")
    assert sitetemplates.apply_bundle(tenant, "vitrine")
    assert vitrine_page.is_on(siteconfig.normalize(tenant.site_config))


def test_home_starts_with_the_tape():
    _cake()
    html = _home(_shop())
    assert "Zwölf Gäste, eine Torte" in _h1(html)
    assert _checked(html, "gaeste") == ["12"]
    assert 'method="get" action="/sortiment/"' in html
    assert html.count('class="vt-mark"') == 4
    assert "84,00" in html or "84.00" in html


def test_home_without_sizes_for_guests_stays_usual():
    _cake(sizes=())
    html = _home(_shop())
    assert "data-vt-start" not in html and "Blutorange" in html


def test_home_is_shared_and_writes_nothing(settings):
    _cake()
    settings.PUBLIC_PAGE_CACHE_TTL = 60
    resp, _html = _get(public_views.storefront_home, _shop())
    assert not resp.cookies


def test_tape_moves_down_when_the_welcome_screen_is_off():
    _cake()
    html = _home(_shop(hero=False))
    assert html.count("data-vt-start") == 1


def test_sold_out_cake_is_not_the_first_screen():
    _cake("Prinzessin", is_featured=True).variants.update(stock_quantity=0)
    _cake("Blutorange")
    start = _home(_shop()).split("data-vt-start", 1)[1].split("</form>")[0]
    assert "Blutorange" in start and "Prinzessin" not in start


def test_occasions_are_the_collections_of_the_cakes():
    cake, other = _cake(), ProductFactory()
    party = Collection.objects.create(name="Taufe", slug="taufe")
    party.products.add(cake)
    Collection.objects.create(name="Ostern", slug="ostern").products.add(other)
    html = _home(_shop())
    assert 'value="taufe"' in html and 'value="ostern"' not in html


# список


def test_list_shows_the_price_for_the_guests():
    _cake()
    _cake("Rosenkleid", sizes=((10, "22 cm", "58"), (25, "36 cm", "112")))
    _cake("Klein", sizes=((2, "10 cm", "9"), (4, "12 cm", "15")))
    html = _list(_shop(), "?gaeste=12")
    assert _h1(html).strip() == "Für zwölf Gäste"
    assert re.search(r"52[,.]00", _card(html, "Blutorange"))
    assert "für 25 Gäste" in _card(html, "Rosenkleid")
    assert "reicht für 4 Gäste" in _card(html, "Klein")
    assert "gaeste=12" in _card(html, "Blutorange")


def test_list_without_guests_shows_from_prices():
    _cake()
    html = _list(_shop())
    assert re.search(r"38[,.]00", _card(html, "Blutorange")) and "data-vt-cakes" in html


@pytest.mark.parametrize(
    "query", ["?gaeste=abc", "?gaeste=-1", "?gaeste=9999", "?tag=quatsch", "?kollektion=%00"]
)
def test_garbage_in_the_address_is_ignored(query):
    _cake()
    assert "data-vt-cakes" in _list(_shop(), query)


def test_cake_that_needs_longer_says_from_when():
    _cake()
    _cake("Rosenkleid", order_lead_days=10)
    html = _list(_shop(), f"?gaeste=12&tag={_day(4).isoformat()}")
    assert "zwölf, am" in _h1(html)
    assert f"frühestens am {date_format(_day(10), 'j. F')}" in _card(html, "Rosenkleid")
    # день едет и к торту, который не успеет: его страница скажет «geht es nicht»
    assert "tag=" in _card(html, "Rosenkleid") and "tag=" in _card(html, "Blutorange")


def test_occasion_keeps_guests_and_day():
    cake, other = _cake(), _cake("Schokolade")
    Collection.objects.create(name="Taufe", slug="taufe").products.add(cake)
    html = _list(_shop(), "?kollektion=taufe&gaeste=12")
    cards = html.split("data-vt-cakes", 1)[1].split("</ul>")[0]
    assert cake.name["de"] in cards and other.name["de"] not in cards
    assert 'href="/sortiment/?gaeste=12"' in html
    assert "data-vt-cakes" not in _list(_shop(), "?kollektion=gibtsnicht")


@pytest.mark.parametrize("query", ["?q=blut", "?sort=name", "?nur_verfuegbar=1"])
def test_search_and_filters_are_the_usual_list(query):
    _cake()
    html = _list(_shop(), query)
    assert "data-vt-cakes" not in html and "Blutorange" in html


def test_own_idea_needs_the_request_form(monkeypatch):
    _cake()
    from apps.core import modules

    real = modules.is_module_active
    for on in (True, False):
        monkeypatch.setattr(
            modules,
            "is_module_active",
            lambda t, k, on=on, **kw: on if k == "jobs" else real(t, k, **kw),
        )
        assert ("vt-idea" in _list(_shop())) is on


def test_canonical_has_no_choice():
    _cake()
    html = _list(_shop(), "?gaeste=12")
    assert "gaeste" not in re.search(r'<link rel="canonical"[^>]*>', html)[0]


def _offered(html):
    return re.findall(r'<option value="(\d{4}-\d\d-\d\d)"', html)


def test_every_day_offered_on_the_home_page_works_in_the_list():
    """Ревью: список знал только самый быстрый и самый долгий торт и молча терял день."""
    _cake("Drei", order_lead_days=3)
    _cake("Fuenf", order_lead_days=5)
    _cake("Weit", order_lead_days=3, order_ahead_days=60, is_featured=True)
    tenant = _shop()
    days = _offered(_home(tenant))
    assert days[-1] >= _day(40).isoformat()
    for day in (days[0], days[-1]):
        html = _list(tenant, f"?gaeste=12&tag={day}")
        assert "zwölf, am" in _h1(html) and f"tag={day}" in _card(html, "Weit")


def test_home_offers_the_day_of_the_fastest_cake():
    _cake("Langsam", order_lead_days=10, is_featured=True)
    _cake("Schnell", order_lead_days=1, is_featured=True)
    assert _offered(_home(_shop()))[0] < _day(9).isoformat()


def test_day_stays_when_the_occasion_has_only_other_cakes():
    _cake("Weit", order_ahead_days=60)
    near = _cake("Nah")
    Collection.objects.create(name="Taufe", slug="taufe").products.add(near)
    html = _list(_shop(), f"?kollektion=taufe&tag={_day(40).isoformat()}")
    assert "an diesem Tag nicht" in _card(html, "Nah") and f"{_day(40).day}." in _h1(html)


def test_impossible_day_is_named_not_dropped():
    _cake(order_lead_days=5)
    html = _list(_shop(), f"?gaeste=12&tag={_day(1).isoformat()}")
    assert "Das geht nicht" in html and "Für zwölf Gäste" in _h1(html)
    assert "Das geht nicht" not in _list(_shop(), f"?gaeste=12&tag={_day(6).isoformat()}")


def test_more_goods_than_one_look_still_show_the_cakes(monkeypatch):
    monkeypatch.setattr(vitrine_page, "SCAN", 2)
    _cake()
    for i in range(5):
        ProductFactory(name={"de": f"A{i}"})
    html = _list(_shop(), "?gaeste=12")
    assert "data-vt-cakes" in html and "zwölf" in _h1(html) and "A0" in html


def test_card_keeps_the_guests_that_were_asked():
    _cake()
    assert "gaeste=30" in _card(_list(_shop(), "?gaeste=30"), "Blutorange")


def test_named_day_travels_to_a_cake_that_cannot_make_it():
    """Повторное ревью: карточка говорила «frühestens…», а страница торта о дне уже не знала."""
    _cake("Schnell")
    slow = _cake("Langsam", order_lead_days=10)
    wanted = _day(4).isoformat()
    assert f"tag={wanted}" in _card(_list(_shop(), f"?tag={wanted}"), "Langsam")
    near = re.findall(r'href="[^"]*tag=([^"&]*)', _page(_shop(), slow, f"?tag={wanted}"))
    assert near and set(near) == {wanted}


def test_day_only_a_sold_out_cake_could_make_is_not_offered():
    _cake("Nah", order_ahead_days=5)
    _cake("Weit", sold_out_until=_day(90), order_ahead_days=60)
    offered = _offered(_list(_shop(), "?gaeste=12"))
    assert offered and offered[-1] <= _day(6).isoformat()


def test_no_word_about_another_day_when_there_is_none_to_choose():
    tenant = _tenant(look="vitrine", hours={})
    tenant.site_config["design"]["layout"] = "vitrine"
    _cake()
    assert "Das geht nicht" not in _list(tenant, f"?tag={_day(3).isoformat()}")


@pytest.mark.parametrize(
    "name", ["q", "marke", "zustand", "kategorie", "groesse", "farbe", "herkunft", "kollektion"]
)
def test_nul_in_a_filter_is_ignored(name):
    _cake()
    assert "Blutorange" in _list(_shop(), f"?{name}=%00")


# страница торта


def test_cake_page_says_that_the_named_day_is_not_possible():
    cake = _cake(order_lead_days=10)
    wanted = _day(4)
    html = _page(_shop(), cake, f"?tag={wanted.isoformat()}")
    assert "geht es nicht" in html and date_format(wanted, "l, j. F") in html
    assert "geht es nicht" not in _page(_shop(), cake, f"?tag={_day(11).isoformat()}")
    assert "geht es nicht" not in _page(_shop(), cake)


def test_cake_page_warns_before_moving_the_day_of_the_cart():
    fast, slow = _cake("Schnell"), _cake("Langsam", order_lead_days=10)
    size = fast.variants.first()
    session = {"cart": {f"{fast.pk}:{size.pk}": 1}, pickup_choice.DAY_KEY: _day(3).isoformat()}
    html = _page(_shop(), slow, session=session)
    assert "geht es nicht" in html and "für Ihre ganze Auswahl" in html


def test_past_day_in_the_address_does_not_hide_the_day_of_the_cart():
    slow = _cake("Langsam", order_lead_days=10)
    session = {pickup_choice.DAY_KEY: _day(3).isoformat()}
    html = _page(_shop(), slow, f"?tag={_day(-2).isoformat()}", session=session)
    assert "geht es nicht" in html and date_format(_day(3), "l, j. F") in html


def test_cart_with_only_a_set_is_warned_too():
    bread = ProductFactory(name={"de": "Brot"})
    combo = Combo.objects.create(name="Frühstück", price=Decimal("9"))
    group = ComboGroup.objects.create(combo=combo, label="Brot")
    option = ComboOption.objects.create(group=group, product=bread)
    slow = _cake("Langsam", order_lead_days=10)
    session = {
        "combo_cart": {f"{combo.pk}|{option.pk}": 1},
        pickup_choice.DAY_KEY: _day(3).isoformat(),
    }
    assert "für Ihre ganze Auswahl" in _page(_shop(), slow, session=session)


def test_bigger_size_is_explained():
    cake = _cake()
    cake.variants.filter(label__startswith="12 ").update(stock_quantity=0)
    assert "Für 12 Gäste gibt es gerade keine eigene Größe" in _page(_shop(), cake, "?gaeste=12")
    assert "keine eigene Größe" not in _page(_shop(), cake, "?gaeste=16")


def test_unit_price_is_shown_with_and_without_the_tape():
    """PAngV: цена за килограмм у размеров, как в «Theke»."""
    cookies = _cake("Kekse", sizes=(("Klein", "", "5"), ("Groß", "", "5")), unit="g")
    cake = _cake(unit="g")
    for p in (cookies, cake):
        p.variants.update(content_amount=Decimal("500"))
    assert re.search(r"10[.,]00 €/kg", _page(_shop(), cookies))
    assert re.search(r"104[.,]00 €/kg", _page(_shop(), cake, "?gaeste=12"))
    assert re.search(r"104[.,]00 €/kg", _card(_list(_shop(), "?gaeste=12"), "Blutorange"))
    assert re.search(r"104[.,]00 €/kg", _home(_shop()))


def test_cart_asks_for_the_day_only_where_it_can_be_chosen():
    cake = _cake()
    session = {"cart": {f"{cake.pk}:{cake.variants.first().pk}": 1}}
    shops = ((_shop(slots=None), session), (_shop(), {**session, "table": "4"}))
    for tenant, kept in shops:
        html = _get(orders_views.cart_view, tenant, "/warenkorb/", session=kept)[1]
        assert "Wann ist das Fest?" not in _h1(html)


def test_empty_cart_does_not_ask_for_the_day():
    assert "Wann ist das Fest?" not in _h1(_get(orders_views.cart_view, _shop(), "/warenkorb/")[1])


def test_tape_picks_the_size_from_the_address():
    cake = _cake()
    sizes = {v.label: str(v.pk) for v in cake.variants.all()}
    assert _checked(_page(_shop(), cake, "?gaeste=16"), "variant") == [sizes["16 Gäste · 28 cm"]]
    html = _page(_shop(), cake, "?gaeste=30")
    assert _checked(html, "variant") == [sizes["20 Gäste · 32 cm"]] and "reicht für 20" in html


def test_sold_out_size_cannot_be_chosen():
    cake = _cake()
    cake.variants.filter(label__startswith="12 ").update(stock_quantity=0)
    html = _page(_shop(), cake, "?gaeste=12")
    sold = str(cake.variants.get(label__startswith="12 ").pk)
    assert sold not in _checked(html, "variant")
    assert re.search(rf'value="{sold}"[^>]*disabled', html)


@pytest.mark.parametrize("lead", [0, 3, 10])
def test_days_start_with_the_first_possible_one(lead):
    html = _page(_shop(), _cake(order_lead_days=lead))
    days = re.findall(r'name="bake_day" value="([^"]+)"', html)
    assert _checked(html, "bake_day") == [days[0]]
    assert days[0] >= _day(lead).isoformat()


def test_later_day_from_the_address_stays_chosen():
    cake = _cake(order_lead_days=1, order_ahead_days=20)
    day = _day(15).isoformat()
    html = _page(_shop(), cake, f"?tag={day}")
    assert _checked(html, "bake_day") == [day]
    assert re.search(r'<details class="vt-later"\s+open', html)


def test_full_day_is_called_full(monkeypatch):
    cake, tenant, real = _cake(), _shop(), pickup_slots.slots_for

    def full(*a, **kw):
        out = []
        for day, row in real(*a, **kw):
            row = [(at, 0) for at, _left in row] if day == _day(2) else row
            if day != _day(2) or kw.get("with_full"):
                out.append((day, row))
        return out

    monkeypatch.setattr(pickup_slots, "slots_for", full)
    html = _page(tenant, cake)
    cell = html.split(f'value="{_day(2).isoformat()}"', 1)[1].split("</label>")[0]
    assert "voll" in cell and "disabled" in cell


def test_inscription_is_a_plain_field():
    cake = _cake(inscription_max=30)
    html = _page(_shop(), cake)
    assert "data-vt-write" in html and "textContent" in html and "Im Preis enthalten" in html
    assert "data-vt-write" not in _page(_shop(), _cake("Ohne"))


def test_cake_goes_to_the_cart_with_size_day_and_words():
    cake = _cake(order_lead_days=3, inscription_max=30)
    size = cake.variants.get(label__startswith="16 ")
    tenant = _shop()
    req = _add(
        tenant, cake, variant=str(size.pk), bake_day=_day(4).isoformat(), inscription="Für T"
    )
    html = _get(orders_views.cart_view, tenant, "/warenkorb/", session=dict(req.session))[1]
    assert "Wann ist das Fest?" in _h1(html)
    assert "16 Gäste" in html and "Für T" in html
    for wrong in ("Anzahlung", "Kostenlos", "kostenlos ändern", "bp-week"):
        assert wrong not in html
    assert pickup_choice.current_day(req) == _day(4)


def test_cart_says_when_the_day_does_not_fit():
    cake = _cake(order_lead_days=3)
    size = cake.variants.first()
    session = {"cart": {f"{cake.pk}:{size.pk}": 1}, pickup_choice.DAY_KEY: _day(1).isoformat()}
    html = _get(orders_views.cart_view, _shop(), "/warenkorb/", session=session)[1]
    assert "Das geht nicht" in html


def test_order_before_the_lead_time_is_refused():
    from apps.orders.models import Order

    tenant, cake = _shop(), _cake(sizes=(), order_lead_days=3)
    grid = dict(pickup_slots.slots_for(tenant))
    _post(tenant, cake, pickup_slot=grid[_day(1)][0][0].isoformat())
    assert not Order.objects.exists()


def test_table_guest_and_shop_without_windows_still_get_the_page():
    cake = _cake()
    assert "data-vt-box" in _page(_shop(slots=None), cake)
    html = _page(_shop(), cake, session={"table": "4"})
    assert "data-vt-box" in html and 'name="bake_day"' not in html


# цена


def test_shown_price_is_the_cart_price_under_a_promotion():
    from apps.promotions.tests.factories import PromotionFactory

    cake = _cake(own_price=False, base_price=Decimal("40"))
    PromotionFactory(product=cake, status="active", discount_percent=25)
    size = cake.variants.get(label__startswith="12 ")
    url = f"/?product={cake.pk}&variant={size.pk}&qty=1"
    total = _get(orders_views.cart_price, _shop(), url)[1]
    price = re.search(r"\d+[.,]\d\d", total)[0].replace(",", ".")
    tape = _page(_shop(), cake).split('class="vt-marks"', 1)[1].split("vt-now", 1)[0]
    shown = {x.replace(",", ".") for x in re.findall(r"\d+[.,]\d\d", tape)}
    assert shown == {price} == {"30.00"}


# меню, скорость, чужие дизайны


def test_menu_shows_cakes_as_arches():
    from apps.tenants.tests.test_fb34_theke_design import _menu

    _cake()
    html = _menu(_shop(), "torten")
    assert "Welche Torte?" in html and "vt-arch" in html


@pytest.mark.parametrize("view", ["home", "list"])
def test_queries_do_not_grow_with_cakes(view):
    tenant = _shop()
    show = {"home": _home, "list": lambda t: _list(t, f"?gaeste=12&tag={_day(4).isoformat()}")}[
        view
    ]
    for i in range(9):  # больше, чем карточек в секции
        _cake(f"Torte {i}", order_lead_days=i % 2)
    show(tenant)
    with CaptureQueriesContext(connection) as few:
        show(tenant)
    for i in range(12):
        _cake(f"Neue {i}", order_lead_days=i % 2)
    with CaptureQueriesContext(connection) as many:
        show(tenant)
    assert len(many) <= len(few), {q["sql"][:200] for q in many} - {q["sql"][:200] for q in few}


def test_other_goods_with_a_lead_time_cost_no_query_each():
    """Ревью: прочие товары считали окна каждый сам, пока у окон есть предел."""
    tenant = _shop()
    tenant.site_config["pickup_slots"]["capacity"] = 6
    _cake()
    day = f"?tag={_day(3).isoformat()}"
    for i in range(3):
        ProductFactory(name={"de": f"Alt {i}"}, order_lead_days=20)
    _list(tenant, day)
    with CaptureQueriesContext(connection) as few:
        _list(tenant, day)
    for i in range(15):
        ProductFactory(name={"de": f"Neu {i}"}, order_lead_days=20)
    with CaptureQueriesContext(connection) as many:
        _list(tenant, day)
    assert len(many) <= len(few)


@pytest.mark.parametrize("view", ["home", "list"])
def test_old_sold_out_marks_cost_no_query_each(view):
    """Повторное ревью: отметка «ausverkauft» сама не стирается — прошедшие даты не повод считать."""
    tenant = _shop()
    tenant.site_config["pickup_slots"]["capacity"] = 6
    show = {"home": _home, "list": _list}[view]
    for i in range(9):
        _cake(f"Torte {i}", order_lead_days=2)
    show(tenant)
    with CaptureQueriesContext(connection) as few:
        show(tenant)
    for i in range(10):
        _cake(f"Neu {i}", order_lead_days=2, sold_out_until=_day(-3 - i))
    with CaptureQueriesContext(connection) as many:
        show(tenant)
    assert len(many) <= len(few)


def test_menu_finds_the_cakes_behind_many_other_goods(monkeypatch):
    from apps.tenants.tests.test_fb34_theke_design import _menu

    monkeypatch.setattr(vitrine_page, "SCAN", 2)
    _cake()
    for i in range(5):
        ProductFactory(name={"de": f"A{i}"}, category=Category.objects.get(slug="torten"))
    assert "vt-arch" in _menu(_shop(), "torten")


@pytest.mark.parametrize("look", ["", "theke", "backplan"])
def test_other_designs_have_nothing_of_it(look):
    cake = _cake()
    tenant = _tenant(look=look)
    if look == "backplan":
        tenant.site_config["design"]["layout"] = "backplan"
    for html in (_home(tenant), _list(tenant, "?gaeste=12"), _page(tenant, cake)):
        assert 'class="vt-' not in html


def test_russian_page_keeps_digits():
    from django.utils import translation

    _cake()
    with translation.override("ru"):
        assert vitrine_page.words(12) == "12"
    assert vitrine_page.words(1) == "1" and vitrine_page.words(21) == "21"

"""FB-34.31–.34: дизайн «Backplan» — сетка «хлеб × день» на главной и в витрине, день на странице
хлеба, общий день в корзине; чужие дизайны прежние."""

import json
import re
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.utils.formats import date_format

from apps.catalog import backplan_page
from apps.catalog.models import Category, Product, ProductVariant
from apps.catalog.tests.factories import ProductFactory
from apps.core import closures
from apps.orders import pickup_choice, preorder
from apps.orders import public_views as orders_views
from apps.promotions import public_views
from apps.tenants import siteconfig, sitetemplates
from apps.tenants.tests.test_fb34_theke_design import _request
from apps.tenants.tests.test_fb34_theke_pages import SLOTS, _get, _tenant

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _shop(**kw):
    tenant = _tenant(look="backplan", **kw)
    tenant.site_config["design"]["layout"] = "backplan"
    return tenant


def _day(offset):
    return timezone.localdate() + timedelta(days=offset)


def _bread(name, offsets=(), **kw):
    """Хлеб с днями выпечки «через N дней от сегодня»; () — каждый день."""
    category, _new = Category.objects.get_or_create(
        slug=kw.pop("slug", "brote"), defaults={"name": {"de": "Brote"}}
    )
    days = sorted(_day(i).weekday() for i in offsets)
    return ProductFactory(name={"de": name}, category=category, available_weekdays=days, **kw)


def _home(tenant, **kw):
    return _get(public_views.storefront_home, tenant, **kw)[1]


def _plan(tenant, path="/sortiment/", **kw):
    return _get(public_views.product_list, tenant, path=path, **kw)[1]


def _page(tenant, product, path="", **kw):
    return _get(public_views.product_detail, tenant, path or "/", pk=product.pk, **kw)[1]


# главная


def test_bundle_sets_the_layout():
    tenant = _tenant(look="")
    assert sitetemplates.apply_bundle(tenant, "backplan")
    assert backplan_page.is_on(siteconfig.normalize(tenant.site_config))


def test_bread_of_the_day_is_the_rarest_one_baked_today():
    _bread("Bauernlaib", range(6))
    _bread("Roggenlaib", (0, 3))
    _bread("Rosinenbrot", (3,))
    html = _home(_shop())
    title = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S).group(1)
    assert "gibt es Roggenlaib" in title
    assert html.count("bp-today") == 4  # шапка столбца и три хлеба


def test_today_without_bread_names_the_next_day():
    _bread("Rosinenbrot", (2,))
    html = _home(_shop())
    title = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S).group(1)
    assert title == f"{date_format(_day(2), 'l')} gibt es Rosinenbrot"


def test_closed_today_and_sold_out_bread_are_not_promised(monkeypatch):
    _bread("Roggenlaib", (0, 3))
    monkeypatch.setattr(closures, "closed_days", lambda *a, **k: {_day(0): "zu"})
    ctx = _home(_shop())
    assert "bp-zu" in ctx.split("</thead>")[0] or ">zu<" in ctx
    monkeypatch.undo()
    _bread("Walnussbrot", (0,), sold_out_until=_day(0))
    assert "gibt es Walnussbrot" not in _home(_shop())


def test_next_baking_day_has_its_own_tiles():
    _bread("Roggenlaib", (0,))
    _bread("Saatenbrot", (1,))
    html = _home(_shop())
    block = html.split("data-bp-next", 1)[1].split("</section>")[0]
    assert "Morgen aus dem Ofen" in block and "Saatenbrot" in block and "Roggenlaib" not in block


def test_shop_without_baking_days_keeps_the_usual_home():
    _bread("Bauernlaib")
    html = _home(_shop())
    assert "data-bp-week" not in html and "Bauernlaib" in html


def test_week_moves_down_when_the_welcome_screen_is_off():
    _bread("Roggenlaib", (0, 3))
    html = _home(_shop(hero=False))
    assert html.count("data-bp-week") == 1 and "data-bp-start" not in html


def test_every_row_leads_to_the_bread_in_the_plan():
    bread = _bread("Roggenlaib", (0, 3))
    assert f"?brot={bread.pk}#brot-{bread.pk}" in _home(_shop())


@pytest.mark.parametrize("view", ["home", "plan"])
def test_queries_do_not_grow_with_breads(view):
    tenant, show = _shop(), {"home": _home, "plan": _plan}[view]
    for i in range(9):  # больше, чем карточек в секции: дальше растёт только план
        _bread(f"Brot {i}", (i % 7, i % 7 + 2), base_price=Decimal("5"))
        _bread(f"Semmel {i}", base_price=Decimal("1"))
    show(tenant)
    with CaptureQueriesContext(connection) as few:
        show(tenant)
    for i in range(8):
        _bread(f"Laib {i}", (i % 7,), base_price=Decimal("5"))
        _bread(f"Weck {i}", base_price=Decimal("1"))
    with CaptureQueriesContext(connection) as many:
        show(tenant)
    assert len(many) <= len(few), {q["sql"][:200] for q in many} - {q["sql"][:200] for q in few}


@pytest.mark.parametrize("view", ["home", "plan"])
def test_long_lead_breads_cost_no_query_each(view):
    """Ревью безопасности: у окон есть предел, срок дольше дней магазина — окна считал каждый хлеб."""
    tenant, show = _shop(), {"home": _home, "plan": _plan}[view]
    tenant.site_config["pickup_slots"]["capacity"] = 6
    for i in range(9):
        _bread(f"Brot {i}", (i % 7, i % 7 + 2), order_lead_days=20)
        _bread(f"Semmel {i}", order_lead_days=20)
    show(tenant)
    with CaptureQueriesContext(connection) as few:
        show(tenant)
    for i in range(12):
        _bread(f"Laib {i}", (i % 7,), order_lead_days=20)
    with CaptureQueriesContext(connection) as many:
        show(tenant)
    assert len(many) <= len(few)


# витрина-план


def test_plan_lists_breads_by_day_and_the_rest_below():
    _bread("Roggenlaib", (0, 3))
    _bread("Laugenbrezel", slug="broetchen")
    html = _plan(_shop())
    plan, rest = html.split("data-bp-plan", 1)[1].split("Immer da, ohne Plan", 1)
    assert "Roggenlaib" in plan and "Laugenbrezel" not in plan and "Laugenbrezel" in rest
    assert 'role="columnheader"' in plan and plan.count('role="cell"') == 8


def test_chosen_bread_opens_without_scripts():
    bread = _bread("Roggenlaib", (1, 4))
    other = _bread("Saatenbrot", (2,))
    html = _plan(_shop(), f"/sortiment/?brot={bread.pk}")
    row = html.split(f'id="brot-{bread.pk}"', 1)[1].split(f'id="brot-{other.pk}"')[0]
    assert 'aria-current="true"' in row and "Bestellen bis" in row
    assert f'name="bake_day" value="{_day(1).isoformat()}"' in row
    assert html.count("bp-row bp-on") == 1


@pytest.mark.parametrize("raw", ["x", "0", "'%00", "00000000-0000-0000-0000-000000000000"])
def test_unknown_bread_in_the_address_is_ignored(raw):
    _bread("Roggenlaib", (0,))
    html = _plan(_shop(), f"/sortiment/?brot={raw}")
    assert "data-bp-plan" in html and "bp-row bp-on" not in html


def test_bread_with_choices_goes_to_its_page_with_the_day():
    bread = _bread("Roggenlaib", (1,))
    ProductVariant.objects.create(product=bread, label="Halb", price="3.50")
    html = _plan(_shop(), f"/sortiment/?brot={bread.pk}")
    assert f"?tag={_day(1).isoformat()}" in html and 'name="bake_day"' not in html


def test_search_keeps_the_usual_list():
    _bread("Roggenlaib", (0,))
    assert "data-bp-plan" not in _plan(_shop(), "/sortiment/?q=rogg")
    assert "data-bp-plan" not in _plan(_shop(), "/sortiment/?sort=name")


@pytest.mark.parametrize("look", ["", "theke", "katalog"])
def test_other_designs_do_not_render_the_plan(look):
    bread = _bread("Roggenlaib", (0,))
    tenant = _tenant(look=look)
    for html in (_home(tenant), _plan(tenant), _page(tenant, bread)):
        assert "bp-" not in html


# страница хлеба


def test_day_is_the_first_choice_on_the_page():
    bread = _bread("Roggenlaib", (1, 4))
    html = _page(_shop(), bread)
    form = html.split("data-tk-buy", 1)[1].split("</form>")[0]
    assert form.index('name="bake_day"') < form.index('name="qty"')
    days = re.findall(r'name="bake_day" value="([\d-]+)"[^>]*?( checked)?( disabled)?>', form)
    assert [d for d, _c, off in days if not off] == [_day(1).isoformat(), _day(4).isoformat()]
    assert [d for d, on, _o in days if on] == [_day(1).isoformat()]


def test_day_from_the_address_and_from_the_session_is_kept():
    bread = _bread("Roggenlaib", (1, 4))
    tenant, far = _shop(), _day(4).isoformat()
    checked = rf'value="{far}" id="bp-day-5" checked'
    assert re.search(checked, _page(tenant, bread, f"/?tag={far}"))
    assert re.search(checked, _page(tenant, bread, session={pickup_choice.DAY_KEY: far}))
    wrong = _page(tenant, bread, f"/?tag={_day(2).isoformat()}")  # в этот день его не пекут
    assert re.search(rf'value="{_day(1).isoformat()}" id="bp-day-2" checked', wrong)


def test_cake_with_a_long_lead_starts_at_its_first_day():
    bread = _bread("Festtagstorte", order_lead_days=10)
    html = _page(_shop(), bread)
    assert f'value="{_day(10).isoformat()}" id="bp-day-1" checked' in html
    assert f'value="{_day(0).isoformat()}"' not in html


def test_sold_out_bread_has_no_button():
    bread = _bread("Roggenlaib", (1,), stock_quantity=0)
    html = _page(_shop(), bread)
    assert "data-tk-buy" not in html and "data-tk-day" in html


def test_day_strip_is_hidden_where_no_day_is_chosen():
    bread = _bread("Roggenlaib", (0,))
    html = _page(_shop(slots=None), bread)
    assert 'name="bake_day"' not in html and "data-tk-buy" in html


# отложить на день


def _add(tenant, product, session=None, **post):
    from importlib import import_module

    from django.conf import settings as dj_settings
    from django.contrib.auth.models import AnonymousUser
    from django.contrib.messages.storage.fallback import FallbackStorage
    from django.test import RequestFactory

    req = RequestFactory().post("/", {"product": str(product.pk), "qty": "1", **post})
    req.tenant, req.user = tenant, AnonymousUser()
    req.session = import_module(dj_settings.SESSION_ENGINE).SessionStore()
    req.session.update(session or {})
    req._messages = FallbackStorage(req)
    orders_views.cart_add(req)
    return req


def test_put_aside_remembers_the_day_but_no_time():
    bread = _bread("Roggenlaib", (1,))
    req = _add(_shop(), bread, bake_day=_day(1).isoformat())
    assert pickup_choice.current_day(req) == _day(1)
    assert pickup_choice.current(req) is None and req.session["cart"]


@pytest.mark.parametrize("raw", ["", "gestern", "2020-01-01", "9999-12-31", "2027-13-40"])
def test_wrong_day_is_not_remembered(raw):
    req = _add(_shop(), _bread("Roggenlaib", (1,)), bake_day=raw)
    assert pickup_choice.DAY_KEY not in req.session
    # пустое поле — дня не спрашивали; невозможный день — отказ словами, а не хлеб без дня
    assert bool(req.session.get("cart")) is (raw == "")
    assert any("neu wählen" in str(m) for m in req._messages) is (raw != "")


def test_time_of_the_same_day_survives_and_of_another_is_dropped():
    from apps.orders import pickup_slots

    tenant, bread = _shop(), _bread("Roggenlaib", (1, 2))
    slot = dict(pickup_slots.slots_for(tenant))[_day(1)][0][0]
    had = {pickup_choice.SESSION_KEY: slot.isoformat()}
    same = _add(tenant, bread, had, bake_day=_day(1).isoformat())
    assert pickup_choice.current(same) is not None
    other = _add(tenant, bread, had, bake_day=_day(2).isoformat())
    assert pickup_choice.current(other) is None and pickup_choice.current_day(other) == _day(2)


def test_forgotten_after_the_order():
    req = _add(_shop(), _bread("Roggenlaib", (1,)), bake_day=_day(1).isoformat())
    pickup_choice.forget(req)
    assert pickup_choice.current_day(req) is None


# корзина


def _cart(tenant, *breads, **session):
    data = {"cart": {str(b.pk): 1 for b in breads}, **session}
    return _get(orders_views.cart_view, tenant, "/warenkorb/", session=data)[1]


def test_cart_offers_only_the_day_with_everything():
    rye, raisin = _bread("Roggenlaib", (1, 4)), _bread("Rosinenbrot", (4,))
    html = _cart(_shop(), rye, raisin, **{pickup_choice.DAY_KEY: _day(1).isoformat()})
    assert "gibt es alles" in re.search(r"<h1[^>]*>.*?</h1>", html, re.S).group(0)
    days = {
        preorder.timezone.localtime(preorder.datetime.fromisoformat(raw)).date()
        for raw in re.findall(r'name="pickup_slot"[^>]*? value="([^"]+)"', html)
    }
    assert days == {_day(4)}


def test_chosen_day_is_open_and_no_time_is_picked_for_the_guest():
    rye = _bread("Roggenlaib", (1, 4))
    html = _cart(_shop(), rye, **{pickup_choice.DAY_KEY: _day(4).isoformat()})
    tabs = re.findall(r'data-tk-tab="(\d)"[^>]*aria-pressed="(\w+)"', html)
    assert tabs == [("1", "false"), ("2", "true")]
    assert not re.search(r'name="pickup_slot"[^>]* checked', html)


def test_no_common_day_is_said_plainly():
    html = _cart(_shop(), _bread("Roggenlaib", (1,)), _bread("Rosinenbrot", (4,)))
    assert "An keinem Tag gibt es alles" in html and 'role="alert"' in html
    assert 'name="pickup_slot"' not in html and html.count("bp-dot") == 12


def test_full_or_missing_windows_do_not_break_the_cart():
    rye = _bread("Roggenlaib", (1,))
    for tenant in (_shop(slots=None), _shop(slots={**SLOTS, "days": 1})):
        assert "checkout-form" in _cart(tenant, rye)


def test_table_guest_is_not_asked_for_a_day():
    html = _cart(_shop(), _bread("Roggenlaib", (0,)), table="4")
    assert "data-bp-cart" not in html and 'name="pickup_slot"' not in html


def test_header_says_the_day_and_the_sum():
    bread = _bread("Roggenlaib", (1,), base_price=Decimal("6.80"))
    tenant = _shop()
    data = {"cart": {str(bread.pk): 1}, pickup_choice.DAY_KEY: _day(1).isoformat()}
    head = _plan(tenant, session=data).split("tk-pill-bag", 1)[1].split("</a>")[0]
    assert "zurückgelegt" in head and "6,80" in head


def test_empty_cart_does_not_ask_when():
    html = _cart(_shop())
    title = re.search(r"<h1[^>]*>.*?</h1>", html, re.S).group(0)
    assert "Zurückgelegt" in title and "Wann" not in title


def test_beside_the_bread_lies_only_what_is_baked_that_day():
    rye = _bread("Roggenlaib", (1,))
    _bread("Saatenbrot", (1, 3))
    _bread("Rosinenbrot", (4,))
    block = _page(_shop(), rye).split('data-sf-section="product_related"', 1)[1]
    assert "liegt daneben" in block and "Saatenbrot" in block and "Rosinenbrot" not in block


def _post(tenant, *breads, **post):
    from apps.orders.tests.test_fb34_theke_checkout import _call

    data = {"name": "Hanna", "email": "hanna@example.com", "phone": "0251 1", **post}
    return _call(orders_views.checkout, tenant, {"cart": {str(b.pk): 1 for b in breads}}, data)[1]


def test_order_for_a_day_without_one_of_the_breads_is_refused():
    from apps.orders import pickup_slots
    from apps.orders.models import Order

    tenant, rye, raisin = _shop(), _bread("Roggenlaib", (1, 4)), _bread("Rosinenbrot", (4,))
    grid = dict(pickup_slots.slots_for(tenant))
    _post(tenant, rye, raisin, pickup_slot=grid[_day(1)][0][0].isoformat())
    _post(tenant, rye, raisin)  # без дня и часа
    assert not Order.objects.exists()
    _post(tenant, rye, raisin, pickup_slot=grid[_day(4)][0][0].isoformat())
    assert Order.objects.count() == 1


def test_confirmation_says_when_to_come():
    from apps.orders.tests.test_fb34_theke_checkout import _call, _order

    _r, resp = _call(orders_views.order_confirmation, _shop(), code=_order().reference_code)
    main = resp.content.decode().split("<main", 1)[1].split("</main>")[0]
    assert "tk-ticket" in main and "Ihre Abholnummer" in main


def test_the_chosen_day_is_said_not_only_coloured():
    rye = _bread("Roggenlaib", (1, 4))
    html = _cart(_shop(), rye, **{pickup_choice.DAY_KEY: _day(4).isoformat()})
    head = html.split("data-bp-cart", 1)[1].split("</thead>")[0]
    now = re.search(r'data-bp-col="([\d-]+)"[^>]*aria-current="true"', head).group(1)
    assert now == _day(4).isoformat() and head.count("aria-current") == 1
    assert html.split('data-bp-tabs="', 1)[1].split('"')[0].split() == [
        _day(1).isoformat(),
        _day(4).isoformat(),
    ]


def test_plan_has_its_own_heading_and_days_say_what_to_choose():
    bread = _bread("Roggenlaib", (1,))
    html = _plan(_shop())
    assert html.index('<h2 id="bp-plan-t"') < html.index("<h3")
    legend = _page(_shop(), bread).split("<legend>", 1)[1].split("</legend>")[0]
    assert "Wann holen Sie ab?" in legend and "Gebacken" in legend


def test_untranslated_name_is_marked_german():
    from django.utils import translation

    _bread("Roggenlaib", (0, 3))
    _bread("Laugenbrezel")
    with translation.override("ru"):
        for html in (_home(_shop()), _plan(_shop())):
            assert '<span lang="de">' in html


# ревью .35: «можно ли положить» — одно правило для столика, занятых окон и корзины с пределом


def _form(html):
    return 'name="qty"' in html


def test_guest_at_a_table_can_order_from_the_bread_page():
    bread = _bread("Roggenlaib", (0,))
    assert _form(_page(_shop(), bread, session={"table": "4"}))


@pytest.mark.parametrize("why", ["voll", "keine Zeiten"])
def test_no_free_window_does_not_close_the_shop(why, monkeypatch):
    bread, tenant = _bread("Bauernlaib", range(7)), _shop()
    if why == "voll":
        monkeypatch.setattr("apps.orders.pickup_slots.slots_for", lambda *a, **kw: [])
    else:
        tenant.opening_hours_structured = {}
    html = _page(tenant, bread)
    assert _form(html) and "Zurzeit nicht zum Zurücklegen" not in html


def test_the_chosen_day_stays_when_another_bread_is_added():
    _bread("Saatenbrot", (1, 4))
    chosen = {pickup_choice.DAY_KEY: _day(4).isoformat()}
    html = _plan(_shop(), path=f"/sortiment/?brot={Product.objects.get().pk}", session=chosen)
    assert set(re.findall(r'name="bake_day" value="([^"]+)"', html)) == {_day(4).isoformat()}


def test_a_limited_item_in_the_cart_does_not_close_other_breads():
    roll = _bread("Brezel", order_ahead_days=2)
    rye = _bread("Roggenlaib", (4,))
    assert _form(_page(_shop(), rye, session={"cart": {str(roll.pk): 1}}))


def test_a_site_without_orders_does_not_refuse_every_bread():
    bread, tenant = _bread("Roggenlaib", (1,)), _shop()
    tenant.disabled_modules = [*(tenant.disabled_modules or []), "orders"]
    html = _page(tenant, bread)
    assert not _form(html) and "Zurzeit nicht zum Zurücklegen" not in html


def test_full_windows_are_not_called_a_baking_conflict(monkeypatch):
    from apps.orders import pickup_slots

    real = pickup_slots.slots_for
    busy = _day(4)
    monkeypatch.setattr(
        pickup_slots, "slots_for", lambda *a, **kw: [g for g in real(*a, **kw) if g[0] != busy]
    )
    rye, raisin = _bread("Roggenlaib", (4,)), _bread("Rosinenbrot", (4,))
    for breads in ((rye,), (rye, raisin)):
        html = _cart(_shop(), *breads)
        assert "Keine Abholzeit frei" in html and "nicht am selben Tag" not in html


def test_far_cake_keeps_the_chosen_day_and_offers_only_days_with_everything():
    cake = _bread("Torte", order_lead_days=10)
    rye = _bread("Roggenlaib", (13,))
    html = _cart(_shop(), cake, rye, **{pickup_choice.DAY_KEY: _day(13).isoformat()})
    picker = html.split('name="pickup_day"', 1)[1].split("</select>")[0]
    days = [d for d in re.findall(r'value="([^"]+)"', picker) if d]
    assert days and {date.fromisoformat(d).weekday() for d in days} == {_day(13).weekday()}
    assert f'value="{_day(13).isoformat()}" selected' in picker


def test_header_and_cart_do_not_promise_a_day_without_everything():
    rye, raisin = _bread("Roggenlaib", (1, 4)), _bread("Rosinenbrot", (4,))
    html = _cart(_shop(), rye, raisin, **{pickup_choice.DAY_KEY: _day(1).isoformat()})
    assert "Das geht nicht" in html
    request = _request(_shop(), {"cart": {str(raisin.pk): 1}, "pickup_day": _day(1).isoformat()})
    assert backplan_page.head(request, 1)["day"] is None


def test_a_day_a_week_away_is_named_with_its_date():
    from apps.tenants.templatetags.siteui import day_near

    far, near = _day(7), _day(6)
    assert f"{far.day}.{far.month}." in day_near(far) and "." not in day_near(near)


# ревью тихих сбоев


def _post_day(tenant, bread, day, session=None):
    from django.contrib.messages.storage.fallback import FallbackStorage
    from django.test import RequestFactory

    data = {"product": str(bread.pk), "qty": "1", "bake_day": day.isoformat()}
    request = RequestFactory().post("/", data, headers={"X-Requested-With": "fetch"})
    base = _request(tenant, session)
    request.tenant, request.user, request.session = tenant, base.user, base.session
    request._messages = FallbackStorage(request)
    return orders_views.cart_add(request), request


@pytest.mark.parametrize("offset", [4, 5])  # 4 — время заняли, 5 — в этот день не пекут
def test_a_lost_day_is_refused_aloud_and_nothing_is_added(offset, monkeypatch):
    from apps.orders import pickup_slots

    real, busy = pickup_slots.slots_for, _day(4)
    monkeypatch.setattr(
        pickup_slots, "slots_for", lambda *a, **kw: [g for g in real(*a, **kw) if g[0] != busy]
    )
    session = {pickup_choice.DAY_KEY: _day(1).isoformat()}
    response, request = _post_day(_shop(), _bread("Roggenlaib", (1, 4)), _day(offset), session)
    assert response.status_code == 400 and "neu wählen" in json.loads(response.content)["error"]
    assert not request.session.get("cart")
    assert request.session[pickup_choice.DAY_KEY] == _day(1).isoformat()


def test_sold_out_bread_is_not_promised_in_the_cart_or_the_headline():
    _bread("Bauernlaib", (0, 1, 2, 3))
    gone = _bread("Rosinenbrot", (0,), stock_quantity=0)
    html = _cart(_shop(), gone)
    assert "Nicht alles ist noch da" in html and 'name="pickup_slot"' not in html
    title = re.search(r"<h1[^>]*>(.*?)</h1>", _home(_shop()), re.S).group(1)
    assert "Rosinenbrot" not in title and "Bauernlaib" in title


def test_header_and_phone_button_promise_only_a_day_with_free_time(monkeypatch):
    from apps.orders import pickup_slots

    bread, real = _bread("Bauernlaib", range(7)), pickup_slots.slots_for
    session = {"cart": {str(bread.pk): 1}, pickup_choice.DAY_KEY: _day(3).isoformat()}
    name = date_format(_day(3), "l")
    assert f"Für {name}: ansehen" in _plan(_shop(), session=session)
    words = backplan_page.day_words(_request(_shop(), session))
    assert name in words["head"] and name in words["bar"] and words["short"]
    monkeypatch.setattr(
        pickup_slots, "slots_for", lambda *a, **kw: [g for g in real(*a, **kw) if g[0] != _day(3)]
    )
    assert f"Für {name}: ansehen" not in _plan(_shop(), session=session)
    assert backplan_page.day_words(_request(_shop(), session))["short"] == ""


def test_a_far_day_from_the_button_is_in_the_strip_and_chosen():
    bread = _bread("Rosinenbrot", (0,))
    tenant = _shop(slots={**SLOTS, "days": 10})
    html = _page(tenant, bread, path=f"/?tag={_day(7).isoformat()}")
    chosen = re.search(r'name="bake_day" value="([^"]+)"[^>]* checked', html)
    assert chosen and chosen.group(1) == _day(7).isoformat()

"""FB-34.60.9.4: «Wochenkarte» и страница блюда — показанный день и время совпадают с тем, что примет заказ."""

import re
from datetime import date
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.db import connections
from django.test import RequestFactory
from django.utils import translation

from apps.catalog import lunch_week
from apps.catalog.models import Product
from apps.catalog.tests.factories import ProductFactory
from apps.catalog.tests.test_fb34_60_lunch_week import HOURS, SLOTS, WED, _at, _dish, _plan
from apps.orders import public_views as orders
from apps.promotions import public_views
from apps.tenants import sitetemplates
from apps.tenants.templatetags import siteui
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db
THU = date(2027, 1, 14)


@pytest.fixture(autouse=True)
def _setup(settings, monkeypatch):  # noqa: F811
    settings.ROOT_URLCONF = "config.urls_tenant"
    _at(monkeypatch, WED)
    with translation.override("de"):
        yield


@pytest.fixture
def shop(monkeypatch):
    def make(slots=SLOTS, **config):
        config = {**({"pickup_slots": slots} if slots else {}), **config}
        tenant = TenantFactory(
            business_type="restaurant", opening_hours_structured=HOURS, site_config=config
        )
        sitetemplates.apply_bundle(tenant, "mittagstisch")
        tenant.refresh_from_db()
        monkeypatch.setattr(connections["default"], "tenant", tenant)
        return tenant

    return make


def _open(view, tenant, path, session=None, post=None, **kwargs):
    rf = RequestFactory()
    request = rf.get(path) if post is None else rf.post(path, post)
    request.tenant, request.user, request.session = tenant, AnonymousUser(), SessionStore()
    request.session.update(session or {})
    request._messages = FallbackStorage(request)
    return request, view(request, **kwargs)


def _page(view, tenant, path, session=None, **kwargs):
    return _open(view, tenant, path, session, **kwargs)[1].content.decode()


def _dish_page(tenant, name, query="", session=None):
    dish = Product.objects.get(name__de=name)
    url = dish.get_absolute_url() + query
    return _page(public_views.product_detail, tenant, url, session, pk=dish.pk)


def _times(html):
    return re.findall(r'name="pickup_slot" value="([^"]+)"([^>]*)>', html)


def test_the_link_of_a_day_opens_the_dish_on_that_day_and_the_cart_takes_it(shop):
    _plan()
    tenant = shop()
    page = _dish_page(tenant, "Korma", "?tag=2027-01-14")
    assert "Abholen am Do, 14.01. um" in page
    chosen = [value for value, rest in _times(page) if " checked" in rest]
    assert len(chosen) == 1 and all(v.startswith("2027-01-14") for v, _rest in _times(page))
    dish = Product.objects.get(name__de="Korma")
    post = {"product": str(dish.pk), "qty": "1", "pickup_slot": chosen[0]}
    request, _resp = _open(orders.cart_add, tenant, "/warenkorb/add/", post=post)
    assert request.session["cart"], [str(m) for m in request._messages]
    cart = _page(orders.cart_view, tenant, "/warenkorb/", dict(request.session))
    assert re.search(r'<option value="[^"]+" selected>Do, 14\.01\., 11:30', cart)


def test_a_lost_day_is_said_and_not_silently_changed(shop):
    _dish("Suppe", 0, 1, 2, 3, 4)
    page = _dish_page(shop(), "Suppe", "?tag=2027-01-11")
    assert "Am Mo, 11.01. geht es nicht mehr" in page and "Abholen am Mi, 13.01. um" in page
    assert 'id="mi-asked"' in page and 'aria-describedby="mi-asked"' in page
    assert 'href="?tag=2027-01-14#mi-wann"' in page
    assert "geht es nicht mehr" not in _dish_page(shop(), "Suppe", "?tag=quatsch")


def test_a_dish_without_a_free_time_has_no_button(shop):
    _dish("Paneer", 2)
    tenant = shop(slots={**SLOTS, "days": 1, "lead": 600})
    page = _dish_page(tenant, "Paneer")
    assert "Zurzeit ist keine Abholzeit frei." in page and "warenkorb/add" not in page


def test_no_time_to_choose_without_slots_and_at_a_table(shop):
    _plan()
    for page in (
        _dish_page(shop(slots=None), "Paneer"),
        _dish_page(shop(), "Paneer", session={"table": "5"}),
    ):
        assert not _times(page) and "warenkorb/add" in page


def test_other_days_do_not_offer_the_same_day_or_the_past(shop):
    _plan()
    box = _dish_page(shop(), "Paneer").split("data-mi-others", 1)[1].split("</section>")[0]
    assert "Korma" in box and "Fisch" in box and "Dal" not in box and "Paneer" not in box


def test_week_card_shows_each_dish_once_and_the_rest_below(shop):
    _plan()
    _dish("Kheer", 2, base_price="1")
    ProductFactory(name={"de": "Pakora"})
    page = _page(public_views.product_list, shop(), "/sortiment/")
    main = page.split("data-mi-week", 1)[1].split("</main>")[0]
    week, rest = main.split("</ol>", 1)
    assert week.count('<li class="mi-wrow') == 5
    assert week.count("mi-past-row") == 2 and week.count(">Vorbestellen<") == 2
    assert "Kheer" in week and "Pakora" not in week
    assert "Pakora" in rest and "Paneer" not in rest and "Kheer" not in rest
    ids = re.findall(r' id="([^"]+)"', main)
    assert len(ids) == len(set(ids))


def test_a_dish_that_does_not_fit_into_its_day_stays_on_the_card():
    rows = [{"product": ProductFactory(name={"de": n})} for n in "abcde"]
    day = {"dish": rows[0], "also": rows[1:3], "closed": False}
    rest = lunch_week.without_week({"days": [day]}, [{"rows": rows}, {"rows": rows[:2]}])
    assert [[r["product"] for r in s["rows"]] for s in rest] == [[r["product"] for r in rows[3:]]]
    closed = lunch_week.without_week({"days": [{**day, "closed": True}]}, [{"rows": rows[:1]}])
    assert len(closed) == 1, "у закрытого дня блюдо не показано — на карте оно остаётся"


def test_filters_show_dishes_and_not_a_week_with_holes(shop):
    _plan()
    _dish("Aloo", 3, diets=["vegan"])
    page = _page(public_views.product_list, shop(), "/sortiment/?diet=vegan")
    assert "data-mi-week" not in page and "Aloo" in page and "Paneer" not in page.split("<main")[1]


def test_vegan_is_not_repeated_as_vegetarian(shop):
    _plan()
    _dish("Aloo", 3, diets=["vegan", "vegetarisch"], base_price="99")
    page = _page(public_views.product_list, shop(menu_labels=True), "/sortiment/")
    row = page.split("Aloo</a>", 1)[1].split("</li>")[0]
    assert ">Vegan<" in row and ">Vegetarisch<" not in row


def test_menu_shows_the_days_that_are_left(shop):
    _plan()
    page = _page(public_views.product_list, shop(), "/sortiment/")
    box = page.split("data-mi-menu", 1)[1].split("</ul>")[0]
    assert [n in box for n in ("Dal", "Paneer", "Korma", "Fisch")] == [False, True, True, True]


def _css():
    return (Path(settings.BASE_DIR) / "static/src/app.css").read_text(encoding="utf-8")


def test_raw_warning_is_not_painted_like_a_diet_mark():
    css = _css()
    assert css.count(".mi-marks .sk-diet:not(.sk-raw)") == 2
    assert ".mi-marks .sk-diet {" not in css


def test_past_days_stay_on_the_card_of_a_phone(shop):
    """`without_week` убирает блюда недели из разделов ниже — спрятанный день терял бы их совсем."""
    assert not re.search(r"\.mi-past-row\s*\{[^}]*display:\s*none", _css())
    _plan()
    page = _page(public_views.product_list, shop(), "/sortiment/")
    past = page.split("mi-past-row", 1)[1].split("</li>", 1)[0]
    assert "Dal" in past and "vorbei" in past


def test_rows_without_a_photo_give_the_text_the_whole_width():
    css = _css()
    assert ".mi-menu:not(:has(img))" in css and ".mi-others > li:not(:has(.mi-row-photo))" in css


def test_the_layout_writes_the_anchor_from_the_registry():
    source = Path(settings.BASE_DIR) / "templates/storefront/mittagstisch/_immer.html"
    anchor = siteui.LAYOUT_ANCHOR_ID["mittagstisch"]["products"]
    assert f'id="{anchor}"' in source.read_text(encoding="utf-8")

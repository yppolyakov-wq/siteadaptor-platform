"""FB-34.22: дизайн «Theke» — главная и витрина на выбранный день; чужие дизайны прежние."""

from datetime import timedelta
from decimal import Decimal
from importlib import import_module

import pytest
from django.conf import settings as dj_settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.fallback import FallbackStorage
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.catalog import theke_page
from apps.catalog.models import Category
from apps.catalog.tests.factories import ProductFactory
from apps.orders import pickup_choice, pickup_slots
from apps.promotions import public_views
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db
SLOTS = {"step": 30, "capacity": 0, "lead": 60, "days": 7}
HOURS = {str(d): ["00:00", "23:59"] for d in range(7)}


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _tenant(look="theke", slots=SLOTS, hero=True, **cfg):
    site = {"design": {"look": look}, **cfg} if look else dict(cfg)
    if hero:
        site["sections"] = [{"key": "hero", "enabled": True}, {"key": "products", "enabled": True}]
    if slots:
        site["pickup_slots"] = slots
    return TenantFactory.build(
        business_type="bakery", opening_hours_structured=HOURS, site_config=site
    )


def _get(view, tenant, path="/", session=None, **kwargs):
    req = RequestFactory().get(path)
    req.tenant = tenant
    req.user = AnonymousUser()
    req.session = import_module(dj_settings.SESSION_ENGINE).SessionStore()
    req.session.update(session or {})
    req._messages = FallbackStorage(req)
    resp = view(req, **kwargs)
    return resp, resp.content.decode()


def _choice(tenant, day_index=2):
    slot = pickup_slots.slots_for(tenant)[day_index][1][0][0]
    return timezone.localtime(slot), {pickup_choice.SESSION_KEY: slot.isoformat()}


def _bread(**kw):
    brote, _new = Category.objects.get_or_create(slug="brote", defaults={"name": {"de": "Brote"}})
    kw.setdefault("name", {"de": "Bauernbrot"})
    return ProductFactory(category=brote, **kw)


def test_home_starts_with_day_and_time():
    _bread()
    _r, html = _get(public_views.storefront_home, _tenant())
    assert "data-tk-pick" in html and 'action="/warenkorb/zeit/"' in html
    assert "data-tk-row>" in html and "data-tk-bag" in html
    assert 'aria-pressed="true"' not in html.split("data-tk-pick", 1)[1].split("</form>")[0]


def test_two_guests_do_not_share_the_day(settings):
    settings.PUBLIC_PAGE_CACHE_TTL = 60
    _bread()
    tenant = _tenant()
    slot, session = _choice(tenant)
    _r, chosen = _get(public_views.storefront_home, tenant, session=session)
    _r, other = _get(public_views.storefront_home, tenant)
    assert "Tüte fertig." in chosen and "Tüte fertig." not in other
    assert f'value="{slot.isoformat()}"' not in other or 'aria-pressed="true"' not in other


@pytest.mark.parametrize("look", ["", "katalog"])
def test_other_designs_do_not_render_theke(look):
    _bread()
    for view, path in (
        (public_views.storefront_home, "/"),
        (public_views.product_list, "/sortiment/"),
    ):
        _r, html = _get(view, _tenant(look=look), path)
        assert "data-tk-" not in html and "tk-row" not in html


def test_shop_without_slots_still_sells():
    _bread()
    _r, html = _get(public_views.storefront_home, _tenant(slots=None))
    assert "data-tk-pick" not in html and "data-tk-row>" in html and "data-tk-bag" in html


def test_not_baked_that_day_is_grey_and_names_the_next_day():
    tenant = _tenant()
    slot, session = _choice(tenant)
    later = slot.date() + timedelta(days=1)
    _bread(name={"de": "Rosinenbrot"}, available_weekdays=[later.weekday()])
    _r, html = _get(public_views.product_list, tenant, "/sortiment/", session)
    row = html.split("data-tk-row", 1)[0][-60:]
    assert "tk-off" in row
    assert f"{later.day}.{later.month}." in html and 'action="/warenkorb/add/"' not in html


def test_listing_groups_and_shows_what_the_law_wants():
    _bread(
        unit="g", content_amount=Decimal("1000"), base_price=Decimal("5.40"), allergens=["gluten"]
    )
    _bread(name={"de": "Honig"}, allergens=[])
    _r, html = _get(public_views.product_list, _tenant(), "/sortiment/")
    assert "1000 g" in html and "€/kg" in html and "Glutenhaltiges Getreide" in html
    assert (
        "Allergene: bitte im Laden erfragen" in html and "ohne kennzeichnungspflichtige" not in html
    )
    assert '<h2 class="tk-h2">Brote</h2>' in html


@pytest.mark.parametrize("query", ["?q=brot", "?sort=price", "?preis_von=1", "?ansicht=preisliste"])
def test_search_and_filter_fall_back_to_the_normal_listing(query):
    _bread()
    _r, html = _get(public_views.product_list, _tenant(), "/sortiment/" + query)
    assert "data-tk-row>" not in html and "data-listing-root" in html


def test_category_page_shows_only_its_own_goods():
    _bread()
    ProductFactory(name={"de": "Zimtschnecke"})
    _r, html = _get(public_views.product_list, _tenant(), "/sortiment/brote/", slug="brote")
    assert "Bauernbrot" in html and "Zimtschnecke" not in html


def test_queries_do_not_grow_with_the_range():
    tenant = _tenant()

    def count():
        with CaptureQueriesContext(connection) as seen:
            _get(public_views.product_list, tenant, "/sortiment/")
        return len(seen)

    for i in range(4):
        _bread(name={"de": f"Brot {i}"}, available_weekdays=[i])
    count()
    few = count()
    for i in range(20):
        _bread(name={"de": f"Laib {i}"}, available_weekdays=[i % 7])
    assert count() <= few


def test_day_strip_keeps_a_far_choice():
    tenant = _tenant(slots={**SLOTS, "days": 14})
    slot, session = _choice(tenant, day_index=10)
    _r, html = _get(public_views.storefront_home, tenant, session=session)
    assert html.count('name="tk_day"') == theke_page.MAX_DAYS
    assert f'value="{slot.date().isoformat()}"' in html


def test_without_the_welcome_screen_the_day_is_chosen_above_the_list():
    _bread()
    _r, html = _get(public_views.storefront_home, _tenant(hero=False))
    assert "tk-when" in html and html.count("data-tk-pick") == 1
    _r, html = _get(public_views.storefront_home, _tenant())
    assert "tk-when" not in html and html.count("data-tk-pick") == 1

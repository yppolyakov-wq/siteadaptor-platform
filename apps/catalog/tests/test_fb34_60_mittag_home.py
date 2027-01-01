"""FB-34.60.9.2: первый экран «Mittagstisch» — цена и кнопка те же, что в корзине; без заказов кнопок нет."""

import re

import pytest
from django.db import connections
from django.utils import translation

from apps.catalog.models import Product, ProductVariant
from apps.catalog.tests.factories import ProductFactory
from apps.catalog.tests.test_fb34_60_lunch_week import HOURS, SLOTS, WED, _at, _plan
from apps.orders.tests.test_fb34_theke_checkout import _call
from apps.promotions import public_views
from apps.tenants import sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _setup(settings, monkeypatch):
    settings.ROOT_URLCONF = "config.urls_tenant"
    _at(monkeypatch, WED)
    with translation.override("de"):
        yield


@pytest.fixture
def home(monkeypatch):
    def render(session=None, slots=SLOTS, **kw):
        config = {"pickup_slots": slots} if slots else {}
        tenant = TenantFactory(
            business_type="restaurant", opening_hours_structured=HOURS, site_config=config, **kw
        )
        sitetemplates.apply_bundle(tenant, "mittagstisch")
        tenant.refresh_from_db()
        monkeypatch.setattr(connections["default"], "tenant", tenant)
        return _call(public_views.storefront_home, tenant, session)[1].content.decode()

    return render


def _form(page):
    return page.split("data-mi-form", 1)[1].split("</form>")[0]


def test_dish_of_the_day_is_the_heading_and_can_be_ordered(home):
    _plan()
    paneer = Product.objects.get(name__de="Paneer")
    page = home()
    assert "Heute gibt es Paneer</h1>" in page and page.count("<h1") == 1
    form = _form(page)
    assert f'name="product" value="{paneer.pk}"' in form
    assert form.count(" checked") == 1 and 'name="pickup_slot"' in form
    assert f"{paneer.base_price:.2f}".replace(".", ",") in form
    assert page.count(">vorbei<") == 2 and page.count(">Vorbestellen<") == 2


def test_choice_leads_to_the_dish_instead_of_a_failing_button(home):
    dish = ProductFactory(name={"de": "Curry"}, available_weekdays=[2])
    ProductVariant.objects.create(product=dish, label="groß", price="9.50")
    page = home()
    assert "data-mi-form" not in page.split("<script")[0] and "Auswählen und bestellen" in page


def test_no_times_and_no_other_days_without_slots_or_at_a_table(home):
    _plan()
    for page in (home(slots=None), home(session={"table": "5"})):
        assert "data-mi-form" in page and 'name="pickup_slot"' not in page
        assert ">Vorbestellen<" not in page


def test_without_orders_there_are_no_buttons(home):
    _plan()
    page = home(disabled_modules=["orders"])
    assert "Heute gibt es Paneer" in page
    assert "warenkorb/add" not in page and ">Vorbestellen<" not in page
    assert not re.search(r"<form[^>]*data-mi-form", page)


def test_without_dishes_of_the_day_the_owners_banner_stays(home):
    ProductFactory(name={"de": "Suppe"})
    page = home()
    assert "mi-week" not in page.split("</main>")[0] and "<h1" in page
    assert "Immer da" in page and "Suppe" in page


def test_daily_dishes_do_not_repeat_the_week(home):
    _plan()
    ProductFactory(name={"de": "Pakora"})
    ProductFactory(name={"de": "Lassi"}, unit="l")
    box = home().split('id="immer-da"', 1)[1].split("</section>")[0]
    assert "Pakora" in box and "Lassi" not in box and "Paneer" not in box

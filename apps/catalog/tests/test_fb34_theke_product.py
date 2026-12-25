"""FB-34.23: страница хлеба «Theke» — выбор плитками, «Bestellen bis», «Passt dazu»."""

from datetime import timedelta
from importlib import import_module

import pytest
from django.conf import settings as dj_settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.fallback import FallbackStorage
from django.http import QueryDict
from django.test import RequestFactory

from apps.catalog.models import Category, ModifierGroup, ModifierOption, ProductVariant
from apps.catalog.modifiers import posted_ids, validate_selection
from apps.catalog.tests.factories import ProductFactory
from apps.orders import public_views as orders_views
from apps.promotions import public_views
from apps.tenants.tests.test_fb34_theke_pages import SLOTS, _choice, _tenant

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _req(tenant, path="/", session=None, post=None):
    rf = RequestFactory()
    req = rf.get(path) if post is None else rf.post(path, post)
    req.tenant = tenant
    req.user = AnonymousUser()
    req.session = import_module(dj_settings.SESSION_ENGINE).SessionStore()
    req.session.update(session or {})
    req._messages = FallbackStorage(req)
    return req


def _page(tenant, product, session=None):
    req = _req(tenant, session=session)
    return public_views.product_detail(req, pk=product.pk).content.decode()


def _bread(**kw):
    shelf, _new = Category.objects.get_or_create(slug="brote", defaults={"name": {"de": "Brote"}})
    return ProductFactory(name={"de": "Bauernbrot"}, category=shelf, unit="g", **kw)


def _cut(product, name, *labels, required=True):
    group = ModifierGroup.objects.create(
        product=product, name=name, min_select=int(required), max_select=1
    )
    return group, [
        ModifierOption.objects.create(group=group, label=label, sort_order=i)
        for i, label in enumerate(labels)
    ]


def test_variants_are_radio_tiles_with_their_own_price_per_kilo():
    bread = _bread(content_amount=1000)
    ProductVariant.objects.create(
        product=bread, label="Halb", price="2.80", content_amount=500, stock_quantity=0
    )
    whole = ProductVariant.objects.create(
        product=bread, label="Ganz", price="5.40", content_amount=1000, sort_order=2
    )
    html = _page(_tenant(), bread)
    assert "Wie viel?" in html and "data-variant-select" not in html
    assert html.count('type="radio" class="sr-only" name="variant"') == 2
    assert "5.60 €/kg" in html or "5,60 €/kg" in html
    # распроданное не выбрать, выбран первый доступный
    first = html.split(f'value="{whole.pk}"', 1)[1].split(">", 1)[0]
    assert " checked" in first and " disabled" not in first


def test_two_slicing_groups_do_not_share_one_radio_name():
    bread = _bread()
    cut, (_a, normal) = _cut(bread, "Schneiden?", "Am Stück", "Normal")
    bag, (paper, _b) = _cut(bread, "Verpackung", "Papier", "Tuch", required=False)
    tenant = _tenant()
    html = _page(tenant, bread)
    assert f'name="mod-{cut.pk}"' in html and f'name="mod-{bag.pk}"' in html
    post = {"product": bread.pk, "qty": 2, f"mod-{cut.pk}": normal.pk, f"mod-{bag.pk}": paper.pk}
    req = _req(tenant, post=post)
    orders_views.cart_add(req)
    (key, qty), *rest = req.session["cart"].items()
    assert qty == 2 and not rest and str(normal.pk) in key and str(paper.pk) in key


def test_required_slicing_is_still_checked_by_the_server():
    bread = _bread()
    _group, (_a, _b) = _cut(bread, "Schneiden?", "Am Stück", "Normal")
    other, (foreign,) = _cut(ProductFactory(), "Fremd", "X")
    req = _req(_tenant(), post={"product": bread.pk, f"mod-{other.pk}": foreign.pk})
    orders_views.cart_add(req)
    assert not req.session.get("cart")
    data = QueryDict(f"mod=1&mod-a={foreign.pk}&mod-b=&model=9")
    assert posted_ids(data) == ["1", str(foreign.pk), ""]
    assert validate_selection(bread, posted_ids(data))[1]


def test_order_until_follows_the_lead_of_this_bread():
    tenant = _tenant()
    slot, session = _choice(tenant, day_index=5)
    assert "Bestellen bis" not in _page(tenant, _bread())
    html = _page(tenant, _bread(order_lead_days=2), session)
    until = slot - timedelta(days=2)
    assert "Bestellen bis" in html and "23:59" in html
    days = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
    assert f"Bestellen bis {days[until.weekday()]}" in html


def test_bread_of_another_day_has_no_button_but_names_its_day():
    tenant = _tenant()
    slot, session = _choice(tenant)
    later = slot + timedelta(days=1)
    html = _page(tenant, _bread(available_weekdays=[later.weekday()]), session)
    assert "data-tk-buy" not in html and f"{later.day}. " in html.split("data-tk-day")[1]
    assert "data-tk-pick" in html


def test_sold_out_and_on_request_offer_no_bag():
    html = _page(_tenant(), _bread(stock_quantity=0))
    assert "data-tk-buy" not in html and 'action="/warenkorb/add/"' not in html
    html = _page(_tenant(slots=None), _bread(primary_action="request"))
    assert "data-tk-buy" not in html


def test_other_designs_keep_their_page():
    bread = _bread()
    for look in ("", "katalog"):
        html = _page(_tenant(look=look), bread)
        assert "tk-" not in html.split("<main", 1)[1].split("</main>")[0]


def test_goes_with_it_is_filled_from_other_shelves_and_can_be_added():
    bread = _bread()
    ProductFactory(name={"de": "Butter"})
    html = _page(_tenant(), bread)
    tiles = html.split('class="tk-tiles"', 1)[1]
    assert "Butter" in tiles and "data-tk-plus" in tiles
    assert "Butter" not in _page(_tenant(look="katalog"), bread)


def test_inscription_and_allergens_stay_on_the_page():
    html = _page(_tenant(slots=SLOTS), _bread(inscription_max=20, allergens=[]))
    assert 'name="inscription"' in html and "Allergene: bitte im Laden erfragen" in html

"""FB-34.26: «Theke» в галерее, панель меню с товарами дня, фишки шапки и демо «Wittkorn»."""

import re
from datetime import timedelta
from importlib import import_module
from pathlib import Path

import pytest
from django.conf import settings as dj_settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.fallback import FallbackStorage
from django.db import connection
from django.http import Http404
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext

from apps.catalog import theke_page
from apps.catalog.tests.factories import CategoryFactory, ProductFactory
from apps.core import context as core_context
from apps.orders import public_views
from apps.tenants import siteconfig, sitetemplates
from apps.tenants.demo_kits import KITS
from apps.tenants.tests.test_fb34_theke_pages import _choice, _tenant

pytestmark = pytest.mark.django_db
STEPPER = Path("templates/storefront/theke/_script.html")


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _request(tenant, session=None, path="/"):
    req = RequestFactory().get(path)
    req.tenant, req.user = tenant, AnonymousUser()
    req.session = import_module(dj_settings.SESSION_ENGINE).SessionStore()
    req.session.update(session or {})
    req._messages = FallbackStorage(req)
    return req


def _menu(tenant, slug, session=None):
    return public_views.cart_menu(_request(tenant, session), slug).content.decode()


def test_bundle_turns_the_design_on_with_the_day_picker():
    tenant = _tenant(look="")
    assert sitetemplates.apply_bundle(tenant, "theke")
    cfg = siteconfig.normalize(tenant.site_config)
    assert theke_page.is_on(cfg)
    assert cfg["nav"]["style"] == "panel"
    on = [row["key"] for row in cfg["sections"] if row["enabled"]]
    assert on[:2] == ["hero", "products"]


def test_menu_section_shows_goods_of_the_chosen_day():
    tenant = _tenant()
    category = CategoryFactory(name={"de": "Brote"}, slug="brote")
    slot, session = _choice(tenant)
    ProductFactory(name={"de": "Bauernbrot"}, category=category)
    ProductFactory(
        name={"de": "Rosinenbrot"},
        category=category,
        available_weekdays=[(slot + timedelta(days=1)).weekday()],
    )
    ProductFactory(name={"de": "Honig"})
    html = _menu(tenant, "brote", session)
    assert "Bauernbrot" in html and "Honig" not in html
    assert "wieder am" in html.split("Rosinenbrot", 1)[1]


def test_menu_choice_opens_the_page_not_a_window_under_the_panel():
    from apps.catalog.models import ProductVariant

    tenant = _tenant()
    product = ProductFactory(category=CategoryFactory(slug="brote"))
    ProductVariant.objects.create(product=product, label="Halb", price="2.80")
    assert "data-quick-url" not in _menu(tenant, "brote")


def test_menu_section_belongs_to_this_design_only():
    CategoryFactory(slug="brote")
    for tenant in (_tenant(look="katalog"), _tenant(look="")):
        with pytest.raises(Http404):
            _menu(tenant, "brote")


def test_menu_queries_do_not_grow_with_goods():
    tenant = _tenant()
    category = CategoryFactory(slug="brote")
    ProductFactory.create_batch(2, category=category)
    _menu(tenant, "brote")
    with CaptureQueriesContext(connection) as few:
        _menu(tenant, "brote")
    ProductFactory.create_batch(4, category=category)
    with CaptureQueriesContext(connection) as many:
        _menu(tenant, "brote")
    assert len(many) <= len(few)


def test_header_total_equals_the_cart():
    tenant = _tenant()
    product = ProductFactory(base_price="5.40")
    _slot, session = _choice(tenant)
    req = _request(tenant, {**session, "cart": {str(product.pk): 2}})
    head = theke_page.head(req, 2)
    assert head["total"].startswith("10,80") and head["count"] == 2 and head["slot"]


def test_empty_cart_costs_the_header_nothing():
    req = _request(_tenant())
    with CaptureQueriesContext(connection) as queries:
        assert theke_page.head(req, 0) == {"slot": None, "count": 0, "total": ""}
    assert len(queries) == 0
    assert core_context._cart_count(req) == 0


def test_script_never_sends_an_order_line_twice():
    """Ответ не пришёл — товар мог уже лечь: вторая отправка удвоила бы его."""
    assert ".submit()" not in STEPPER.read_text()


def test_demo_bakery_wears_the_design():
    kit = KITS["bakery_counter"]
    assert (kit.look, kit.bundle, kit.subdomain) == ("theke", "theke", "wittkorn")
    assert siteconfig.normalize_pickup_slots(kit.config_patch["pickup_slots"])
    goods = [item for category in kit.categories for item in category[2]]
    assert set(kit.featured) <= {item["name"] for item in goods}
    for item in goods:  # фото есть, у хлеба и булочек — вес для цены за кг
        assert Path(f"static/demo/photos/{item['img']}.webp").exists(), item["name"]
        assert item["content"] or item["name"] == "Rettertüte"


def test_demo_allergen_codes_are_known():
    from apps.catalog.food import ALLERGENS

    known = {code for code, _label in ALLERGENS}
    for category in KITS["bakery_counter"].categories:
        for item in category[2]:
            assert set(item["allergens"]) <= known, item["name"]


def test_styles_of_the_design_are_built():
    css = Path("static/css/app.css").read_text()
    for name in set(
        re.findall(
            r"tk-(?:pill|menu-title|warn|legend|err)",
            STEPPER.parent.parent.joinpath("menu/_drawer.html").read_text()
            + "tk-pill tk-menu-title tk-legend tk-err",
        )
    ):
        assert f".{name}" in css, name


def test_demo_menu_speaks_the_language_of_the_guest():
    top = KITS["bakery_counter"].menus["top"]["items"]
    assert [node["label_i18n"]["ru"] for node in top[:2]] == ["Витрина", "Хлеб"]
    kept = siteconfig.normalize({"menus": KITS["bakery_counter"].menus})["menus"]
    for node in kept["top"]["items"]:
        assert set(node["label_i18n"]) == {"en", "tr", "ru", "uk"}, node["label"]


def test_menu_line_under_an_item_is_translated_and_bounded():
    node = {"label": "Brote", "type": "archetype", "target": "catalog", "desc": "Halb"}
    tr = {"ru": "Половина", "xx": "?", "en": " "}
    cfg = siteconfig.normalize({"menus": {"top": {"items": [{**node, "desc_i18n": tr}]}}})
    assert cfg["menus"]["top"]["items"][0]["desc_i18n"] == {"ru": "Половина"}
    plain = siteconfig.normalize({"menus": {"top": {"items": [{**node, "desc_i18n": "x"}]}}})
    # новая подпись в кабинете снимает переводы прежней
    assert "delete n.desc_i18n" in Path("templates/tenant/site_menu.html").read_text()
    assert "desc_i18n" not in plain["menus"]["top"]["items"][0]  # старое меню не раздуваем


def test_demo_sections_have_real_photos():
    from apps.tenants.demo_images import photo_static_name

    for category in KITS["bakery_counter"].categories:
        assert photo_static_name(category[6]), category[0]

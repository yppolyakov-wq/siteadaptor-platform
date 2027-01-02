"""FB-34.90.0: цена номера — только с правом «Preise» на любом входе; опечатка в цене на слайде
мастера — отказ у поля, а не бесплатная позиция."""

import json
import re

import pytest
from django.template.loader import render_to_string

from apps.booking.models import Service
from apps.catalog.models import Product
from apps.core import inline_edit, setup_steps
from apps.core.models import Membership
from apps.events.models import Event
from apps.stays.models import StayUnit
from apps.stays.tests.test_d4_room_page import _req
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

STAFF = Membership.ROLE_STAFF


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _inline(model, obj, field, value, role):
    request = _req("post", {}, role=role)
    request._body = json.dumps({"pk": str(obj.pk), "field": field, "value": value}).encode()
    return inline_edit.dispatch(request, model).status_code


def _wizard(kind, data, monkeypatch, role=Membership.ROLE_OWNER):
    monkeypatch.setattr(setup_steps, "_offer_kind", lambda tenant: kind)
    request = _req("post", data, role=role)
    request.tenant = TenantFactory.build(business_type="hotel")
    setup_steps.create_offer(request)
    errors = [str(m) for m in request._messages if m.level_tag == "error"]
    return (
        request,
        errors,
        render_to_string("tenant/setup/_step_offer.html", setup_steps._ctx_content(request)),
    )


def test_staff_cannot_change_a_room_price_on_the_page():
    unit = StayUnit.objects.create(name="Seeblick", price_cents=8000)
    assert _inline("stay", unit, "price_eur", "0", STAFF) == 403
    unit.refresh_from_db()
    assert unit.price_cents == 8000
    assert _inline("stay", unit, "name", "Talblick", STAFF) == 204  # тексты — «Sortiment»
    assert _inline("stay", unit, "price_eur", "90", Membership.ROLE_OWNER) == 204
    unit.refresh_from_db()
    assert unit.price_cents == 9000 and unit.name == "Talblick"


def test_staff_still_changes_product_and_service_prices_on_the_page():
    """Решение владельца 2026-11-06: цену товара и услуги меняет и право «Sortiment»."""
    product = Product.objects.create(name={"de": "Brot"}, base_price=3)
    service = Service.objects.create(name="Schnitt", price_cents=3000)
    assert _inline("product", product, "base_price", "4", STAFF) == 204
    assert _inline("service", service, "price_eur", "40", STAFF) == 204


def test_staff_cannot_create_a_room_in_the_wizard(monkeypatch):
    data = {"offer_name": "Seeblick", "offer_price": "1", "gap_deal": "1"}
    _request, errors, html = _wizard("stays", data, monkeypatch, role=STAFF)
    assert not StayUnit.objects.exists() and errors
    assert "data-offer-denied" in html and 'name="offer_price"' not in html


@pytest.mark.parametrize(
    "kind, model, price",
    [
        ("catalog", Product, lambda p: int(p.base_price * 100)),
        ("booking", Service, lambda s: s.price_cents),
        ("events", Event, lambda e: e.price_cents),
        ("stays", StayUnit, lambda u: u.price_cents),
    ],
)
def test_typo_in_the_wizard_price_creates_nothing(kind, model, price, monkeypatch):
    data = {"offer_name": "Seeblick", "offer_price": "8O", "offer_starts_at": "2030-07-20T14:30"}
    for raw in ("8O", "1.500", "-5"):
        _request, errors, html = _wizard(kind, {**data, "offer_price": raw}, monkeypatch)
        assert not model.objects.exists() and len(errors) == 1
        field = re.search(r'<input id="id_offer_price"[^>]*>', html).group(0)
        assert f'value="{raw}"' in field and 'aria-invalid="true"' in field
        assert 'value="Seeblick"' in html
        assert ('value="2030-07-20T14:30"' in html) == (kind == "events")
    _request, errors, html = _wizard(kind, {**data, "offer_price": "1.234,50 €"}, monkeypatch)
    assert not errors and price(model.objects.get()) == 123450
    assert "aria-invalid" not in html


@pytest.mark.parametrize("kind, model", [("catalog", Product), ("booking", Service)])
def test_wizard_without_a_price_still_works_for_goods_and_services(kind, model, monkeypatch):
    _request, errors, _html = _wizard(kind, {"offer_name": "Brot", "offer_price": ""}, monkeypatch)
    assert not errors and model.objects.count() == 1


@pytest.mark.parametrize("role, editable", [(Membership.ROLE_OWNER, True), (STAFF, False)])
def test_room_price_is_clickable_in_the_editor_only_with_the_right(role, editable, monkeypatch):
    from apps.core import views

    seen = {}
    monkeypatch.setattr(views, "render", lambda request, name, ctx: seen.update(ctx))
    request = _req("get", {}, role=role)
    request.tenant = TenantFactory(schema_name="public", slug="pr", name="PR")
    views.home_builder_view(request)
    assert seen["can_edit_prices"] is editable

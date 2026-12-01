"""FB-29.4b S2 (FB-33 M6c4: вкладка снята): сохранение формы товара не трогает отличия страницы
(W0), формы несут строку «Seite im Shop» вместо вкладки «Seitenaufbau»."""

import pathlib

import pytest
from django.contrib.auth import get_user_model
from django.test import RequestFactory

from apps.catalog import views
from apps.catalog.tests.factories import ProductFactory
from apps.catalog.tests.test_views import _attach_session_user
from apps.core import object_structure as ost

M6_LEGACY_OBJECTS = True  # FB-33 M6 §4.1: объекты тестов — «не тронуто» (шов, стопка 20)

BASE = {
    "name_de": "Tee", "name_en": "", "description_de": "", "description_en": "",
    "base_price": "2.00", "currency": "EUR", "sku": "", "is_active": "on",
}  # fmt: skip


@pytest.fixture
def user(db):
    return get_user_model().objects.create_user(
        username="owner29", email="owner29@test.de", password="pw12345678"
    )


def _edit(product, user, extra):
    req = RequestFactory().post(f"/catalog/products/{product.pk}/edit/", {**BASE, **extra})
    _attach_session_user(req, user)
    assert views.product_edit(req, pk=product.pk).status_code == 302
    product.refresh_from_db()
    return product


@pytest.mark.django_db
def test_save_without_the_tab_keeps_the_override(user):
    p = ProductFactory(name={"de": "Tee", "en": ""}, base_price="2.00")
    p.page_override = {"hidden": ["reviews"]}
    p.save(update_fields=["page_override"])
    _edit(p, user, {"ps_reviews": "standard"})  # сентинела нет — чужая форма
    assert p.page_override == {"hidden": ["reviews"]}


def test_forms_carry_the_page_row_instead_of_the_tab():
    """FB-33 M6c4: вкладка «Seitenaufbau» (партиал, сентинел, разбор `ps_*`, `panel`) снята —
    формы объектов несут строку «Seite im Shop». Что поля вкладки не пишутся и у партиала нет
    вызовов — замки `catalog/tests/test_fb33_m6c4_form_row.py` 100–101."""
    assert not pathlib.Path("templates/tenant/_object_structure.html").exists()
    assert not hasattr(ost, "apply_post") and not hasattr(ost, "panel")
    for path in (
        "templates/catalog/product_form.html",
        "templates/booking/service_page.html",
        "templates/events/event_form.html",
        "templates/events/tour_form.html",
    ):
        form = pathlib.Path(path).read_text()
        assert "tenant/_object_structure.html" not in form
        assert "tenant/_object_page_row.html" in form

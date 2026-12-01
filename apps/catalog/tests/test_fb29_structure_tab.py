"""FB-29.4b S2: вкладка «Seitenaufbau» в форме товара и на странице услуги — показ
разделов, шаблон страницы, сброс. Сохранение из другого места поле не трогает (W0)."""

import pathlib
from types import SimpleNamespace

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


def test_post_garbage_is_dropped():
    post = {"page_override_present": "1", "ps_reviews": "DROP", "ps_nope": "hide", "ps_layout": "x"}
    assert ost.from_post(post, "catalog") == {}
    assert ost.from_post({"ps_reviews": "hide"}, "catalog") is None


def test_panel_describes_every_section_for_the_tab():
    cfg = {"product_detail": {"hidden": ["related"]}}
    obj = SimpleNamespace(page_override={"shown": ["related"], "hidden": ["reviews"]})
    panel = ost.panel(cfg, "product", obj)
    rows = {r["key"]: r for r in panel["rows"]}
    assert rows["related"]["state"] == "show" and rows["related"]["shared_visible"] is False
    assert rows["reviews"]["state"] == "hide" and rows["reviews"]["shared_visible"] is True
    assert rows["description"]["state"] == "standard"
    assert panel["deviations"] == 2
    assert [o["value"] for o in panel["layouts"]][0] == ""  # «wie alle»


def test_templates_carry_the_tab_and_the_sentinel():
    part = pathlib.Path("templates/tenant/_object_structure.html").read_text()
    assert 'name="page_override_present"' in part and 'name="ps_reset"' in part
    # FB-31 P5 R8 (осознанно): разделы — сводкой со ссылкой в схему, выбор шаблона — радио
    assert 'name="ps_layout"' in part and "data-ps-summary" in part and "ps.blocks_url" in part
    assert 'aria-describedby="ps-reset-help"' in part
    # FB-33 M6c4: формы товара и услуги вкладку больше не несут — строка «Seite im Shop»
    # (замки `catalog/tests/test_fb33_m6c4_form_row.py` 100–102)
    for path in ("templates/catalog/product_form.html", "templates/booking/service_page.html"):
        form = pathlib.Path(path).read_text()
        assert "tenant/_object_structure.html" not in form
        assert "tenant/_object_page_row.html" in form

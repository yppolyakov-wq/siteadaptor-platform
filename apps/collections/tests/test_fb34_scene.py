"""FB-34 D5: точки на фото — образ подборки с товарами, «alles zusammen», редактор точек."""

from decimal import Decimal

import pytest
from django.http import Http404
from django.template.loader import render_to_string
from django.urls import reverse

from apps.catalog.tests.factories import ProductFactory
from apps.collections import scene
from apps.collections.models import Collection
from apps.collections.pages import collection_edit
from apps.collections.tests.test_lookbook import _req
from apps.core import list_blocks, list_panel
from apps.tenants import siteconfig

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urls(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _look(points=True, **kw):
    a = ProductFactory(name={"de": "Sessel"}, base_price=Decimal("349.00"), **kw)
    b = ProductFactory(name={"de": "Kissen"}, base_price=Decimal("39.00"))
    img = {"id": "i1", "url": "/media/ecke.jpg", "is_primary": True, "sort_order": 0}
    if points:
        img["points"] = {str(a.pk): [58, 60], str(b.pk): [47.5, 84]}
    col = Collection.objects.create(name="Leseecke", slug="leseecke", images=[img])
    col.products.add(a, b)
    return col, a, b


def _block(**kw):
    data = siteconfig._clean_list_block(
        {"source": "products", "collection": "leseecke", "out": "szene", **kw}
    )
    return list_blocks.resolve({}, data)


def test_block_shows_photo_points_and_the_sum():
    _look()
    sc = _block()["scene"]
    assert sc["photo"] == "/media/ecke.jpg" and sc["title"] == "Leseecke"
    assert sorted((str(r["p"]), r["x"], r["y"]) for r in sc["rows"]) == [
        ("Kissen", "47.5", "84"),
        ("Sessel", "58", "60"),
    ]
    assert sc["total"] == Decimal("388.00") and len(sc["together"]) == 2


def test_sum_only_for_goods_that_can_be_bought_right_away():
    """Распродано, варианты, «auf Anfrage» — одной кнопкой не купить: кнопки нет."""
    _look(stock_quantity=0)
    sc = _block()["scene"]
    assert sc["total"] is None and sc["together"] == []


def test_without_photo_the_block_stays_a_plain_list():
    col, *_ = _look()
    col.images = []
    col.save()
    assert _block()["scene"] is None
    assert list_blocks.resolve({}, {"source": "products"})["scene"] is None


def test_markup_names_the_points_and_keeps_them_reachable():
    _look()
    html = render_to_string(
        "storefront/_scene.html", {"scene": _block()["scene"], "storefront_quick_add": True}
    )
    assert html.count("data-scene-point") == 2
    assert "left: 58%" in html
    assert "388,00" in html or "388.00" in html


def test_window_offers_the_scene_only_for_a_collection_with_a_photo():
    col, *_ = _look()
    data = {"source": "products", "collection": "leseecke"}

    def outs(d):
        rows = [f for g in list_panel.groups(_req(), {}, d) for f in g["fields"]]
        return [v for f in rows if f["name"] == "out" for v, _lab in f["options"]]

    assert "szene" in outs(data)
    assert "szene" not in outs({"source": "products"})
    col.images = []
    col.save()
    assert "szene" not in outs(data)


def _post(col, **data):
    body = {"action": "points", "collection": str(col.pk), "image": "i1", **data}
    return collection_edit(_req("/x/", "post", body), pk=col.pk)


def test_owner_sets_and_removes_points():
    col, a, b = _look(points=False)
    _post(col, **{f"x_{a.pk}": "12,5", f"y_{a.pk}": "80", f"x_{b.pk}": "", f"y_{b.pk}": ""})
    col.refresh_from_db()
    assert col.images[0]["points"] == {str(a.pk): [12.5, 80]}
    _post(col, **{f"x_{a.pk}": "", f"y_{a.pk}": ""})
    col.refresh_from_db()
    assert "points" not in col.images[0]


def test_wrong_input_is_shown_again_with_the_field_named():
    col, a, b = _look()
    html = _post(
        col, **{f"x_{a.pk}": "50 %", f"y_{a.pk}": "7", f"x_{b.pk}": "120", f"y_{b.pk}": "5"}
    ).content.decode()
    assert 'value="50 %"' in html and 'value="120"' in html
    assert f'id="pt-err-{b.pk}"' in html and f'id="pt-err-{a.pk}"' not in html


def test_photo_description_follows_the_language():
    """`images.py` хранит alt словарём — в разметку он уходил текстом словаря."""
    col, *_ = _look()
    col.images[0]["alt"] = {"de": "", "en": "Corner"}
    col.save()
    assert _block()["scene"]["alt"] == ""
    col.images[0]["alt"] = {"de": "Leseecke am Fenster"}
    col.save()
    assert _block()["scene"]["alt"] == "Leseecke am Fenster"


def test_wrong_input_changes_nothing():
    col, a, _b = _look()
    before = col.images
    stranger = ProductFactory()
    for data in (
        {f"x_{a.pk}": "120", f"y_{a.pk}": "5"},
        {f"x_{a.pk}": "nan", f"y_{a.pk}": "5"},
        {f"x_{a.pk}": "5", f"y_{a.pk}": ""},
        {f"x_{stranger.pk}": "5", f"y_{stranger.pk}": "5"},
    ):
        _post(col, **data)
        col.refresh_from_db()
        assert col.images == before
    with pytest.raises(Http404):
        _post(col, image="fremd")


def test_product_with_a_point_is_shown_whatever_the_block_order_is():
    """Редактор — по имени, блок — в своём порядке: товар с точкой не должен выпасть."""
    col, a, b = _look()
    col.products.add(*[ProductFactory(name={"de": f"Neu {i}"}) for i in range(10)])
    rows = _block(sort="new", limit=6)["scene"]["rows"]
    assert {r["p"].pk for r in rows[:2]} == {a.pk, b.pk} and len(rows) == scene.MAX_POINTS


def test_point_of_a_paused_product_survives_a_save():
    col, a, b = _look()
    b.is_active = False
    b.save()
    _post(col, **{f"x_{a.pk}": "1", f"y_{a.pk}": "2"})
    col.refresh_from_db()
    assert col.images[0]["points"] == {str(a.pk): [1, 2], str(b.pk): [47.5, 84]}


def test_photo_change_keeps_points_saved_meanwhile():
    col, a, b = _look(points=False)
    stale = Collection.objects.get(pk=col.pk)
    scene.save_points(col, "i1", {str(a.pk): [1, 2]})
    scene.change_photos(stale, remove="fremd")
    col.refresh_from_db()
    assert col.images[0]["points"] == {str(a.pk): [1, 2]}


def test_scene_output_belongs_to_a_collection_only():
    assert "out" not in siteconfig._clean_list_block({"source": "products", "out": "szene"})


def test_product_that_left_the_collection_loses_its_point_on_the_page():
    col, a, _b = _look()
    col.products.remove(a)
    assert [str(r["p"]) for r in _block()["scene"]["rows"]] == ["Kissen"]


def test_lookbook_page_uses_the_points():
    from apps.collections.public_views import lookbook

    _look()
    assert "data-scene-point" in lookbook(_req(), slug="leseecke").content.decode()


def test_points_survive_adding_a_second_photo():
    from apps.catalog import images

    col, *_ = _look()
    assert "points" in images.gallery_remove(col.images, "nope")[0]


def test_all_together_goes_into_the_cart_at_once():
    from apps.orders import public_views

    _col, a, b = _look()
    req = _req("/warenkorb/zusammen/", "post", {"product": [str(a.pk), str(b.pk), str(a.pk)]})
    assert public_views.cart_add_many(req).status_code == 302
    assert req.session["cart"] == {f"{a.pk}:": 1, f"{b.pk}:": 1}
    assert reverse("storefront-cart-add-many")


def test_all_or_nothing_when_one_is_gone():
    """Половина набора в корзине хуже отказа: покупатель нажал «alles zusammen»."""
    from apps.orders import public_views

    _col, a, b = _look()
    b.stock_quantity = 0
    b.save()
    for ids in ([str(a.pk), str(b.pk)], [str(a.pk), "kaputt"], []):
        req = _req("/warenkorb/zusammen/", "post", {"product": ids})
        public_views.cart_add_many(req)
        assert not req.session.get("cart")

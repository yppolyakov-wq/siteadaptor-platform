"""FB-33 33h2: страница товара, открытая до продажи, не возвращает проданное в остаток."""

import re
from html import unescape
from types import SimpleNamespace

import pytest
from django.contrib.messages import get_messages
from django.contrib.messages.storage.fallback import FallbackStorage
from django.db import DataError, connection, transaction
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext

from apps.catalog import views, writers
from apps.catalog.forms import ProductForm
from apps.catalog.models import Product, ProductVariant
from apps.imports.processors.product import ProductProcessor, ProductVariantProcessor
from apps.inventory.services import apply_manual_movement, reconciliation, record_movement
from apps.orders.services import create_order

pytestmark = pytest.mark.django_db


def _request(data=None):
    rf = RequestFactory()
    req = rf.get("/x/") if data is None else rf.post("/x/", data)
    req.user = SimpleNamespace(is_authenticated=True, username="o")
    req.tenant, req.session = None, {}
    req._messages = FallbackStorage(req)
    return req


def _inputs(html):
    """name → value всех полей ввода куска страницы (как их пришлёт браузер)."""
    found = {}
    for tag in re.findall(r"<input[^>]*>", html):
        name = re.search(r'\bname="([^"]+)"', tag)
        kind = re.search(r'\btype="([^"]+)"', tag)
        if not name or (kind and kind[1] in ("file", "checkbox", "radio")):
            continue
        value = re.search(r'\bvalue="([^"]*)"', tag)
        found[name[1]] = unescape(value[1]) if value else ""
    return found


def _marks(html):
    """Отметки главной формы товара: у неё свой id, мини-формы вариантов — отдельно."""
    main = html.split('id="product-form"', 1)[1].split("</form>", 1)[0]
    return {k: v for k, v in _inputs(main).items() if k.startswith("opened_")}


def _page(product):
    return views.product_edit(_request(), pk=product.pk).content.decode()


def _open(product):
    """GET страницы → то, что отправит её Save без правок."""
    html = _page(product)
    data = writers.blank_data(ProductForm(instance=Product.objects.get(pk=product.pk)))
    return {**data.dict(), **_marks(html)}


def _open_variant(variant):
    html = _page(variant.product)
    form = html.split(f"/variants/{variant.pk}/update/", 1)
    if len(form) == 1:
        form = re.split(rf'action="[^"]*{variant.pk}[^"]*"', html, maxsplit=1)
    data = _inputs(form[1].split("</form>", 1)[0])
    return {**data, "is_active": "1"}


def _save(product, data):
    return views.product_edit(_request(data), pk=product.pk)


def _save_variant(variant, data):
    """→ тексты сообщений об ошибке."""
    req = _request(data)
    assert views.variant_update(req, pk=variant.product_id, vid=variant.pk).status_code == 302
    return [str(m) for m in get_messages(req) if m.level_tag == "error"]


def _row(obj):
    return type(obj).objects.get(pk=obj.pk)


def _sell(product, qty, variant=None):
    create_order(items=[(product, variant, qty)], name="K", email="k@x.de")


def _sync(product, variant=None):
    return reconciliation(_row(product), _row(variant) if variant else None)


@pytest.fixture
def product():
    row = Product.objects.create(name={"de": "Brot"}, base_price="5.00", stock_quantity=10)
    record_movement(product=row, kind="adjustment", delta=10)
    return row


@pytest.fixture
def variant(product):
    Product.objects.filter(pk=product.pk).update(stock_quantity=None)
    row = ProductVariant.objects.create(product=product, label="L", stock_quantity=10)
    record_movement(product=product, variant=row, kind="adjustment", delta=10)
    return row


def _during_lock(table, action):
    """Выполнить `action` в миг, когда запрос идёт за блокировкой строки `table`."""
    done = []

    def wrapper(execute, sql, params, many, context):
        if "FOR NO KEY UPDATE" in sql and f'FROM "{table}"' in sql and not done:
            done.append(sql)
            action()
        return execute(sql, params, many, context)

    return done, connection.execute_wrapper(wrapper)


# --- товар -----------------------------------------------------------------


def test_sales_while_the_page_was_open_stay_sold(product):
    data = _open(product)
    _sell(product, 3)
    assert _save(product, {**data, "name_de": "Neu"}).status_code == 302
    row = _row(product)
    assert (row.stock_quantity, row.name["de"]) == (7, "Neu")


def test_new_quantity_without_sales_is_saved_and_logged(product):
    assert _save(product, {**_open(product), "stock_quantity": "25"}).status_code == 302
    assert _row(product).stock_quantity == 25
    assert _sync(product)["ok"]


def test_new_quantity_against_sales_is_refused_then_accepted(product):
    data = {**_open(product), "stock_quantity": "25", "name_de": "Neu"}
    apply_manual_movement(product=product, kind="sale", delta=-3)
    response = _save(product, data)
    html = response.content.decode()
    assert response.status_code == 200 and "data-field-error" in html
    row = _row(product)
    assert row.stock_quantity == 7 and row.name["de"] != "Neu"
    field = re.search(r'<input[^>]*name="stock_quantity"[^>]*>', html)[0]
    assert 'value="7"' in field and _marks(html)["opened_stock_quantity"] == "7"
    assert _save(product, {**data, **_marks(html)}).status_code == 302
    assert _row(product).stock_quantity == 25
    assert _sync(product)["ok"]


def test_other_error_does_not_renew_the_mark(product):
    """Отказ из-за имени: отметка прежняя, продажа до второго Save всё равно замечена."""
    data = {**_open(product), "stock_quantity": "25", "name_de": ""}
    _sell(product, 3)
    first = _save(product, data)
    assert first.status_code == 200
    data = {**_open(product), "stock_quantity": "25", "name_de": ""}
    html = _save(product, data).content.decode()
    _sell(product, 2)
    assert _save(product, {**data, **_marks(html), "name_de": "X"}).status_code == 200
    assert _row(product).stock_quantity == 5


def test_page_without_marks_cannot_return_sold_units(product):
    data = {k: v for k, v in _open(product).items() if not k.startswith("opened_")}
    _sell(product, 3)
    assert _save(product, data).status_code == 200
    assert _row(product).stock_quantity == 7


def test_unlimited_can_be_switched_on_and_off(product):
    assert _save(product, {**_open(product), "stock_quantity": ""}).status_code == 302
    assert _row(product).stock_quantity is None
    assert _save(product, {**_open(product), "stock_quantity": "4"}).status_code == 302
    assert _row(product).stock_quantity == 4


def test_sale_during_the_save_is_kept(product):
    data = _open(product)
    done, hook = _during_lock(
        "catalog_product",
        lambda: apply_manual_movement(product=product, kind="sale", delta=-4),
    )
    with hook:
        assert _save(product, data).status_code == 302
    assert done and _row(product).stock_quantity == 6
    assert _sync(product)["ok"]


# --- вариант ---------------------------------------------------------------


def test_variant_sales_while_the_page_was_open_stay_sold(product, variant):
    data = _open_variant(variant)
    assert data["stock"] == "10"
    _sell(product, 3, variant)
    assert _save_variant(variant, {**data, "sku": "NEU"}) == []
    row = _row(variant)
    assert (row.stock_quantity, row.sku) == (7, "NEU")


def test_variant_new_quantity_without_sales_is_saved_and_logged(product, variant):
    assert _save_variant(variant, {**_open_variant(variant), "stock": "25"}) == []
    assert _row(variant).stock_quantity == 25
    assert _sync(product, variant)["ok"]


def test_variant_new_quantity_against_sales_is_refused_then_accepted(product, variant):
    data = {**_open_variant(variant), "stock": "25", "sku": "NEU"}
    apply_manual_movement(product=product, variant=variant, kind="sale", delta=-3)
    assert len(_save_variant(variant, data)) == 1
    row = _row(variant)
    assert (row.stock_quantity, row.sku) == (7, "")
    again = _open_variant(variant)
    assert (again["stock"], again["opened_stock"]) == ("7", "7")
    assert _save_variant(variant, {**again, "stock": "25"}) == []
    assert _row(variant).stock_quantity == 25
    assert _sync(product, variant)["ok"]


def test_variant_page_without_marks_cannot_return_sold_units(product, variant):
    data = _open_variant(variant)
    data.pop("opened_stock", None)
    _sell(product, 3, variant)
    assert len(_save_variant(variant, data)) == 1
    assert _row(variant).stock_quantity == 7


def test_variant_sale_during_the_save_is_kept(product, variant):
    data = _open_variant(variant)
    done, hook = _during_lock(
        "catalog_productvariant",
        lambda: apply_manual_movement(product=product, variant=variant, kind="sale", delta=-4),
    )
    with hook:
        assert _save_variant(variant, data) == []
    assert done and _row(variant).stock_quantity == 6
    assert _sync(product, variant)["ok"]


def test_refused_variant_leaves_no_new_photo(product, variant, monkeypatch):
    ref = {"id": "n", "path": "products/n.webp", "url": "/n.webp"}
    dropped = []
    monkeypatch.setattr(views, "_uploaded_variant_image", lambda request: ref)
    monkeypatch.setattr("apps.catalog.images.delete_stored_image", dropped.append)
    data = {**_open_variant(variant), "stock": "25"}
    _sell(product, 3, variant)
    assert len(_save_variant(variant, data)) == 1
    assert dropped == [ref] and not _row(variant).images


def test_failed_variant_save_leaves_no_new_photo(product, variant, monkeypatch):
    """33-DR: запись не удалась — новый файл убран, ошибка видна."""
    ref = {"id": "n", "path": "variants/n.jpg", "url": "/n.jpg"}
    dropped = []
    monkeypatch.setattr(views, "_uploaded_variant_image", lambda request: ref)
    monkeypatch.setattr(views, "_drop_unused", dropped.extend)
    data = {**_open_variant(variant), "sku": "x" * 101}
    with pytest.raises(DataError), transaction.atomic():
        views.variant_update(_request(data), pk=product.pk, vid=variant.pk)
    assert dropped == [ref]


def test_variant_form_locks_the_product_first(product, variant):
    """33-DR: смета и производство берут товар, потом его вариант; форма — тем же порядком, иначе на
    COMMIT вариант ждёт товар, а товар — вариант (взаимная блокировка)."""
    data = {**_open_variant(variant), "stock": "12"}
    with CaptureQueriesContext(connection) as queries:
        assert _save_variant(variant, data) == []
    locks = [q["sql"] for q in queries if "FOR NO KEY UPDATE" in q["sql"]]
    assert ['FROM "catalog_product"' in sql for sql in locks[:2]] == [True, False]


# --- массовая правка и импорт ----------------------------------------------


def test_bulk_price_does_not_write_stock(product):
    from decimal import Decimal

    early = [_row(product)]
    _sell(product, 3)
    assert views._apply_bulk_price(early, "set", Decimal("6")) == 1
    row = _row(product)
    assert (row.stock_quantity, row.base_price) == (7, Decimal("6.00"))


def _at_update(table, action):
    done = []

    def wrapper(execute, sql, params, many, context):
        if sql.startswith(f'UPDATE "{table}"') and not done:
            done.append(sql)
            action()
        return execute(sql, params, many, context)

    return done, connection.execute_wrapper(wrapper)


PHOTO = [{"id": "a", "path": "products/a.webp", "url": "/a.webp", "is_primary": True}]


def test_import_update_keeps_foreign_columns(product):
    Product.objects.filter(pk=product.pk).update(sku="B1")
    done, hook = _at_update(
        "catalog_product",
        lambda: Product.objects.filter(pk=product.pk).update(images=PHOTO, is_featured=True),
    )
    with hook:
        ProductProcessor().create_or_update(
            {"name_de": "Neu", "sku": "B1", "base_price": "6", "stock_quantity": "4"},
            update_existing=True,
        )
    row = _row(product)
    assert done and (row.images, row.is_featured) == (PHOTO, True)
    # остаток импорт пишет осознанно; «подтверждено» — тоже
    assert (row.name["de"], row.stock_quantity, bool(row.confirmed_at)) == ("Neu", 4, True)


def test_variant_import_update_keeps_foreign_columns(product, variant):
    Product.objects.filter(pk=product.pk).update(sku="B1")
    done, hook = _at_update(
        "catalog_productvariant",
        lambda: ProductVariant.objects.filter(pk=variant.pk).update(images=PHOTO, cost_price="2"),
    )
    with hook:
        ProductVariantProcessor().create_or_update(
            {"product_sku": "B1", "label": "L", "size": "L", "stock_quantity": "4"},
            update_existing=True,
        )
    row = _row(variant)
    assert done and (row.images, row.cost_price) == (PHOTO, 2)
    assert (row.size, row.stock_quantity) == ("L", 4)

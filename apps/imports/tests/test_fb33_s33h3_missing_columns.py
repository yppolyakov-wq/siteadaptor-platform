"""FB-33 33h3: колонки нет в файле — поле при обновлении прежнее (решение владельца
2026-12-23 об остатке; тем же правилом — прочие поля, которые стирались так же).

Колонка есть, ячейка пустая — поведение прежнее; новая позиция без колонки — прежние
умолчания. Идёт настоящий импорт: файл → превью → запись."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.catalog.models import Category, Product, ProductVariant
from apps.imports.models import ImportJob
from apps.imports.tasks import preview_import, run_import
from apps.promotions.models import Promotion

pytestmark = pytest.mark.django_db


def _import(resource, header, *rows, match_field="sku", ignore=()):
    """Колонки названы как поля; `ignore` — «— ignorieren —» в мастере."""
    job = ImportJob.objects.create(
        resource_type=resource,
        status="mapped",
        source_file=SimpleUploadedFile("i.csv", "\n".join([header, *rows]).encode()),
        column_mapping={c: c for c in header.split(",") if c not in ignore},
        options={"update_existing": True, "match_field": match_field, "delimiter": "comma"},
    )
    preview_import(dedupe_key=None, schema_name="public", job_id=str(job.id))
    run_import(dedupe_key=None, schema_name="public", job_id=str(job.id))
    job.refresh_from_db()
    assert (job.status, job.error_rows) == ("completed", 0), job.error_summary


def _product(**kw):
    return Product.objects.create(
        **{"name": {"de": "Brot"}, "base_price": Decimal("2.00"), "sku": "B-1", **kw}
    )


def _promo(**kw):
    return Promotion.objects.create(**{"title": {"de": "Aktion"}, "status": "active", **kw})


# --- остаток: решение владельца ------------------------------------------------------------


def test_product_stock_survives_a_file_without_the_column():
    p = _product(stock_quantity=5)
    _import("product", "sku,name_de,base_price", "B-1,Brot,3.00")
    p.refresh_from_db()
    assert (p.stock_quantity, p.base_price) == (5, Decimal("3.00"))


def test_product_stock_survives_an_ignored_column():
    p = _product(stock_quantity=5)
    _import(
        "product",
        "sku,name_de,base_price,stock_quantity",
        "B-1,Brot,3.00,9",
        ignore=("stock_quantity",),
    )
    p.refresh_from_db()
    assert p.stock_quantity == 5


def test_variant_stock_survives_a_file_without_the_column():
    v = ProductVariant.objects.create(product=_product(), label="100 g", stock_quantity=4)
    _import("product_variant", "product_sku,label,price", "B-1,100 g,4.50")
    v.refresh_from_db()
    assert (v.stock_quantity, v.price) == (4, Decimal("4.50"))


def test_promotion_stock_survives_a_file_without_the_column():
    a = _promo(available_quantity=3)
    _import("promotion", "title_de,discount_percent", "Aktion,20", match_field="title_de")
    a.refresh_from_db()
    assert (a.available_quantity, a.discount_percent) == (3, 20)


# --- прочие поля: то же правило ------------------------------------------------------------


def test_product_other_fields_survive_a_file_without_their_columns():
    category = Category.objects.create(name={"de": "Backwaren"}, slug="backwaren")
    p = _product(
        name={"de": "Brot", "en": "Bread", "tr": "Ekmek"},
        description={"de": "Knusprig", "en": "Crisp"},
        currency="CHF",
        is_active=False,
        category=category,
    )
    _import("product", "sku,name_de,base_price", "B-1,Brot neu,3.00")
    p.refresh_from_db()
    assert p.name == {"de": "Brot neu", "en": "Bread", "tr": "Ekmek"}
    assert p.description == {"de": "Knusprig", "en": "Crisp"}
    assert (p.currency, p.is_active, p.category) == ("CHF", False, category)


def test_variant_other_fields_survive_a_file_without_their_columns():
    v = ProductVariant.objects.create(
        product=_product(),
        label="100 g",
        sku="V-1",
        gtin="4006381333931",
        price=Decimal("4.50"),
        content_amount=Decimal("100"),
        is_active=False,
    )
    _import("product_variant", "product_sku,label,stock_quantity", "B-1,100 g,8")
    v.refresh_from_db()
    assert v.stock_quantity == 8
    assert (v.sku, v.gtin, v.price, v.content_amount, v.is_active) == (
        "V-1",
        "4006381333931",
        Decimal("4.50"),
        Decimal("100"),
        False,
    )


def test_variant_axis_survives_a_file_without_its_column():
    """33-DR: нашли по названию — ось без колонки не стирается, ось с колонкой пишется."""
    v = ProductVariant.objects.create(product=_product(), label="S Blau", size="S", color="Blau")
    _import("product_variant", "product_sku,label,size", "B-1,S Blau,M")
    v.refresh_from_db()
    assert (v.label, v.size, v.color) == ("S Blau", "M", "Blau")


def test_an_empty_axis_cell_still_clears_the_axis():
    v = ProductVariant.objects.create(product=_product(), label="S Blau", size="S", color="Blau")
    _import("product_variant", "product_sku,label,size,color", "B-1,S Blau,M,")
    v.refresh_from_db()
    assert (v.size, v.color) == ("M", "")


def test_imported_price_refreshes_the_city_listing_of_a_running_promotion(monkeypatch):
    """33-DR: цену акции «−20 %» каталог города считает от цены товара."""
    from apps.aggregator import stock_sync

    promo = _promo(product=_product(), discount_percent=20)
    touched = []
    monkeypatch.setattr(stock_sync, "touch_promotion", touched.append)
    _import("product", "sku,name_de,base_price", "B-1,Brot,3.00")
    assert touched == [promo.pk]


def test_promotion_other_fields_survive_a_file_without_their_columns():
    now = timezone.now()
    a = _promo(
        title={"de": "Aktion", "en": "Deal"},
        description={"de": "Nur heute"},
        product=_product(),
        promo_type="discount",
        discount_percent=10,
        price_override=Decimal("1.50"),
        compare_at_price=Decimal("2.00"),
        max_per_customer=3,
        reservation_ttl_hours=48,
        auto_confirm=True,
        starts_at=now,
        ends_at=now + timedelta(days=2),
    )
    keep = [f.attname for f in Promotion._meta.concrete_fields]
    keep = [f for f in keep if f not in ("available_quantity", "updated_at")]
    before = Promotion.objects.values(*keep).get(pk=a.pk)
    _import("promotion", "title_de,available_quantity", "Aktion,7", match_field="title_de")
    a.refresh_from_db()
    assert a.available_quantity == 7
    assert Promotion.objects.values(*keep).get(pk=a.pk) == before


# --- защита: пустая ячейка и новая позиция — как раньше ------------------------------------


def test_an_empty_stock_cell_still_clears_the_stock():
    p = _product(stock_quantity=5)
    v = ProductVariant.objects.create(product=p, label="100 g", stock_quantity=4)
    a = _promo(available_quantity=3)
    _import("product", "sku,name_de,base_price,stock_quantity", "B-1,Brot,3.00,")
    _import("product_variant", "product_sku,label,stock_quantity", "B-1,100 g,")
    _import("promotion", "title_de,available_quantity", "Aktion,", match_field="title_de")
    for obj in (p, v, a):
        obj.refresh_from_db()
    assert (p.stock_quantity, v.stock_quantity, a.available_quantity) == (None, None, None)


def test_an_empty_text_cell_still_clears_only_its_language():
    p = _product(description={"de": "Knusprig", "en": "Crisp"})
    _import("product", "sku,name_de,base_price,description_de", "B-1,Brot,3.00,")
    p.refresh_from_db()
    assert p.description == {"en": "Crisp"}


def test_new_items_without_the_columns_get_the_old_defaults():
    _import("product", "sku,name_de,base_price", "N-1,Neu,3.00")
    _import("product_variant", "product_sku,label", "N-1,100 g")
    _import("promotion", "title_de", "Neue Aktion", match_field="title_de")
    p = Product.objects.get(sku="N-1")
    v = ProductVariant.objects.get(product=p)
    a = Promotion.objects.get(title__de="Neue Aktion")
    assert (p.stock_quantity, p.currency, p.is_active, p.description) == (None, "EUR", True, {})
    assert (v.stock_quantity, v.price, v.is_active) == (None, None, True)
    assert (a.available_quantity, a.max_per_customer, a.reservation_ttl_hours, a.status) == (
        None,
        1,
        24,
        "draft",
    )

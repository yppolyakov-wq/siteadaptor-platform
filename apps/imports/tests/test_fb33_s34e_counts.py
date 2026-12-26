"""FB-33 34e: целые числа импорта — один разбор; отставший перевод — в итоге импорта.

Непонятное число раньше молча становилось «остаток не ограничен»: «12 Stk» стирало остаток.
Теперь строка — в ошибках превью. Идёт настоящий импорт: файл (CSV или Excel) → превью → запись."""

import io
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import render_to_string
from django.utils import translation
from openpyxl import Workbook

from apps.catalog.models import Product, ProductVariant
from apps.imports.models import ImportJob
from apps.imports.processors import base
from apps.imports.tasks import preview_import, run_import
from apps.promotions.models import Promotion

GOOD = [
    ("12", 12),
    (" 12 ", 12),
    ("0", 0),
    ("007", 7),
    ("+5", 5),
    (12, 12),
    (12.0, 12),  # Excel
    (11.999999999999998, 12),  # Excel: формула, на экране «12»
    ("12,0", 12),
    ("12.0", 12),
    ("12,00", 12),
    ("12.00", 12),
    ("12,0000", 12),  # выгрузки складских программ
    ("0,000", 0),
    ("0.000", 0),
    ("1 200", 1200),
    ("1\u00a0200", 1200),
    ("1\u202f200", 1200),
    ("1.200,00", 1200),
    ("1.234.567", 1234567),
]
EMPTY = [None, "", "  ", "\u00a0"]
BAD = [
    "1.000",  # 1000 или 1 — решает человек
    "1,000",
    "12.000",
    "12 Stk",
    "12x",
    "abc",
    "-5",
    -5,
    -5.0,
    "12,5",
    12.5,
    "1 2",
    "12 34",
    "1.2.3",
    "1,000.00",
    "1e3",
    "0x10",
    "1_000",  # int() такое принимал
    "\u0661\u0662",  # цифры другого письма
    "#N/A",
    "nan",
    float("nan"),
    float("inf"),
    True,
    "4006381333931",  # штрихкод в колонке остатка: не влезает в столбец базы
    "9" * 5000,
]


@pytest.mark.parametrize(("raw", "value"), GOOD, ids=[repr(r) for r, _ in GOOD])
def test_count_is_read(raw, value):
    got = base.parse_count(raw)
    assert (got, type(got)) == (value, int)


@pytest.mark.parametrize("raw", EMPTY, ids=repr)
def test_an_empty_cell_is_no_count(raw):
    assert base.parse_count(raw) is None


@pytest.mark.parametrize("raw", BAD, ids=lambda r: repr(r)[:20])
def test_an_unclear_count_is_refused(raw):
    with pytest.raises(ValueError):
        base.parse_count(raw)


# --- импорт целиком ------------------------------------------------------------------------


def _file(kind, header, rows):
    if kind == "csv":
        text = "\n".join(";".join(str(c) for c in r) for r in [header, *rows])
        return SimpleUploadedFile("i.csv", text.encode())
    book = Workbook()
    for r in [header, *rows]:
        book.active.append(r)
    out = io.BytesIO()
    book.save(out)
    return SimpleUploadedFile("i.xlsx", out.getvalue())


def _job(resource, header, *rows, kind="csv", match_field="sku"):
    job = ImportJob.objects.create(
        resource_type=resource,
        status="mapped",
        source_file=_file(kind, header, rows),
        column_mapping={c: c for c in header},
        options={"update_existing": True, "match_field": match_field, "delimiter": "semicolon"},
    )
    return _preview(job)


def _preview(job):
    preview_import(dedupe_key=None, schema_name="public", job_id=str(job.id))
    job.refresh_from_db()
    return job


def _run(job):
    run_import(dedupe_key=None, schema_name="public", job_id=str(job.id))
    job.refresh_from_db()
    assert job.status == "completed", job.error_summary
    return job


def _product(**kw):
    return Product.objects.create(
        **{"name": {"de": "Brot"}, "base_price": Decimal("2.00"), "sku": "B-1", **kw}
    )


PRODUCT = ["sku", "name_de", "base_price", "stock_quantity"]


@pytest.mark.django_db
@pytest.mark.parametrize("raw", ["12 Stk", "1.000", "-5", "4006381333931"])
def test_a_bad_product_stock_is_a_preview_error_and_changes_nothing(raw):
    p = _product(stock_quantity=5)
    job = _job("product", PRODUCT, ["B-1", "Brot", "3.00", raw], ["B-2", "Neu", "1.00", "4"])
    assert (job.ok_rows, job.error_rows) == (1, 1)
    assert job.rows.get(line_no=1).errors == ["stock_quantity is not a valid number"]
    _run(job)
    p.refresh_from_db()
    assert (p.stock_quantity, p.base_price) == (5, Decimal("2.00"))
    assert Product.objects.get(sku="B-2").stock_quantity == 4


@pytest.mark.django_db
def test_a_bad_variant_stock_is_a_preview_error():
    v = ProductVariant.objects.create(product=_product(), label="100 g", stock_quantity=4)
    job = _job(
        "product_variant", ["product_sku", "label", "stock_quantity"], ["B-1", "100 g", "12 Stk"]
    )
    assert [r.errors for r in job.rows.all()] == [["stock_quantity is not a valid number"]]
    _run(job)
    v.refresh_from_db()
    assert v.stock_quantity == 4


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field", "raw"),
    [
        ("available_quantity", "12 Stk"),
        ("max_per_customer", "zwei"),
        ("max_per_customer", "40000"),  # столбец базы — до 32767
        ("reservation_ttl_hours", "48 Std."),
        ("reservation_ttl_hours", "2000000000"),  # срок резерва не помещался в дату — 500
        ("discount_percent", "-5"),
        ("discount_percent", "40000"),
    ],
)
def test_a_bad_promotion_number_is_a_preview_error(field, raw):
    job = _job("promotion", ["title_de", field], ["Aktion", raw], match_field="title_de")
    assert [r.errors for r in job.rows.all()] == [[f"{field} is not a valid number"]]
    _run(job)
    assert not Promotion.objects.exists()


@pytest.mark.django_db
def test_promotion_numbers_from_excel_are_read():
    header = ["title_de", "discount_percent", "available_quantity", "max_per_customer"]
    job = _job("promotion", header, ["Aktion", 20.0, "50,00", 0], kind="xlsx")
    assert job.error_rows == 0
    _run(job)
    a = Promotion.objects.get()
    # «0» на покупателя — прежнее умолчание 1
    assert (a.discount_percent, a.available_quantity, a.max_per_customer) == (20, 50, 1)


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_an_ordinary_price_list_has_no_errors(kind):
    """Защита: обычный прайс — без ошибок, остатки точные, пустой остаток — не ведётся."""
    rows = [
        ["4711", "Brot", "2,50", "12"],
        ["4712", "Kuchen", "3.10", "12,00" if kind == "csv" else 12.0],
        ["4713", "Torte", "28,00", "1.200,00" if kind == "csv" else 1200],
        ["4714", "Milch", "1.20", "0,000" if kind == "csv" else 0],
        ["4715", "Kaffee", "9", ""],
    ]
    job = _job("product", PRODUCT, *rows, kind=kind)
    assert (job.ok_rows, job.error_rows) == (5, 0), [r.errors for r in job.rows.all()]
    _run(job)
    got = dict(Product.objects.values_list("sku", "stock_quantity"))
    assert got == {"4711": 12, "4712": 12, "4713": 1200, "4714": 0, "4715": None}


@pytest.mark.django_db
def test_junk_weight_is_still_skipped_not_refused():
    p = _product(shipping_weight_g=300, length_cm=10)
    header = ["sku", "name_de", "base_price", "shipping_weight_g", "length_cm"]
    job = _job("product", header, ["B-1", "Brot", "3.00", "250 g", "12,0"])
    assert job.error_rows == 0
    _run(job)
    p.refresh_from_db()
    assert (p.shipping_weight_g, p.length_cm, p.base_price) == (300, 12, Decimal("3.00"))


@pytest.mark.django_db
def test_excel_numbers_in_text_columns_do_not_break_the_import():
    """Артикул 4711 и размер 38 в Excel — числа; раньше на них падало всё превью."""
    job = _job("product", ["sku", "name_de", "base_price"], [4711, 1882, 2.5], kind="xlsx")
    _run(job)
    assert Product.objects.get(sku="4711").name["de"] == "1882"
    header = ["product_sku", "size", "stock_quantity"]
    job = _job("product_variant", header, [4711, 38, 3.0], kind="xlsx")
    assert (job.status, job.error_rows) == ("previewed", 0)
    _run(job)
    v = ProductVariant.objects.get()
    assert (v.product.sku, v.size, v.stock_quantity) == ("4711", "38", 3)
    job = _job("promotion", ["title_de"], [2026], kind="xlsx", match_field="title_de")
    _run(job)
    assert Promotion.objects.get().title == {"de": "2026"}


# --- запуск не доверяет превью -------------------------------------------------------------


@pytest.mark.django_db
def test_run_does_not_trust_an_old_preview():
    """Превью посчитано до выката: «12 Stk» стоит в годных."""
    p = _product(stock_quantity=5)
    job = _job("product", PRODUCT, ["B-1", "Brot", "3.00", "12 Stk"], ["B-2", "Neu", "1.00", "4"])
    job.rows.update(status="ok", errors=[])
    ImportJob.objects.filter(pk=job.pk).update(ok_rows=2, error_rows=0)
    _run(job)
    p.refresh_from_db()
    assert (p.stock_quantity, p.base_price) == (5, Decimal("2.00"))
    row = job.rows.get(line_no=1)
    assert (row.status, row.errors) == ("error", ["stock_quantity is not a valid number"])
    assert (job.total_rows, job.ok_rows, job.error_rows, job.processed_rows) == (2, 1, 1, 1)
    assert Product.objects.get(sku="B-2").stock_quantity == 4


@pytest.mark.django_db
def test_a_parent_deleted_after_the_preview_is_a_row_error_not_a_failed_import():
    product = _product()
    _product(sku="B-2")
    header = ["product_sku", "label"]
    job = _job("product_variant", header, ["B-1", "100 g"], ["B-2", "100 g"])
    product.delete()
    _run(job)
    assert (job.ok_rows, job.error_rows, job.processed_rows) == (1, 1, 1)
    assert ProductVariant.objects.get().product.sku == "B-2"


@pytest.mark.django_db
@pytest.mark.parametrize("raw", ["101", "150"])
def test_a_discount_above_100_percent_is_a_row_error(raw):
    """34-CR: «150» давало отрицательную цену."""
    header = ["title_de", "discount_percent"]
    job = _job("promotion", header, ["Zu viel", raw], ["Gratis", "100"], match_field="title_de")
    assert job.rows.get(line_no=1).errors == ["discount_percent must be between 0 and 100"]
    _run(job)
    assert [p.discount_percent for p in Promotion.objects.all()] == [100]


@pytest.mark.django_db
def test_the_result_names_the_refused_rows():
    """34-CR: отказ при запуске был виден только числом — какая строка и почему, не узнать."""
    job = _job("product", PRODUCT, ["B-1", "Brot", "3.00", "12 Stk"], ["B-2", "Neu", "1.00", "4"])
    job.rows.update(status="ok", errors=[])
    ImportJob.objects.filter(pk=job.pk).update(ok_rows=2, error_rows=0)
    html = render_to_string("imports/_status_card.html", {"job": _run(job)})
    assert "stock_quantity is not a valid number" in html
    assert html.count("data-error-row") == 1


@pytest.mark.django_db
def test_a_lagged_translation_is_not_shown_as_an_error():
    _product(name={"de": "Brot", "en": "Bread"})
    job = _run(_job("product", ["sku", "name_de", "base_price"], ["B-1", "Neu", "1"]))
    html = render_to_string("imports/_status_card.html", {"job": job})
    assert job.rows.get().errors == ["i18n_lagged"]
    assert "data-error-row" not in html and "i18n_lagged" not in html


# --- отставший перевод ---------------------------------------------------------------------


def _lagged(job):
    return (job.options or {}).get("i18n_lagged", 0)


@pytest.mark.django_db
def test_changed_german_with_an_old_translation_is_counted():
    a = _product(sku="A", name={"de": "Brot", "en": "Bread"})
    _product(sku="B", name={"de": "Kuchen", "tr": "Kek"}, description={"de": "Alt", "ru": "Старый"})
    _product(sku="C", name={"de": "Milch"})  # перевода нет — не отстал
    _product(sku="D", name={"de": "Tee", "en": "Tea"})  # немецкий прежний
    _product(sku="E", name={"de": "Saft", "en": ""})  # пустой перевод — не перевод
    _product(sku="F", name={"de": "Eis", "en": "Ice"}, description={"en": "Cold"})
    header = ["sku", "name_de", "base_price", "description_de"]
    job = _job(
        "product",
        header,
        ["A", "Brot neu", "1", ""],
        ["B", "Kuchen neu", "1", "Neu"],  # два поля — один товар
        ["C", "Milch neu", "1", ""],
        ["D", " Tee ", "1", ""],
        ["E", "Saft neu", "1", ""],
        ["F", "Eis", "1", "Kalt"],  # немецкого не было — не «изменён»
        ["G", "Neu", "1", ""],
    )
    assert _lagged(job) == 0
    _run(job)
    assert _lagged(job) == 2
    assert job.options["match_field"] == "sku"  # прочие настройки целы
    a.refresh_from_db()
    assert a.name == {"de": "Brot neu", "en": "Bread"}  # перевод оставлен


@pytest.mark.django_db
def test_a_language_with_its_own_column_does_not_lag():
    _product(name={"de": "Brot", "en": "Bread"})
    header = ["sku", "name_de", "name_en", "base_price"]
    assert _lagged(_run(_job("product", header, ["B-1", "Brot neu", "Bread", "1"]))) == 0
    Product.objects.update(name={"de": "Brot", "en": "Bread", "tr": "Ekmek"})
    assert _lagged(_run(_job("product", header, ["B-1", "Brot neu", "New", "1"]))) == 1


@pytest.mark.django_db
def test_a_product_description_alone_can_lag():
    _product(description={"de": "Alt", "tr": "Eski"})
    header = ["sku", "name_de", "base_price", "description_de"]
    assert _lagged(_run(_job("product", header, ["B-1", "Brot", "1", "Neu"]))) == 1


@pytest.mark.django_db
def test_a_promotion_description_can_lag():
    Promotion.objects.create(
        title={"de": "Aktion", "en": "Deal"}, description={"de": "Alt", "en": "Old"}
    )
    header = ["title_de", "description_de"]
    job = _job("promotion", header, ["Aktion", "Neu"], match_field="title_de")
    assert _lagged(_run(job)) == 1


@pytest.mark.django_db
def test_a_second_run_neither_doubles_nor_loses_the_count():
    _product(name={"de": "Brot", "en": "Bread"})
    header = ["sku", "name_de", "base_price"]
    # один товар двумя строками: немецкий меняется и в первом, и во втором запуске
    job = _job("product", header, ["B-1", "Brot A", "1"], ["B-1", "Brot B", "1"])
    assert _lagged(_run(job)) == 1
    assert _lagged(_run(job)) == 1


@pytest.mark.django_db
def test_a_new_preview_starts_the_count_again():
    job = _job("product", ["sku", "name_de", "base_price"], ["B-1", "Brot", "1"])
    ImportJob.objects.filter(pk=job.pk).update(options={**job.options, "i18n_lagged": 7})
    job = _preview(job)
    assert (_lagged(job), job.options["match_field"]) == (0, "sku")


@pytest.mark.django_db
def test_the_count_survives_a_run_broken_in_the_middle(monkeypatch):
    """Первая пачка записана, вторая упала: повтор не видит разницы в первой — счёт из неё цел."""
    from apps.imports import tasks
    from apps.imports.processors.product import ProductProcessor

    monkeypatch.setattr(tasks, "BATCH_SIZE", 1)
    for sku in ("A", "B"):
        _product(sku=sku, name={"de": "Brot", "en": "Bread"})
    header = ["sku", "name_de", "base_price"]
    job = _job("product", header, ["A", "Neu", "1"], ["B", "Neu", "1"])
    real = ProductProcessor.create_or_update

    def broken(self, data, **kw):
        if data["sku"] == "B":
            raise RuntimeError("Abbruch")
        return real(self, data, **kw)

    monkeypatch.setattr(ProductProcessor, "create_or_update", broken)
    with pytest.raises(RuntimeError):
        run_import(dedupe_key=None, schema_name="public", job_id=str(job.id))
    job.refresh_from_db()
    assert (job.status, _lagged(job)) == ("failed", 1)
    monkeypatch.setattr(ProductProcessor, "create_or_update", real)
    assert _lagged(_run(job)) == 2


@pytest.mark.django_db
def test_the_card_says_it_only_when_something_lags():
    job = ImportJob.objects.create(status="completed", options={"i18n_lagged": 1})

    def card():
        with translation.override("de"):
            return render_to_string("imports/_status_card.html", {"job": job})

    assert "Bei 1 Artikel wurde der deutsche Text geändert" in card()
    job.options = {"i18n_lagged": 3}
    assert "Bei 3 Artikeln wurde der deutsche Text geändert" in card()
    for quiet in ({}, {"i18n_lagged": 0}):
        job.options = quiet
        assert "data-i18n-lagged" not in card()

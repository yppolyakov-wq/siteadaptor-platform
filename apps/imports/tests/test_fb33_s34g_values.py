"""FB-33 34g: цена, дата, да/нет, ссылка и длина в импорте — непонятное это ошибка строки.

Раньше «1.200» становилось 1,20 €, «nö» включало товар, опечатка в адресе категории стирала категорию,
мусор в дате делал акцию бессрочной, а «1e50» и артикул в 300 знаков роняли весь импорт."""

import csv
import datetime as dt
import io
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from django.utils import timezone

from apps.catalog import price_list
from apps.catalog.models import Category, Product, ProductVariant
from apps.core import money
from apps.imports.models import ImportJob
from apps.imports.processors import base
from apps.imports.tests.test_fb33_s34e_counts import _job, _preview, _product, _run
from apps.promotions.models import Promotion

NBSP, NNBSP = "\u00a0", "\u202f"

PRICES = [
    ("12", "12.00"),
    ("12,5", "12.50"),
    ("12,50", "12.50"),
    ("12.50", "12.50"),
    (" 12,50 ", "12.50"),
    ("0", "0.00"),
    ("0,00", "0.00"),
    ("+5", "5.00"),
    (",50", "0.50"),
    (".50", "0.50"),
    ("1200", "1200.00"),
    ("1200,5", "1200.50"),
    ("1.200,00", "1200.00"),
    ("1,200.00", "1200.00"),
    ("1.200,5", "1200.50"),
    ("1 200,00", "1200.00"),
    ("1 200.00", "1200.00"),
    ("1 200", "1200.00"),
    (f"1{NBSP}200,00", "1200.00"),
    (f"1{NNBSP}200,00", "1200.00"),
    ("1.234.567", "1234567.00"),
    ("1,234,567.89", "1234567.89"),
    ("12,50 €", "12.50"),
    ("12,50€", "12.50"),
    (f"12,50{NBSP}€", "12.50"),
    ("€ 12.50", "12.50"),
    ("12,50 EUR", "12.50"),
    ("0,500", "0.50"),  # ноль впереди — не тысячи
    ("12,5000", "12.50"),  # выгрузки складских программ
    ("11.7691", "11.77"),
    ("1234.567", "1234.57"),  # четыре цифры до знака — не тысячи
    (12, "12.00"),  # Excel
    (12.5, "12.50"),
    (1.2, "1.20"),
    (1200.0, "1200.00"),
    (2.3000000000000003, "2.30"),
    (11.7691, "11.77"),  # формула «нетто × 1,19»
    (1.005, "1.01"),
    (99_999_999.99, "99999999.99"),
]
BAD_PRICES = [
    "1.200",  # 1200 € или 1,20 € — решает человек
    "1,200",
    "1.200 €",
    "12.345",
    "+1.200",
    "-1",
    "-0,50",
    -1,
    -1.5,
    "1 2",
    "12 50",
    "1 200.500,00",
    "1.2.3",
    "1.23,45",
    "1,23.45",
    "12,50,00",
    "abc",
    "12 Euro und mehr",
    "ab 12,50",
    "12,50/kg",
    "€",
    "NaN",
    "Infinity",
    float("nan"),
    float("inf"),
    "1e50",
    "1E3",
    1e50,
    "100000000",  # больше столбца
    100_000_000,
    "0,004",  # стало бы бесплатным
    0.001,
    "1_000",
    "\u0661\u0662",
    "#N/A",
    True,
    "9" * 5000,
]


@pytest.mark.parametrize(("raw", "value"), PRICES, ids=[repr(r) for r, _ in PRICES])
def test_price_is_read(raw, value):
    assert str(money.parse_cell_amount(raw)) == value


@pytest.mark.parametrize("raw", [None, "", "  ", NBSP], ids=repr)
def test_an_empty_price_cell_is_none(raw):
    assert money.parse_cell_amount(raw) is None


@pytest.mark.parametrize("raw", BAD_PRICES, ids=lambda r: repr(r)[:20])
def test_an_unclear_price_is_refused(raw):
    with pytest.raises(ValueError):
        money.parse_cell_amount(raw)


def test_the_screens_keep_their_own_rules():
    """Разбор форм кабинета не изменился: файлу позволено больше, чем полю ввода."""
    assert money.parse_money("1.200") == Decimal("1.200")
    assert money.parse_money("-5") == Decimal("-5")
    for raw in ("1.200", "1,200.00", "12,5000", "12,50 EUR"):
        with pytest.raises(ValueError):
            money.parse_amount(raw)


FLAGS = [
    *((raw, True) for raw in ("1", "ja", "JA", " Ja ", "j", "yes", "y", "true", "TRUE", "wahr")),
    *((raw, True) for raw in ("WAHR", "on", "x", "X", "aktiv", "да", "Да", "evet", "так", "✓")),
    *((raw, True) for raw in (True, 1, 1.0)),
    *((raw, False) for raw in ("0", "nein", "NEIN", "n", "no", "false", "FALSCH", "off")),
    *((raw, False) for raw in ("inaktiv", "нет", "hayır", "HAYIR", "ні", False, 0, 0.0)),
]


@pytest.mark.parametrize(("raw", "value"), FLAGS, ids=[repr(r) for r, _ in FLAGS])
def test_flag_is_read(raw, value):
    assert base.parse_flag(raw, default=not value) is value


@pytest.mark.parametrize("default", [True, False])
@pytest.mark.parametrize("raw", [None, "", "  "], ids=repr)
def test_an_empty_flag_is_the_default(raw, default):
    assert base.parse_flag(raw, default=default) is default


@pytest.mark.parametrize("raw", ["nö", "vielleicht", "2", 2, "10", "jain", "?", "-", 0.5])
def test_an_unclear_flag_is_refused(raw):
    with pytest.raises(ValueError):
        base.parse_flag(raw, default=True)


MOMENTS = [
    ("2026-12-31", (2026, 12, 31, 0, 0)),
    ("2026-12-31 18:00", (2026, 12, 31, 18, 0)),
    ("2026-12-31T18:00", (2026, 12, 31, 18, 0)),
    ("2026-12-31 18:00:00", (2026, 12, 31, 18, 0)),
    ("2026-07-01T16:00:00Z", (2026, 7, 1, 18, 0)),
    ("2026-07-01T18:00:00+02:00", (2026, 7, 1, 18, 0)),
    ("31.12.2026", (2026, 12, 31, 0, 0)),
    ("31.12.2026 18:00", (2026, 12, 31, 18, 0)),
    ("31.12.2026, 18:00", (2026, 12, 31, 18, 0)),
    ("31.12.2026 18:00:00", (2026, 12, 31, 18, 0)),
    ("31.12.2026 18:00 Uhr", (2026, 12, 31, 18, 0)),
    ("1.2.2026 9:05", (2026, 2, 1, 9, 5)),
    ("31.12.26", (2026, 12, 31, 0, 0)),
    ("1.2.2026", (2026, 2, 1, 0, 0)),
    ("20261231", (2026, 12, 31, 0, 0)),
    ("9999-12-31", (9999, 12, 31, 0, 0)),
]


@pytest.mark.parametrize(("raw", "value"), MOMENTS, ids=[r for r, _ in MOMENTS])
def test_moment_is_read(raw, value):
    got = base.parse_moment(raw)
    assert timezone.is_aware(got)
    assert timezone.localtime(got).replace(tzinfo=None) == dt.datetime(*value)


DATES_ONLY = ("31.12.2026", "1.2.2026", "31.12.26", "2026-12-31", "20261231", "9999-12-31")


@pytest.mark.parametrize(("raw", "value"), MOMENTS, ids=[r for r, _ in MOMENTS])
def test_an_end_without_a_time_is_the_end_of_that_day(raw, value):
    """34-S: «Ende 31.12.2026» — весь день 31-го; время указано, даже 00:00, — как указано."""
    got = timezone.localtime(base.parse_moment(raw, end_of_day=True)).replace(tzinfo=None)
    clock = (23, 59) if raw in DATES_ONLY else value[3:]
    assert got == dt.datetime(*value[:3], *clock)


@pytest.mark.parametrize("raw", ["31.12.2026 00:00", "2026-12-31 00:00:00", "2026-12-31T00:00"])
def test_an_end_with_a_given_midnight_stays_midnight(raw):
    got = timezone.localtime(base.parse_moment(raw, end_of_day=True)).replace(tzinfo=None)
    assert got == dt.datetime(2026, 12, 31)


def test_the_end_of_a_day_follows_summer_time():
    ends = [base.parse_moment(d, end_of_day=True) for d in ("28.3.2026", "29.3.2026")]
    assert [e.astimezone(dt.UTC).hour for e in ends] == [22, 21]


@pytest.mark.parametrize(
    ("fmt", "clock"),
    [
        ("mm-dd-yy", (23, 59)),  # «Datum, kurz» Excel
        ("DD.MM.YYYY", (23, 59)),
        ('[$-407]d. mmmm yyyy" (Schluss)";@', (23, 59)),
        ("yyyy-mm-dd h:mm:ss", (0, 0)),
        ("DD.MM.YYYY HH:MM", (0, 0)),
    ],
)
@pytest.mark.django_db
def test_an_excel_date_cell_without_a_time_ends_that_day(fmt, clock):
    """34-S: Excel хранит дату и дату с 00:00 одинаково — различает их формат ячейки."""
    from openpyxl import Workbook

    book = Workbook()
    book.active.append(["title_de", "starts_at", "ends_at"])
    book.active.append(["A", dt.datetime(2026, 12, 1), dt.datetime(2026, 12, 31)])
    for cell in book.active[2][1:]:
        cell.number_format = fmt
    buf = io.BytesIO()
    book.save(buf)
    job = _job("promotion", ["title_de", "starts_at", "ends_at"], kind="xlsx")
    job.source_file.save("a.xlsx", SimpleUploadedFile("a.xlsx", buf.getvalue()), save=False)
    job.status = "mapped"
    job.save()
    _run(_preview(job))
    a = Promotion.objects.get()
    local = [timezone.localtime(m).replace(tzinfo=None) for m in (a.starts_at, a.ends_at)]
    assert local == [dt.datetime(2026, 12, 1), dt.datetime(2026, 12, 31, *clock)]


@pytest.mark.django_db
def test_a_column_named_by_an_excel_date_keeps_its_name():
    """34-Z: заголовок-дата («остаток на 01.12.») звался по-разному при сопоставлении и при чтении
    строк: колонка терялась молча, остаток становился «не ограничен»."""
    from openpyxl import Workbook

    from apps.imports import xlsxutil

    book = Workbook()
    book.active.append(["sku", "name_de", "base_price", dt.date(2026, 12, 1)])
    book.active.append(["B-1", "Brot", 3, 5])
    buf = io.BytesIO()
    book.save(buf)
    p = _product(stock_quantity=9)
    job = _job("product", ["sku", "name_de", "base_price"], kind="xlsx")
    job.source_file.save("a.xlsx", SimpleUploadedFile("a.xlsx", buf.getvalue()), save=False)
    headers = xlsxutil.read_headers(job.source_file)
    assert headers == list(next(xlsxutil.read_rows(job.source_file)))
    fields = ["sku", "name_de", "base_price", "stock_quantity"]
    job.column_mapping = dict(zip(headers, fields, strict=True))
    job.status = "mapped"
    job.save()
    _run(_preview(job))
    p.refresh_from_db()
    assert p.stock_quantity == 5


@pytest.mark.django_db
def test_a_csv_promotion_without_times_runs_through_its_last_day():
    header = ["title_de", "starts_at", "ends_at"]
    _run(_job("promotion", header, ["A", "1.12.2026", "31.12.2026"]))
    a = Promotion.objects.get()
    local = [timezone.localtime(m).replace(tzinfo=None) for m in (a.starts_at, a.ends_at)]
    assert local == [dt.datetime(2026, 12, 1), dt.datetime(2026, 12, 31, 23, 59)]


@pytest.mark.parametrize("raw", [None, "", "  "], ids=repr)
def test_an_empty_moment_is_none(raw):
    assert base.parse_moment(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        "12/31/2026",
        "03/04/2026",  # 3 апреля или 4 марта
        "31.02.2026",
        "2026-02-30",
        "32.12.2026",
        "31.12.2026 25:00",
        "46387",  # порядковый номер дня Excel
        46387,
        46387.75,
        "18:00:00",
        "31.12.",
        "Ende Dezember",
        "bald",
        "2026",
        "0001-01-01",
        "9999-12-31T23:59:00-05:00",
        True,
        "9" * 5000,
    ],
    ids=lambda r: repr(r)[:28],
)
def test_an_unclear_moment_is_refused(raw):
    with pytest.raises(ValueError):
        base.parse_moment(raw)


# --- импорт целиком ------------------------------------------------------------------------

PRODUCT = ["sku", "name_de", "base_price"]
GOOD_ROW = {"sku": "OK-1", "name_de": "Gut", "base_price": "1.00"}


def _one_bad(resource, good, bad, **kw):
    """Файл из двух строк: плохая и хорошая. Ошибки плохой; хорошая обязана записаться."""
    header = list({**good, **bad})
    rows = [[row.get(c, "") for c in header] for row in (bad, good)]
    job = _job(resource, header, *rows, **kw)
    assert job.status == "previewed"
    assert (job.ok_rows, job.error_rows) == (1, 1), [r.errors for r in job.rows.all()]
    errors = job.rows.get(line_no=1).errors
    # старое превью: плохая строка стоит в годных — запуск проверяет её заново
    job.rows.update(status="ok", errors=[])
    ImportJob.objects.filter(pk=job.pk).update(ok_rows=2, error_rows=0)
    _run(job)
    assert (job.ok_rows, job.error_rows, job.processed_rows) == (1, 1, 1)
    assert job.rows.get(line_no=1).errors == errors
    return errors


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field", "raw", "error"),
    [
        ("base_price", "1.200", "base_price is not a valid number"),
        ("base_price", "NaN", "base_price is not a valid number"),
        ("base_price", "1e50", "base_price is not a valid number"),
        ("base_price", "-1", "base_price is not a valid number"),
        ("list_price", "1.200", "list_price is not a valid number"),
        ("cost_price", "k. A.", "cost_price is not a valid number"),
        ("vat_rate", "Infinity", "vat_rate must be 0, 7 or 19"),
        ("vat_rate", "1e50", "vat_rate must be 0, 7 or 19"),
        ("is_active", "nö", "is_active must be yes or no"),
        ("bulky", "vielleicht", "bulky must be yes or no"),
        ("category_slug", "broht", "category_slug not found"),
        ("sku", "A" * 101, "sku is too long (max. 100)"),
        ("gtin", "4006381333931, 4006381333948", "gtin is too long (max. 14)"),
        ("brand", "M" * 121, "brand is too long (max. 120)"),
        ("currency", "Taler", "currency is not valid"),
        ("currency", "12", "currency is not valid"),
    ],
)
def test_a_bad_product_cell_is_an_error_of_its_row_only(field, raw, error):
    bread = Category.objects.create(name={"de": "Brot"}, slug="brot")
    _product(stock_quantity=5, category=bread, is_active=False, list_price=Decimal("3.00"))
    before = Product.objects.values().get()
    bad = {"sku": "B-1", "name_de": "Neu", "base_price": "3.00", field: raw}
    assert _one_bad("product", GOOD_ROW, bad) == [error]
    assert Product.objects.values().get(pk=before["id"]) == before
    assert list(Product.objects.exclude(pk=before["id"]).values_list("sku", flat=True)) == ["OK-1"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field", "raw", "error"),
    [
        ("price", "1.200", "price is not a valid number"),
        ("price", "1e50", "price is not a valid number"),
        ("price", "-1", "price is not a valid number"),
        ("content_amount", "100 g", "content_amount is not a valid number"),
        ("content_amount", "1.000", "content_amount is not a valid number"),
        ("is_active", "nö", "is_active must be yes or no"),
        ("sku", "A" * 101, "sku is too long (max. 100)"),
        ("gtin", "4" * 15, "gtin is too long (max. 14)"),
        ("size", "S" * 41, "size is too long (max. 40)"),
        ("color", "B" * 41, "color is too long (max. 40)"),
        ("label", "L" * 101, "label is too long (max. 100)"),
    ],
)
def test_a_bad_variant_cell_is_an_error_of_its_row_only(field, raw, error):
    ProductVariant.objects.create(
        product=_product(), label="100 g", price=Decimal("4.00"), content_amount=100
    )
    before = ProductVariant.objects.values().get()
    good = {"product_sku": "B-1", "label": "250 g", "price": "5"}
    bad = {"product_sku": "B-1", "label": "100 g", "price": "4", field: raw}
    assert _one_bad("product_variant", good, bad) == [error]
    assert ProductVariant.objects.values().get(pk=before["id"]) == before
    assert ProductVariant.objects.count() == 2


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field", "raw", "error"),
    [
        ("price_override", "1.200", "price_override is not a valid number"),
        ("compare_at_price", "NaN", "compare_at_price is not a valid number"),
        ("starts_at", "bald", "starts_at is not a valid date"),
        ("ends_at", "12/31/2026", "ends_at is not a valid date"),
        ("ends_at", "2026-02-30", "ends_at is not a valid date"),
        ("auto_confirm", "nö", "auto_confirm must be yes or no"),
        ("product_sku", "B-9", "product_sku not found"),
        ("promo_type", "Gutschein", "promo_type must be reservation or discount"),
    ],
)
def test_a_bad_promotion_cell_is_an_error_of_its_row_only(field, raw, error):
    end = timezone.make_aware(dt.datetime(2026, 12, 31))
    Promotion.objects.create(title={"de": "Aktion"}, product=_product(), ends_at=end)
    before = Promotion.objects.values().get()
    bad = {"title_de": "Aktion", field: raw}
    assert _one_bad("promotion", {"title_de": "Neu"}, bad, match_field="title_de") == [error]
    assert Promotion.objects.values().get(pk=before["id"]) == before


@pytest.mark.django_db
def test_an_empty_cell_works_as_before():
    bread = Category.objects.create(name={"de": "Brot"}, slug="brot")
    p = _product(category=bread, is_active=False, gtin="123", list_price=Decimal("3.00"))
    header = [*PRODUCT, "is_active", "category_slug", "gtin", "list_price", "currency"]
    _run(_job("product", header, ["B-1", "Brot", "1", "", "", "", "", ""]))
    p.refresh_from_db()
    assert (p.is_active, p.category, p.currency) == (True, None, "EUR")
    assert (p.gtin, p.list_price) == ("123", Decimal("3.00"))
    header = ["title_de", "starts_at", "ends_at", "price_override", "promo_type", "product_sku"]
    job = _run(_job("promotion", header, ["A", "", "", "", "", ""], match_field="title_de"))
    a = Promotion.objects.get()
    assert (job.error_rows, a.ends_at, a.price_override, a.product) == (0, None, None, None)
    assert a.promo_type == "reservation"


@pytest.mark.django_db
def test_excel_dates_flags_and_prices_are_read():
    p = _product()
    header = ["title_de", "product_sku", "starts_at", "ends_at", "price_override", "auto_confirm"]
    row = ["A", "B-1", dt.datetime(2026, 12, 1, 9, 30), dt.date(2026, 12, 31), 11.7691, True]
    _run(_job("promotion", header, row, kind="xlsx", match_field="title_de"))
    a = Promotion.objects.get()
    local = [timezone.localtime(m).replace(tzinfo=None) for m in (a.starts_at, a.ends_at)]
    assert local == [dt.datetime(2026, 12, 1, 9, 30), dt.datetime(2026, 12, 31, 23, 59)]
    assert (a.product, a.price_override, a.auto_confirm) == (p, Decimal("11.77"), True)
    header = [*PRODUCT, "is_active", "gtin", "currency"]
    row = [4711.0, "Brot", 1200, False, 4006381333931.0, "€"]
    _run(_job("product", header, row, kind="xlsx"))
    p = Product.objects.get(sku="4711")
    assert (p.base_price, p.is_active) == (Decimal("1200.00"), False)
    assert (p.gtin, p.currency) == ("4006381333931", "EUR")


@pytest.mark.django_db
def test_the_cabinet_export_comes_back_without_errors():
    """Обычный файл — выгрузка самого кабинета, и категорию из неё могли уже удалить."""
    from apps.catalog.views import products_export_csv

    bread = Category.objects.create(name={"de": "Brot"}, slug="brot")
    gone = Category.objects.create(name={"de": "Alt"}, slug="alt")
    _product(category=bread, list_price=Decimal("1200.00"), gtin="4006381333931", brand="Bio")
    _product(sku="-5", category=gone, is_active=False, bulky=True, vat_rate=Decimal("7.00"))
    gone.delete()
    req = RequestFactory().get("/")
    req.user = get_user_model().objects.create_user(username="chef", password="x")
    req.tenant = None
    raw = products_export_csv(req).content
    header = next(csv.reader(io.StringIO(raw.decode("utf-8-sig")), delimiter=";"))
    fields = ("sku", "base_price", "list_price", "vat_rate", "gtin", "brand", "is_active", "bulky")
    before = list(Product.objects.order_by("sku").values(*fields))
    job = ImportJob.objects.create(
        status="mapped",
        source_file=SimpleUploadedFile("p.csv", raw),
        column_mapping={c: c for c in header},
        options={"update_existing": True, "match_field": "sku", "delimiter": "semicolon"},
    )
    from apps.imports.tests.test_fb33_s34e_counts import _preview

    job = _preview(job)
    assert (job.ok_rows, job.error_rows) == (2, 0), [r.errors for r in job.rows.all()]
    _run(job)
    assert list(Product.objects.order_by("sku").values(*fields)) == before
    assert Product.objects.get(sku="B-1").category == bread


# --- прайс-лист ----------------------------------------------------------------------------


@pytest.fixture
def tea(db):
    p = _product(sku="HT1")
    for label, grams in (("100 g", 100), ("1.000 g", 1000)):
        ProductVariant.objects.create(
            product=p, label=label, content_amount=grams, price=Decimal("9.00")
        )
    return p


@pytest.mark.parametrize("raw", ["1.200", "1,200", "1 2", "NaN", "1e50", "-3", "0"])
def test_price_list_refuses_an_unclear_price(tea, raw):
    job = _job("price_list", ["sku", "size", "price"], ["HT1", "100 g", raw])
    assert (job.ok_rows, job.error_rows) == (0, 1)


@pytest.mark.parametrize(
    ("raw", "value"), [("1,200.00", "1200.00"), (11.7691, "11.77"), ("9,30 €", "9.30")]
)
def test_price_list_reads_the_same_prices(tea, raw, value):
    _run(_job("price_list", ["sku", "size", "price"], ["HT1", "100 g", raw], kind="xlsx"))
    assert tea.variants.get(label="100 g").price == Decimal(value)


def test_price_list_pack_with_a_thousands_dot(tea):
    """«1.000 g» читалось как 1 g: верный ответ даёт только фасовка с таким же названием."""
    price_list.apply_row("HT1", "1.000 g", "20", "")
    assert tea.variants.get(label="1.000 g").price == Decimal("20.00")
    for size, action in (("1.000 g", "nur"), ("2.000 g", ""), ("99999999 kg", "nur"), ("0", "nur")):
        with pytest.raises(price_list.PriceListError):
            price_list.check_row("HT1", size, "20", action)


@pytest.mark.parametrize(("size", "label"), [("2,500 kg", "2,5 kg"), ("1.250 kg", "1,25 kg")])
def test_price_list_kilograms_with_three_digits_are_clear(tea, size, label):
    """Ревью 34g: три знака у веса в кг — обычная запись, раньше такие строки входили."""
    ProductVariant.objects.create(product=tea, label=label, price=Decimal("1"))
    price_list.apply_row("HT1", size, "20", "")
    assert tea.variants.get(label=label).price == Decimal("20.00")


def test_price_list_article_from_excel_with_a_float(tea):
    Product.objects.filter(pk=tea.pk).update(sku="4711")
    job = _job("price_list", ["sku", "size", "price"], [4711.0, 100.0, 5], kind="xlsx")
    assert job.error_rows == 0, job.rows.get().errors


# --- ревью 34g -----------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("raw", "value"), [("Reservierung", "reservation"), ("Rabatt", "discount"), ("", "reservation")]
)
def test_promotion_type_as_the_cabinet_names_it(raw, value):
    _run(_job("promotion", ["title_de", "promo_type"], ["A", raw], match_field="title_de"))
    assert Promotion.objects.get().promo_type == value


@pytest.mark.django_db
def test_a_decimal_comma_that_split_the_cell_is_an_error():
    """«Brot,3,50» в файле с запятой: цена читалась как 3,00, а «50» молча терялось."""
    job = ImportJob.objects.create(
        status="mapped",
        source_file=SimpleUploadedFile("p.csv", b"Name,Preis\nBrot,3,50\nEis,2.50,\nTee,1.20\n"),
        column_mapping={"Name": "name_de", "Preis": "base_price"},
        options={"delimiter": "comma"},
    )
    from apps.imports.tests.test_fb33_s34e_counts import _preview

    job = _preview(job)
    assert (job.ok_rows, job.error_rows) == (2, 1)  # пустой хвост — не ошибка
    assert job.rows.get(line_no=1).errors == ["more cells than columns"]
    job.rows.update(status="ok", errors=[])  # старое превью
    _run(job)
    assert sorted(p.name["de"] for p in Product.objects.all()) == ["Eis", "Tee"]


@pytest.mark.django_db
def test_a_variant_label_taken_by_another_variant_is_a_row_error():
    p = _product()
    for size in ("S", "M"):
        ProductVariant.objects.create(product=p, label=size, size=size)
    good = {"product_sku": "B-1", "label": "L", "size": "L"}
    bad = {"product_sku": "B-1", "label": "M", "size": "S"}
    assert _one_bad("product_variant", good, bad) == ["label is already used by another variant"]
    assert sorted(p.variants.values_list("label", "size")) == [("L", "L"), ("M", "M"), ("S", "S")]


@pytest.mark.django_db
def test_a_row_the_base_refuses_does_not_take_the_batch_with_it(monkeypatch, caplog):
    from django.db import connection

    from apps.imports.processors.product import ProductProcessor

    real = ProductProcessor.create_or_update

    def write(self, data, **kw):
        obj = real(self, data, **kw)
        if data["sku"] == "B-1":
            with connection.cursor() as cursor:
                cursor.execute("SELECT 'x'::integer")
        return obj

    monkeypatch.setattr(ProductProcessor, "create_or_update", write)
    job = _run(_job("product", PRODUCT, ["B-1", "Brot", "1"], ["B-2", "Eis", "2"]))
    assert (job.ok_rows, job.error_rows, job.processed_rows) == (1, 1, 1)
    assert job.rows.get(line_no=1).errors == ["row could not be saved"]
    assert [p.sku for p in Product.objects.all()] == ["B-2"]
    assert any("line 1" in r.getMessage() for r in caplog.records)


@pytest.mark.django_db
def test_excel_false_clears_the_bulky_flag():
    p = _product(bulky=True)
    _run(_job("product", [*PRODUCT, "bulky"], ["B-1", "Brot", 1, False], kind="xlsx"))
    p.refresh_from_db()
    assert p.bulky is False


@pytest.mark.django_db
def test_the_export_apostrophe_is_not_counted_in_the_length():
    """Артикул «-…» в 100 знаков выгрузка пишет с защитным апострофом — это не «слишком длинный»."""
    sku = "-" + "5" * 99
    job = _run(_job("product", PRODUCT, ["'" + sku, "Brot", "1"]))
    assert job.error_rows == 0 and Product.objects.get().sku == sku

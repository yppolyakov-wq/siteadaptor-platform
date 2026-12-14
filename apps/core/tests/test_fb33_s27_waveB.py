"""FB-33 стопка 27, волна B — 27e/27f (roadmap `MC`, план стопки 27 §1.2, ответ владельца 11).

Суммы и ставки из форм кабинета читаются одним разбором `apps/core/money.py`
(`parse_amount`/`parse_money`), а не `Decimal(raw.replace(",", "."))`:
«1.234,50» — 1234,50 €, а не мусор/1,234 €; мусор, `NaN`, лишние знаки («12,345») — ошибка
формы `money.FORM_ERROR` («höchstens 2 Nachkommastellen»), запись не меняется (раньше — молча
0 €, округление или `None`); пустое поле — прежнее поведение.

27e — сделки: смета Handwerker (кол-во, цена, EK-ставка), книга поставщиков события (цена,
сумма в валюте), скидка рекламации закупки.
27f — цены и ставки: быстрая правка цены (`inline_edit`), процент цен ночей
(`allow_negative`), ставка НДС (`vat.parse_rate*` — мусор → прежние `None`/default)."""

from decimal import Decimal

import pytest
from django.contrib.messages import get_messages

from apps.core import money

pytestmark = pytest.mark.django_db


def _errors(req):
    return [str(m) for m in get_messages(req) if m.level_tag == "error"]


# --- 27e: смета Handwerker -------------------------------------------------------------


def _save_lines(**fields):
    from apps.jobs import views
    from apps.jobs.tests.test_erp6_margin import _job, _req

    job = _job()
    req = _req("post", data={"action": "save_lines", "line_text_1": "Arbeitszeit", **fields})
    views.job_detail(req, pk=job.pk)
    return job, req


@pytest.mark.parametrize(
    "field, raw",
    [
        ("line_price_1", "abc"),
        ("line_price_1", "12,345"),
        ("line_price_1", "NaN"),
        ("line_cost_1", "abc"),
        ("line_cost_1", "38,555"),
        ("line_qty_1", "zwei"),
    ],
)
def test_27e_job_line_garbage_is_form_error_not_saved(field, raw):
    job, req = _save_lines(**{"line_qty_1": "1", "line_price_1": "55", field: raw})
    assert _errors(req), raw
    assert not job.lines.exists()


def test_27e_job_line_german_thousands_and_blank():
    job, req = _save_lines(line_qty_1="1,5", line_price_1="1.234,50", line_cost_1="")
    line = job.lines.get()
    assert line.unit_price == Decimal("1234.50") and line.qty == Decimal("1.50")
    assert line.cost_rate is None  # пусто без расходника — ставка неизвестна, как было
    assert not _errors(req)
    job, _ = _save_lines(line_qty_1="", line_price_1="")
    line = job.lines.get()
    assert line.qty == 1 and line.unit_price == 0  # пустое — прежнее поведение


# --- 27e: книга поставщиков события -----------------------------------------------------


@pytest.mark.parametrize("raw", ["abc", "12,345", "Infinity", "1e30", "-5"])
def test_27e_event_supplier_cost_garbage_is_form_error(raw):
    from apps.events.logistics import SupplierBooking
    from apps.events.tests.test_t2_logistics_roster import _cab, _event
    from apps.events.views import event_logistics

    event = _event()
    req = _cab("post", {"action": "add_booking", "supplier_name": "Hotel", "cost_eur": raw})
    event_logistics(req, pk=event.pk)
    assert _errors(req) and not SupplierBooking.objects.exists()


def test_27e_event_supplier_original_amount_garbage_is_form_error():
    from apps.events.tests.test_t2_logistics_roster import _booking, _cab, _event
    from apps.events.views import event_logistics

    event = _event()
    b = _booking(event)
    req = _cab(
        "post",
        {"action": "edit_booking", "id": b.pk, "cost_eur": "10", "amount_original": "abc"},
    )
    event_logistics(req, pk=event.pk)
    b.refresh_from_db()
    assert _errors(req) and b.cost_cents == 42000  # запись не тронута


def test_27e_event_supplier_thousands_and_blank():
    from apps.events.logistics import SupplierBooking
    from apps.events.tests.test_t2_logistics_roster import _cab, _event
    from apps.events.views import event_logistics

    event = _event()
    req = _cab("post", {"action": "add_booking", "cost_eur": "1.234,50", "amount_original": ""})
    event_logistics(req, pk=event.pk)
    b = SupplierBooking.objects.get()
    assert b.cost_cents == 123450 and b.amount_original is None and not _errors(req)
    event_logistics(_cab("post", {"action": "add_booking", "cost_eur": ""}), pk=event.pk)
    assert SupplierBooking.objects.filter(cost_cents=0).exists()  # пусто — 0, как было


# --- 27e: скидка рекламации закупки -----------------------------------------------------


def _resolve(discount):
    from apps.inventory.tests.test_erp8_cabinet import _create_via_view, _received, _req
    from apps.inventory.views_purchasing import purchasing_view

    po, line = _received()
    _create_via_view(po, line)
    mangel = po.maengel.get().maengel.get()
    req = _req(
        "post",
        {
            "action": "resolve_mangel",
            "po": str(po.pk),
            "mangel": str(mangel.pk),
            "decision": "discount",
            "discount": discount,
        },
    )
    purchasing_view(req)
    mangel.refresh_from_db()
    return mangel, req


@pytest.mark.parametrize("raw", ["abc", "7,505", "NaN"])
def test_27e_mangel_discount_garbage_is_form_error(raw):
    mangel, req = _resolve(raw)
    assert mangel.resolved_at is None
    assert str(money.FORM_ERROR) in _errors(req)


def test_27e_mangel_discount_thousands():
    mangel, req = _resolve("1.234,50")
    assert mangel.discount == Decimal("1234.50") and not _errors(req)


# --- 27f: быстрая правка цены ------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, value",
    [("1.234,50", Decimal("1234.50")), ("12,5", Decimal("12.5")), (12.5, Decimal("12.5"))],
)
def test_27f_inline_edit_reads_german_amounts(raw, value):
    from apps.core import inline_edit

    assert inline_edit._parse_decimal(raw) == value


@pytest.mark.parametrize("raw", ["abc", "12,345", "NaN", "-1", "", "1e30"])
def test_27f_inline_edit_rejects_garbage_and_extra_digits(raw):
    from apps.core import inline_edit

    assert inline_edit._parse_decimal(raw) is None


# --- 27f: процент цен ночей --------------------------------------------------------------


@pytest.mark.parametrize("raw, pct", [("-10", -10), ("+15", 15), ("15,00", 15)])
def test_27f_night_rates_percent_signed(raw, pct):
    from apps.stays.night_rates import parse_action

    action, errors = parse_action({"price_mode": "percent", "percent": raw})
    assert not errors and action.percent == pct


@pytest.mark.parametrize("raw", ["abc", "1.000", "12,5", "NaN", ""])
def test_27f_night_rates_percent_garbage_is_error(raw):
    from apps.stays.night_rates import parse_action

    _, errors = parse_action({"price_mode": "percent", "percent": raw})
    assert errors


# --- 27f: ставка НДС ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, rate", [("19,00", Decimal("19.00")), ("7", Decimal("7.00")), (" 0,0 ", Decimal("0"))]
)
def test_27f_vat_rate_reads_comma(raw, rate):
    from apps.core import vat

    assert vat.parse_rate(raw, Decimal("19.00")) == rate
    assert vat.parse_rate_optional(raw) == rate


@pytest.mark.parametrize("raw", ["abc", "NaN", "16", "1.234,50", None, ""])
def test_27f_vat_rate_garbage_keeps_default(raw):
    from apps.core import vat

    assert vat.parse_rate(raw, Decimal("7.00")) == Decimal("7.00")
    assert vat.parse_rate_optional(raw) is None


# --- общая ошибка формы ------------------------------------------------------------------


def test_form_error_names_two_decimals():
    assert "höchstens 2 Nachkommastellen" in str(money.FORM_ERROR)


# --- ревью 27-B (django/silent-failure): минус-строка сметы, qty «0», потолок EK ---------


def test_27e_review_job_negative_line_is_saved_and_resaved():
    """Строка «Rabatt −50» законна (как в счёте, `allow_negative`): не ошибка формы, и смета с
    уже записанной минус-строкой сохраняется снова."""
    job, req = _save_lines(line_qty_1="1", line_price_1="-50")
    assert not _errors(req) and job.lines.get().unit_price == Decimal("-50")


def test_27e_review_job_zero_qty_is_not_one():
    job, _ = _save_lines(line_qty_1="0", line_price_1="10")
    assert job.lines.get().qty == Decimal("0.01")  # как раньше — нижний кламп, не 1


def test_27e_review_job_cost_over_field_is_form_error_not_500():
    job, req = _save_lines(line_qty_1="1", line_price_1="10", line_cost_1="1000000")
    assert _errors(req) and not job.lines.exists()


def test_27e_review_form_error_is_general():
    """Текст годится и для минуса/потолка, а не только для лишних знаков."""
    assert "gültigen Betrag" in str(money.FORM_ERROR)

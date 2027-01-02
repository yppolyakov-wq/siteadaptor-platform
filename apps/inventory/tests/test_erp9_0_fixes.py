"""ERP-9.0: ошибки склада и отчёта, найденные при разборе ТЗ кафе (план erp9 §E)."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.catalog.tests.factories import ProductFactory
from apps.finance import views as finance_views
from apps.finance.services import record_reversal
from apps.inventory import purchasing, services
from apps.inventory.book_views import stock_book
from apps.inventory.models import BestellPosition, Bestellung, Lot, StockMovement
from apps.inventory.tests.test_purchasing_cabinet import _req
from apps.inventory.views import stock
from apps.inventory.views_purchasing import purchasing_view
from apps.orders import services as order_services
from apps.orders.state_machine import OrderSM

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


# --- E1: «Ergebnis» после возврата ------------------------------------------------


def _sold_order(qty=3):
    p = ProductFactory(base_price=Decimal("10.00"), stock_quantity=10, cost_price=Decimal("6.00"))
    order = order_services.create_order(items=[(p, qty)], name="K", email="k@t.de")
    for status in ("confirmed", "ready", "picked_up"):
        OrderSM().apply(order, status)
    return order


def _cogs():
    from apps.finance.models import RevenueEntry

    return finance_views._order_cogs(list(RevenueEntry.objects.all()))[0]


def test_ergebnis_opens_after_full_return_and_cogs_go_back():
    order = _sold_order()
    assert _cogs() == Decimal("18.00")
    OrderSM().apply(order, "returned")
    assert finance_views.ergebnis(_req()).status_code == 200
    assert _cogs() == 0  # товар снова на складе — проданным не считается


def test_return_in_a_later_period_reduces_that_period():
    from apps.finance.models import RevenueEntry

    order = _sold_order()
    OrderSM().apply(order, "returned")
    only_return = [e for e in RevenueEntry.objects.all() if e.source_ref.endswith(":return")]
    assert finance_views._order_cogs(only_return)[0] == Decimal("-18.00")


def test_damaged_pieces_stay_a_cost_after_full_return():
    order = _sold_order()
    order.items.update(returned_qty=1, restocked_qty=0)  # одну вернули испорченной
    OrderSM().apply(order, "returned")
    assert _cogs() == Decimal("6.00")


def test_ergebnis_opens_after_price_reduction():
    order = _sold_order()
    record_reversal(source="order", source_ref=f"{order.pk}:minderung:k1", amount=Decimal("2"))
    assert finance_views.ergebnis(_req()).status_code == 200
    assert _cogs() == Decimal("18.00")


# --- E2: двойная приёмка и двойной возврат ----------------------------------------


def _ordered(qty=10):
    product = ProductFactory(stock_quantity=0, cost_price=Decimal("1.00"))
    po = purchasing.create_po()
    line = purchasing.add_po_line(po, product=product, qty=qty)
    purchasing.set_po_status(po, Bestellung.STATUS_ORDERED)
    return product, po, line


def test_second_receipt_with_a_stale_line_books_nothing():
    product, _po, line = _ordered()
    first, second = (BestellPosition.objects.get(pk=line.pk) for _ in range(2))
    assert purchasing.receive_po_line(first) == 10
    assert purchasing.receive_po_line(second) == 0
    product.refresh_from_db()
    assert product.stock_quantity == 10
    assert StockMovement.objects.filter(product=product).count() == 1


def test_second_supplier_return_with_a_stale_line_books_nothing():
    product, _po, line = _ordered()
    purchasing.receive_po_line(line)
    first, second = (BestellPosition.objects.get(pk=line.pk) for _ in range(2))
    assert purchasing.return_po_line(first, qty=10) == 10
    services.apply_manual_movement(product=product, kind=StockMovement.KIND_RECEIPT, delta=20)
    assert purchasing.return_po_line(second, qty=10) == 0
    product.refresh_from_db()
    assert product.stock_quantity == 20


def test_double_click_on_a_partial_receipt_books_once():
    product, po, line = _ordered()
    html = purchasing_view(_req(query=f"?po={po.pk}")).content.decode()
    assert 'name="seen" value="0"' in html
    for _ in range(2):
        _post(po, action="receive_line", line=str(line.pk), qty="4", seen="0")
    product.refresh_from_db()
    assert product.stock_quantity == 4
    _post(po, action="receive_line", line=str(line.pk), qty="4", seen="4")  # вторая поставка
    product.refresh_from_db()
    assert product.stock_quantity == 8


def test_double_click_on_a_partial_supplier_return_books_once():
    product, po, line = _ordered()
    purchasing.receive_po_line(line)
    for _ in range(2):
        _post(po, action="return_line", line=str(line.pk), qty="2", seen="0")
    product.refresh_from_db()
    assert product.stock_quantity == 8


def test_order_and_line_are_locked_before_booking():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    _product, _po, line = _ordered()
    with CaptureQueriesContext(connection) as ctx:
        purchasing.receive_po_line(line)
    locked = [q["sql"] for q in ctx.captured_queries if "FOR NO KEY UPDATE" in q["sql"]]
    assert "inventory_bestellung" in locked[0]
    assert "inventory_bestellposition" in locked[1]


def test_line_removed_meanwhile_is_a_message_not_500():
    _product, _po, line = _ordered()
    BestellPosition.objects.filter(pk=line.pk).delete()
    with pytest.raises(purchasing.LineChanged):
        purchasing.receive_po_line(line)


# --- E4: устаревшая вкладка закупки -----------------------------------------------


def _post(po, **data):
    return purchasing_view(_req("post", {"po": str(po.pk), **data}))


def test_cancelled_order_cannot_be_received():
    product, po, line = _ordered()
    purchasing.set_po_status(po, Bestellung.STATUS_CANCELLED)
    _post(po, action="receive_line", line=str(line.pk))
    with pytest.raises(purchasing.LineChanged):
        purchasing.receive_po_line(BestellPosition.objects.get(pk=line.pk))
    product.refresh_from_db()
    assert product.stock_quantity == 0


def test_lines_change_only_in_a_draft():
    product, po, line = _ordered()
    _post(po, action="remove_line", line=str(line.pk))
    assert po.positions.count() == 1
    _post(po, action="add_line", entity=f"p{product.pk}", qty="1")
    assert po.positions.count() == 1


def test_received_order_cannot_be_cancelled_from_an_old_tab():
    _product, po, line = _ordered()
    purchasing.receive_po_line(line)
    _post(po, action="set_status", status="cancelled")
    po.refresh_from_db()
    assert po.status == Bestellung.STATUS_RECEIVED


def test_double_click_on_ordered_is_not_an_error():
    po = purchasing.create_po()
    for _ in range(2):
        req = _req("post", {"action": "set_status", "po": str(po.pk), "status": "ordered"})
        purchasing_view(req)
        assert "error" not in [m.level_tag for m in req._messages]


@pytest.mark.parametrize("raw", ["abc", "0", "²"])
def test_garbage_ids_are_not_found_instead_of_500(raw):
    _product, po, _line = _ordered()
    assert purchasing_view(_req(query=f"?po={raw}")).status_code == 200
    assert purchasing_view(_req("post", {"action": "set_status", "po": raw})).status_code == 302
    assert (
        purchasing_view(_req("post", {"action": "create_po", "supplier": raw})).status_code == 302
    )
    for action in ("receive_line", "return_line", "remove_line"):
        assert _post(po, action=action, line=raw).status_code == 302


# --- E3: корректировка и инвентура двигают партии ---------------------------------


def _with_lots():
    product = ProductFactory(stock_quantity=0)
    today = timezone.localdate()
    services.receive_lot(product=product, qty=4, mhd=today, lot_code="near")
    services.receive_lot(product=product, qty=6, mhd=today + timedelta(days=365))
    product.refresh_from_db()
    return product


def _state(product):
    product.refresh_from_db()
    return product.stock_quantity, services.lot_balance(product)


def _book(product, **data):
    req = _req("post", {"entity": f"p{product.pk}", **data})
    assert stock_book(req).status_code == 302


def test_correction_takes_from_the_nearest_lot():
    product = _with_lots()
    _book(product, art="adjustment", delta="-5", reason="verderb")
    assert _state(product) == (5, 5)
    assert Lot.objects.get(lot_code="near").qty_remaining == 0


def test_stocktake_moves_lots_down():
    product = _with_lots()
    _book(product, art="stocktake", counted="3")
    assert _state(product) == (3, 3)


@pytest.mark.parametrize(
    "data",
    [
        {"action": "adjustment", "delta": "-2"},
        {"action": "stocktake", "counted": "8"},
        {"action": "stocktake_bulk"},
    ],
)
def test_old_stock_page_moves_lots_too(data):
    product = _with_lots()
    data = {"entity": f"p{product.pk}", f"count_p{product.pk}": "8", **data}
    stock(_req("post", data))
    assert _state(product) == (8, 8)


def test_found_goods_do_not_refill_written_off_lots():
    product = _with_lots()
    services.writeoff_lot(Lot.objects.get(lot_code="near").pk)
    _book(product, art="adjustment", delta="3")
    assert _state(product) == (9, 6)  # найденное — без срока, испорченная партия не оживает


def test_stocktake_heals_lots_that_drifted_earlier():
    product = _with_lots()
    services.apply_manual_movement(product=product, kind="adjustment", delta=-4)  # старая ошибка
    assert _state(product) == (6, 10)
    _book(product, art="stocktake", counted="6")
    assert _state(product) == (6, 6)


def test_catalog_form_change_moves_lots():
    product = _with_lots()
    type(product).objects.filter(pk=product.pk).update(stock_quantity=7)
    services.log_catalog_change(product=product, old=10, new=7)
    assert _state(product) == (7, 7)


def test_merge_keeps_expiry_dates_with_the_goods():
    from apps.catalog.merge import merge_products

    product, main = _with_lots(), ProductFactory()
    merge_products(main, [product])
    variant = main.variants.get()
    assert variant.stock_quantity == services.lot_balance(main, variant) == 10
    assert services.lot_balance(product) == 0
    assert Lot.objects.get(lot_code="near").variant == variant


def test_supplier_return_lowers_lots_even_when_lots_are_switched_off():
    product, _po, line = _ordered()
    services.receive_lot(product=product, qty=5)
    purchasing.receive_po_line(line, qty=5)
    purchasing.return_po_line(line, qty=5)
    assert _state(product)[1] <= _state(product)[0]


def test_return_of_last_month_is_shown_with_one_sign():
    from apps.finance.models import RevenueEntry

    order = _sold_order()
    RevenueEntry.objects.update(date=timezone.localdate() - timedelta(days=60))
    OrderSM().apply(order, "returned")
    html = finance_views.ergebnis(_req()).content.decode()
    assert "−-" not in html and "+18" in html

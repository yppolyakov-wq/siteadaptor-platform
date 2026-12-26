"""FB-33 34-CR: складскую опцию сделки убрали и снова добавили — склад двигается каждый раз.

Метка движения была одна на пару «сделка — опция»: второе списание принималось за повтор первого, и
опция уходила гостю без списания (а отмена её не возвращала)."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.catalog.models import Product
from apps.catalog.tests.factories import ProductFactory
from apps.core import option_trackers
from apps.core.tests.test_option_trackers import _snap, _stock_extra, _unit
from apps.inventory.models import Lot
from apps.inventory.services import ledger_balance, lot_balance, record_opening_balance
from apps.stays import services as stay_services

pytestmark = pytest.mark.django_db


@pytest.fixture
def deal():
    day = timezone.localdate() + timedelta(days=30)
    return stay_services.book_stay(
        _unit(), arrival=day, departure=day + timedelta(days=2), name="G"
    )


def _sync(old, new, deal):
    option_trackers.sync_options(old, new, kind="stay", deal=deal)


def _stock(product):
    product.refresh_from_db()
    assert ledger_balance(product) == product.stock_quantity, "журнал и счётчик сходятся"
    return product.stock_quantity


def test_an_option_added_again_is_taken_from_stock_again(deal):
    product = ProductFactory(stock_quantity=5)
    record_opening_balance(product=product)
    Lot.objects.create(product=product, qty_received=5, qty_remaining=5)
    option = _snap(_stock_extra(product))
    for _round in range(3):
        _sync([], option, deal)
        assert (_stock(product), lot_balance(product)) == (4, 4)
        _sync(option, [], deal)
        assert (_stock(product), lot_balance(product)) == (5, 5)


def test_a_repeated_call_in_any_round_moves_nothing(deal):
    """Два Save подряд, зеркало своих статусов: повтор без смены состава склад не трогает."""
    product = ProductFactory(stock_quantity=5)
    record_opening_balance(product=product)
    option = _snap(_stock_extra(product))
    for _round in range(2):
        for _twice in range(2):
            option_trackers.commit_options(option, kind="stay", deal=deal)
            assert _stock(product) == 4
        for _twice in range(2):
            option_trackers.release_options("stay", deal, snap=option)
            assert _stock(product) == 5


def test_the_second_sale_refuses_an_empty_shelf_and_returns_what_it_took(deal):
    product = ProductFactory(stock_quantity=3)
    record_opening_balance(product=product)
    extra = _stock_extra(product, consume_qty=2)
    option = _snap(extra)
    _sync([], option, deal)
    _sync(option, [], deal)
    extra.consume_qty = 3  # рецепт сменился между продажами: вернуть — ровно последнее списание
    extra.save(update_fields=["consume_qty"])
    _sync([], option, deal)
    assert _stock(product) == 0
    _sync(option, [], deal)
    assert _stock(product) == 3
    product.stock_quantity = 1
    product.save(update_fields=["stock_quantity"])
    with pytest.raises(option_trackers.OptionOutOfStock):
        _sync([], option, deal)


def test_an_archived_product_is_refused_on_sale_and_refilled_on_release(deal):
    """Было: продажа — 500 (`DoesNotExist`), отмена — склад молча не пополнялся."""
    product = ProductFactory(stock_quantity=5)
    record_opening_balance(product=product)
    option = _snap(_stock_extra(product))
    _sync([], option, deal)
    product.delete()
    _sync(option, [], deal)
    kept = Product.all_objects.get(pk=product.pk)
    assert (kept.stock_quantity, ledger_balance(kept)) == (5, 5)
    with pytest.raises(option_trackers.OptionOutOfStock):
        _sync([], option, deal)


# --- правка состава против отмены и второй вкладки --------------------------------------------


def test_the_change_starts_from_the_saved_deal_not_from_the_open_page(deal):
    product = ProductFactory(stock_quantity=5)
    option = _snap(_stock_extra(product))
    stale = type(deal).objects.get(pk=deal.pk)
    assert option_trackers.change_options(deal, option, kind="stay")
    assert deal.extras == option
    assert option_trackers.change_options(stale, [], kind="stay")  # страница открыта до правки
    product.refresh_from_db()
    assert product.stock_quantity == 5


def test_a_cancelled_deal_takes_nothing_from_stock(deal):
    product = ProductFactory(stock_quantity=5)
    option = _snap(_stock_extra(product))
    type(deal).objects.filter(pk=deal.pk).update(status="cancelled")
    assert not option_trackers.change_options(deal, option, kind="stay")
    product.refresh_from_db()
    assert product.stock_quantity == 5 and deal.extras == []


def test_a_failed_save_of_the_deal_returns_the_goods(deal, monkeypatch):
    product = ProductFactory(stock_quantity=5)

    def broken(*args, **kwargs):
        raise RuntimeError("Abbruch")

    monkeypatch.setattr(type(deal), "save", broken)
    with pytest.raises(RuntimeError):
        option_trackers.change_options(deal, _snap(_stock_extra(product)), kind="stay")
    product.refresh_from_db()
    assert product.stock_quantity == 5

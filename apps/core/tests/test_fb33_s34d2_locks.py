"""FB-33 34d2: общий порядок блокировок на складе, в сметах и у складских опций.

Гонки — на двух связях, помощники — из замков 34d1: обе стороны встречаются после ПЕРВОЙ взятой
строки из набора `_meet_at`. Разный порядок — `deadlock detected` у одной из сторон; одинаковый —
вторая ждёт на первой же строке и до барьера не доходит.
"""

import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import connection, connections, transaction
from django.db.models import Sum
from django.utils import timezone

from apps.booking import services as booking_services
from apps.booking.models import Booking, Resource
from apps.booking.state_machine import BookingSM
from apps.catalog import views as catalog_views
from apps.catalog.models import Product, ProductVariant
from apps.catalog.tests.test_fb33_s33h2_stale_product_form import _request
from apps.core import assistant_actions, option_trackers
from apps.core.models import Extra
from apps.events import services as event_services
from apps.events.models import Event
from apps.events.state_machine import TicketSM
from apps.inventory import services as inventory
from apps.inventory.models import Lot, StockMovement
from apps.jobs import services as jobs
from apps.jobs.models import Job
from apps.jobs.state_machine import JobSM
from apps.loyalty.models import Voucher
from apps.orders.tests import test_fb33_s34d1_locks as base
from apps.orders.tests.test_fb33_s34d1_locks import HIGH, LOW, _buy, _product, _stock
from apps.stays import services as stay_services
from apps.stays.models import StayBooking, StayUnit
from apps.stays.state_machine import StayBookingSM
from apps.stays.tests.test_mx3_edit_extras import _update

pytestmark = pytest.mark.django_db(transaction=True)

GOODS = {"catalog_product": "product", "catalog_productvariant": "variant"}
LOTS = {**GOODS, "inventory_lot": "lot"}
OPTIONS = {**GOODS, "core_extra": "extra"}
ROOMS = {"stays_stayunit": "unit", "core_extra": "extra"}


@pytest.fixture(autouse=True)
def _env(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    yield
    ContentType.objects.clear_cache()


@pytest.fixture
def meet_at(monkeypatch):
    """Какие строки считать блокировками продажи: на первой из них стороны встречаются."""
    return lambda tables: monkeypatch.setattr(base, "_TABLES", tables)


@pytest.fixture(params=["left", "right"])
def race(request):
    return lambda *sides: base._run(sides if request.param == "left" else sides[::-1])


def _variant(pk, stock=10):
    owner = _product(uuid.uuid4(), None)
    return ProductVariant.objects.create(id=pk, product=owner, label="M", stock_quantity=stock)


def _lot(entity, qty):
    is_variant = isinstance(entity, ProductVariant)
    return Lot.objects.create(
        product=entity.product if is_variant else entity,
        variant=entity if is_variant else None,
        qty_received=qty,
        qty_remaining=qty,
    )


def _ledger(entity):
    key = "variant" if isinstance(entity, ProductVariant) else "product"
    return StockMovement.objects.filter(**{key: entity}).aggregate(s=Sum("delta"))["s"] or 0


# --- Склад -----------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["product", "variant"])
def test_writeoff_and_buying(race, meet_at, kind):
    meet_at(LOTS)
    entity = _product(LOW, 20) if kind == "product" else _variant(LOW, 20)
    lot = _lot(entity, 10)
    assert race(_buy((entity, 1)), lambda: inventory.writeoff_lot(lot.pk)) == []
    lot.refresh_from_db()
    assert lot.qty_remaining == 0
    # Кто успел первым, решает, взята ли проданная штука из партии; леджер сходится в обоих случаях
    assert _stock(entity) in (9, 10)
    assert _ledger(entity) == _stock(entity) - 20


def test_two_writeoffs_of_one_lot_count_once(race, meet_at):
    meet_at(LOTS)
    product = _product(LOW, 20)
    lot = _lot(product, 10)
    off = lambda: inventory.writeoff_lot(lot.pk)  # noqa: E731
    assert race(off, off) == []
    assert (_stock(product), _ledger(product)) == (10, -10)


@pytest.mark.parametrize("case", ["inputs", "output", "variant"])
def test_production_and_buying(race, meet_at, case):
    """Сырьё — в порядке ввода, готовое — последним: обратный порядок покупки."""
    meet_at(GOODS)
    low = _product(LOW)
    high = _variant(HIGH) if case == "variant" else _product(HIGH)
    bread = low if case == "output" else _product(uuid.uuid4(), 0)
    rows = [(high.product, high) if case == "variant" else (high, None)]
    if case != "output":
        rows.append((low, None))
    made = lambda: inventory.produce(  # noqa: E731
        output_product=bread, qty=5, inputs=[(p, v, 2) for p, v in rows]
    )
    assert race(_buy((low, 1), (high, 1)), made) == []
    assert _stock(high) == 7
    assert _stock(low) == (14 if case == "output" else 7)


# --- Сметы -------------------------------------------------------------------------


def _estimate(*entities, qty=2, status="accepted"):
    job = jobs.create_job(title="Reparatur", name="K")
    _lines(job, *entities, qty=qty)
    for dst in ("quoted", "accepted")[: ("quoted", "accepted").index(status) + 1]:
        job = JobSM().apply(job, dst)
    return job


def _lines(job, *entities, qty=2):
    rows = []
    for e in entities:
        is_variant = isinstance(e, ProductVariant)
        rows.append(
            {
                "text": "Teil",
                "qty": qty,
                "unit_price": "5.00",
                "product": e.product if is_variant else e,
                "variant": e if is_variant else None,
            }
        )
    jobs.set_lines(job, rows)


def _job_to(job, dst):
    return lambda: JobSM().apply(Job.objects.get(pk=job.pk), dst)


def _pair(kind):
    """Две позиции, которые покупка берёт в порядке (первая, вторая)."""
    return _product(LOW), (_variant(HIGH) if kind == "variant" else _product(HIGH))


@pytest.mark.parametrize("kind", ["product", "variant"])
def test_accepted_estimate_and_buying(race, meet_at, kind):
    meet_at(GOODS)
    a, b = _pair(kind)
    job = _estimate(b, a, status="quoted")
    assert race(_buy((a, 1), (b, 1)), _job_to(job, "accepted")) == []
    assert (_stock(a), _stock(b)) == (7, 7)


@pytest.mark.parametrize("kind", ["product", "variant"])
def test_cancelled_estimate_and_buying(race, meet_at, kind):
    """Возврат резерва идёт по леджеру, новые движения — первыми."""
    meet_at(GOODS)
    a, b = _pair(kind)
    job = _estimate(a, b)
    assert (_stock(a), _stock(b)) == (8, 8)
    assert race(_buy((a, 1), (b, 1)), _job_to(job, "cancelled")) == []
    assert (_stock(a), _stock(b)) == (9, 9)


def test_edited_estimate_and_buying(race, meet_at):
    """Правка сметы возвращает старое и берёт новое в одной транзакции."""
    meet_at(GOODS)
    a, b = _product(LOW), _product(HIGH)
    job = _estimate(b)
    assert race(_buy((a, 1), (b, 1)), lambda: _lines(Job.objects.get(pk=job.pk), a)) == []
    assert (_stock(a), _stock(b)) == (7, 9)


# --- Складские опции ------------------------------------------------------------------


def _option(product, pk=None, **kw):
    return Extra.objects.create(
        **({"id": pk} if pk else {}),
        label="Wein",
        price_cents=100,
        tracker=Extra.TRACKER_STOCK,
        product=product,
        **kw,
    )


def _snap(*extras):
    return [
        {"id": str(e.pk), "label": e.label, "price_cents": 100, "unit_cents": 100} for e in extras
    ]


def _resource():
    return Resource.objects.create(name="Platz", capacity=5)


def _slot():
    start = datetime.combine(
        timezone.localdate() + timedelta(days=9), datetime.min.time(), UTC
    ) + timedelta(hours=10)
    return {"start": start, "end": start + timedelta(minutes=30)}


def _event(**kw):
    start = timezone.now() + timedelta(days=15)
    return Event.objects.create(
        **{
            "title": "Tour",
            "starts_at": start,
            "ends_at": start + timedelta(days=2),
            "status": Event.STATUS_PUBLISHED,
            "capacity": 20,
            "price_cents": 5000,
            **kw,
        }
    )


def _unit(**kw):
    return StayUnit.objects.create(name="Z", price_cents=10000, quantity=5, max_guests=4, **kw)


def _night(shift=20):
    arrival = timezone.localdate() + timedelta(days=shift)
    return {"arrival": arrival, "departure": arrival + timedelta(days=1)}


def _deal(kind, *extras, **kw):
    """Продажа с опциями: запись, билет или номер."""
    snap = _snap(*extras)
    if kind == "booking":
        place = _resource()
        return lambda: booking_services.book(
            place, name="B", extras=snap, price_cents=5000, **_slot(), **kw
        )
    if kind == "ticket":
        event = _event()
        return lambda: event_services.book_ticket(
            event, name="T", email="t@t.de", extras=snap, **kw
        )
    unit = _unit()
    return lambda: stay_services.book_stay(unit, name="S", extras=snap, **_night(), **kw)


@pytest.mark.parametrize("kind", ["booking", "ticket", "stay"])
def test_two_stock_options_and_buying(race, meet_at, kind):
    """Опции берутся по своему ключу, а не по ключу товара."""
    meet_at(GOODS)
    a, b = _product(LOW), _product(HIGH)
    deal = _deal(kind, _option(b, LOW), _option(a, HIGH))
    assert race(_buy((a, 1), (b, 1)), deal) == []
    assert (_stock(a), _stock(b)) == (8, 8)


def test_cancelled_booking_with_two_options_and_buying(race, meet_at):
    meet_at(GOODS)
    a, b = _product(LOW), _product(HIGH)
    booking = _deal("booking", _option(b, LOW), _option(a, HIGH))()
    cancel = lambda: BookingSM().apply(Booking.objects.get(pk=booking.pk), "cancelled")  # noqa: E731
    assert race(_buy((a, 1), (b, 1)), cancel) == []
    assert (_stock(a), _stock(b)) == (9, 9)


@pytest.mark.parametrize("gone", [HIGH, LOW])
def test_changed_options_and_buying(race, meet_at, gone):
    """Правка состава: возврат убранного, потом списание добавленного."""
    meet_at(GOODS)
    a, b = _product(LOW), _product(HIGH)
    old, new = (_option(b), _option(a)) if gone == HIGH else (_option(a), _option(b))
    booking = _deal("booking", old)()
    change = lambda: option_trackers.sync_options(  # noqa: E731
        _snap(old), _snap(new), kind="booking", deal=booking
    )
    assert race(_buy((a, 1), (b, 1)), change) == []
    assert (_stock(a), _stock(b)) == ((8, 9) if gone == HIGH else (9, 8))


def test_changed_options_and_a_new_booking(race, meet_at):
    """Правка держала товар убранной опции и ждала строку добавленной, новая запись — наоборот."""
    meet_at(OPTIONS)
    a, b = _product(LOW), _product(HIGH)
    old, new = _option(b), _option(a)
    booking = _deal("booking", old)()
    change = lambda: option_trackers.sync_options(  # noqa: E731
        _snap(old), _snap(new), kind="booking", deal=booking
    )
    assert race(_deal("booking", old, new), change) == []
    assert (_stock(a), _stock(b)) == (8, 9)


def test_edited_stay_and_a_new_stay_of_the_same_room(race, meet_at):
    """Правка брала опцию раньше номера, новая бронь — номер раньше опции."""
    meet_at(ROOMS)
    a = _product(LOW)
    option, unit = _option(a), _unit()
    stay = stay_services.book_stay(unit, name="S", adults=1, **_night())
    edit = lambda: _update(stay, extras_present="1", extra=[str(option.pk)])  # noqa: E731
    fresh = lambda: stay_services.book_stay(  # noqa: E731
        unit, name="N", extras=_snap(option), **_night()
    )
    assert race(fresh, edit) == []
    assert _stock(a) == 8
    stay.refresh_from_db()
    assert [e["id"] for e in stay.extras] == [str(option.pk)]


def test_ticket_with_a_room_and_a_stay_of_the_same_room(race, meet_at):
    """Билет с номером брал опцию раньше номера, бронь номера — наоборот."""
    meet_at(ROOMS)
    a = _product(LOW)
    option, unit = _option(a), _unit()
    event = _event(offers_accommodation=True)
    event.accommodation_units.set([unit])
    ticket = lambda: event_services.book_ticket(  # noqa: E731
        event, name="T", email="t@t.de", extras=_snap(option), stay_unit_id=unit.pk
    )
    fresh = lambda: stay_services.book_stay(  # noqa: E731
        unit, name="N", extras=_snap(option), **_night()
    )
    assert race(fresh, ticket) == []
    assert _stock(a) == 8
    assert StayBooking.objects.filter(unit=unit).count() == 2


CODE = "ALL10"


@pytest.mark.parametrize("cancel", [False, True])
@pytest.mark.parametrize("kind", ["booking", "ticket", "stay"])
def test_one_voucher_in_the_shop_and_in_a_booking(race, meet_at, kind, cancel):
    """Заказ берёт товар раньше промокода; запись, номер и все отмены брали наоборот."""
    a = _product(LOW, 50)
    Voucher.objects.create(code=CODE, label="x", discount_percent=10, max_uses=0)
    deal = _deal(kind, _option(a), voucher_code=CODE)
    other, left = deal, 48
    if cancel:
        sold, sm = deal(), {"booking": BookingSM, "ticket": TicketSM, "stay": StayBookingSM}[kind]
        other, left = lambda: sm().apply(type(sold).objects.get(pk=sold.pk), "cancelled"), 49
    meet_at({**GOODS, "loyalty_voucher": "voucher"})
    assert race(_buy((a, 1), voucher_code=CODE), other) == []
    assert _stock(a) == left
    assert Voucher.objects.get().used_count == 50 - left


def test_one_voucher_in_the_shop_and_in_a_cancelled_estimate(race, meet_at):
    a = _product(LOW, 50)
    Voucher.objects.create(code=CODE, label="x", discount_percent=10, used_count=1, max_uses=0)
    job = _estimate(a)
    Job.objects.filter(pk=job.pk).update(voucher_code=CODE)
    meet_at({**GOODS, "loyalty_voucher": "voucher"})
    assert race(_buy((a, 1), voucher_code=CODE), _job_to(job, "cancelled")) == []
    assert _stock(a) == 49
    assert Voucher.objects.get().used_count == 1


def test_promotion_option_and_voucher_in_one_booking(race, meet_at):
    """Запись по акции: лимит — раньше товара и промокода, как в заказе."""
    a = _product(LOW, 50)
    promo = base._promo(a)
    Voucher.objects.create(code=CODE, label="x", discount_percent=10, max_uses=0, combinable=True)
    deal = _deal("booking", _option(a), voucher_code=CODE, promotion=promo)
    meet_at({**base._TABLES, "loyalty_voucher": "voucher"})
    assert race(_buy((a, 1), voucher_code=CODE), deal) == []
    assert (_stock(a), base._limit(promo)) == (48, 8)


def test_refused_option_leaves_the_removed_one_sold():
    """Правка — одно целое: раньше убранная опция возвращалась на склад, хотя запись её сохраняла."""
    a, b = _product(LOW, 0), _product(HIGH)
    old, new = _option(b), _option(a)
    booking = _deal("booking", old)()
    assert _stock(b) == 9
    with pytest.raises(option_trackers.OptionOutOfStock):
        option_trackers.sync_options(_snap(old), _snap(new), kind="booking", deal=booking)
    assert (_stock(a), _stock(b)) == (0, 9)
    assert not StockMovement.objects.filter(kind="return").exists()


# --- Каталог и помощник владельца ----------------------------------------------------------


@pytest.mark.parametrize("form", ["primary", "delete", "edit", "variant"])
def test_catalog_forms_and_buying(race, meet_at, form):
    """Полный `FOR UPDATE` у форм фото остаётся: форма держит одну строку — ждать по кругу нечего."""
    a, b = _product(LOW), _product(HIGH)
    variant = ProductVariant.objects.create(product=a, label="M", stock_quantity=9)
    Product.objects.filter(pk=a.pk).update(images=[{"id": "1"}, {"id": "2"}])
    calls = {
        "primary": lambda: catalog_views.product_image_primary(_request({"x": "1"}), a.pk, "2"),
        "delete": lambda: catalog_views.product_image_delete(_request({"x": "1"}), a.pk, "2"),
        "edit": lambda: catalog_views.product_edit(_request({"base_price": "3"}), a.pk),
        "variant": lambda: catalog_views._write_variant(
            _request({"price": "2"}), a.pk, variant.pk, None
        ),
    }
    meet_at(GOODS)
    assert race(_buy((b, 1), (a, 1), (variant, 1)), calls[form]) == []


def test_owner_assistant_and_the_commit_of_a_sale():
    """Пакет помощника держит несколько товаров, а продажа вариантов проверяет ссылки на них в
    порядке корзины: `FOR UPDATE` ждал эту проверку. COMMIT здесь растянут, как в замках 34d1."""
    low, high = _product(LOW, None), _product(HIGH, None)
    first, second = (
        ProductVariant.objects.create(product=p, label="M", stock_quantity=9) for p in (high, low)
    )
    pks = [str(LOW), str(HIGH)]
    errors, half = [], threading.Event()

    def sale():
        def wrapper(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if "orders_orderitem" in sql and sql.startswith("INSERT") and not half.is_set():
                half.set()
                time.sleep(0.8)  # помощник успевает взять LOW и встать за HIGH
            return result

        with connection.cursor() as cur:
            cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
        with connection.execute_wrapper(wrapper):
            _buy((first, 1), (second, 1))()

    def assistant():
        assert half.wait(base.WAIT)
        assistant_actions._lock_targets([("product", pk) for pk in pks])

    def run(call):
        try:
            with transaction.atomic():
                call()
        except Exception as exc:  # noqa: BLE001 — ошибка потока — в проверку
            errors.append(exc)
        finally:
            half.set()
            connections.close_all()

    threads = [threading.Thread(target=run, args=(call,)) for call in (sale, assistant)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(base.WAIT)
    assert errors == []
    assert (_stock(first), _stock(second)) == (8, 8)


# --- Чужая вставка не держит, порядок SQL ------------------------------------------------


def _flows():
    product, variant = _product(HIGH, 50), _variant(LOW, 50)
    owner = variant.product
    lot, vlot = _lot(product, 10), _lot(variant, 10)
    bread = _product(uuid.uuid4(), 0)
    option = _option(product)
    first, second = _option(product), _option(product)
    sold = _deal("booking", first)()
    quoted = _estimate(variant, product, status="quoted")
    accepted = _estimate(variant, product)
    edited = _estimate(variant)

    def cancel():
        BookingSM().apply(Booking.objects.get(pk=sold.pk), "cancelled")

    return [product, variant], {
        "writeoff": lambda: inventory.writeoff_lot(lot.pk),
        "writeoff_variant": lambda: inventory.writeoff_lot(vlot.pk),
        "receive": lambda: inventory.receive_lot(product=product, qty=1),
        "stocktake": lambda: inventory.apply_manual_movement(
            product=owner, variant=variant, kind="stocktake", set_absolute=3
        ),
        "produce": lambda: inventory.produce(
            output_product=bread, qty=1, inputs=[(owner, variant, 1), (product, None, 1)]
        ),
        "accept": _job_to(quoted, "accepted"),
        "cancel_job": _job_to(accepted, "cancelled"),
        "edit_job": lambda: _lines(Job.objects.get(pk=edited.pk), product),
        "option": _deal("booking", option),
        "option_cancel": cancel,
        "option_change": lambda: option_trackers.sync_options(
            _snap(first), _snap(second), kind="booking", deal=sold
        ),
    }


FLOWS = [
    "writeoff",
    "writeoff_variant",
    "receive",
    "stocktake",
    "produce",
    "accept",
    "cancel_job",
    "edit_job",
    "option",
    "option_cancel",
    "option_change",
]


@pytest.mark.parametrize("name", FLOWS)
def test_a_foreign_insert_does_not_block(name):
    rows, flows = _flows()
    base._sell_during_insert(rows, flows[name])


@pytest.mark.parametrize("name", FLOWS)
def test_options_then_products_then_variants_then_lots(name, meet_at):
    meet_at({**OPTIONS, **LOTS})
    _rows, flows = _flows()
    kinds = list(dict.fromkeys(base._lock_kinds(flows[name])))
    assert kinds
    assert kinds == sorted(kinds, key=["extra", "product", "variant", "lot"].index)

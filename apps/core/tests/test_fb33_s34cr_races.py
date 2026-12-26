"""FB-33 34-CR: пути, которые брали строки продажи мимо общего порядка (34d1, 34d2), и отмена билета,
терявшая склад опций связанного проживания. Гонки — на двух связях, как в замках 34d1 и 34d2."""

import threading
import time
import uuid

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections, transaction
from django.test import RequestFactory

from apps.catalog import views as catalog_views
from apps.catalog.models import Category, Product, ProductVariant
from apps.core import freshness
from apps.core.status_effects import restore_stock_for
from apps.core.tests.test_fb33_s34d2_locks import (  # noqa: F401 — _env, meet_at, race: фикстуры
    CODE,
    _env,
    _estimate,
    _event,
    _job_to,
    _lines,
    _night,
    _option,
    _unit,
    meet_at,
    race,
)
from apps.events import services as event_services
from apps.events.models import Ticket
from apps.events.state_machine import TicketSM
from apps.imports.models import ImportJob
from apps.imports.tasks import preview_import, run_import
from apps.jobs import public_views
from apps.jobs.models import Job
from apps.loyalty.models import Voucher
from apps.orders.tests import test_fb33_s34d1_locks as base
from apps.orders.tests.test_fb33_s34d1_locks import HIGH, LOW, _buy, _gift, _product, _stock
from apps.promotions import gifts
from apps.stays import services as stay_services
from apps.stays.models import StayBooking
from apps.stays.tests.test_mx3_edit_extras import _update
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db(transaction=True)

GOODS = {"catalog_product": "product", "catalog_productvariant": "variant"}
MIDDLE = uuid.UUID(int=2**60)


def _request(view, data, **kw):
    request = RequestFactory().post("/x/", data)
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = TenantFactory.build(enabled_modules=["jobs"])
    return view(request, **kw)


# --- смета с промокодом ---------------------------------------------------------------------


@pytest.mark.parametrize("other", ["buy", "cancel"])
def test_estimate_accepted_with_a_code(race, meet_at, other):  # noqa: F811
    a = _product(LOW, 50)
    Voucher.objects.create(code=CODE, label="x", discount_percent=10, used_count=1, max_uses=0)
    done = _estimate(a)
    Job.objects.filter(pk=done.pk).update(voucher_code=CODE)
    job = _estimate(a, status="quoted")
    meet_at({**GOODS, "loyalty_voucher": "voucher"})
    data = {"action": "accept", "voucher_code": CODE}
    accept = lambda: _request(public_views.angebot, data, token=job.public_token)  # noqa: E731
    rival = _buy((a, 1), voucher_code=CODE) if other == "buy" else _job_to(done, "cancelled")
    assert race(accept, rival) == []
    job.refresh_from_db()
    assert job.status == "accepted" and job.voucher_code == CODE


def test_estimate_edited_on_a_page_opened_before_the_cancellation():
    """Было: отменённая смета снова списывала материал."""
    a = _product(LOW, 10)
    job = _estimate(a)
    stale = Job.objects.get(pk=job.pk)
    _job_to(job, "cancelled")()
    assert _stock(a) == 10
    _lines(stale, a, qty=3)
    job.refresh_from_db()
    assert (_stock(a), job.stock_committed, job.status) == (10, False, "cancelled")


# --- импорт ---------------------------------------------------------------------------------


def _import(resource, header, *rows, match_field="sku"):
    text = "\n".join(";".join(r) for r in [header, *rows])
    job = ImportJob.objects.create(
        resource_type=resource,
        status="mapped",
        source_file=SimpleUploadedFile("i.csv", text.encode()),
        column_mapping={c: c for c in header},
        options={"update_existing": True, "match_field": match_field, "delimiter": "semicolon"},
    )
    preview_import(dedupe_key=None, schema_name="public", job_id=str(job.id))
    job.refresh_from_db()
    assert job.error_rows == 0, [r.errors for r in job.rows.all()]
    return lambda: run_import(dedupe_key=None, schema_name="public", job_id=str(job.id))


@pytest.mark.parametrize("resource", ["product", "product_variant", "price_list", "promotion"])
def test_import_and_buying(race, meet_at, resource):  # noqa: F811
    """Файл идёт в своём порядке (Б, А), корзина — по ключу."""
    a, b = _product(LOW, sku="A-1"), _product(HIGH, sku="B-1")
    cart = [(a, 1), (b, 1)]
    kw = {}
    if resource == "product":
        rows = _import(
            resource, ["sku", "name_de", "base_price"], ["B-1", "Neu", "9"], ["A-1", "Neu", "9"]
        )
    elif resource == "promotion":
        base._promo(a, LOW, title={"de": "A"})
        base._promo(b, HIGH, title={"de": "B"})
        kw = {"apply_promotions": True}
        rows = _import(resource, ["title_de"], ["B"], ["A"], match_field="title_de")
    else:
        size = {"size": "100", "label": "100 g", "stock_quantity": 9, "price": 5}
        cart = [(ProductVariant.objects.create(id=p.pk, product=p, **size), 1) for p in (a, b)]
        header = ["product_sku", "size", "price"] if resource != "price_list" else None
        header = header or ["sku", "size", "price"]
        rows = _import(resource, header, ["B-1", "100", "4"], ["A-1", "100", "4"])
    # Прайс-лист сперва метит товар: встречаемся на фасовке, её берут обе стороны
    meet_at({"catalog_productvariant": "variant"} if resource == "price_list" else base._TABLES)
    assert race(_buy(*cart, **kw), rows) == []


# --- массовая запись товаров ----------------------------------------------------------------


@pytest.mark.parametrize("what", ["reparent", "cascade", "confirm"])
def test_mass_update_and_buying(monkeypatch, what):
    """`UPDATE` берёт строки в порядке таблицы. Третья связь держит средний товар: к её уходу обе
    стороны уже взяли по крайнему."""
    shelf = Category.objects.create(name={"de": "K"}, slug="k")
    high, middle, low = (_product(pk, category=shelf) for pk in (HIGH, MIDDLE, LOW))
    errors, go = [], threading.Event()

    def side(call):
        def run():
            try:
                call()
            except Exception as exc:  # noqa: BLE001 — ошибка потока — в проверку
                errors.append(exc)
            finally:
                connections.close_all()

        thread = threading.Thread(target=run)
        thread.start()
        time.sleep(0.7)
        return thread

    def hold():
        with transaction.atomic():
            list(Product.objects.select_for_update(no_key=True).filter(pk=middle.pk))
            go.wait(10)

    def write():
        if what == "confirm":
            freshness.confirm_all("public")
            return
        view = getattr(catalog_views.category_delete, "__wrapped__", catalog_views.category_delete)
        _request(view, {"strategy": what}, pk=shelf.pk)

    monkeypatch.setattr("apps.aggregator.tasks.reconcile_city_catalog.delay", lambda **kw: None)
    sides = [side(hold), side(write), side(_buy((low, 1), (high, 1)))]
    go.set()
    for thread in sides:
        thread.join(15)
    assert errors == [] and _stock(low) == 9
    if what != "confirm":
        assert not Product.objects.filter(category__isnull=False).exists()


# --- подарок, проживание, билет --------------------------------------------------------------


def test_a_gift_activated_after_the_cart_took_its_rows(race, meet_at, monkeypatch):  # noqa: F811
    """Корзина, не видевшая подарка при захвате, его и не выбирает: его строк она не держит."""
    a = _product(LOW, 50)
    _gift(a, limit=10)
    real, late = gifts.possible, threading.local()
    monkeypatch.setattr(gifts, "possible", lambda: [] if getattr(late, "on", 0) else real())

    def early_cart():
        late.on = 1
        _buy((a, 1), with_gift=True)()

    meet_at(base._TABLES)
    assert race(early_cart, _buy((a, 1), with_gift=True)) == []
    assert _stock(a) == 47, "две покупки и один подарок"


def test_stay_form_and_moving_the_same_stay(race, meet_at):  # noqa: F811
    unit = _unit()
    stay = stay_services.book_stay(unit, name="S", adults=1, **_night())
    meet_at({"stays_stayunit": "unit", "stays_staybooking": "stay"})

    def move():
        fresh = StayBooking.objects.get(pk=stay.pk)
        stay_services.move_stay(fresh, reprice=False, **_night(25))

    assert race(move, lambda: _update(stay)) == []


@pytest.mark.parametrize("own_status", [False, True])
def test_cancelled_ticket_returns_the_options_of_its_room(own_status):
    a = _product(LOW, 10)
    option, unit = _option(a), _unit()
    event = _event(offers_accommodation=True)
    event.accommodation_units.set([unit])
    ticket = event_services.book_ticket(event, name="T", email="t@t.de", stay_unit_id=unit.pk)
    stay = ticket.stay_booking
    _update(stay, extras_present="1", extra=[str(option.pk)])
    assert _stock(a) == 9
    ticket = Ticket.objects.get(pk=ticket.pk)
    if own_status:
        restore_stock_for("ticket", ticket)
        restore_stock_for("ticket", ticket)
    else:
        TicketSM().apply(ticket, "cancelled")
    stay.refresh_from_db()
    assert (stay.status, _stock(a)) == ("cancelled", 10)


def test_cancelled_ticket_with_two_sets_of_options_and_buying(race, meet_at):  # noqa: F811
    """Опции билета и его номера — одним захватом: по очереди они шли бы мимо порядка."""
    a, b = _product(LOW), _product(HIGH)
    unit, event = _unit(), _event(offers_accommodation=True)
    event.accommodation_units.set([unit])
    ticket_option, room_option = _option(a), _option(b)
    from apps.core.tests.test_fb33_s34d2_locks import _snap

    ticket = event_services.book_ticket(
        event, name="T", email="t@t.de", stay_unit_id=unit.pk, extras=_snap(ticket_option)
    )
    _update(ticket.stay_booking, extras_present="1", extra=[str(room_option.pk)])
    meet_at(GOODS)
    cancel = lambda: TicketSM().apply(Ticket.objects.get(pk=ticket.pk), "cancelled")  # noqa: E731
    assert race(cancel, _buy((a, 1), (b, 1))) == []
    assert (_stock(a), _stock(b)) == (9, 9)

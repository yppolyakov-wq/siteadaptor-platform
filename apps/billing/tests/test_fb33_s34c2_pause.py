"""FB-33 34c2: пропал листинг — оплаченные дни стоят; вернулся — идут дальше.

Дни живут в `FeaturedTerm`, листинг — отражение. Удаляет листинги только `featured_terms.drop` (и
`forget` вместе с бизнесом), создаёт — `_upsert_listing` через `featured_terms.show`.
"""

import ast
import threading
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from django.apps import apps as django_apps
from django.contrib import messages
from django.contrib.admin.sites import AdminSite
from django.db import close_old_connections, connection, connections, transaction
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone, translation

from apps.aggregator import tasks, visibility
from apps.aggregator.admin import AggregatorListingAdmin
from apps.aggregator.models import AggregatorListing
from apps.audit.models import AuditEvent
from apps.billing import featured_terms, services
from apps.billing.models import FeaturedPayment, FeaturedTerm
from apps.billing.state_machine import ACTIVE, PAST_DUE, SUSPENDED, SubscriptionSM
from apps.billing.tests.killed_process import Killed, Steps
from apps.billing.tests.test_fb33_s34c1_terms import (  # noqa: F401 — фикстура
    DAY,
    MAX_STEPS,
    SCHEMA,
    _contenttypes,
    _days,
    _listing,
    _pay,
)
from apps.core.tests.test_fb33_s32abr_race import _race
from apps.events.models import Event, Tour
from apps.promotions.models import Promotion
from apps.stays.models import StayUnit
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db
real_transactions = pytest.mark.django_db(transaction=True)

EVENT = AggregatorListing.KIND_EVENT
STAY = AggregatorListing.KIND_STAY
#: Сколько ждёт на перекрёстке первый, если второй уже стоит на его блокировке.
CROSSING = 1.0


@pytest.fixture
def tenant():
    return TenantFactory(
        schema_name=SCHEMA,
        slug="s34c2",
        name="Hof",
        subscription_status=ACTIVE,
        enabled_modules=["catalog", "promotions", "stays", "events", "booking"],
    )


@pytest.fixture
def clock(monkeypatch):
    """Часы, которые переводит тест: пауза обязана пережить дни, а не миллисекунды."""

    class Clock:
        now = timezone.now()

        def skip(self, days):
            self.now += days * DAY

    clock = Clock()
    monkeypatch.setattr(timezone, "now", lambda: clock.now)
    return clock


@pytest.fixture
def reconciled(monkeypatch, django_capture_on_commit_callbacks):
    """`apply_visibility` ставит реконсиляцию в очередь — здесь она идёт сразу после коммита."""
    monkeypatch.setattr(tasks.reconcile_aggregator_schema, "delay", tasks.reconcile_schema)

    def run(action):
        with django_capture_on_commit_callbacks(execute=True):
            action()

    return run


def _unit(**kw):
    return StayUnit.objects.create(
        **{"name": "Zimmer", "price_cents": 5000, "is_active": True, **kw}
    )


def _event(**kw):
    return Event.objects.create(
        **{
            "title": "Kurs",
            "status": Event.STATUS_PUBLISHED,
            "starts_at": timezone.now() + 60 * DAY,
            **kw,
        }
    )


def _sync(unit):
    return tasks.sync_stay_listing(SCHEMA, str(unit.pk))


def _paid_unit(tenant, days=7, ref="pi_1"):
    unit = _unit()
    _sync(unit)
    _pay(tenant, ref, days, source_ref=str(unit.pk))
    return unit


def _at(ref, kind=STAY):
    return AggregatorListing.objects.filter(listing_kind=kind, source_ref=str(ref)).first()


def _term(ref=None):
    rows = FeaturedTerm.objects.all()
    return rows.get(source_ref=str(ref)) if ref else rows.get()


def _state(ref=None):
    """(идёт дней, стоит дней)."""
    term = _term(ref)
    return tuple(None if v is None else round(_days(v), 2) for v in (term.until, term.left))


# --- пауза и возврат --------------------------------------------------------------------------


def test_seven_paid_two_used_thirty_closed_five_left(tenant, clock, reconciled):
    """Главный случай: закрыли за неоплату, заплатил — осталось ровно 5 дней."""
    unit = _paid_unit(tenant)
    clock.skip(2)
    reconciled(lambda: SubscriptionSM().apply(tenant, PAST_DUE))
    reconciled(lambda: SubscriptionSM().apply(tenant, SUSPENDED))
    assert _at(unit.pk) is None
    assert (_term().until, _term().left) == (None, 5 * DAY)
    clock.skip(30)
    tasks.reconcile_schema(SCHEMA)  # ночная сверка закрытого бизнеса срок не запускает
    assert (_term().until, _term().left) == (None, 5 * DAY)
    reconciled(lambda: services.activate_subscription(tenant))
    assert _at(unit.pk).featured_until == _term().until == clock.now + 5 * DAY
    assert _term().left is None
    clock.skip(1)
    _sync(unit)
    tasks.reconcile_schema(SCHEMA)
    assert _at(unit.pk).featured_until == _term().until == clock.now + 4 * DAY


def _promo():
    row = Promotion.objects.create(status="active", title={"de": "Brot"})
    return row, "promotion", tasks.sync_listing


def _stay():
    return _unit(), "stay", tasks.sync_stay_listing


def _single_event():
    return _event(), "event", tasks.sync_event_listing


@pytest.mark.parametrize(
    ("make", "off", "on"),
    [
        (_promo, {"status": "ended"}, {"status": "active"}),
        (_stay, {"is_active": False}, {"is_active": True}),
        (_single_event, {"status": Event.STATUS_DRAFT}, {"status": Event.STATUS_PUBLISHED}),
    ],
)
def test_owner_takes_the_offer_down_and_back(tenant, clock, make, off, on):
    row, kind, sync = make()
    sync(SCHEMA, str(row.pk))
    _pay(tenant, listing_kind=kind, source_ref=str(row.pk))
    clock.skip(2)
    type(row).objects.filter(pk=row.pk).update(**off)
    assert sync(SCHEMA, str(row.pk)) == "removed"
    assert _state() == (None, 5)
    sync(SCHEMA, str(row.pk))
    clock.skip(10)
    type(row).objects.filter(pk=row.pk).update(**on)
    sync(SCHEMA, str(row.pk))
    assert _state() == (5, None)
    assert _at(row.pk, kind).featured_until == _term().until


def test_second_resume_returns_nothing_more(tenant, clock):
    unit = _paid_unit(tenant)
    clock.skip(2)
    featured_terms.drop(AggregatorListing.objects.filter(source_ref=str(unit.pk)))
    _sync(unit)
    clock.skip(1)
    for _ in range(3):
        _sync(unit)
    assert _state() == (4, None)


def test_hidden_by_a_moderator_days_go_on(tenant, clock):
    unit = _paid_unit(tenant)
    until = _term().until
    AggregatorListing.objects.update(hidden_at=clock.now, hidden_reason="Moderation")
    clock.skip(2)
    _sync(unit)
    tasks.reconcile_schema(SCHEMA)
    assert (_term().until, _term().left) == (until, None)
    assert _at(unit.pk).hidden_at is not None


def test_expired_term_is_not_brought_back(tenant, clock):
    unit = _paid_unit(tenant)
    clock.skip(8)
    featured_terms.drop(AggregatorListing.objects.all())
    clock.skip(1)
    _sync(unit)
    assert _term().left is None
    assert not _at(unit.pk).is_featured_now
    _pay(tenant, "pi_2", source_ref=str(unit.pk))
    assert _state() == (7, None)


def test_paid_while_away_starts_when_the_listing_appears(tenant, clock):
    unit = _unit()
    _pay(tenant, source_ref=str(unit.pk))
    clock.skip(20)
    _sync(unit)
    assert _state() == (7, None)
    assert _at(unit.pk).featured_until == _term().until


def test_days_waiting_beside_an_unchanged_listing_are_started(tenant, clock):
    """Оплата и создание листинга разминулись: ранний выход «ничего не изменилось» их не прячет."""
    unit = _unit()
    _sync(unit)
    FeaturedTerm.objects.create(
        tenant=tenant, listing_kind=STAY, source_ref=str(unit.pk), left=7 * DAY
    )
    tasks.reconcile_schema(SCHEMA)
    assert _state() == (7, None)
    assert _at(unit.pk).featured_until == _term().until


def test_running_term_without_a_listing_is_paused_at_night(tenant, clock):
    """Листинг удалил старый процесс во время выката — дни не горят дольше ночи."""
    unit = _paid_unit(tenant)
    StayUnit.objects.update(is_active=False)
    AggregatorListing.objects.filter(source_ref=str(unit.pk)).delete()
    clock.skip(1)
    tasks.reconcile_schema(SCHEMA)
    assert _state() == (None, 6)


def test_term_hidden_by_the_previous_release_is_shown_again(tenant, clock):
    """34-BR: старый процесс во время выката снял и создал листинг заново — без даты. Срок идёт, а
    показа нет; карточка не менялась, но первый же синк возвращает дату."""
    unit = _paid_unit(tenant)
    until = _term().until
    AggregatorListing.objects.filter(source_ref=str(unit.pk)).update(
        featured_until=None, featured_payment_ref=""
    )
    _sync(unit)
    assert _at(str(unit.pk)).featured_until == until and _term().until == until


def test_term_that_ran_out_while_the_pass_waited(tenant, clock, monkeypatch):
    """34-BR: срок кончился между выборкой и блокировкой — сверка не падает, дней на паузе нет."""
    _paid_unit(tenant)
    AggregatorListing.objects.all().delete()
    whole = featured_terms._lock_tenant

    def slow(**kw):
        row = whole(**kw)
        clock.skip(8)
        return row

    monkeypatch.setattr(featured_terms, "_lock_tenant", slow)
    featured_terms.pause_lost(tenant.schema_name)
    assert not _term().left


def test_pause_and_return_are_in_the_journal(tenant, clock):
    unit = _paid_unit(tenant)
    clock.skip(2)
    featured_terms.drop(AggregatorListing.objects.all())
    featured_terms.drop(AggregatorListing.objects.all())
    _sync(unit)
    _sync(unit)
    rows = AuditEvent.objects.filter(action__startswith="featured.").order_by("pk")
    assert [r.action for r in rows] == ["featured.paused", "featured.resumed"]
    assert all(r.changes["left_seconds"] == 5 * 86400 for r in rows)
    assert all(r.resource_id == f"stay:{unit.pk}" for r in rows)


# --- закрытый бизнес --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "closed", [{"is_active": False}, {"subscription_status": SUSPENDED}, {"in_city_catalog": False}]
)
@pytest.mark.parametrize("listed", [True, False])
def test_late_sync_does_not_start_the_term_of_a_closed_business(
    tenant, clock, monkeypatch, closed, listed
):
    """Синк прочитал бизнес до приостановки, пишет после неё."""
    unit = _paid_unit(tenant)
    clock.skip(2)
    if not listed:
        featured_terms.drop(AggregatorListing.objects.all())
    snapshot = tasks._stay_snapshot

    monkeypatch.setattr(tasks, "_withheld", lambda _t: False)  # прочитал открытым
    monkeypatch.setattr(
        tasks, "_stay_snapshot", lambda pk: {**snapshot(pk), "title": {"de": "Neu"}}
    )
    Tenant.objects.update(**closed)
    _sync(unit)
    assert _at(unit.pk) is None
    assert _state() == (None, 5)


def test_late_sync_makes_no_listing_for_a_deleted_business(tenant):
    key = {"tenant_schema": "weg", "listing_kind": STAY, "source_ref": "u"}
    assert (
        tasks._upsert_listing(key, {"title": {"de": "Z"}, "detail_url": "https://x.de/"}) is False
    )
    assert not AggregatorListing.objects.exists()


# --- сроки, купленные до 34c1 -----------------------------------------------------------------


def test_untouched_old_term_survives_the_removal(tenant, clock):
    unit = _unit()
    _sync(unit)
    AggregatorListing.objects.update(
        featured_until=clock.now + 3 * DAY, featured_payment_ref="pi_alt"
    )
    clock.skip(1)
    featured_terms.drop(AggregatorListing.objects.all())
    assert _state() == (None, 2)
    clock.skip(9)
    _sync(unit)
    _pay(tenant, "pi_alt", source_ref=str(unit.pk))  # повтор прежнего платежа
    assert _state() == (2, None)


@pytest.mark.parametrize("ended", ["expired", "by_hand"])
def test_ended_old_payment_is_remembered_after_the_removal(tenant, clock, ended):
    until = clock.now - DAY if ended == "expired" else None
    _listing(featured_until=until, featured_payment_ref="pi_alt")
    featured_terms.drop(AggregatorListing.objects.all())
    _listing()
    _pay(tenant, "pi_alt")
    assert not AggregatorListing.objects.get().is_featured_now
    assert FeaturedPayment.objects.get().days is None


def test_days_written_by_the_previous_release_survive_a_sync(tenant, clock):
    """Старый процесс во время выката продлил прямо на листинге — синк не возвращает прежнюю дату."""
    unit = _paid_unit(tenant)
    later = _term().until + 7 * DAY
    AggregatorListing.objects.update(featured_until=later, featured_payment_ref="pi_alter_code")
    StayUnit.objects.update(name="Neu")
    _sync(unit)
    assert _at(unit.pk).featured_until == _term().until == later


# --- пачка ------------------------------------------------------------------------------------


def test_batch_removal_costs_the_same_for_three_and_thirty(tenant, clock):
    def removal(n):
        FeaturedTerm.objects.all().delete()
        FeaturedPayment.objects.all().delete()
        for i in range(n):
            _listing(source_ref=f"u{i}")
        paid = _listing(source_ref="paid", featured_until=clock.now + 5 * DAY)
        fresh = _listing(
            source_ref="alt", featured_payment_ref=f"pi_{n}", featured_until=clock.now + DAY
        )
        with CaptureQueriesContext(connection) as queries:
            featured_terms.drop(AggregatorListing.objects.filter(tenant_schema=SCHEMA))
        assert not AggregatorListing.objects.exists()
        assert (_state(paid.source_ref), _state(fresh.source_ref)) == ((None, 5), (None, 1))
        return len(queries)

    assert removal(3) == removal(30)


def test_paid_batch_reads_and_writes_the_terms_once(tenant, clock):
    """Много оплаченных в одной пачке: чтение и запись сроков — по одному запросу."""

    def removal(n):
        for i in range(n):
            _listing(
                source_ref=f"p{n}-{i}",
                featured_until=clock.now + 5 * DAY,
                featured_payment_ref=f"pi_{n}_{i}",
            )
        with CaptureQueriesContext(connection) as queries:
            featured_terms.drop(AggregatorListing.objects.all())
        return len([q for q in queries if '"billing_' in q["sql"] or "agg" in q["sql"].lower()])

    assert removal(2) == removal(20)
    assert FeaturedTerm.objects.filter(left=5 * DAY).count() == 22


def test_nothing_to_remove_locks_nothing(tenant):
    with CaptureQueriesContext(connection) as queries:
        featured_terms.drop(AggregatorListing.objects.filter(source_ref="nichts"))
    assert not [q for q in queries if "FOR NO KEY" in q["sql"]]
    assert not FeaturedTerm.objects.exists()


def test_free_listings_get_no_rows(tenant):
    unit = _unit()
    _sync(unit)
    StayUnit.objects.update(is_active=False)
    _sync(unit)
    tasks.reconcile_schema(SCHEMA)
    assert not FeaturedTerm.objects.exists() and not FeaturedPayment.objects.exists()
    assert not AuditEvent.objects.filter(action__startswith="featured.").exists()


def test_removal_across_businesses_keeps_each_term_with_its_owner(tenant, clock):
    other = TenantFactory(schema_name="zwei", slug="zwei")
    for schema, days in ((SCHEMA, 5), ("zwei", 3), ("verwaist", 9)):
        _listing(tenant_schema=schema, featured_until=clock.now + days * DAY)
    featured_terms.drop(AggregatorListing.objects.all())
    assert not AggregatorListing.objects.exists()
    assert dict(FeaturedTerm.objects.values_list("tenant_id", "left")) == {
        tenant.pk: 5 * DAY,
        other.pk: 3 * DAY,
    }


# --- событие вошло в тур или серию ------------------------------------------------------------


def _group(event, how):
    if how == "tour":
        tour = Tour.objects.create(title="Runde", slug="runde", is_published=True)
        Event.objects.filter(pk=event.pk).update(tour=tour)
        return f"tour:{tour.pk}"
    series = uuid.uuid4()
    Event.objects.filter(pk=event.pk).update(series_id=series)
    return f"series:{series}"


def _paid_event(tenant, ref="pi_1", days=7):
    event = _event()
    tasks.sync_event_listing(SCHEMA, str(event.pk))
    _pay(tenant, ref, days, listing_kind=EVENT, source_ref=str(event.pk))
    return event


@pytest.mark.parametrize("how", ["tour", "series"])
@pytest.mark.parametrize("by_night", [True, False])
def test_term_moves_with_the_event_into_its_group(tenant, clock, how, by_night):
    event = _paid_event(tenant)
    clock.skip(2)
    ref = _group(event, how)
    if by_night:
        tasks.reconcile_schema(SCHEMA)
    else:
        tasks.sync_event_listing(SCHEMA, str(event.pk))
    assert _at(event.pk, EVENT) is None
    assert _term().source_ref == ref, "строка прежнего ключа не остаётся"
    assert _state() == (5, None)
    assert _at(ref, EVENT).featured_until == _term().until
    _pay(tenant, "pi_1", listing_kind=EVENT, source_ref=str(event.pk))  # повтор Stripe
    assert _state(ref) == (5, None)


@pytest.mark.parametrize("target", ["running", "paused"])
def test_moved_days_add_to_those_of_the_group(tenant, clock, target):
    first, second = _paid_event(tenant, "pi_1", 7), _paid_event(tenant, "pi_2", 14)
    ref = _group(first, "tour")
    if target == "running":
        tasks.sync_event_listing(SCHEMA, str(first.pk))
    else:
        AggregatorListing.objects.filter(source_ref=str(first.pk)).delete()
        FeaturedTerm.objects.filter(source_ref=str(first.pk)).update(
            source_ref=ref, until=None, left=7 * DAY
        )
    Event.objects.filter(pk=second.pk).update(tour_id=ref.split(":")[1])
    tasks.sync_event_listing(SCHEMA, str(second.pk))
    assert _term().source_ref == ref and _state() == (21, None)
    assert _at(ref, EVENT).featured_until == _term().until


def test_payment_that_reached_the_event_after_the_move_follows_at_night(tenant, clock):
    """Оплату начали до входа в тур: она пришла на прежний ключ."""
    event = _event()
    ref = _group(event, "tour")
    tasks.sync_event_listing(SCHEMA, str(event.pk))
    _pay(tenant, listing_kind=EVENT, source_ref=str(event.pk))
    assert _state() == (None, 7)
    tasks.reconcile_schema(SCHEMA)
    assert _term().source_ref == ref and _state() == (7, None)


def test_moved_term_of_a_closed_business_stays_paused(tenant, clock):
    event = _paid_event(tenant)
    ref = _group(event, "tour")
    Tenant.objects.update(is_active=False)
    tasks.sync_event_listing(SCHEMA, str(event.pk))
    assert _term().source_ref == ref and _state() == (None, 7)


def test_event_page_shows_the_days_of_its_group(tenant, clock, event_page):
    event = _paid_event(tenant)
    _group(event, "tour")
    tasks.sync_event_listing(SCHEMA, str(event.pk))
    assert "Aktiv beworben bis" in event_page(event)
    Event.objects.update(status=Event.STATUS_DRAFT)
    tasks.sync_event_listing(SCHEMA, str(event.pk))
    assert "Beworben – pausiert, noch 7 Tage" in event_page(event)


# --- удаление бизнеса -------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["object", "queryset"])
def test_deleted_business_takes_its_listings_along(tenant, clock, how):
    TenantFactory(schema_name="zwei", slug="zwei")
    _listing(tenant_schema="zwei")
    unit = _paid_unit(tenant)
    # прежний срок, ещё не взятый в таблицу: строка срока при удалении не заводится
    _listing(source_ref="alt", featured_until=clock.now + 3 * DAY, featured_payment_ref="pi_alt")
    if how == "object":
        tenant.delete()
    else:
        Tenant.objects.filter(pk=tenant.pk).delete()
    assert list(AggregatorListing.objects.values_list("tenant_schema", flat=True)) == ["zwei"]
    assert not FeaturedTerm.objects.exists() and not FeaturedPayment.objects.exists()
    TenantFactory(
        schema_name=SCHEMA, slug="neu", subscription_status=ACTIVE, enabled_modules=["stays"]
    )
    _sync(unit)
    assert _at(unit.pk).featured_until is None, "чужих дней новый бизнес не получил"


# --- админка ----------------------------------------------------------------------------------


@pytest.mark.parametrize("bulk", [True, False])
def test_admin_removal_pauses_the_days(tenant, clock, admin_user, bulk):
    unit = _paid_unit(tenant)
    clock.skip(2)
    page = AggregatorListingAdmin(AggregatorListing, AdminSite())
    request = RequestFactory().post("/")
    request.user = admin_user
    if bulk:
        page.delete_queryset(request, AggregatorListing.objects.order_by("-updated_at"))
    else:
        page.delete_model(request, _at(unit.pk))
    assert not AggregatorListing.objects.exists()
    assert _state() == (None, 5)


# --- страницы продвижения ---------------------------------------------------------------------


@pytest.fixture
def owner_request(settings, admin_user):
    from django.contrib.messages.storage.fallback import FallbackStorage

    settings.ROOT_URLCONF = "config.urls_tenant"

    def build(path="/"):
        request = RequestFactory().get(path)
        request.user, request.session = admin_user, {}
        request._messages = FallbackStorage(request)
        assert not list(messages.get_messages(request))
        return request

    return build


@pytest.fixture
def event_page(owner_request):
    from apps.events import views

    return lambda event: views.event_feature(owner_request(), event.pk).content.decode()


def _unit_page(request, unit):
    from apps.stays import views

    return views.unit_feature(request, unit.pk).content.decode()


def _promo_page(request, promo):
    from apps.promotions import views

    return views.promotion_feature(request, promo.pk).content.decode()


@pytest.mark.parametrize(
    ("left", "text"),
    [
        (5 * DAY, "Beworben – pausiert, noch 5 Tage"),
        (4 * DAY + timedelta(minutes=1), "Beworben – pausiert, noch 5 Tage"),
        (timedelta(hours=3), "Beworben – pausiert, noch 1 Tag"),
    ],
)
@pytest.mark.parametrize("which", ["stay", "promotion"])
def test_page_names_the_waiting_days(tenant, owner_request, which, left, text):
    if which == "stay":
        row, page = _unit(is_active=False), _unit_page
    else:
        row, page = Promotion.objects.create(status="ended", title={"de": "Brot"}), _promo_page
    FeaturedTerm.objects.create(
        tenant=tenant, listing_kind=which, source_ref=str(row.pk), left=left
    )
    body = page(owner_request(), row)
    line = next(x.strip() for x in body.splitlines() if "pausiert" in x)
    assert line.endswith(text)
    assert "Die bezahlten Tage laufen weiter" in body
    assert "Aktiv beworben bis" not in body
    with translation.override("ru"):
        assert "Продвижение на паузе" in page(owner_request(), row)


def test_page_without_waiting_days_says_nothing(tenant, clock, owner_request):
    unit = _paid_unit(tenant)
    assert "Aktiv beworben bis" in _unit_page(owner_request(), unit)
    assert "pausiert" not in _unit_page(owner_request(), unit)
    assert "pausiert" not in _unit_page(owner_request(), _unit())


# --- две связи --------------------------------------------------------------------------------

_LOCKS = ("FOR NO KEY UPDATE", "FOR UPDATE")
_WRITES = ("INSERT", "UPDATE", "DELETE")


def _cross(*jobs):
    """Обе операции сразу; каждая после первой взятой блокировки ждёт другую на перекрёстке. Взаимная
    блокировка — ошибка базы в одном из потоков."""
    crossing, errors = threading.Barrier(len(jobs)), []

    def run(job):
        met = []

        def sql(execute, query, params, many, context):
            result = execute(query, params, many, context)
            if not met and (query.startswith(_WRITES) or any(x in query for x in _LOCKS)):
                met.append(True)
                try:
                    crossing.wait(CROSSING)
                except threading.BrokenBarrierError:
                    pass
            return result

        try:
            with connection.execute_wrapper(sql):
                job()
        except Exception as exc:  # noqa: BLE001 — ошибка потока — в проверку
            errors.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=run, args=(job,)) for job in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    close_old_connections()
    assert not errors, errors
    assert not any(t.is_alive() for t in threads)


@real_transactions
@pytest.mark.parametrize("first", ["pay", "sync", "together"])
def test_payment_meets_the_creation_of_the_listing(tenant, first):
    unit = _unit()

    def pay():
        _pay(tenant, source_ref=str(unit.pk))

    if first == "together":
        _cross(pay, lambda: _sync(unit))
    else:
        jobs = [lambda *_: pay(), lambda *_: _sync(unit)]
        assert _race(tenant, *(jobs if first == "pay" else reversed(jobs)))
    assert _state() == (7, None)
    assert _at(unit.pk).featured_until == _term().until


@real_transactions
@pytest.mark.parametrize("first", ["pay", "drop", "together"])
def test_payment_meets_the_removal_of_the_listing(tenant, first):
    unit = _paid_unit(tenant)
    StayUnit.objects.update(is_active=False)

    def pay():
        _pay(tenant, "pi_2", source_ref=str(unit.pk))

    if first == "together":
        _cross(pay, lambda: _sync(unit))
    else:
        jobs = [lambda *_: pay(), lambda *_: _sync(unit)]
        assert _race(tenant, *(jobs if first == "pay" else reversed(jobs)))
    assert _at(unit.pk) is None
    assert _term().until is None
    assert _days(_term().left) == pytest.approx(14, abs=0.01)


@real_transactions
def test_two_syncs_return_the_days_once(tenant):
    unit = _unit()
    FeaturedTerm.objects.create(
        tenant=tenant, listing_kind=STAY, source_ref=str(unit.pk), left=5 * DAY
    )
    _cross(lambda: _sync(unit), lambda: _sync(unit))
    assert _state() == (5, None)
    assert _at(unit.pk).featured_until == _term().until


@real_transactions
def test_move_meets_the_payment_of_the_group(tenant):
    event = _paid_event(tenant)
    ref = _group(event, "tour")
    tasks.sync_event_group_listing(SCHEMA, ref)
    _cross(
        lambda: _pay(tenant, "pi_2", listing_kind=EVENT, source_ref=ref),
        lambda: tasks.sync_event_listing(SCHEMA, str(event.pk)),
    )
    assert _term().source_ref == ref
    assert _days(_term().until) == pytest.approx(14, abs=0.01)


@real_transactions
def test_payment_meets_the_deletion_of_the_business(tenant):
    unit = _paid_unit(tenant)
    pk = tenant.pk

    def pay():
        services.apply_featured_purchase(
            tenant_id=pk,
            tenant_schema=SCHEMA,
            listing_kind=STAY,
            source_ref=str(unit.pk),
            days=7,
            payment_ref="pi_2",
        )

    _cross(pay, lambda: Tenant.objects.get(pk=pk).delete())
    assert not Tenant.objects.filter(pk=pk).exists()
    assert not AggregatorListing.objects.exists()
    assert not FeaturedTerm.objects.exists() and not FeaturedPayment.objects.exists()


@real_transactions
def test_late_sync_waits_for_the_suspension(tenant):
    """Приостановка ещё не зафиксирована, синк уже прочитал бизнес открытым."""
    unit = _paid_unit(tenant)

    def suspend(_cfg):
        Tenant.objects.filter(pk=tenant.pk).update(is_active=False)
        visibility.apply_visibility(tenant)

    StayUnit.objects.update(name="Neu")
    assert _race(tenant, suspend, lambda _t: _sync(unit))
    assert _at(unit.pk) is None
    assert _term().until is None and _days(_term().left) == pytest.approx(7, abs=0.01)


@real_transactions
@pytest.mark.parametrize("step", ["drop", "resume", "move"])
def test_killed_process_loses_no_day(tenant, step):
    """Процесс умирает перед каждой записью; повтор доводит — дни не пропали и не удвоились."""
    finished = False
    for at in range(1, MAX_STEPS * 2):
        for model in (FeaturedPayment, FeaturedTerm, AggregatorListing, StayUnit, Event, Tour):
            model.objects.all().delete()
        if step == "move":
            event = _paid_event(tenant)
            _group(event, "tour")
            job = lambda event=event: tasks.sync_event_listing(SCHEMA, str(event.pk))  # noqa: E731
        else:
            unit = _paid_unit(tenant)
            StayUnit.objects.update(is_active=False)
            job = lambda unit=unit: _sync(unit)  # noqa: E731
            if step == "resume":
                job()
                StayUnit.objects.update(is_active=True)
        steps = Steps(at)
        try:
            with connection.execute_wrapper(steps.sql):
                job()
            finished = True
        except Killed:
            pass
        term = _term()
        listing = AggregatorListing.objects.first()
        assert _days(term.until or term.left) == pytest.approx(7, abs=0.01), f"шаг {at}"
        assert (term.until is not None) == bool(listing and listing.is_featured_now), f"шаг {at}"
        job()
        term = _term()
        assert _days(term.left if step == "drop" else term.until) == pytest.approx(7, abs=0.01)
        if finished:
            break
    assert finished and at > 2, "стенд прошёл все шаги, и шаги были"


def test_every_path_takes_the_business_first(tenant, clock):
    """`Tenant` → срок → листинг: на создании, удалении и переносе."""
    unit = _paid_unit(tenant)
    event = _paid_event(tenant, "pi_2")
    _group(event, "tour")
    StayUnit.objects.update(name="Neu")

    def off():
        StayUnit.objects.update(is_active=False)
        _sync(unit)

    order = ("tenants_tenant", "featuredterm", "aggregatorlisting")
    for run in (lambda: _sync(unit), off):
        with CaptureQueriesContext(connection) as queries:
            run()
        locked = [
            next(order.index(t) for t in order if t in q.split(" WHERE ")[0].lower())
            for q in (q["sql"] for q in queries)
            if "FOR NO KEY" in q or "FOR UPDATE" in q
        ]
        assert locked and locked[0] == 0
        assert locked.index(2) > locked.index(1) if 1 in locked else True
        assert set(locked) >= {0, 1, 2}


# --- единственное удаление --------------------------------------------------------------------

_MODEL = "AggregatorListing"


def _names(node) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _foreign_deletes(source: str) -> list[int]:
    """Строки, где удаляют листинги: `.delete()` у модели, её псевдонима или переменной с выборкой."""
    tree = ast.parse(source)
    known = {_MODEL}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            known |= {a.asname for a in node.names if a.name == _MODEL and a.asname}
    scopes = [tree, *(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef))]
    found = set()
    for scope in scopes:
        names, grown = set(known), True
        while grown:
            grown = False
            for node in ast.walk(scope):
                if isinstance(node, ast.Assign):
                    targets, value = node.targets, node.value
                elif isinstance(node, ast.For | ast.comprehension):
                    targets, value = [node.target], node.iter
                else:
                    continue
                new = {t.id for t in targets if isinstance(t, ast.Name)} - names
                if new and _names(value) & names and "get_or_create" not in ast.unparse(value):
                    names |= new
                    grown = True
        for node in ast.walk(scope):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("delete", "_raw_delete")
                and _names(node.func.value) & names
            ):
                found.add(node.lineno)
    return sorted(found)


def test_only_featured_terms_removes_listings():
    root = Path(django_apps.get_app_config("billing").path).parents[1]
    offenders = {}
    for path in [*(root / "apps").rglob("*.py"), *(root / "scripts").rglob("*.py")]:
        name = path.relative_to(root).as_posix()
        if "/tests/" in name or "/migrations/" in name or name == "apps/billing/featured_terms.py":
            continue
        source = path.read_text(encoding="utf-8")
        if _MODEL in source and (lines := _foreign_deletes(source)):
            offenders[name] = lines
    assert offenders == {}


@pytest.mark.parametrize(
    "source",
    [
        "AggregatorListing.objects.filter(pk=1).delete()",
        "from x import AggregatorListing as L\nL.objects.all().delete()",
        "qs = AggregatorListing.objects.all()\nold = qs.filter(a=1)\nold.delete()",
        "def f():\n    for row in AggregatorListing.objects.all():\n        row.delete()",
        "AggregatorListing.objects.all()._raw_delete('x')",
    ],
)
def test_removal_scan_sees(source):
    assert _foreign_deletes(source)


def test_rolled_back_removal_rolls_the_pause_back(tenant, clock):
    """Удаление внутри чужой транзакции откатывается вместе с ней — и пауза тоже."""
    unit = _paid_unit(tenant)
    with pytest.raises(RuntimeError), transaction.atomic():
        featured_terms.drop(AggregatorListing.objects.all())
        raise RuntimeError
    assert _state() == (7, None) and _at(unit.pk) is not None

"""FB-34.20: день и час выдачи до товара — сессия, кэш, сетка, граница заказа."""

from datetime import UTC, datetime, timedelta
from importlib import import_module

import pytest
from django.conf import settings as dj_settings
from django.contrib.messages.storage.fallback import FallbackStorage
from django.http import Http404, HttpResponse
from django.test import RequestFactory
from django.utils import timezone

from apps.catalog.tests.factories import ProductFactory
from apps.core.pagecache import cache_storefront_page
from apps.orders import pickup_choice, pickup_slots, preorder, public_views
from apps.orders.models import Order
from apps.promotions.models import Customer
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db
CFG = {"step": 30, "capacity": 1, "lead": 60, "days": 7}
ALL_DAY = {str(d): ["00:00", "23:59"] for d in range(7)}


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _tenant(cfg=CFG):
    return TenantFactory.build(
        business_type="bakery",
        opening_hours_structured=ALL_DAY,
        site_config={"pickup_slots": cfg} if cfg else {},
    )


def _req(tenant=None, data=None, session=None):
    rf = RequestFactory()
    req = rf.post("/warenkorb/zeit/", data) if data is not None else rf.get("/")
    req.tenant = tenant or _tenant()
    engine = import_module(dj_settings.SESSION_ENGINE)
    req.session = session or engine.SessionStore()
    req._messages = FallbackStorage(req)
    return req


def _slot(tenant, index=0):
    return pickup_slots.slots_for(tenant)[1][1][index][0]


def _choose(tenant, **data):
    req = _req(tenant, data)
    return req, public_views.pickup_choice_set(req)


def test_get_reads_nothing_and_writes_nothing():
    req = _req()
    assert pickup_choice.current(req) is None
    assert not req.session.modified and req.session.is_empty()


def test_post_remembers_a_slot_from_the_grid():
    tenant = _tenant()
    slot = _slot(tenant)
    req, resp = _choose(tenant, pickup_slot=slot.isoformat(), next="/sortiment/?x=1")
    assert resp.status_code == 302 and resp.url == "/sortiment/?x=1"
    assert pickup_choice.current(req) == slot
    assert not list(req._messages)


@pytest.mark.parametrize("raw", ["", "junk", "2000-01-01T08:00", "0001-01-01T00:00"])
def test_choice_outside_the_grid_keeps_the_old_one(raw):
    tenant = _tenant()
    slot = _slot(tenant)
    req, _r = _choose(tenant, pickup_slot=slot.isoformat())
    again = _req(tenant, {"pickup_slot": raw}, session=req.session)
    public_views.pickup_choice_set(again)
    assert pickup_choice.current(again) == slot
    assert len(list(again._messages)) == 1


@pytest.mark.parametrize("bad", ["//evil.example/", "https://evil.example/", "/\\evil"])
def test_next_must_be_local(bad):
    tenant = _tenant()
    _r, resp = _choose(tenant, pickup_slot=_slot(tenant).isoformat(), next=bad)
    assert resp.url == "/warenkorb/"


def test_shop_without_slots_remembers_nothing():
    slot = _slot(_tenant())
    req, _r = _choose(_tenant(cfg=None), pickup_slot=slot.isoformat())
    assert req.session.is_empty()


def test_expired_choice_reads_as_empty_without_writing():
    tenant = _tenant()
    slot = _slot(tenant)
    req, _r = _choose(tenant, pickup_slot=slot.isoformat())
    req.session.modified = False
    assert pickup_choice.current(req, now=slot - timedelta(minutes=59)) is None
    assert pickup_choice.current(req, now=slot - timedelta(minutes=60)) == slot
    assert not req.session.modified


def test_junk_in_session_is_ignored():
    req = _req()
    for junk in (5, None, ["x"], "nope"):
        req.session[pickup_choice.SESSION_KEY] = junk
        assert pickup_choice.current(req) is None


def test_personal_page_stays_out_of_the_shared_cache(settings):
    settings.PUBLIC_PAGE_CACHE_TTL = 60
    tenant = _tenant()

    @cache_storefront_page
    def page(request):
        return HttpResponse(str(pickup_choice.current(request)))

    chosen, _r = _choose(tenant, pickup_slot=_slot(tenant).isoformat())
    guest = _req(tenant, session=chosen.session)
    assert page(guest).content != b"None"
    assert page(_req(tenant)).content == b"None"


def test_full_slot_is_shown_but_cannot_be_chosen():
    tenant = _tenant()
    slot = _slot(tenant)
    before = pickup_slots.slots_for(tenant)
    guest = Customer.objects.create(name="Anna")
    Order.objects.create(customer=guest, fulfillment=Order.FULFILLMENT_PICKUP, pickup_slot=slot)
    plain = {s for _d, row in pickup_slots.slots_for(tenant) for s, _l in row}
    shown = {
        s: left for _d, row in pickup_slots.slots_for(tenant, with_full=True) for s, left in row
    }
    assert slot not in plain and shown[slot] == 0
    assert set(shown) == {s for _d, row in before for s, _l in row}
    assert pickup_slots.validate(tenant, slot.isoformat()) is None
    req, _r = _choose(tenant, pickup_slot=slot.isoformat())
    assert pickup_choice.current(req) is None


def test_cart_product_with_lead_moves_the_first_day():
    tenant = _tenant()
    torte = ProductFactory(order_lead_days=4)
    req = _req(tenant, {"pickup_slot": _slot(tenant).isoformat()})
    req.session["cart"] = {str(torte.pk): 1}
    public_views.pickup_choice_set(req)
    assert pickup_choice.current(req) is None


def test_checkout_trusts_only_the_form():
    """Выбор в сессии — не заказ: без поля формы время не выбрано."""
    slot, _cap, error = pickup_slots.resolve_from_post(_tenant(), {})
    assert slot is None and error


def test_order_until_names_the_real_limit():
    slot = timezone.make_aware(datetime(2027, 3, 13, 8, 30))
    assert preorder.order_until(slot, [], CFG) == slot - timedelta(minutes=60)
    torte = ProductFactory.build(order_lead_days=3)
    last = preorder.order_until(slot, [torte], CFG)
    assert timezone.localtime(last).strftime("%d.%m. %H:%M") == "10.03. 23:59"
    assert preorder.order_until(slot, [torte], None) is None
    # выдача сразу после полуночи: срок магазина строже
    early = timezone.make_aware(datetime(2027, 3, 13, 0, 30))
    assert preorder.order_until(early, [], CFG).date().day == 12


# --- замки ревью ------------------------------------------------------------------------------


def test_shop_without_slots_refuses_aloud_even_with_a_lead_product():
    """Выбор без сеток раньше принимался молча, а читался как «не выбрано» (HIGH)."""
    tenant = _tenant(cfg=None)
    torte = ProductFactory(order_lead_days=4)
    cfg = preorder.slot_config(None, preorder.need([torte]))
    slot = pickup_slots.slots_for(tenant, cfg=cfg)[0][1][0][0]
    req = _req(tenant, {"pickup_slot": slot.isoformat()})
    req.session["cart"] = {str(torte.pk): 1}
    public_views.pickup_choice_set(req)
    assert pickup_choice.SESSION_KEY not in req.session and len(list(req._messages)) == 1


@pytest.mark.parametrize("source", ["_cart_items", "_combo_items", "_pool_items"])
def test_lead_counts_for_every_part_of_the_cart(monkeypatch, source):
    tenant = _tenant()
    torte = ProductFactory.build(order_lead_days=4)
    row = {
        "_cart_items": (torte, None, [], 1),
        "_combo_items": None,
        "_pool_items": (None, [torte], 1, True, "k"),
    }[source]
    if source == "_combo_items":
        monkeypatch.setattr(
            preorder,
            "cart_products",
            lambda items=(), combos=(), pools=(): [torte] if combos else [],
        )
        row = ("combo", [], 1)
    monkeypatch.setattr(public_views, source, lambda _r: [row])
    req, _resp = _choose(tenant, pickup_slot=_slot(tenant).isoformat())
    assert pickup_choice.current(req) is None


def test_junk_reads_no_cart(monkeypatch):
    monkeypatch.setattr(public_views, "_cart_items", lambda _r: pytest.fail("корзину читать рано"))
    _choose(_tenant(), pickup_slot="junk")


def test_choice_is_rate_limited(monkeypatch):
    monkeypatch.setattr(public_views.ratelimit, "hit", lambda *a, **k: True)
    tenant = _tenant()
    req, _resp = _choose(tenant, pickup_slot=_slot(tenant).isoformat())
    assert pickup_choice.current(req) is None


def test_choice_needs_post_and_active_orders(monkeypatch):
    assert public_views.pickup_choice_set(_req()).status_code == 405
    monkeypatch.setattr(public_views, "orders_active", lambda _t: False)
    with pytest.raises(Http404):
        _choose(_tenant(), pickup_slot="x")


def test_forget_and_local_time():
    tenant = _tenant()
    slot = _slot(tenant)
    req, _resp = _choose(tenant, pickup_slot=slot.isoformat())
    assert pickup_choice.current(req).utcoffset() == timezone.localtime(slot).utcoffset()
    pickup_choice.forget(req)
    assert pickup_choice.current(req) is None


def test_full_slot_is_refused_by_the_form():
    tenant = _tenant()
    slot = _slot(tenant)
    Order.objects.create(
        customer=Customer.objects.create(name="Anna"),
        fulfillment=Order.FULFILLMENT_PICKUP,
        pickup_slot=slot,
    )
    got, _cap, error = pickup_slots.resolve_from_post(tenant, {"pickup_slot": slot.isoformat()})
    assert got is None and error


@pytest.mark.parametrize("day", [(2027, 10, 31), (2027, 3, 28)])
def test_limit_is_the_same_in_the_night_of_the_clock_change(day):
    """Окно 06:00, срок 10 часов: граница показа = граница сетки = граница выбора."""
    slot = timezone.make_aware(datetime(*day, 6, 0))
    cfg = {**CFG, "lead": 600, "capacity": 0}
    tenant = _tenant(cfg=cfg)
    for shown in (slot, slot.astimezone(UTC)):
        until = preorder.order_until(shown, [], cfg)
        assert (slot.astimezone(UTC) - until.astimezone(UTC)) == timedelta(minutes=600)
    req = _req(tenant)
    req.session[pickup_choice.SESSION_KEY] = slot.isoformat()
    for minutes, open_ in ((1, True), (-1, False)):
        now = (until.astimezone(UTC) - timedelta(minutes=minutes)).astimezone(UTC)
        assert (pickup_slots.validate(tenant, slot.isoformat(), now=now) is not None) is open_
        assert (pickup_choice.current(req, now=now) is not None) is open_


def test_order_until_edges():
    assert preorder.order_until(None, [], CFG) is None
    slot = timezone.make_aware(datetime(2027, 3, 13, 0, 30)).astimezone(UTC)
    torte = ProductFactory.build(order_lead_days=1)
    # местный день окна — 13-е, хотя в UTC ещё 12-е
    assert timezone.localtime(preorder.order_until(slot, [torte], CFG)).day == 12
    near = ProductFactory.build(order_ahead_days=2)
    assert preorder.order_until(slot, [near], CFG) == slot - timedelta(minutes=60)
    # срок магазина строже срока товара
    strict = {**CFG, "lead": 2880}
    late = timezone.make_aware(datetime(2027, 3, 13, 8, 0))
    assert timezone.localtime(preorder.order_until(late, [torte], strict)).day == 11

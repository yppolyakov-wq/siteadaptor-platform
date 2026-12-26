# ruff: noqa: F811 — фикстура `clock` приходит импортом
"""FB-33 34-BR (`34b4-rest`): «Jetzt bezahlen» и «Neues Abo starten» ведут туда, где можно заплатить.

Куда — решает ответ Stripe, а не статус в базе: закончившуюся подписку портал не возобновит (нужна
новая), а при живой или просроченной новая стала бы второй."""

import pytest
import stripe
from django.contrib.messages import get_messages

from apps.billing import views
from apps.billing.state_machine import ACTIVE, CANCELED, PAST_DUE, SUSPENDED, TRIAL, TRIAL_EXPIRED
from apps.billing.tests.platform_fake import patch_platform, patch_subscriptions, sub
from apps.billing.tests.test_fb33_s34b3_grace import DAY, _state, _tenant, clock  # noqa: F401
from apps.billing.tests.test_views import _req_full

pytestmark = pytest.mark.django_db

CHECKOUT, PORTAL = "https://stripe/checkout", "https://stripe/portal"
PATH = "/dashboard/billing/checkout/"


@pytest.fixture
def platform(monkeypatch, settings):
    """Клиент Stripe платформы: что открыли и для какого клиента."""
    settings.STRIPE_PRICE_ID = "price_1"
    opened = []

    def answer(kind, url):
        def create(**params):
            opened.append((kind, params["customer"]))
            return {"id": "x", "url": url}

        return create

    patch_platform(
        monkeypatch,
        customers=lambda **kw: {"id": "cus_new"},
        checkout=answer("checkout", CHECKOUT),
        portal=answer("portal", PORTAL),
    )
    return opened


def _press(tenant, view=views.checkout):
    request = _req_full("post", PATH, tenant)
    response = view(request)
    assert response.status_code == 302
    return response.url, [str(m) for m in get_messages(request)]


@pytest.mark.parametrize("status", [PAST_DUE, CANCELED, SUSPENDED, TRIAL_EXPIRED])
@pytest.mark.parametrize("ended", ["canceled", "incomplete_expired"])
def test_ended_subscription_leads_to_a_new_one(monkeypatch, clock, platform, status, ended):
    patch_subscriptions(monkeypatch, cus_x=[sub(ended, start=clock.renewal, end=clock(5))])
    assert _press(_tenant(status)) == (CHECKOUT, [])
    assert platform == [("checkout", "cus_x")]


@pytest.mark.parametrize("status", [PAST_DUE, CANCELED, SUSPENDED, TRIAL_EXPIRED])
@pytest.mark.parametrize("alive", ["past_due", "unpaid", "incomplete", "paused"])
def test_open_subscription_leads_to_the_portal_never_to_a_second_one(
    monkeypatch, clock, platform, status, alive
):
    """Рядом с прежней, закончившейся, — тоже."""
    patch_subscriptions(monkeypatch, cus_x=[sub("canceled"), sub(alive)])
    assert _press(_tenant(status)) == (PORTAL, [])
    assert platform == [("portal", "cus_x")]


@pytest.mark.parametrize("status", [PAST_DUE, CANCELED])
def test_already_paid_and_the_event_was_lost(monkeypatch, clock, platform, status):
    """Живая подписка есть: новая не нужна, статус догоняет ответ Stripe, плашка уходит."""
    paid = clock.renewal + DAY * 30
    patch_subscriptions(monkeypatch, cus_x=[sub("active", start=clock.renewal, end=paid)])
    tenant = _tenant(status, subscription_ends_at=clock.renewal)
    url, notes = _press(tenant)
    assert url == "/dashboard/billing/" and len(notes) == 1
    assert platform == []
    assert _state(tenant) == (ACTIVE, paid)


def test_paid_but_closed_business_is_told_to_write_to_us(monkeypatch, clock, platform, caplog):
    """Закрытый открывает только событие об оплате (34-AR): кнопка его не открывает, но и не молчит."""
    patch_subscriptions(monkeypatch, cus_x=[sub("active", end=clock.renewal + DAY)])
    tenant = _tenant(SUSPENDED, is_active=False)
    url, notes = _press(tenant)
    assert url == "/dashboard/billing/" and len(notes) == 1
    assert platform == [] and _state(tenant)[0] == SUSPENDED
    assert [r for r in caplog.records if r.levelname == "ERROR" and str(tenant.pk) in r.message]


@pytest.mark.parametrize("status", [TRIAL, TRIAL_EXPIRED])
def test_second_press_before_the_payment_event_arrived(
    monkeypatch, clock, platform, caplog, status
):
    """Оплатил на пробном сроке, вебхук в пути, нажал ещё раз: не вторая подписка и не «отключён»."""
    patch_subscriptions(monkeypatch, cus_x=[sub("active", end=clock.renewal + DAY * 30)])
    _url, [note] = _press(_tenant(status))
    assert platform == [] and "abgeschaltet" not in note
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


def test_subscription_of_another_stripe_customer_is_found(monkeypatch, clock, platform):
    """Платил другим клиентом Stripe — портал открывается на него."""
    tenant = _tenant(PAST_DUE)
    fake = patch_subscriptions(monkeypatch, cus_x=[sub("canceled")])
    fake.customers["cus_other"] = [sub("past_due", tenant=tenant)]
    assert _press(tenant) == (PORTAL, [])
    assert platform == [("portal", "cus_other")]


def test_first_subscription_asks_nothing(monkeypatch, clock, platform):
    fake = patch_subscriptions(monkeypatch)
    assert _press(_tenant(TRIAL, stripe_customer_id="")) == (CHECKOUT, [])
    assert fake.calls == [] and platform == [("checkout", "cus_new")]


@pytest.mark.parametrize("view", [views.checkout, views.portal])
def test_stripe_silent_is_a_message_not_an_error_page(monkeypatch, clock, settings, view):
    """Не знаем, есть ли живая подписка, — новую не открываем (и 500 не показываем)."""
    settings.STRIPE_PRICE_ID = "price_1"
    down = stripe.error.APIConnectionError("down")
    patch_subscriptions(monkeypatch).error = down

    def refuse(**params):
        raise down

    patch_platform(monkeypatch, portal=refuse)  # запрос на новую подписку уронит тест
    url, notes = _press(_tenant(PAST_DUE), view)
    assert url == "/dashboard/billing/" and len(notes) == 1


def test_unknown_stripe_status_opens_nothing(monkeypatch, clock, platform):
    patch_subscriptions(monkeypatch, cus_x=[sub("new_status")])
    url, notes = _press(_tenant(PAST_DUE))
    assert url == "/dashboard/billing/" and len(notes) == 1 and platform == []


def test_customer_unknown_to_stripe_is_told_to_write_to_us(monkeypatch, clock, platform):
    """«Попробуйте позже» здесь не поможет никогда."""
    patch_subscriptions(monkeypatch).missing = {"cus_x"}
    url, [note] = _press(_tenant(PAST_DUE))
    assert url == "/dashboard/billing/" and "schreiben" in note and platform == []


def test_portal_needs_no_price(monkeypatch, clock, platform, settings):
    """Цена платформы нужна только новой подписке."""
    settings.STRIPE_PRICE_ID = ""
    fake = patch_subscriptions(monkeypatch, cus_x=[sub("past_due")])
    assert _press(_tenant(PAST_DUE)) == (PORTAL, [])
    fake.customers["cus_x"] = [sub("canceled")]
    url, notes = _press(_tenant(CANCELED))
    assert url == "/dashboard/billing/" and len(notes) == 1


@pytest.mark.parametrize(
    ("status", "pay", "portal"),
    [
        (PAST_DUE, "Jetzt bezahlen", True),
        (CANCELED, "Neues Abo starten", True),
        (SUSPENDED, "39", False),
        (TRIAL, "39", False),
        (ACTIVE, None, True),
    ],
)
def test_page_offers_the_way_to_pay(settings, status, pay, portal):
    settings.STRIPE_PRICE_ID = "price_1"
    tenant = _tenant(status)
    html = views.billing(_req_full("get", "/dashboard/billing/", tenant)).content.decode()
    forms = html.split("<form")[1:]
    to_pay = [f for f in forms if f'action="{PATH}"' in f]
    assert len(to_pay) == (0 if pay is None else 1)
    assert pay is None or pay in to_pay[0].split("</form>")[0]
    assert ('action="/dashboard/billing/portal/"' in html) is portal

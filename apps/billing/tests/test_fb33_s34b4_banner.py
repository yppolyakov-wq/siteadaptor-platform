"""FB-33 34b4: плашка «подписка не оплачена» на экранах кабинета — кто её видит и что в ней."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.utils import timezone, translation

from apps.billing import closing
from apps.billing.context import subscription
from apps.billing.state_machine import (
    ACTIVE,
    CANCELED,
    PAST_DUE,
    SUSPENDED,
    TRIAL,
    TRIAL_EXPIRED,
)
from apps.billing.tests.platform_fake import warned
from apps.core.models import Membership
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

MARK = "data-subscription-closing"
TEMPLATE = "tenant/_subscription_closing.html"


def _tenant(status=PAST_DUE, **kw):
    kw.setdefault("subscription_ends_at", timezone.now() - timedelta(days=2))
    return TenantFactory(subscription_status=status, **kw)


def _html(tenant, *, role="owner", nav="orders"):
    user = get_user_model().objects.create_user(username=f"u{tenant.pk}", email="u@example.de")
    Membership.objects.create(user=user, role=role)
    request = RequestFactory().get("/dashboard/")
    request.user, request.tenant, request.session = user, tenant, {}
    return render_to_string(TEMPLATE, {"nav": nav, **subscription(request)}, request)


@pytest.mark.parametrize("status, word", [(PAST_DUE, "nicht eingegangen"), (CANCELED, "beendet")])
def test_owner_sees_the_day_and_the_way_to_pay(status, word):
    tenant = _tenant(status)
    html = _html(tenant)
    assert MARK in html and word in html
    assert f"{closing.closes_on(tenant):%d.%m.%Y}" in html
    assert 'href="/dashboard/billing/"' in html


def test_no_link_to_the_same_page():
    html = _html(_tenant(), nav="billing")
    assert MARK in html and "href=" not in html


@pytest.mark.parametrize("status", [ACTIVE, TRIAL, TRIAL_EXPIRED, SUSPENDED])
def test_other_states_show_nothing(status):
    assert MARK not in _html(_tenant(status))


@pytest.mark.parametrize("kw", [{"is_demo": True}, {"is_active": False}])
def test_demo_and_closed_business_show_nothing(kw):
    assert MARK not in _html(_tenant(**kw))


@pytest.mark.parametrize("role", ["staff", "admin"])
def test_who_may_not_open_the_subscription_does_not_see_it(role):
    assert MARK not in _html(_tenant(), role=role)


@pytest.mark.parametrize("ends_at", [None, timezone.now() - timedelta(days=40)])
def test_without_a_future_day_no_wrong_date(ends_at):
    """Дня нет или он прошёл (Stripe не ответил, не закрыли): текст без даты."""
    tenant = _tenant(subscription_ends_at=ends_at)
    if ends_at:
        warned(tenant)  # письмо ушло давно — срок и правда прошёл
    html = _html(tenant)
    assert MARK in html and "nicht eingegangen" in html and "vor dem" not in html


def test_gone_right_after_the_payment():
    from apps.billing.services import activate_subscription

    tenant = _tenant()
    activate_subscription(tenant)
    assert MARK not in _html(tenant)


@pytest.mark.parametrize("status", [PAST_DUE, CANCELED])
@pytest.mark.parametrize("lang", ["en", "tr", "ru", "uk"])
def test_banner_is_translated(status, lang):
    with translation.override(lang):
        html = _html(_tenant(status))
    assert MARK in html
    assert "Ihr Abo" not in html and "Website ab" not in html and "Abo &" not in html


def test_page_of_the_cabinet_includes_it_and_keeps_the_closed_notice():
    source = open("templates/tenant/_base_dashboard.html", encoding="utf-8").read()
    gated = source.index("{% if subscription_gated %}")
    assert gated < source.index(TEMPLATE) < source.index("{% block dash_content %}")
    ctx = subscription(SimpleNamespace(tenant=SimpleNamespace(subscription_status=SUSPENDED)))
    assert ctx["subscription_gated"] is True and ctx["subscription_closing"] is None

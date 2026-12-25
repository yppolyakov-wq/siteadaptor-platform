"""FB-34.50.40 (владелец, 2026-12-25): к мастеру без отметки «Online buchbar» на сайте не
записаться — ни «кем угодно», ни прямой ссылкой; кабинет записывает к нему как раньше."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory
from django.utils import timezone

from apps.booking import availability, public_views, services
from apps.booking.models import Booking
from apps.booking.tests.test_services import _aware, _future_day, _resource, _rule, _service
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _env(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture
def shop():
    day = _future_day()
    inside, online = _resource(type="staff", bookable_online=False), _resource(type="staff")
    _rule(inside, day, "09:00", "12:00", 60)
    _rule(online, day, "10:00", "11:00", 60)
    return SimpleNamespace(day=day, inside=inside, online=online, service=_service())


def _request(method, path, data):
    request = getattr(RequestFactory(), method)(path, data)
    SessionMiddleware(lambda r: None).process_request(request)
    request._messages = FallbackStorage(request)
    request.user = SimpleNamespace(is_authenticated=False)
    request.tenant = TenantFactory(business_type="friseur")
    return request


def test_only_online_masters_are_offered(shop):
    at = [timezone.localtime(s).hour for s in availability.service_slots(shop.service, shop.day)]
    assert at == [10]
    assert availability.service_pool(shop.service) == [shop.online]
    assert set(availability.next_free_map([shop.service])) == {(shop.service.pk, shop.online.pk)}
    assert availability.assign_resource(shop.service, _aware(shop.day, 9)) is None


def test_skill_list_does_not_open_him(shop):
    shop.service.resources.set([shop.inside])
    assert availability.service_pool(shop.service) == []
    assert availability.next_free_slot(shop.service) is None
    # остальные мастера услугу не оказывают — к ним тоже не записываем
    assert availability.has_skill(shop.service, shop.inside)
    assert not availability.has_skill(shop.service, shop.online)


@pytest.mark.parametrize("resource", [True, False])
def test_direct_post_is_refused(shop, resource):
    data = {"start": _aware(shop.day, 9).isoformat(), "name": "Gast", "email": "g@example.com"}
    if resource:
        data["resource"] = str(shop.inside.pk)
    response = public_views.service_book(_request("post", "/", data), shop.service.pk)
    assert response.status_code == 302 and not Booking.objects.exists()


def test_cabinet_still_books_him(shop):
    start = _aware(shop.day, 9)
    booking = services.book(
        shop.inside, start=start, end=start + timedelta(hours=1), name="Gast", service=shop.service
    )
    assert booking.resource == shop.inside


def test_guest_moves_his_own_appointment_with_the_same_master(shop):
    from apps.booking import cancel_policy

    start = _aware(shop.day, 9)
    booking = services.book(
        shop.inside, start=start, end=start + timedelta(hours=1), name="Gast", service=shop.service
    )
    moved = cancel_policy.guest_reschedule(booking, start=_aware(shop.day, 11))
    assert moved.resource == shop.inside
    assert timezone.localtime(moved.start).hour == 11


def test_diagnosis_names_the_reason(shop):
    from apps.core import diagnoses

    shop.service.resources.set([shop.inside])
    from unittest import mock

    with mock.patch("apps.core.storefront_state.booking_active", return_value=True):
        texts = [str(f.text) for f in diagnoses._no_slots(TenantFactory())]
    assert any("online buchbar" in t for t in texts)


def test_guest_reads_why_there_is_no_time(shop):
    shop.service.resources.set([shop.inside])
    html = public_views.service_slots(_request("get", "/", {}), shop.service.pk).content.decode()
    assert "Bitte rufen Sie uns an" in html


def test_team_of_the_service_keeps_the_master(shop):
    type(shop.inside).objects.update(title="Meisterin")
    request = _request("get", "/", {})
    rich = public_views._service_rich_context(request, shop.service, request.tenant)
    assert {r.pk for r in rich["resources"]} == {shop.inside.pk, shop.online.pk}

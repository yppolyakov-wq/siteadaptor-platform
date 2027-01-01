"""FB-34.60.10.3, .4: главная и страница стола «Abend» — время с кнопки и есть время брони."""

import re
from importlib import import_module
from unittest import mock

import pytest
from django.conf import settings as dj_settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.cache import cache
from django.db import connection, connections
from django.http import Http404
from django.test import RequestFactory
from django.utils import timezone, translation

from apps.booking import public_views, services
from apps.booking.models import Booking
from apps.booking.tests.test_fb34_60_evening import HOURS, WED, _at, _book, _table, time
from apps.promotions import public_views as shop
from apps.tenants import sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def house(monkeypatch, settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    cache.clear()
    tenant = TenantFactory(business_type="restaurant", opening_hours_structured=HOURS)
    sitetemplates.apply_bundle(tenant, "abend")
    rule = {"booking": {"tables": {"instant_max": 6, "online_max": 6}}}
    type(tenant).objects.filter(pk=tenant.pk).update(site_config={**tenant.site_config, **rule})
    tenant.refresh_from_db()
    monkeypatch.setattr(connections["default"], "tenant", tenant)
    with mock.patch("django.utils.timezone.now", return_value=WED), translation.override("de"):
        yield tenant
    connection.set_schema_to_public()  # запись брони переключает соединение на тенанта


def _ask(tenant, query=None, post=None, view=public_views.tisch_slots):
    """Бронь пишет в схему соединения: в тесте она общая (`public`)."""
    tenant.schema_name = connection.schema_name if view is public_views.tisch_slots else "abend"
    rf = RequestFactory()
    path = "/termin/tisch/"
    request = rf.get(path, query or {}) if post is None else rf.post(path, post)
    request.tenant, request.user = tenant, AnonymousUser()
    request.session = import_module(dj_settings.SESSION_ENGINE).SessionStore()
    request._messages = FallbackStorage(request)
    return view(request)


def _html(tenant, query=None, **kw):
    return _ask(tenant, query, **kw).content.decode()


def _iso(hour, minute=0):
    return timezone.localtime(_at(hour, minute)).isoformat()


def _hidden(page, name):
    return re.search(rf'name="{name}" value="([^"]*)"', page)[1]


def test_button_says_and_opens_exactly_the_shown_time(house):
    _table(2, time(17), time(18))
    found = _ask(house, {"box": "wahl", "gaeste": "2"})
    page = found.content.decode()
    assert found["Cache-Control"] == "private, no-store" and "noindex" in found["X-Robots-Tag"]
    go = re.search(r'<a [^>]*href="([^"]*)"[^>]*data-ab-go>([^<]*)</a>', page)
    assert go[2] == "Mittwoch, 19:30 Uhr, 2 Gäste reservieren"
    assert "Unser Vorschlag: 19:30 Uhr." in page and "Ihr Tisch bis 22:00 Uhr." in page
    assert "<html" not in page and "slot=2027-01-13T19%3A30" in go[1]
    opened = _html(house, {"tag": "2027-01-13", "gaeste": "2", "slot": _iso(19, 30)})
    assert "Mittwoch, 19:30 Uhr, 2 Gäste</h1>" in opened
    assert _hidden(opened, "start") == _iso(19, 30) and _hidden(opened, "end") == _iso(22)
    assert "Unser Vorschlag" not in opened


def test_form_end_is_the_booked_end(house):
    small, big = _table(2, time(17), length=90), _table(4, time(17), length=180)
    _book(small, _at(17), 90)
    page = _html(house, {"tag": "2027-01-13", "gaeste": "2", "slot": _iso(17)})
    fields = {k: _hidden(page, k) for k in ("start", "end", "party_size", "form_token")}
    answer = _ask(house, post={**fields, "name": "Miriam", "email": "m@example.com"})
    assert answer.status_code == 302
    booked = Booking.objects.get(customer__name="Miriam")
    assert booked.resource == big and booked.end == _at(20)


def test_refusal_keeps_what_was_typed(house):
    table = _table(2, time(19))
    page = _html(house, {"tag": "2027-01-13", "gaeste": "2", "slot": _iso(19)})
    fields = {k: _hidden(page, k) for k in ("start", "end", "party_size", "form_token")}
    services.book(resource=table, start=_at(19), end=_at(21, 30), name="A", email="a@example.com")
    answer = _ask(house, post={**fields, "name": "Miriam", "note": "Ohne Sellerie"})
    page = answer.content.decode()
    assert "Ohne Sellerie" in page and "ab-card" in page


@pytest.mark.parametrize(
    "query",
    [
        {"box": "wahl", "tag": "kaputt", "gaeste": "-3", "slot": "<script>"},
        {"tag": "9999-99-99", "gaeste": "99999999999", "slot": "x" * 3000},
        {"box": "fremd"},
    ],
)
def test_garbage_in_the_address_is_harmless(house, query):
    _table(2, time(19))
    answer = _ask(house, query)
    assert answer.status_code == 200 and b"<script>&" not in answer.content
    assert b"slot=<script>" not in answer.content


def test_picker_has_its_own_limit(house, monkeypatch):
    _table(2, time(19))
    seen = []
    monkeypatch.setattr(public_views.ratelimit, "hit", lambda key, *a, **k: seen.append(key))
    _ask(house, {"box": "wahl"})
    _ask(house)
    assert seen == ["tisch_wahl", "tisch_slots"]


def test_request_is_called_request(house):
    _table(6, time(19))
    house.site_config["booking"] = {"tables": {"instant_max": 2, "online_max": 6}}
    page = _html(house, {"box": "wahl", "gaeste": "5"})
    assert "5 Gäste anfragen</a>" in page
    page = _html(house, {"gaeste": "5"})
    assert ">Tisch anfragen</button>" in page and "Sofort bestätigt." not in page


def test_home_is_cacheable_and_asks_for_tables_separately(house):
    _table(2, time(19))
    page = _html(house, view=shop.storefront_home)
    assert page.count("<h1") == 1 and 'data-ab-wahl="/termin/tisch/"' in page
    assert "19:00" not in page.split("</main>")[0]
    assert re.search(r'<form method="get" action="/termin/tisch/"', page)


def test_without_online_tables_the_owner_speaks(house):
    page = _html(house, view=shop.storefront_home)
    assert "data-ab-wahl=" not in page and "ab-title" in page


def test_today_and_the_suggestion_are_said(house):
    """Ревью a11y: имя ссылки содержит видимое «Heute», предложение не звучит как выбор."""
    _table(2, time(17), time(18))
    page = _html(house, {"box": "wahl", "gaeste": "2"})
    assert '<span class="sr-only">Heute, Mittwoch, 13. Januar' in page
    said = re.search(r"data-ab-status>([^<]*)<", page)[1]
    assert "Unser Vorschlag: 19:30 Uhr." in said


def test_picker_belongs_to_this_layout_only(house):
    """Старая главная из кэша при другом дизайне: не целая страница внутрь карточки, а отказ."""
    _table(2, time(19))
    with pytest.raises(Http404):
        _ask(house, {"box": "wahl", "embed": "1"})
    sitetemplates.apply_bundle(house, "speisekarte")
    house.refresh_from_db()
    with pytest.raises(Http404):
        _ask(house, {"box": "wahl"})


def test_the_page_tells_what_to_remember(house):
    _table(2, time(17), time(18))
    _table(4, time(17), time(18))
    asked = {"tag": "2027-01-13", "gaeste": "4", "slot": _iso(19, 30)}
    note = re.search(r"<i hidden data-ab-merk([^>]*)>", _html(house, asked))[1]
    assert f'data-at="{_iso(19, 30)}"' in note and "4 Personen" in note and "gaeste=4" in note
    # предложение — не выбор; занятое время стирает запись
    assert "<i hidden data-ab-merk" not in _html(house, {"gaeste": "2"})
    lost = re.search(r"<i hidden data-ab-merk([^>]*)>", _html(house, {**asked, "slot": "weg"}))[1]
    assert "data-at" not in lost
    home = _html(house, view=shop.storefront_home)
    assert "sf-abend" in home


def test_without_a_rule_the_button_promises_a_request(house):
    """Правила столов нет — бронь ждёт хозяина (`table_rules`): «anfragen», не «reservieren»."""
    _table(2, time(19))
    config = {**house.site_config}
    config.pop("booking", None)
    type(house).objects.filter(pk=house.pk).update(site_config=config)
    house.refresh_from_db()
    assert "2 Gäste anfragen" in _html(house, {"box": "wahl", "gaeste": "2"})
    page = _html(house, {"tag": "2027-01-13", "gaeste": "2", "slot": _iso(19)})
    assert "Tisch anfragen" in page and "bestätigen wir persönlich" in page


def test_refusal_is_never_an_empty_page(house):
    """Лимит просмотров исчерпан — ответ на отправку всё равно показывает причину и набранное."""
    _table(2, time(19))
    sent = {"start": _iso(19), "end": _iso(21, 30), "party_size": "2"}
    with mock.patch.object(
        public_views.ratelimit, "hit", side_effect=lambda scope, *a, **kw: scope == "tisch_slots"
    ):
        answer = _ask(house, post={**sent, "name": "Mir", "email": "kaputt", "note": "Nuss"})
    assert "Nuss" in answer.content.decode()

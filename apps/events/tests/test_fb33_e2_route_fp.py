"""FB-33 стопка 20 E2: форма тура сверяет свой маршрут; ветки «нет `details_base`» больше нет.

- S14-E4-route-fp: маршрут тура (`itinerary`) форма пишет со своим отпечатком `itinerary_base`
  (`apps/events/landing.py::route_fingerprint`) — под ТОЙ ЖЕ блокировкой строки, что и `details_base`,
  и одной записью формы (`apps/events/views.py::_save_form_fresh`). Чужая правка маршрута после
  открытия формы — отказ, как у `details`: ничего не пишется, маршрут — как набран, отпечаток свежий,
  повторный POST перезаписывает осознанно. Половина «разделы структуры» закрыта стопкой 18 (M6c4):
  форма структуру не пишет — здесь охранный замок.
- S14-E4-compat: выкат 2026-12-02 был — POST без `details_base` (или с маршрутом без
  `itinerary_base`) больше не проходит без проверки: отказ с набранным.
"""

import html
import re

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.events import views
from apps.events.models import Event, Tour
from apps.events.tests.test_fb33_e4_details_base import CONFLICT
from apps.events.tests.test_tours import _cab

M6_LEGACY_OBJECTS = True  # FB-33 M6 §4.1: объекты тестов — «не тронуто» (шов, стопка 20)

pytestmark = pytest.mark.django_db

OLD_ROUTE = [{"day": 1, "title": "Alt Etappe"}]
FOREIGN_ROUTE = [{"day": 1, "title": "Fremde Etappe"}]


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _tour(**kw):
    return Tour.objects.create(
        title="Manali – Leh",
        slug=f"manali-e2-{Tour.objects.count()}",
        itinerary=OLD_ROUTE,
        **kw,
    )


def _get(obj) -> str:
    resp = views.tour_edit(_cab(), pk=obj.pk)
    assert resp.status_code == 200
    return resp.content.decode()


def _hidden(page: str, name: str):
    m = re.search(rf'name="{name}" value="([^"]*)"', page)
    return html.unescape(m.group(1)) if m else None


def _data(obj, page: str, *, route=True, **extra) -> dict:
    data = {"title": obj.title, "sort_order": "0"}
    for name in ("details_base", "itinerary_base"):
        value = _hidden(page, name)
        if value is not None:
            data[name] = value
    if route:
        data.update(it_present="1", it_day_0="1", it_title_0="Meine Etappe")
    data.update(extra)
    return data


def _post(obj, data):
    return views.tour_edit(_cab(method="post", data=data), pk=obj.pk)


def _titles(obj) -> list:
    return [s.get("title") for s in Tour.objects.get(pk=obj.pk).itinerary]


# ───────────── S14-E4-route-fp ─────────────


@pytest.mark.xfail(strict=True, reason="E2: до правки")
def test_form_carries_route_base():
    """Форма тура несёт отпечаток маршрута рядом с `details_base`."""
    page = _get(_tour())
    assert _hidden(page, "itinerary_base"), "форма не несёт itinerary_base"


@pytest.mark.xfail(strict=True, reason="E2: до правки")
def test_foreign_route_refused():
    """Чужая правка маршрута после открытия формы — отказ: ничего не пишется, маршрут как набран."""
    obj = _tour()
    page = _get(obj)
    Tour.objects.filter(pk=obj.pk).update(itinerary=FOREIGN_ROUTE)
    resp = _post(obj, _data(obj, page, title="Neuer Titel"))
    assert resp.status_code == 200
    fresh = Tour.objects.get(pk=obj.pk)
    assert fresh.itinerary == FOREIGN_ROUTE
    assert fresh.title == "Manali – Leh"
    body = html.unescape(resp.content.decode())
    assert CONFLICT in body
    assert 'value="Meine Etappe"' in body


@pytest.mark.xfail(strict=True, reason="E2: до правки")
def test_repeat_after_refusal_overwrites():
    """Повторный POST со свежими отпечатками из страницы отказа перезаписывает осознанно."""
    obj = _tour()
    page = _get(obj)
    Tour.objects.filter(pk=obj.pk).update(itinerary=FOREIGN_ROUTE)
    first = _post(obj, _data(obj, page))
    assert first.status_code == 200
    refused = first.content.decode()
    resp = _post(obj, _data(obj, refused))
    assert resp.status_code == 302
    assert _titles(obj) == ["Meine Etappe"]


@pytest.mark.xfail(strict=True, reason="E2: до правки")
def test_route_written_by_form_save_under_lock():
    """Маршрут уходит той же записью формы под блокировкой: одна `UPDATE` строки тура."""
    obj = _tour()
    page = _get(obj)
    table = Tour._meta.db_table
    with CaptureQueriesContext(connection) as ctx:
        resp = _post(obj, _data(obj, page))
    assert resp.status_code == 302
    updates = [
        q["sql"]
        for q in ctx.captured_queries
        if q["sql"].startswith("UPDATE") and f'"{table}"' in q["sql"]
    ]
    assert len(updates) == 1, updates
    assert _titles(obj) == ["Meine Etappe"]


def test_foreign_details_only_route_ok_still_refused():
    """Свой отпечаток маршрута не ослабляет `details_base`: чужая правка `details` — отказ."""
    obj = _tour(details={"idea": "Alt"})
    page = _get(obj)
    Tour.objects.filter(pk=obj.pk).update(details={"idea": "Fremd"})
    resp = _post(obj, _data(obj, page))
    assert resp.status_code == 200
    assert _titles(obj) == ["Alt Etappe"]


def test_without_route_sentinel_route_kept():
    """Охранный: POST без `it_present` маршрут не трогает — чужой остаётся."""
    obj = _tour()
    page = _get(obj)
    Tour.objects.filter(pk=obj.pk).update(itinerary=FOREIGN_ROUTE)
    resp = _post(obj, _data(obj, page, route=False, title="Neu"))
    assert resp.status_code == 302
    fresh = Tour.objects.get(pk=obj.pk)
    assert fresh.itinerary == FOREIGN_ROUTE
    assert fresh.title == "Neu"


def test_foreign_structure_kept():
    """Охранный (половина «разделы», закрыта M6c4): своя структура, записанная в окне после
    открытия формы, формой не перетирается."""
    obj = _tour()
    page = _get(obj)
    own = {"hidden": ["faq"]}
    Tour.objects.filter(pk=obj.pk).update(page_override=own)
    resp = _post(obj, _data(obj, page))
    assert resp.status_code == 302
    assert Tour.objects.get(pk=obj.pk).page_override == own


# ───────────── S14-E4-compat ─────────────


@pytest.mark.parametrize("kind", ["event", "tour"])
@pytest.mark.xfail(strict=True, reason="E2: до правки")
def test_missing_details_base_refused(kind):
    """POST без `details_base` больше не проходит без проверки — отказ, ничего не пишется."""
    if kind == "event":
        obj = Event.objects.create(
            title="Konzert", starts_at="2030-01-01T10:00:00Z", details={"idea": "Alt"}
        )
        data = {
            "title": "Neu",
            "starts_at": "2030-01-01T10:00",
            "capacity": 0,
            "price_eur": "0",
        }
        resp = views.event_edit(_cab(method="post", data=data), pk=obj.pk)
        model = Event
    else:
        obj = _tour(details={"idea": "Alt"})
        page = _get(obj)
        data = _data(obj, page, title="Neu")
        data.pop("details_base")
        resp = _post(obj, data)
        model = Tour
    assert resp.status_code == 200
    assert model.objects.get(pk=obj.pk).title != "Neu"
    assert CONFLICT in html.unescape(resp.content.decode())


@pytest.mark.xfail(strict=True, reason="E2: до правки")
def test_missing_route_base_refused():
    """Маршрут в POST без `itinerary_base` — отказ (без ветки «поля нет — без проверки»)."""
    obj = _tour()
    page = _get(obj)
    data = _data(obj, page)
    data.pop("itinerary_base", None)
    resp = _post(obj, data)
    assert resp.status_code == 200
    assert _titles(obj) == ["Alt Etappe"]

"""FB-31 P5 R0: характеризация детальных страниц ДО разбивки разделов на строки схемы.

Товар, услуга, номер, событие, тур × раскладка (Standard · Tabs · Breit) × скрытые разделы ×
свои блоки страницы × порядок разделов события. План — `docs/fb31-p5-detail-plan-2026-11-16.md`.

Обновить (осознанно): FB31P5_GOLDEN=update uv run pytest <этот файл>
"""

import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory
from django.utils import timezone

from apps.promotions.tests import test_fb31p3_promo_golden as _p3
from apps.tenants.tests.factories import TenantFactory

M6_LEGACY_OBJECTS = True  # FB-33 M6 §4.1: объекты тестов — «не тронуто» (шов, стопка 20)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("m6_golden_mode")]
#: FB-33 M6b1b (Р3-A7, §12.1): сторож идёт и в режиме «born» — тот же эталон
M6_BORN_GOLDEN = True
GOLDEN = Path(__file__).parent / "golden_fb31p5"
UPDATE = os.environ.get("FB31P5_GOLDEN") == "update"
DETAILS = {
    "idea": "Musik unter freiem Himmel.",
    "for_whom": ["Familien", "Paare"],
    "includes": [{"title": "Getränk", "text": "ein Glas"}],
    "bring": ["Gute Laune", "Decke"],
    "faq": [{"q": "Parkplatz?", "a": "Ja."}],
}
TEXT = {
    "key": "text",
    "id": "t-det",
    "data": {"title": "Gut zu wissen", "body": "Abholung ab 8 Uhr"},
}


#: «сегодня» эталонов: календарь номера и сводки «по времени» зависят от даты (урок CI
#: 2026-11-17 — снимки сняты 16-го, на следующий день прошедший день стал серым)
FROZEN_NOW = datetime(2026, 11, 16, 10, 0, tzinfo=UTC)


def ticking_clock(start):
    """«Сейчас» от `start`, но идущее (порядок по времени создания сохраняется)."""
    real = timezone.now
    began = real()
    return lambda: start + (real() - began)


@pytest.fixture
def frozen_now(monkeypatch):
    monkeypatch.setattr(timezone, "now", ticking_clock(FROZEN_NOW))
    return FROZEN_NOW


@pytest.fixture(autouse=True)
def _urlconf(settings, frozen_now):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _normalize(html: str) -> str:
    """Область страницы от <main> до подвала: свои блоки деталей стоят и ниже <main>."""
    start, end = html.find("<main"), html.find("<footer")
    if start != -1 and end != -1:
        html = html[start:end]
    for rx, sub in (
        (_p3._CSRF, r"\1X"),
        (_p3._NONCE, r"\1X"),
        (_p3._UUID, "UUID"),
        (_p3._HEX32, "HEX"),
        (_p3._ISO, "ISO"),
        (_p3._DAY, "DAY"),
        (_p3._DATE, "DATE"),
        (_p3._TIME, "TIME"),
        (_p3._EPOCH, "EPOCH"),
        (_p3._PK, r"\1N"),
    ):
        html = rx.sub(sub, html)
    return "\n".join(line.rstrip() for line in html.splitlines() if line.strip()) + "\n"


def _check(name, html):
    path = GOLDEN / f"{name}.html"
    got = _normalize(html)
    from conftest import golden_rewrites, golden_text  # FB-33 M6b1b: режим «born»

    if UPDATE and not golden_rewrites():
        # пересъёмка — только в «legacy»; «born» сверяет с тем, что снято (если снято)
        if path.exists():
            assert golden_text(got) == golden_text(path.read_text()), path.name
        return
    if UPDATE or not path.exists():
        if not UPDATE:
            pytest.fail(f"нет снимка {path.name}: FB31P5_GOLDEN=update")
        GOLDEN.mkdir(exist_ok=True)
        path.write_text(got)
        return
    want = path.read_text()
    assert golden_text(got) == golden_text(want), f"детальная страница изменилась: {path.name}"


def _req(path, cfg):
    request = RequestFactory().get(path)
    request.META["REMOTE_ADDR"] = "10.1.2.3"
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = TenantFactory.build(
        name="Laden X", business_type="cafe", disabled_modules=[], site_config=cfg
    )
    return request


def _product(cfg):
    from apps.catalog.tests.factories import ProductFactory
    from apps.promotions import public_views

    p = ProductFactory(name={"de": "Bauernbrot"}, description={"de": "Sauerteig, 1 kg."})
    return public_views.product_detail(_req(f"/sortiment/{p.pk}/", cfg), pk=p.pk)


def _service(cfg):
    from apps.booking import public_views
    from apps.booking.models import Service

    s = Service.objects.create(
        name="Haarschnitt",
        description="Waschen, schneiden, föhnen.",
        duration_minutes=30,
        price_cents=4900,
        is_active=True,
    )
    return public_views.service_detail(_req("/leistung/", cfg), pk=s.pk)


def _stay(cfg):
    from apps.stays import public_views
    from apps.stays.models import StayUnit

    unit = StayUnit.objects.create(
        name="FeWo See", price_cents=9000, description="Blick auf den See."
    )
    return public_views.unterkunft_unit(_req(f"/unterkunft/{unit.pk}/", cfg), pk=unit.pk)


def _event(cfg):
    from apps.events import public_views
    from apps.events.models import Event

    ev = Event.objects.create(
        title="Konzert",
        description="Ein Abend mit Live-Musik.",
        starts_at=timezone.now() + timedelta(days=7),
        status=Event.STATUS_PUBLISHED,
        details=DETAILS,
    )
    return public_views.veranstaltung_detail(_req(f"/veranstaltung/{ev.pk}/", cfg), pk=ev.pk)


def _tour(cfg):
    from apps.events import public_views
    from apps.events.models import Event, Tour

    tour = Tour.objects.create(
        title="Manali – Leh",
        slug=f"manali-{uuid.uuid4().hex[:6]}",
        is_published=True,
        details=DETAILS,
    )
    Event.objects.create(
        title="Juni-Tour",
        tour=tour,
        starts_at=timezone.now() + timedelta(days=30),
        status=Event.STATUS_PUBLISHED,
    )
    return public_views.tour_detail(_req(f"/touren/{tour.slug}/", cfg), slug=tour.slug)


RENDER = {
    "product": (_product, "product_detail", "catalog"),
    "service": (_service, "service_detail", "booking"),
    "stay": (_stay, "stay_detail", "stays"),
    "event": (_event, "event_detail", "events"),
    "tour": (_tour, "event_detail", "events"),
}
HIDE = {
    "product": ["description"],
    "service": ["description"],
    "stay": ["description"],
    "event": ["includes"],
    "tour": ["bring"],
}


def _cfg(kind, layout="", hide=False, blocks=False, order=None):
    key = RENDER[kind][1]
    detail = {}
    if layout:
        detail["layout"] = layout
    if hide:
        detail["hidden"] = HIDE[kind]
    if order:
        detail["order"] = order
    cfg = {key: detail} if detail else {}
    if blocks:
        host = "event_detail" if kind == "tour" else key
        cfg["page_blocks"] = {host: [TEXT]}
    return cfg


def _html(kind, **kw):
    render = RENDER[kind][0]
    return render(_cfg(kind, **kw)).content.decode()


@pytest.mark.parametrize("blocks", [False, True], ids=["plain", "blocks"])
@pytest.mark.parametrize("hide", [False, True], ids=["all", "hidden"])
@pytest.mark.parametrize("layout", ["", "tabs", "breit"])
@pytest.mark.parametrize("kind", sorted(RENDER))
def test_detail_page_looks_as_before(kind, layout, hide, blocks):
    name = f"{kind}-{layout or 'standard'}-{'hidden' if hide else 'all'}-{'blocks' if blocks else 'plain'}"
    _check(name, _html(kind, layout=layout, hide=hide, blocks=blocks))


@pytest.mark.parametrize("kind", ["event", "tour"])
def test_event_section_order_looks_as_before(kind):
    order = ["bring", "includes", "for_whom", "idea"]
    _check(f"{kind}-ordered", _html(kind, order=order))


def test_cart_upsell_switch_looks_as_before():
    from apps.orders import public_views

    for flag in (True, False):
        req = _req("/warenkorb/", {"cart_show_upsell": flag})
        html = public_views.cart_view(req).content.decode()
        _check(f"cart-upsell-{'on' if flag else 'off'}", html)


# ── R9: тур — с раскладкой страницы событий ──


def test_tour_follows_the_event_page_layout_and_its_own_choice_wins():
    from apps.events.models import Tour

    html = _html("tour", layout="tabs")
    assert 'data-detail-layout="tabs"' in html and "data-pd-tabs" in html
    tour = Tour.objects.get()
    tour.page_override = {"layout": "standard"}
    tour.save(update_fields=["page_override"])
    from apps.events import public_views

    cfg = _cfg("tour", layout="tabs")
    html = public_views.tour_detail(_req("/touren/x/", cfg), slug=tour.slug).content.decode()
    assert "data-detail-layout" not in html and "data-pd-tabs" not in html, "«nur hier» главнее"


def test_tour_tabs_keep_own_blocks_under_the_tabs():
    html = _html("tour", layout="tabs", blocks=True)
    assert html.index("data-pd-tabs") < html.index("Gut zu wissen")

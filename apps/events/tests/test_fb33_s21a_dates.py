"""FB-33 стопка 21, срез 21a — раздел «Weitere Termine» детали события (P2-4).

План — `docs/fb33-stack21-plan-2026-12-07.md` §5 (21a), §7 (замки 21a), §10 п.2–4, §12 Л1–Л8.
Замки: вид раздела читается из `event_detail.dates_view` (три ветки рендера); «noch N Plätze»
при N ≤ порог (янтарный) и серым выше; 0 — «ausgebucht» (+ «Warteliste»); безлимит — без
надписи; число запросов на 12 дат не растёт с датами; прошедшие — отдельным запросом, свёрнуты
внизу, без «noch N» и кнопок; будущие 12 прошедшими не режутся; шапка события не меняется;
календарь — таблица с `<th scope>`, день — ссылка, `aria-current`, без JS, месяц и день — по
Europe/Berlin; тур не изменился; имя `data-event-date-tile` не переиспользовано.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.events import listing, public_views
from apps.events.models import Event, Ticket
from apps.promotions.models import Customer
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

#: замки первого коммита: поведения ещё нет (снимается кодом среза)
RED = pytest.mark.xfail(strict=True, reason="FB-33 стопка 21, 21a: код среза следом")

#: число запросов страницы на 12 дат серии не должно расти с датами (замок Л4)
QUERIES_PER_12_DATES = 6


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _detail(event, site_config=None, tenant=None):
    request = RequestFactory().get(f"/veranstaltung/{event.pk}/")
    SessionMiddleware(lambda r: None).process_request(request)
    request.user = type("U", (), {"is_authenticated": False})()
    request.tenant = tenant or TenantFactory(enabled_modules=["events"])
    request.tenant.site_config = site_config or {}
    return public_views.veranstaltung_detail(request, pk=event.pk).content.decode()


def _event(days=10, **kw):
    kw.setdefault("title", f"Kurs {uuid.uuid4().hex[:6]}")
    kw.setdefault("starts_at", timezone.now() + timedelta(days=days))
    kw.setdefault("status", Event.STATUS_PUBLISHED)
    kw.setdefault("capacity", 20)
    kw.setdefault("price_cents", 2400)
    return Event.objects.create(**kw)


def _series(count=4, **kw):
    sid = uuid.uuid4()
    head = _event(days=5, series_id=sid, **kw)
    return head, [_event(days=5 + 7 * i, series_id=sid, **kw) for i in range(1, count)]


def _sell(event, quantity):
    customer, _created = Customer.objects.get_or_create(email="gast@example.com")
    Ticket.objects.create(
        event=event,
        customer=customer,
        reference_code=f"E-{uuid.uuid4().hex[:8].upper()}",
        quantity=quantity,
        status=Ticket.STATUS_CONFIRMED,
    )


def _dates_block(html):
    """Только раздел «Weitere Termine» (от тега секции до её конца)."""
    if "data-dates-view=" not in html:
        return ""
    start = html.index("data-dates-view=")
    return html[start : html.index("</section>", start)]


# ───────────── вид хранится и читается ─────────────


def test_dates_view_is_read_from_event_detail():
    assert listing.dates_view({}) == ""
    assert listing.dates_view({"event_detail": {"dates_view": "kalender"}}) == "kalender"
    assert listing.dates_view({"event_detail": {"dates_view": "kacheln"}}) == "kacheln"
    assert listing.dates_view({"event_detail": {"dates_view": "junk"}}) == ""


@pytest.mark.parametrize("view", ["", "kacheln", "kalender"])
def test_three_render_branches(view):
    head, _rest = _series()
    cfg = {"event_detail": {"dates_view": view}} if view else {}
    block = _dates_block(_detail(head, cfg))
    assert f'data-dates-view="{view or "zeilen"}"' in block


def test_event_date_tile_name_is_not_reused():
    """Л8: имя `data-event-date-tile` — шапки события (19 эталонов), раздел его не берёт."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[3] / "templates" / "storefront"
    text = (root / "_event_dates.html").read_text(encoding="utf-8")
    assert "data-event-date-tile" not in text


# ───────────── «noch N Plätze» ─────────────


def test_low_seats_are_amber_and_many_are_gray():
    sid = uuid.uuid4()
    head = _event(days=3, series_id=sid)
    few = _event(days=10, series_id=sid, capacity=10)
    many = _event(days=17, series_id=sid, capacity=30)
    _sell(few, 7)  # 3 места — янтарный
    block = _dates_block(_detail(head))
    # ревью 21a: ≥ 4,5:1 и на подложках Look'ов (#f6efe1, #f4f1ea)
    assert re.search(r"text-amber-800[^>]*>\s*noch 3 Plätze", block)
    assert re.search(r"text-gray-600[^>]*>\s*noch 30 Plätze", block)
    assert many.pk  # 30 мест, ничего не продано — серый


def test_threshold_is_five_inclusive():
    sid = uuid.uuid4()
    head = _event(days=3, series_id=sid)
    five = _event(days=10, series_id=sid, capacity=10)
    six = _event(days=17, series_id=sid, capacity=10)
    _sell(five, 5)
    _sell(six, 4)
    block = _dates_block(_detail(head))
    assert re.search(r"text-amber-800[^>]*>\s*noch 5 Plätze", block)
    assert re.search(r"text-gray-600[^>]*>\s*noch 6 Plätze", block)


def test_one_seat_is_singular():
    sid = uuid.uuid4()
    head = _event(days=3, series_id=sid)
    one = _event(days=10, series_id=sid, capacity=4)
    _sell(one, 3)
    assert "noch 1 Platz<" in _dates_block(_detail(head))


def test_sold_out_says_ausgebucht_with_waitlist_and_no_count():
    sid = uuid.uuid4()
    head = _event(days=3, series_id=sid)
    full = _event(days=10, series_id=sid, capacity=2)
    _sell(full, 2)
    block = _dates_block(_detail(head))
    assert "ausgebucht" in block and "Warteliste" in block
    assert "noch 0" not in block and "0 frei" not in block


def test_unlimited_capacity_shows_no_count():
    sid = uuid.uuid4()
    head = _event(days=3, series_id=sid)
    _event(days=10, series_id=sid, capacity=0)
    block = _dates_block(_detail(head))
    assert "noch " not in block and "ausgebucht" not in block


# ───────────── число запросов (Л4) ─────────────


def test_query_count_does_not_grow_with_dates():
    head, _rest = _series(count=2)
    with CaptureQueriesContext(connection) as small:
        _detail(head)
    big_head, _big_rest = _series(count=12)
    with CaptureQueriesContext(connection) as big:
        _detail(big_head)
    assert len(big) <= len(small) + 1  # лишь счётчик «Alle Termine», не по запросу на дату
    with CaptureQueriesContext(connection) as seats:
        listing.event_dates(big_head, "")
    assert len(seats) <= QUERIES_PER_12_DATES


# ───────────── прошедшие (Л2) ─────────────


def test_past_dates_are_collapsed_without_count_or_buttons():
    sid = uuid.uuid4()
    head = _event(days=3, series_id=sid)
    for d in (-20, -10):
        _event(days=d, series_id=sid)
    block = _dates_block(_detail(head))
    m = re.search(r"<details[^>]*data-dates-past[^>]*>(.*?)</details>", block, re.S)
    assert m, "прошедшие — в свёрнутом <details>"
    assert "open" not in re.match(r"<details[^>]*>", m.group(0)).group(0).split()
    assert "Vergangene Termine (2)" in m.group(0)
    assert "noch " not in m.group(0) and "Tickets" not in m.group(0)


def test_past_cap_does_not_cut_future_dates():
    sid = uuid.uuid4()
    head = _event(days=3, series_id=sid)
    for d in range(1, 16):
        _event(days=-d, series_id=sid)  # 15 прошедших — потолок 12
    future = [_event(days=10 + 7 * i, series_id=sid) for i in range(12)]
    data = listing.event_dates(head, "")
    assert len(data["rows"]) == 12
    assert [r["event"].pk for r in data["rows"]] == [e.pk for e in future]
    assert len(data["past"]) == listing.DATES_PAST_LIMIT == 12


def test_all_dates_link_only_with_natural_target():
    head, _rest = _series(count=4)
    assert "Alle Termine" not in _dates_block(_detail(head))
    sid = uuid.uuid4()
    big = _event(days=3, series_id=sid)
    for i in range(1, 15):
        _event(days=3 + 7 * i, series_id=sid)
    block = _dates_block(_detail(big))
    assert "Alle Termine (14)" in block
    assert "/veranstaltung/kalender/" in block


# ───────────── шапка события не меняется (Л7) ─────────────


def _head(html):
    return html[: html.index('id="buchen"')]


def test_event_head_does_not_depend_on_the_dates_view():
    head, _rest = _series()
    tenant = TenantFactory(enabled_modules=["events"])
    plain = _head(_detail(head, tenant=tenant))
    for view in ("kacheln", "kalender"):
        assert _head(_detail(head, {"event_detail": {"dates_view": view}}, tenant)) == plain


# ───────────── календарь: a11y, без JS, Europe/Berlin ─────────────


def _calendar(html):
    block = _dates_block(html)
    return block[: block.index("data-dates-past")] if "data-dates-past" in block else block


def test_calendar_is_a_table_with_header_scope_links_and_aria_current():
    # разброс дат в списке — 35 дней: граница месяца внутри при любом дне запуска, стрелки есть
    head, _rest = _series(count=7)
    html = _calendar(_detail(head, {"event_detail": {"dates_view": "kalender"}}))
    assert "<table" in html and html.count('<th scope="col"') >= 7
    assert re.search(r'<a [^>]*href="#termine-d-\d{4}-\d{2}-\d{2}"', html)
    assert "Vorheriger Monat" in html and "Nächster Monat" in html
    assert "<script" not in html and "onclick" not in html


def test_calendar_month_and_day_follow_berlin_not_utc():
    sid = uuid.uuid4()
    head = _event(days=3, series_id=sid)
    # последний день месяца, 23:30 UTC: в Берлине (UTC+1/+2) это уже первое число следующего
    base = (timezone.now() + timedelta(days=40)).date()
    last = (base.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    nxt = last + timedelta(days=1)
    late = datetime(last.year, last.month, last.day, 23, 30, tzinfo=UTC)
    _event(series_id=sid, starts_at=late)
    html = _detail(head, {"event_detail": {"dates_view": "kalender"}})
    assert f'id="termine-d-{nxt.isoformat()}"' in html
    assert f'id="termine-d-{last.isoformat()}"' not in html


def test_day_panel_counts_times_with_plural():
    sid = uuid.uuid4()
    head = _event(days=3, series_id=sid)
    day = timezone.localtime(timezone.now() + timedelta(days=20)).replace(hour=19, minute=0)
    _event(series_id=sid, starts_at=day)
    _event(series_id=sid, starts_at=day.replace(hour=21, minute=30))
    html = _detail(head, {"event_detail": {"dates_view": "kalender"}})
    assert "2 Uhrzeiten" in html


# ───────────── тур не изменился (Л3) ─────────────


def test_tour_detail_has_no_dates_view_markup():
    from pathlib import Path

    root = Path(__file__).resolve().parents[3] / "templates" / "storefront"
    tour = (root / "tour_detail.html").read_text(encoding="utf-8")
    assert "data-dates-view" not in tour and "_event_dates.html" not in tour


# ───────────── ревью 21a (HIGH + MEDIUM) ─────────────

_TPL = Path(__file__).resolve().parents[3] / "templates" / "storefront"


def test_waitlist_cta_has_aa_contrast():
    """HIGH: белый на `bg-amber-600` — 3,19:1; `bg-amber-700` — 5:1."""
    sid = uuid.uuid4()
    head = _event(days=3, series_id=sid)
    full = _event(days=10, series_id=sid, capacity=2)
    _sell(full, 2)
    block = _dates_block(_detail(head))
    assert "Warteliste" in block
    assert "bg-amber-600" not in block
    assert re.search(r'class="[^"]*bg-amber-700 [^"]*hover:bg-amber-800[^"]*">Warteliste', block)


def _tier_event(sid, **kw):
    return _event(days=10, series_id=sid, capacity=0, **kw)


def test_sold_out_follows_event_is_sold_out_for_tiers():
    """MEDIUM: дата решает «распродано» как страница события (`is_sold_out`): тир с лимитом
    распродан при capacity события 0 → «ausgebucht»/«Warteliste»."""
    sid = uuid.uuid4()
    head = _event(days=3, series_id=sid)
    tiered = _tier_event(sid, tiers=[{"label": "Std", "price_cents": 2400, "capacity": 2}])
    customer, _created = Customer.objects.get_or_create(email="gast@example.com")
    Ticket.objects.create(
        event=tiered,
        customer=customer,
        reference_code=f"E-{uuid.uuid4().hex[:8].upper()}",
        quantity=2,
        tier_label="Std",
        status=Ticket.STATUS_CONFIRMED,
    )
    assert tiered.is_sold_out
    block = _dates_block(_detail(head))
    assert "ausgebucht" in block and "Warteliste" in block and "Tickets<" not in block


def test_sold_out_when_all_tiers_closed():
    sid = uuid.uuid4()
    head = _event(days=3, series_id=sid)
    _tier_event(sid, tiers=[{"label": "Early", "price_cents": 1900, "until": "2020-01-01"}])
    row = listing.event_dates(head, "")["rows"][0]
    assert row["sold_out"] is True


def test_dates_text_is_not_light_gray():
    """MEDIUM: серый текст раздела ≥ 4,5:1 на тёплых подложках — не `gray-400`/`gray-500`."""
    for name in ("_event_dates.html", "_event_dates_seats.html"):
        text = (_TPL / name).read_text(encoding="utf-8")
        assert "text-gray-400" not in text and "text-gray-500" not in text, name


def _rows_on(*days):
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Europe/Berlin")
    return [{"local": datetime(d.year, d.month, d.day, 19, 0, tzinfo=tz)} for d in days]


def _current(months):
    return [c["iso"] for m in months for w in m["weeks"] for c in w if c and c["current"]]


def test_aria_current_is_today_in_berlin_not_first_date():
    from datetime import date

    rows = _rows_on(date(2027, 3, 10), date(2027, 3, 24), date(2027, 4, 7))
    assert _current(listing.calendar_months(rows, today=date(2027, 3, 4))) == ["2027-03-04"]
    assert _current(listing.calendar_months(rows, today=date(2027, 3, 10))) == ["2027-03-10"]
    assert _current(listing.calendar_months(rows, today=date(2027, 2, 27))) == []


def test_aria_current_render_by_value():
    from zoneinfo import ZoneInfo

    berlin = ZoneInfo("Europe/Berlin")
    sid = uuid.uuid4()
    head = _event(days=3, series_id=sid)
    _event(days=45, series_id=sid)  # месяц без сегодняшнего дня
    html = _calendar(_detail(head, {"event_detail": {"dates_view": "kalender"}}))
    assert 'aria-current="date"' not in html
    today = timezone.localtime(timezone.now(), berlin)
    late = today.replace(hour=23, minute=59, second=0, microsecond=0)
    if late <= timezone.now():
        pytest.skip("последняя минута суток по Берлину")
    _event(series_id=sid, starts_at=late)
    html = _calendar(_detail(head, {"event_detail": {"dates_view": "kalender"}}))
    tags = re.findall(r'<[a-z]+ [^>]*aria-current="date"[^>]*>', html)
    assert len(tags) == 1 and f'href="#termine-d-{today.date().isoformat()}"' in tags[0]


def test_calendar_anchor_targets_have_scroll_margin():
    head, _rest = _series()
    html = _calendar(_detail(head, {"event_detail": {"dates_view": "kalender"}}))
    tags = re.findall(r'<[a-z]+ [^>]*id="termine-[^>]*>', html)
    assert tags and all("scroll-mt-24" in t for t in tags)


def test_calendar_day_link_name_has_month_and_times():
    head, rest = _series()
    html = _calendar(_detail(head, {"event_detail": {"dates_view": "kalender"}}))
    from zoneinfo import ZoneInfo

    first = timezone.localtime(rest[0].starts_at, ZoneInfo("Europe/Berlin"))
    m = re.search(
        rf'<a [^>]*href="#termine-d-{first.date().isoformat()}"[^>]*>(.*?)</a>', html, re.S
    )
    assert m
    name = m.group(1)
    assert name.lstrip().startswith(str(first.day))  # видимое число — первым (SC 2.5.3)
    assert re.search(r'<span class="sr-only">[^<]*\d{4}', name)
    assert "1 Uhrzeit" in name


def test_past_summary_keeps_a_visible_marker():
    sid = uuid.uuid4()
    head = _event(days=3, series_id=sid)
    _event(days=-10, series_id=sid)
    block = _dates_block(_detail(head))
    m = re.search(r"<summary[^>]*>(.*?)</summary>", block, re.S)
    assert m and re.search(r'<span aria-hidden="true"[^>]*data-dates-past-chevron', m.group(1))

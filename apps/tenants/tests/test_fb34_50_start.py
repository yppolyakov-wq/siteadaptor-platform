"""FB-34.50.3: главная и меню устройства «Preisliste».

Главная лежит в кэше — свободного времени в ней нет; пустых блоков нет; чужие сайты не меняются."""

import re
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import pytest
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection
from django.http import Http404
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone, translation

from apps.booking import public_views as booking_views
from apps.booking import salon_start
from apps.booking.tests.test_e44b_variants_s2 import _variant
from apps.booking.tests.test_services import _resource, _rule, _service
from apps.collections.models import Collection
from apps.loyalty.models import LoyaltyProgram
from apps.promotions import public_views
from apps.tenants import sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db
KEY = "salon_preise"


@pytest.fixture(autouse=True)
def _env(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    with translation.override("de"):
        yield


@pytest.fixture
def salon():
    tenant = TenantFactory(business_type="friseur", address="Kirchstraße 12\n42653 Solingen")
    assert sitetemplates.apply_bundle(tenant, KEY)
    tenant.refresh_from_db()
    return tenant


def _request(tenant, path="/", params=None):
    request = RequestFactory().get(path, params or {})
    SessionMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=False)
    request.tenant = tenant
    return request


def _home(tenant, params=None):
    return public_views.storefront_home(_request(tenant, "/", params)).content.decode()


def _set(tenant, **config):
    tenant.site_config = {**tenant.site_config, **config}
    tenant.save(update_fields=["site_config"])


def _col(name, *services, order=0):
    c = Collection.objects.create(name=name, slug=name.lower(), sort_order=order)
    for s in services:
        s.collections.add(c)


def _week(resource):
    for n in range(1, 8):
        _rule(resource, timezone.localdate() + timedelta(days=n))


def _part(html, name):
    """Содержимое куска `data-sp-part` — по разметке, как его берёт браузер."""
    start = re.search(rf'<div[^>]*data-sp-part="{name}"[^>]*>', html)
    if not start:
        return ""
    depth, at = 1, start.end()
    for tag in re.finditer(r"<(/?)div\b", html[at:]):
        depth += -1 if tag.group(1) else 1
        if not depth:
            return " ".join(html[at : at + tag.start()].split())
    raise AssertionError(name)


def test_first_screen_is_the_price_list(salon):
    cuts = [_service(name=f"Schnitt{i}") for i in range(7)]
    dyes = [_service(name=f"Farbe{i}") for i in range(5)]
    _col("Schneiden", *cuts, order=1)
    _col("Farbe", *dyes, order=2)
    _set(salon, hero_title="Erst der Preis")
    html = _home(salon)
    assert "sp-home" in html and "Erst der Preis" in html
    assert "Alle 12 Leistungen mit Preis" in html
    rows = _part(html, "zeilen")
    assert rows.count(' id="l-') == salon_start.START_ROWS
    more = _part(html, "bereiche")
    assert more.count(' id="l-') == salon_start.MORE_ROWS and "Schnitt" not in more
    # одна услуга — одно место: якорей-двойников нет
    ids = re.findall(r'\bid="(l-[^"]+)"', html)
    assert len(ids) == len(set(ids))


def test_cached_home_never_shows_a_time(salon):
    _week(_resource())
    cut = _service(name="Schnitt")
    html = _home(salon)
    assert "Wann passt es?" not in html and not re.search(r"[?&;]slot=", html)
    # с выбранной услугой адрес уже не общий — кэш страниц такой запрос обходит
    html = _home(salon, {"leistung": str(cut.pk)})
    assert "Wann passt es?" in html and "sp-home-bar" in html
    assert re.search(r'href="\?[^"]*slot=', html)


def test_piece_equals_the_page(salon):
    _week(_resource())
    cut = _service(name="Schnitt")
    _col("Schneiden", cut)
    _col("Farbe", _service(name="Farbe"), order=2)
    params = {"leistung": str(cut.pk)}
    page = _home(salon, params)
    piece = booking_views.termin_index(
        _request(salon, "/termin/", {**params, "box": "1", "start": "1"})
    ).content.decode()
    for name in ("zeilen", "besuch", "leiste", "bereiche"):
        assert (
            " ".join(_part(piece, name).split())[:900] == " ".join(_part(page, name).split())[:900]
        )
        assert f'data-sp-part="{name}"' in piece
    assert "start=" not in piece and "box=" not in piece


def test_owner_choice_and_other_designs_win(salon):
    _service(name="Schnitt")
    sections = [
        {**s, "style": "list"} if s["key"] == "team" else s for s in salon.site_config["sections"]
    ]
    _set(salon, sections=sections, team=[{"name": "Mara"}])
    assert "sp-people" not in _home(salon)
    _set(salon, hero_style="accent")
    html = _home(salon)
    # баннер владельца — его; прайс тогда начинается с первого раздела
    assert "sp-home" not in html and "Schnitt" in _part(html, "bereiche")
    _set(salon, design={})
    assert "sp-" not in re.sub(r"<style.*?</style>", "", _home(salon), flags=re.S)


def test_no_services_no_empty_boxes(salon):
    html = _home(salon)
    assert "sp-visit" not in html and "sp-people" not in html and "sp-cards" not in html
    assert "data-hero-split" in html  # обычный первый экран


def test_team_shows_only_people_one_can_book(salon):
    mara = _resource(type="staff")
    _week(mara)
    _service(name="Schnitt")
    team = [{"name": "Mara", "role": "Schnitt", "resource": str(mara.pk)}, {"name": "Olaf"}]
    _set(salon, team=team)
    html = _home(salon)
    people = re.search(r'<div data-frei="team">.*?</ul>', html, re.S).group(0)
    assert "Mara" in people and "Olaf" not in people and "Zeiten" in people
    assert "tag=" not in people  # время приходит отдельно
    # никто не связан — обычный блок команды
    _set(salon, team=[{"name": "Mara"}, {"name": "Olaf"}])
    html = _home(salon)
    assert "sp-people" not in html and "Olaf" in html


def test_free_people_come_uncached_and_sorted(salon):
    late, soon = _resource(type="staff"), _resource(type="staff")
    _rule(late, timezone.localdate() + timedelta(days=3))
    _rule(soon, timezone.localdate() + timedelta(days=1))
    _service(name="Schnitt")
    team = [
        {"name": "Spaet", "resource": str(late.pk)},
        {"name": "Bald", "resource": str(soon.pk)},
    ]
    _set(salon, team=team)
    resp = booking_views.wer_frei(_request(salon, "/termin/frei/"))
    html = resp.content.decode()
    assert "no-store" in resp["Cache-Control"] and resp["X-Robots-Tag"] == "noindex"
    assert html.index("Bald") < html.index("Spaet")
    assert "morgen " in html and f"resource={soon.pk}" in html
    assert "Heute noch frei" not in html  # сегодня никто не свободен — блока нет
    today = [{"name": "Heute", "booking": {**_booking(soon), "free": timezone.now()}}]
    with mock.patch.object(salon_start, "people", return_value=today):
        html = booking_views.wer_frei(_request(salon, "/termin/frei/")).content.decode()
    assert "Heute noch frei" in html


def _booking(resource):
    service = _service(name="Kurz")
    return {"resource": resource, "services": [service], "more": 0, "free_service": service}


def test_free_people_is_limited(salon, monkeypatch):
    monkeypatch.setattr(booking_views.ratelimit, "hit", lambda *a, **k: True)
    assert booking_views.wer_frei(_request(salon, "/termin/frei/")).status_code == 429
    salon.disabled_modules = ["booking"]
    with mock.patch.object(booking_views, "_require_booking_active", side_effect=Http404):
        with pytest.raises(Http404):
            booking_views.wer_frei(_request(salon, "/termin/frei/"))


def test_stamps_and_vouchers_only_when_they_exist(salon):
    LoyaltyProgram.objects.create(
        label="Treuekarte", stamps_required=10, reward_label="Schnitt gratis", is_active=True
    )
    with mock.patch("apps.core.modules.is_module_active", return_value=True):
        html = _home(salon)
    assert "Nach 10 Stempeln: <span>Schnitt gratis</span>" in html
    assert "Gutschein ab" not in html  # онлайн-оплаты нет — сертификат не продать
    with mock.patch("apps.loyalty.public_views.gift_purchase_active", return_value=True):
        assert "Gutschein ab 10 €" in _home(salon)
    # адрес — всегда
    assert "Kirchstraße 12" in html and "So finden Sie uns" in html


def test_menu_shows_sections_with_lowest_prices(salon):
    cut = _service(name="Schnitt", price_cents=5200)
    _variant(cut, "Kurz", price=-1000)
    _variant(cut, "Lang", price=1000)
    ask = _service(name="Perücke", price_cents=0, primary_action="request")
    _col("Schneiden", cut, ask)
    found = salon_start.menu(salon)
    assert found["total"] == 2
    section = found["sections"][0]
    assert (section["count"], section["low"], section["low_from"]) == (2, 42, True)
    html = _menu(salon)
    text = " ".join(re.sub(r"<[^>]+>", " ", html).split())
    assert "Schnitt ab 42 €" in text and "2 Leistungen , ab 42 €" in text.replace(
        "2 Leistungen,", "2 Leistungen ,"
    )
    assert "Perücke 0 €" not in text


def _menu(tenant):
    from django.urls import reverse

    item = {"label": "Preise", "url": reverse("storefront-termin"), "children": []}
    request = _request(tenant)
    return render_to_string(
        "storefront/menu/_drawer.html",
        {"storefront_menu": [item], "storefront_layout": KEY, "request": request},
        request=request,
    )


def test_menu_of_other_designs_is_untouched(salon):
    _service(name="Schnitt")
    assert "sp-menu" in _menu(salon)
    _set(salon, design={})
    assert "sp-menu" not in _menu_plain(salon)


def _menu_plain(tenant):
    from django.urls import reverse

    request = _request(tenant)
    item = {"label": "Preise", "url": reverse("storefront-termin"), "children": []}
    return render_to_string(
        "storefront/menu/_drawer.html", {"storefront_menu": [item]}, request=request
    )


def test_home_queries_do_not_grow(salon):
    def fill(n, tag):
        for i in range(n):
            s = _service(name=f"{tag}{i}")
            _variant(s, "Lang", price=100)
            _col(f"{tag}c{i}", s)

    def count():
        with CaptureQueriesContext(connection) as seen:
            _home(salon)
        return len(seen)

    fill(3, "a")
    _home(salon)
    few = count()
    fill(9, "b")
    assert count() == few


def test_plus_without_the_first_screen_leads_to_the_price_page(salon):
    """Ревью: при другом баннере «+» перезагружал главную, а «Ihr Besuch» там нет."""
    from django.urls import reverse

    cut = _service(name="Schnitt")
    _set(salon, hero_style="accent")
    tag = re.search(rf'<a [^>]*id="sp-a-{cut.pk}"[^>]*>', _home(salon)).group(0)
    assert f'href="{reverse("storefront-termin")}?' in tag and "data-sp-go" not in tag


def test_source_of_the_guest_survives_the_choice(salon):
    _week(_resource())
    cut = _service(name="Schnitt")
    html = _home(salon, {"leistung": str(cut.pk), "ch": "portal"})
    book = re.search(r'<a href="([^"]+)" class="sp-button"', html).group(1)
    assert "slot=" in book and "ch=portal" in book


def test_people_never_promise_a_request_service(salon):
    mara = _resource(type="staff")
    _week(mara)
    _service(name="Beratung", primary_action="request", duration_minutes=15)
    _set(salon, team=[{"name": "Mara", "role": "Schnitt", "resource": str(mara.pk)}])
    team = salon.site_config["team"]
    assert salon_start.people(team, salon) == []
    cut = _service(name="Schnitt")
    (row,) = salon_start.people(team, salon)
    assert row["booking"]["free_service"] == cut and row["booking"]["services"] == [cut]
    # роль без перевода помечена языком
    with translation.override("ru"):
        html = booking_views.wer_frei(_request(salon, "/termin/frei/")).content.decode()
    assert re.search(r'class="sp-muted" lang="de">Schnitt<', html)


def test_closed_till_shows_people_without_times(salon):
    mara = _resource(type="staff")
    _week(mara)
    _service(name="Schnitt")
    _set(salon, team=[{"name": "Mara", "resource": str(mara.pk)}])
    with mock.patch("apps.core.readiness.sell_allowed", return_value=False):
        html = booking_views.wer_frei(_request(salon, "/termin/frei/")).content.decode()
    assert "Mara" in html and "tag=" not in html


def test_menu_keeps_owner_children_and_is_drawn_once(salon):
    from django.urls import reverse

    from apps.tenants.templatetags import siteui

    _service(name="Schnitt")
    url = reverse("storefront-termin")
    ctx = {"storefront_layout": KEY, "request": _request(salon)}
    assert siteui.salon_menu(ctx, {"url": url, "children": [{"label": "Eigenes"}]}) is None
    assert siteui.salon_menu(ctx, {"url": url, "children": []})
    assert siteui.salon_menu(ctx, {"url": url, "children": []}) is None

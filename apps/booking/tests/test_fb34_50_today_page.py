"""FB-34.50.6: устройство «Heute frei» — главная, доска и сборка."""

import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory
from django.utils import timezone, translation

from apps.booking import public_views as booking_views
from apps.booking.models import Resource
from apps.booking.tests.test_services import _rule, _service
from apps.promotions import public_views
from apps.tenants import siteconfig, sitetemplates
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

KEY = "salon_heute"


@pytest.fixture(autouse=True)
def _env(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    with translation.override("de"):
        yield


@pytest.fixture
def salon():
    tenant = TenantFactory(business_type="friseur", contact_phone="0341 555 01 27")
    sitetemplates.apply_bundle(tenant, KEY)
    return Tenant.objects.get(pk=tenant.pk)


@pytest.fixture
def konrad():
    man = Resource.objects.create(name="Konrad", type="staff")
    _rule(man, timezone.localdate() + timedelta(days=1), "09:00", "12:00", 10)
    return man


def _get(view, tenant, path="/", query=""):
    request = RequestFactory().get(path + query)
    SessionMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=False)
    request.tenant = tenant
    return view(request)


def _home(tenant, query=""):
    return _get(public_views.storefront_home, tenant, "/", query).content.decode()


def _board(tenant, query=""):
    return _get(booking_views.heute_frei, tenant, "/termin/heute/", query)


def test_design_brings_its_layout_and_theme(salon):
    assert salon.site_config["design"] == {"look": KEY, "bundle": KEY, "layout": KEY}
    cfg = siteconfig.normalize(salon.site_config)
    assert cfg["font"] == "organic" and salon.primary_color == "#c23414"
    assert KEY in [b["key"] for b in sitetemplates.bundles_for("friseur")]
    assert KEY not in [b["key"] for b in sitetemplates.bundles_for("bakery")]


def test_home_from_the_cache_carries_no_times(salon, konrad):
    """Главная лежит в кэше: время в ней устарело бы. Без JS ведёт ссылка на свежую доску."""
    _service(name="Haarschnitt", price_cents=2900)
    html = _home(salon)
    assert html.count("<h1") == 1 and "data-heute-leer" in html
    assert 'href="?zeiten=1"' in html and "sh-time" not in re.sub(
        r"<script.*?</script>", "", html, flags=re.S
    )
    fresh = _home(salon, "?zeiten=1")
    assert 'class="sh-time"' in fresh and "data-heute-leer>" not in fresh


def test_board_leads_from_time_to_the_booking_page(salon, konrad):
    cut = _service(name="Haarschnitt", price_cents=2900)
    response = _board(salon)
    assert (
        response["Cache-Control"] == "private, no-store" and response["X-Robots-Tag"] == "noindex"
    )
    first = re.search(
        r'<a href="(\?[^"#]+)#sh-wahl" id="sh-t-0900"', response.content.decode()
    ).group(1)
    html = _board(salon, first.replace("&amp;", "&")).content.decode()
    assert "Um 09:00 Uhr bei Konrad. Was darf es sein?" in html and 'aria-current="true"' in html
    pick = re.search(rf'<a href="(\?[^"#]+)#sh-wahl" id="sh-s-{cut.pk}"', html).group(1)
    html = _board(salon, pick.replace("&amp;", "&")).content.decode()
    go = re.search(r'<a href="(/[^"]+)" class="sh-button"', html).group(1).replace("&amp;", "&")
    assert f"resource={konrad.pk}" in go and "29 €" in html
    # адрес ведёт на форму записи с этим временем, а не на пустой выбор
    path, query = go.split("?")
    page = _get(
        lambda r: booking_views.service_slots(r, cut.pk), salon, path, "?" + query
    ).content.decode()
    assert "09:00" in page and 'name="email"' in page


def test_nothing_free_leaves_the_phone(salon):
    _service(name="Haarschnitt")
    html = _board(salon).content.decode()
    assert "Online ist gerade nichts frei." in html and 'href="tel:0341 555 01 27"' in html


def test_without_services_the_usual_first_screen(salon):
    html = _home(salon)
    assert "data-heute" not in re.sub(r"<script.*?</script>", "", html, flags=re.S)
    assert html.count("<h1") == 1


def test_other_designs_do_not_get_the_board(salon, konrad):
    _service(name="Haarschnitt")
    for key in ("", "salon_preise"):
        salon.site_config["design"]["layout"] = key
        assert "data-heute" not in _home(salon), key


def test_services_below_show_price_not_a_free_time(salon, konrad):
    _service(name="Haarschnitt", duration_minutes=30, price_cents=2900, description="Mit Waschen.")
    html = _home(salon)
    block = html[html.index('id="sh-l-1"') :][:900]
    assert "30 Minuten, 29 €" in block and "Mit Waschen." in block and "Zeit wählen" in block


def test_menu_times_lead_to_the_board_on_the_home_page(salon, konrad):
    _service(name="Haarschnitt", duration_minutes=30)
    html = _get(booking_views.wer_frei, salon, "/termin/frei/").content.decode()
    menu = html[html.index('data-frei="menu"') :]
    assert "Als Nächstes frei" in menu and "bis 30 Min." in menu
    href = re.search(r'href="/(\?[^"#]+)#sh-wahl"', menu).group(1).replace("&amp;", "&")
    assert "Um 09:00 Uhr bei Konrad" in _home(salon, href)
    # первого экрана с доской нет — ссылки вели бы в пустоту
    salon.site_config["hero_style"] = "accent"
    html = _get(booking_views.wer_frei, salon, "/termin/frei/").content.decode()
    assert "#sh-wahl" not in html


def test_portal_mark_survives_until_the_booking_link(salon, konrad):
    cut = _service(name="Haarschnitt")
    mark = "ch=city-solingen&cl=42"
    assert f'href="?zeiten=1&{mark}"' in _home(salon, f"?{mark}").replace("&amp;", "&")
    html = _board(salon, f"?{mark}").content.decode()
    first = (
        re.search(r'<a href="(\?[^"#]+)#sh-wahl" id="sh-t-', html).group(1).replace("&amp;", "&")
    )
    assert mark in first
    html = _board(salon, f"{first}&leistung={cut.pk}").content.decode()
    go = re.search(r'<a href="(/[^"]+)" class="sh-button"', html).group(1).replace("&amp;", "&")
    assert mark in go


def test_no_board_names_the_real_reason(salon, konrad, monkeypatch):
    from apps.booking import salon_start
    from apps.core import readiness

    _service(name="Haarschnitt")
    monkeypatch.setattr(salon_start, "times_allowed", lambda *a, **k: False)
    html = _board(salon).content.decode()
    assert "Gerade fragen sehr viele" in html and "nichts frei" not in html
    monkeypatch.setattr(readiness, "sell_allowed", lambda *a, **k: False)
    html = _board(salon).content.decode()
    assert "data-sell-closed" in html and "nichts frei" not in html


def test_services_by_request_keep_the_usual_first_screen(salon, konrad):
    _service(name="Hochzeit", primary_action="request")
    html = re.sub(r"<script.*?</script>", "", _home(salon), flags=re.S)
    assert "data-heute" not in html and "sh-feature" not in html

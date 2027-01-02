"""FB-34.50.8: устройство «Team» — главная с людьми, страница команды и страница мастера."""

import re
from datetime import UTC, timedelta
from types import SimpleNamespace

import pytest
from django.contrib.sessions.middleware import SessionMiddleware
from django.http import Http404
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone, translation

from apps.booking import public_views as booking_views
from apps.booking import salon_team
from apps.booking.models import AvailabilityRule, Booking, Resource
from apps.booking.tests.test_services import _aware, _rule, _service
from apps.collections.models import Collection
from apps.promotions import public_views
from apps.promotions.models import Customer
from apps.tenants import siteconfig, sitetemplates
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

KEY = "salon_team"


@pytest.fixture(autouse=True)
def _env(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    settings.NEXT_FREE_CACHE_TTL = 0
    with translation.override("de"):
        yield


def _day(n):
    return timezone.localdate() + timedelta(days=n)


@pytest.fixture
def leonie():
    r = Resource.objects.create(name="Leonie", type="staff", bio="Mischt jede Farbe selbst.")
    _rule(r, _day(3), "09:00", "12:00")
    return r


@pytest.fixture
def milan():
    r = Resource.objects.create(name="Milan", type="staff")
    _rule(r, _day(1), "10:00", "12:00")
    return r


@pytest.fixture
def salon(leonie, milan):
    tenant = TenantFactory(business_type="friseur", contact_phone="0171 3920027")
    tenant.site_config = {
        "team": [
            {"name": "Leonie", "role": "Farbe", "resource": str(leonie.pk), "photo": "/l.webp"},
            {"name": "Milan", "role": "Locken", "resource": str(milan.pk)},
            {"name": "Anna", "role": "Empfang"},
        ]
    }
    tenant.save()
    sitetemplates.apply_bundle(tenant, KEY)
    return Tenant.objects.get(pk=tenant.pk)


def _get(view, tenant, path="/", query="", **kwargs):
    request = RequestFactory().get(path + query)
    SessionMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=False)
    request.tenant = tenant
    return view(request, **kwargs)


def _home(tenant):
    return _no_js(_get(public_views.storefront_home, tenant).content.decode())


def _team(tenant, query=""):
    return _no_js(_get(public_views.team_page, tenant, "/team/", query).content.decode())


def _member(tenant, resource, query=""):
    path = reverse("storefront-team-member", args=[resource.pk])
    return _get(booking_views.team_member, tenant, path, query, pk=resource.pk)


def _member_html(tenant, resource, query=""):
    return _no_js(_member(tenant, resource, query).content.decode())


def _wer(tenant):
    return _get(booking_views.wer_frei, tenant, "/termin/frei/").content.decode()


def _no_js(html):
    return re.sub(r"<(script|style).*?</\1>", "", html, flags=re.S)


def test_design_brings_its_layout_and_theme(salon):
    assert salon.site_config["design"] == {"look": KEY, "bundle": KEY, "layout": KEY}
    cfg = siteconfig.normalize(salon.site_config)
    assert cfg["font"] == "bricolage" and salon.primary_color == "#14584a"
    assert KEY in [b["key"] for b in sitetemplates.bundles_for("friseur")]
    assert KEY not in [b["key"] for b in sitetemplates.bundles_for("bakery")]


def test_home_shows_people_without_times_from_the_cache(salon, leonie, milan):
    """Главная лежит в кэше: люди и ссылки есть, времени нет. Место в команде — цвет человека."""
    _service(name="Tönung", price_cents=3800)
    html = _home(salon)
    assert html.count("<h1") == 1 and "Zu wem möchten Sie?" in html
    for person, tone in ((leonie, 1), (milan, 2)):
        url = reverse("storefront-team-member", args=[person.pk])
        assert f'href="{url}"' in html and f"st-tone-{tone}" in html
    assert "Empfang" not in html  # к ней не записаться — на главной ей не место
    assert "Als Nächstes frei" not in html and not re.search(r"\b\d\d:\d\d\b", html)
    # мастер без фото — буква
    assert re.search(r'class="st-letter"[^>]*>M<', html)


def test_fresh_part_puts_the_next_free_person_first(salon, leonie, milan):
    cut = _service(name="Tönung", price_cents=3800)
    html = _wer(salon)
    faces = html[html.index('data-frei="gesichter"') : html.index('data-frei="koennen"')]
    assert faces.index("Milan") < faces.index("Leonie")
    assert faces.count("Als Nächstes frei") == 1 and "morgen" in faces
    first = re.search(r'href="([^"]+slot[^"]+)"', faces).group(1).replace("&amp;", "&")
    assert first.startswith(reverse("storefront-team-member", args=[milan.pk]))
    assert str(cut.pk) in first
    # «Sie wissen nur, was?» — у услуги первым тот, кто раньше свободен
    can = html[html.index('data-frei="koennen"') :]
    assert can.index("Milan") < can.index("Leonie")


def test_who_can_respects_skills(salon, leonie, milan):
    paint = _service(name="Balayage", price_cents=16500)
    paint.resources.add(leonie)
    data = salon_team.fresh(salon.site_config["team"], salon)
    [row] = data["services"]
    assert [p["name"] for p in row["people"]] == ["Leonie"]
    assert [m["name"] for m in data["people"]] == ["Leonie"]  # Milan услуг не оказывает


def test_no_people_linked_keeps_the_usual_home(salon):
    _service(name="Tönung")
    for m in salon.site_config["team"]:
        m.pop("resource", None)
    html = _home(salon)
    assert "st-faces" not in html and html.count("<h1") == 1


def test_team_page_lists_services_times_and_everyone(salon, leonie, milan):
    _service(name="Tönung", duration_minutes=45, price_cents=3800)
    html = _team(salon)
    assert html.count("<h1") == 1
    assert "Tönung" in html and "45 Min." in html and "38 €" in html
    assert "Mischt jede Farbe selbst." in html and "Mehr über Leonie" in html
    assert "Anna" in html and "Mehr über Anna" not in html
    assert "10:00" in html  # страница не в кэше: время сразу, и без JS


def test_team_page_filter_by_skill(salon, leonie, milan):
    paint, cut = _service(name="Balayage"), _service(name="Schnitt")
    paint.resources.add(leonie)
    for name, slug, service in (("Farbe", "farbe", paint), ("Schnitte", "schnitt", cut)):
        Collection.objects.create(name=name, slug=slug, is_active=True).services.add(service)
    html = _team(salon)
    assert re.search(r'href="\?kann=farbe"[^>]*rel="nofollow"', html)
    only = _team(salon, "?kann=farbe")
    assert "Mehr über Leonie" in only and "Mehr über Milan" not in only and "Anna" not in only
    assert "Mehr über Milan" in _team(salon, "?kann=quatsch")


def test_weekly_days_not_dates_or_hours(salon, leonie, milan):
    """Рабочие дни сотрудника — обычная неделя без часов: отпуск и болезнь сайт не выдаёт."""
    _service(name="Tönung")
    week = salon_team.week_table(salon_team.people(salon.site_config["team"], salon), salon)
    assert len(week["days"]) == 2  # лишь дни, когда кто-то работает
    assert [r["name"] for r in week["rows"]] == ["Leonie", "Milan"]
    assert sum(week["rows"][0]["works"]) == 1


def test_member_page_leads_to_booking_with_this_person(salon, leonie):
    tint = _service(name="Tönung", duration_minutes=45, price_cents=3800)
    html = _member_html(salon, leonie)
    assert html.count("<h1") == 1 and "Mischt jede Farbe selbst." in html and "st-tone-1" in html
    book = reverse("storefront-service-slots", args=[tint.pk])
    go = re.search(rf'href="({book}\?[^"]+)" class="st-button', html).group(1)
    go = go.replace("&amp;", "&")
    assert f"resource={leonie.pk}" in go and "slot=" in go
    path, query = go.split("?")
    page = _get(booking_views.service_slots, salon, path, "?" + query, pk=tint.pk)
    assert "09:00" in page.content.decode() and 'name="email"' in page.content.decode()


def test_member_page_keeps_the_time_the_guest_tapped(salon, leonie):
    tint = _service(name="Tönung", duration_minutes=30)
    slot = _aware(_day(3), 10, 30).isoformat()
    from urllib.parse import urlencode

    query = "?" + urlencode({"leistung": str(tint.pk), "slot": slot})
    html = _member_html(salon, leonie, query)
    on = re.search(r'<a [^>]*aria-current="true"[^>]*>\s*(\d\d:\d\d)', html)
    assert on and on.group(1) == "10:30"
    # занятое или чужое время не показываем выбранным
    Booking.objects.create(
        resource=leonie,
        service=tint,
        customer=Customer.objects.create(name="X"),
        start=_aware(_day(3), 10, 30),
        end=_aware(_day(3), 11, 0),
        status="confirmed",
    )
    html = _member_html(salon, leonie, query)
    assert urlencode({"slot": slot}) not in html and "ist nicht mehr frei" in html


def test_member_page_offers_an_earlier_colleague(salon, leonie, milan):
    tint = _service(name="Tönung")
    html = _member_html(salon, leonie)
    other = reverse("storefront-team-member", args=[milan.pk])
    assert "Geht es auch früher?" in html and f'href="{other}?leistung={tint.pk}' in html
    assert "Geht es auch früher?" not in _member_html(salon, milan)
    tint.resources.add(leonie)  # Milan её не делает — не предлагаем
    assert "Geht es auch früher?" not in _member_html(salon, leonie)


@pytest.mark.parametrize("change", ["inactive", "salon_only", "table", "unlinked", "design"])
def test_member_page_is_gone_at_once(salon, leonie, change):
    """Ушёл, выключен, «только в салоне», не человек или снят с команды — страницы нет сразу."""
    _service(name="Tönung")
    assert _member(salon, leonie).status_code == 200
    if change == "inactive":
        leonie.is_active = False
    elif change == "salon_only":
        leonie.bookable_online = False
    elif change == "table":
        leonie.type = "table"
    elif change == "unlinked":
        salon.site_config["team"][0].pop("resource")
    else:
        salon.site_config["design"]["layout"] = "salon_preise"
    leonie.save()
    with pytest.raises(Http404):
        _member(salon, leonie)


def test_member_page_with_nothing_free(salon, leonie):
    _service(name="Tönung")
    AvailabilityRule.objects.all().delete()
    html = _member_html(salon, leonie)
    assert "gerade nichts frei" in html and "Tönung" in html


def test_garbage_in_the_address(salon, leonie):
    _service(name="Tönung")
    for query in ("?leistung=x", "?tag=9999-12-31", "?tag=0001-01-01", "?slot=%00", "?tag=x"):
        assert _member(salon, leonie, query).status_code == 200, query


def test_other_salon_designs_are_untouched(salon):
    _service(name="Tönung")
    for key in ("", "salon_preise", "salon_heute"):
        salon.site_config["design"]["layout"] = key
        assert "st-faces" not in _home(salon) and "st-band" not in _team(salon), key


def test_filter_shows_the_asked_skill_first(salon, leonie):
    for n in range(salon_team.BAND_SERVICES + 1):
        _service(name=f"Schnitt {n}")
    paint = _service(name="Balayage")
    other = Collection.objects.create(name="Schnitte", slug="schnitt", is_active=True)
    other.services.set([s for s in type(paint).objects.exclude(pk=paint.pk)])
    Collection.objects.create(name="Farbe", slug="farbe", is_active=True).services.add(paint)
    assert "+ 2 weitere" in _team(salon)
    band = _team(salon, "?kann=farbe")
    assert "Balayage" in band[band.index("st-band-body") : band.index("weitere")]


def test_extreme_time_in_the_address(salon, leonie):
    """Время на краю календаря не ложится в местный пояс — страница открывается без него."""
    _service(name="Tönung")
    for slot in ("9999-12-31T23:59%2B00:00", "0001-01-01T00:00%2B14:00"):
        assert _member(salon, leonie, f"?slot={slot}").status_code == 200


def test_time_in_another_zone_becomes_ours(salon, leonie):
    _service(name="Tönung", duration_minutes=30)
    utc = _aware(_day(3), 10, 30).astimezone(UTC).isoformat().replace("+", "%2B")
    html = _member_html(salon, leonie, f"?slot={utc}")
    go = re.search(r'href="([^"]+)" class="st-button', html).group(1)
    assert "T10%3A30" in go


def test_words_in_the_base_language_are_marked(salon, leonie):
    _service(name="Tönung")
    with translation.override("ru"):
        html = _member_html(salon, leonie)
    assert '«<span lang="de">Tönung</span>»' in html


def test_team_page_has_its_own_search_texts(salon, leonie):
    _service(name="Tönung")
    html = _get(public_views.team_page, salon, "/team/").content.decode()
    assert f"<title>Unser Team — {salon.name}</title>" in html
    assert re.search(r'<meta name="description" content="Wer was macht', html)
    page = _member(salon, leonie, "?tag=2030-01-01").content.decode()
    assert f"<title>Leonie – Farbe — {salon.name}</title>" in page
    assert 'content="Mischt jede Farbe selbst."' in page


def test_switching_a_person_off_refreshes_the_cached_home(
    salon, leonie, monkeypatch, django_capture_on_commit_callbacks
):
    """Выключенный мастер уходит с главной сразу, а не когда истечёт кэш."""
    from apps.booking import views_resources
    from apps.core import pagecache

    bumped = []
    monkeypatch.setattr(pagecache, "bump_storefront_cache", bumped.append)
    request = RequestFactory().post("/", {"action": "toggle", "resource": str(leonie.pk)})
    request.tenant = salon
    with django_capture_on_commit_callbacks(execute=True):
        views_resources.dispatch(request, "toggle")
    leonie.refresh_from_db()
    assert not leonie.is_active and bumped == [salon.schema_name]


def test_times_withheld_are_explained(salon, leonie, monkeypatch):
    from apps.booking import salon_start

    _service(name="Tönung")
    monkeypatch.setattr(salon_start, "times_allowed", lambda *a, **k: False)
    assert "Freie Zeiten stehen auf der Seite der Person" in _team(salon)


def test_price_is_the_one_of_the_booked_day(salon, leonie):
    """Сезон начинается завтра: рядом с кнопкой на этот день — его цена, а не сегодняшняя."""
    tint = _service(name="Tönung", price_cents=3800)
    tint.season_rates.create(
        label="Feiertage", start_date=_day(1), end_date=_day(20), price_cents=5200
    )
    html = _member_html(salon, leonie)
    html = html[html.index('id="zeiten"') :]  # в меню — прайс на сегодня
    assert "52 €" in html and "Feiertage" in html and "38 €" not in html


def test_rare_worker_has_later_days(salon, leonie):
    """Один день в неделю: за прочитанный месяц страница неполная, но дальше дни есть."""
    tint = _service(name="Tönung", max_days_ahead=90)
    html = _member_html(salon, leonie)
    later = re.search(r'href="\?(leistung=[^"]+tag=[^"]+)#zeiten"', html).group(1)
    page = _member_html(salon, leonie, "?" + later.replace("&amp;", "&"))
    assert "Zum nächsten freien Tag" in page and page.count("st-day-times") >= 4
    assert str(tint.pk) in page


def test_chosen_time_wins_over_the_day(salon, leonie):
    _service(name="Tönung", duration_minutes=30)
    slot = _aware(_day(3), 10, 30).isoformat().replace("+", "%2B")
    html = _member_html(salon, leonie, f"?tag={_day(10)}&slot={slot}")
    assert "ist nicht mehr frei" not in html and 'aria-current="true"' in html


# --- FB-34.50.9: запись с выбранным мастером, меню «Team», демо ---


def _booking(tenant, service, query=""):
    path = reverse("storefront-service-slots", args=[service.pk])
    response = _get(booking_views.service_slots, tenant, path, query, pk=service.pk)
    return _no_js(response.content.decode())


def _menu(tenant, path="/"):
    request = RequestFactory().get(path)
    request.tenant = tenant
    from django.template import Context, Template

    template = Template(
        "{% load siteui %}{% salon_menu item as price_menu %}"
        '{% if price_menu %}{% include "storefront/salon_preise/_menue.html" %}{% endif %}'
    )
    item = {"label": "Team", "url": "/team/"}
    layout = sitetemplates.layout_of(tenant.site_config)
    context = {"request": request, "item": item, "storefront_layout": layout}
    return template.render(Context(context))


def test_booking_with_a_person_offers_their_services_and_colleagues(salon, leonie, milan):
    color = _service(name="Farbe", duration_minutes=60, price_cents=5200)
    color.resources.set([leonie])
    both = _service(name="Schnitt", duration_minutes=60, price_cents=3900)
    beard = _service(name="Bart", duration_minutes=30, price_cents=2200)
    beard.resources.set([milan])
    slot = _aware(_day(3), 9).isoformat().replace("+", "%2B")
    html = _booking(salon, both, f"?resource={leonie.pk}&tag={_day(3)}&slot={slot}")
    assert "Ihr Termin bei" in html and "Bei wem?" not in html
    what = html.split("Was machen wir?")[1].split("</section>")[0]
    assert "Farbe" in what and "Bart" not in what
    # услуга меняется, а человек и время остаются
    link = re.search(rf'href="([^"]*{color.pk}[^"]*)"', what)[1]
    assert f"resource={leonie.pk}" in link and "slot=" in link
    other = html.split("Lieber jemand anderes?")[1].split("</section>")[0]
    assert "Milan" in other and "Leonie" not in other and f"resource={milan.pk}" in other
    assert "Egal, wer zuerst frei ist" in other


def test_colleague_who_cannot_do_it_is_not_offered(salon, leonie, milan):
    color = _service(name="Farbe", duration_minutes=60, price_cents=5200)
    color.resources.set([leonie])
    html = _booking(salon, color, f"?resource={leonie.pk}")
    assert "Ihr Termin bei" in html
    assert "Lieber jemand anderes?" not in html and "Milan" not in html


def test_booking_without_a_person_keeps_the_usual_choice(salon, leonie, milan):
    cut = _service(name="Schnitt", duration_minutes=60, price_cents=3900)
    html = _booking(salon, cut)
    assert "Bei wem?" in html and "Ihr Termin bei" not in html


def test_menu_shows_people_and_skills_without_times(salon, leonie, milan):
    color = _service(name="Farbe", duration_minutes=60, price_cents=5200)
    color.resources.set([leonie])
    cut = _service(name="Schnitt", duration_minutes=60, price_cents=3900)
    Collection.objects.create(name="Farbe", slug="farbe").services.add(color)
    Collection.objects.create(name="Schnitt", slug="schnitt").services.add(cut)
    html = _menu(salon)
    assert "Zu wem?" in html and 'data-frei="menu-leute"' in html
    assert "frei ab" not in html  # меню лежит в общем кэше — времени в нём быть не должно
    assert "?kann=farbe" in html and "Oder nach Wunsch" in html
    fresh = _wer(salon)
    assert "frei ab" in fresh.split('data-frei="menu-leute"')[1]


def test_team_menu_is_only_for_this_design(salon, leonie, milan):
    _service(name="Schnitt", duration_minutes=60, price_cents=3900)
    assert "Zu wem?" in _menu(salon)
    sitetemplates.apply_bundle(salon, "salon_preise")
    assert "Zu wem?" not in _menu(Tenant.objects.get(pk=salon.pk))


def test_team_demo_stands_in_this_design():
    from apps.tenants import demo_kits

    tenant = TenantFactory(business_type="friseur")
    assert demo_kits.apply_kit(tenant, "fuenferlei")
    tenant.refresh_from_db()
    assert sitetemplates.layout_of(tenant.site_config) == KEY
    assert Resource.objects.filter(is_active=True).count() == 5
    html = _team(tenant)
    for name in ("Milan", "Leonie", "Henrik", "Paula", "Britta"):
        assert name in html
    assert "Balayage" in html and "Kurz &amp; Gut" not in html and "Gutschein" not in html
    keys = [kit.subdomain or key for key, kit in demo_kits.KITS.items()]
    assert keys.count("fuenferlei") == 1


def _section(html, title):
    return html.split(title)[1].split("</section>")[0]


def test_switch_link_opens_the_time_it_names(salon, leonie, milan):
    """Ревью: «Milan — morgen, 10:00» вело на прежний день гостя."""
    cut = _service(name="Schnitt", duration_minutes=60, price_cents=3900)
    html = _booking(salon, cut, f"?resource={leonie.pk}&tag={_day(3)}")
    link = re.search(r'href="([^"]*)"', _section(html, "Lieber jemand anderes?"))[1]
    assert f"tag={_day(1)}" in link and f"slot={_day(1)}T10%3A00" in link


def test_colleague_missing_in_the_team_list_can_be_chosen(salon, leonie):
    """Ревью: мастер не показан в команде сайта, но услугу делает — тупика быть не должно."""
    ben = Resource.objects.create(name="Ben", type="staff")
    _rule(ben, _day(2), "09:00", "12:00")
    cut = _service(name="Schnitt", duration_minutes=60, price_cents=3900)
    cut.resources.set([leonie, ben])
    part = _section(_booking(salon, cut, f"?resource={leonie.pk}"), "Lieber jemand anderes?")
    assert "Ben" in part and "Egal, wer zuerst frei ist" in part


def test_changing_the_service_keeps_extras_and_length(salon, leonie):
    """Ревью: доплата терялась, а цена текущей услуги была не той длины."""
    from apps.booking.models import ServiceVariant
    from apps.core.models import Extra

    color = _service(name="Farbe", duration_minutes=60, price_cents=5200)
    _service(name="Schnitt", duration_minutes=150, price_cents=3900)
    long = ServiceVariant.objects.create(
        service=color, name="Lang", price_delta_cents=2000, duration_delta_minutes=30
    )
    extra = Extra.objects.create(label="Haarkur", price_cents=1800, minutes=60, scope="booking")
    slot = _aware(_day(3), 9).isoformat().replace("+", "%2B")
    query = f"?resource={leonie.pk}&tag={_day(3)}&slot={slot}&variante={long.pk}"
    what = _section(_booking(salon, color, query), "Was machen wir?")
    assert "72 €" in what and "90 Min." in what and "andere Zeit" not in what
    what = _section(_booking(salon, color, f"{query}&extra={extra.pk}"), "Was machen wir?")
    assert f"extra={extra.pk}" in what
    assert "andere Zeit" in what  # 150 + 60 минут в девять уже не помещаются


def test_booking_speaks_the_language_of_the_guest(salon, leonie):
    cut = _service(name="Schnitt", duration_minutes=60, price_cents=3900)
    config = salon.site_config
    config["i18n"] = {"ru": {"team": [{"name": "Леони"}]}}
    Tenant.objects.filter(pk=salon.pk).update(site_config=config)
    salon.refresh_from_db()
    with translation.override("ru"):
        html = _booking(salon, cut, f"?resource={leonie.pk}")
    assert "Леони" in html

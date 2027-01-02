"""FB-34.50.7: «Heute frei» — услуги по минутам и запись одной фразой."""

import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory
from django.utils import timezone, translation

from apps.booking import public_views, today_free
from apps.booking.models import Booking, Resource
from apps.booking.tests.test_fb34_next_free import _busy
from apps.booking.tests.test_services import _aware, _rule, _service
from apps.tenants import sitetemplates
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _env(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    with translation.override("de"):
        yield


def _day(n):
    return timezone.localdate() + timedelta(days=n)


@pytest.fixture
def salon():
    tenant = TenantFactory(business_type="friseur")
    sitetemplates.apply_bundle(tenant, "salon_heute")
    return Tenant.objects.get(pk=tenant.pk)


@pytest.fixture
def team():
    out = []
    for name in ("Konrad", "Emil"):
        man = Resource.objects.create(name=name, type="staff", title="Barber")
        _rule(man, _day(1), "09:00", "12:00", 10)
        out.append(man)
    return out


def _get(view, tenant, url, *args, data=None):
    make = RequestFactory()
    request = make.post(url, data) if data is not None else make.get(url)
    SessionMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=False)
    request._messages = FallbackStorage(request)
    request.tenant = tenant
    return view(request, *args)


def _slot(hour, minute=0):
    return _aware(_day(1), hour, minute).isoformat().replace("+", "%2B")


def _visit(tenant, service, query=""):
    return _get(public_views.service_slots, tenant, f"/t/?{query}", service.pk).content.decode()


def _sentence(html):
    """Фраза, как её прочтёт гость: слова по порядку, без списков внутри."""
    block = html[html.index('class="sh-sentence"') : html.index('<p class="sh-hint"')]
    block = re.sub(r'<div class="sh-panel">.*?</details>', "", block, flags=re.S)
    block = re.sub(r'<span class="sr-only".*?</span>', "", block, flags=re.S)
    return " ".join(re.sub(r"<[^>]+>", " ", block.split(">", 1)[1]).split())


def _services_page(tenant, query=""):
    return _get(public_views.termin_index, tenant, f"/termin/{query}").content.decode()


def test_services_stand_by_minutes_with_times_of_the_day(salon, team):
    _service(name="Schnitt und Bart", duration_minutes=50, price_cents=4600)
    bart = _service(name="Bart", duration_minutes=20, price_cents=1900)
    _service(name="Kinder", duration_minutes=20, price_cents=2100)
    _service(name="Hochzeit", duration_minutes=20, primary_action="request")
    html = _services_page(salon)
    assert re.findall(r"<strong>(\d+)</strong> Minuten", html) == ["20", "50"]
    html = html[html.index('class="sh-group"') :]  # меню называет услуги в своём порядке
    assert html.index("Kinder") < html.index("Schnitt und Bart") < html.index("Auf Anfrage")
    assert "19 €" in html
    times = re.findall(rf'href="/termin/leistung/{bart.pk}/[^"]*slot=[^"]*"[^>]*>(\d\d:\d\d)', html)
    assert times == ["09:00", "10:00", "11:00"]
    # одно и то же время двух мастеров — одна кнопка, а не две
    assert "14 weitere Zeiten" in html


def test_services_page_without_free_time_has_no_buttons(salon):
    _service(name="Bart", duration_minutes=20)
    html = _services_page(salon)
    assert "sh-chip" not in html and "Zeit wählen" in html and "Darunter" not in html


def test_time_from_the_card_becomes_a_sentence(salon, team):
    bart = _service(name="Bart", duration_minutes=20, price_cents=1900)
    html = _services_page(salon)
    href = re.search(r'href="([^"]+)" class="sh-chip"', html).group(1).replace("&amp;", "&")
    html = _visit(salon, bart, href.split("?")[1])
    assert re.fullmatch(r"Bart morgen um 09:00 bei (Konrad|Emil)", _sentence(html))
    assert "Fertig um 09:20 Uhr" in html and 'name="start"' in html
    assert html.count("<h1") == 1


@pytest.mark.parametrize(
    ("lang", "expected"),
    [
        ("de", "Bart morgen um 09:00 bei Konrad"),
        ("tr", "Bart yarın saat 09:00 Konrad ile"),
        ("ru", "Bart завтра в 09:00 у мастера Konrad"),
    ],
)
def test_sentence_is_translated_as_a_whole(salon, team, lang, expected):
    bart = _service(name="Bart", duration_minutes=20)
    visit = {
        "service": bart,
        "name": "Bart",
        "when": {"day": _day(1), "slot": _aware(_day(1), 9)},
        "master": team[0],
    }
    with translation.override(lang):
        parts = today_free.sentence(visit, salon, people=True)["parts"]
    assert " ".join(p.get("word") or p["text"] for p in parts) == expected
    assert {p["key"] for p in parts if "key" in p} == {"service", "day", "time", "master"}


def test_other_services_keep_the_time_only_if_they_fit(salon, team):
    bart = _service(name="Bart", duration_minutes=20)
    kurz = _service(name="Maschine", duration_minutes=20)
    lang = _service(name="Komplett", duration_minutes=60)
    for man in team:
        _busy(man, _aware(_day(1), 9, 30), 60)
    html = _visit(salon, bart, f"tag={_day(1)}&slot={_slot(9)}")
    links = {
        str(pk): href.replace("&amp;", "&")
        for href, pk in re.findall(
            r'href="(/termin/leistung/([0-9a-f-]+)/[^"]*)" class="sh-service"', html
        )
    }
    assert "slot=" in links[str(kurz.pk)]
    assert "slot=" not in links[str(lang.pk)] and f"tag={_day(1)}" in links[str(lang.pk)]
    assert "auch um 09:00" in html and "andere Zeit" in html
    # ссылка без времени открывает ближайшее подходящее, а не отказ
    assert "nicht mehr frei" not in _visit(salon, lang, links[str(lang.pk)].split("?")[1])


def test_taken_time_asks_for_another_and_opens_the_list(salon, team):
    bart = _service(name="Bart", duration_minutes=20)
    for man in team:
        _busy(man, _aware(_day(1), 9), 20)
    html = _visit(salon, bart, f"tag={_day(1)}&slot={_slot(9)}")
    assert "Diese Uhrzeit ist nicht mehr frei" in html
    assert re.search(
        r'<details class="sh-choice" name="sh-satz" open>\s*<summary id="sh-w-time"', html
    )
    assert 'name="start"' not in html


def test_sentence_books_the_shown_time(salon, team):
    bart = _service(name="Bart", duration_minutes=20, price_cents=1900)
    html = _visit(salon, bart, f"tag={_day(1)}&slot={_slot(9, 30)}&resource={team[1].pk}")
    form = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', html))
    form.update(name="Tobias", email="t@example.com", phone="0151")
    _get(public_views.service_book, salon, "/t/", bart.pk, data=form)
    booking = Booking.objects.get()
    assert booking.start == _aware(_day(1), 9, 30) and booking.resource == team[1]
    assert booking.total_cents == 1900


def test_embedded_page_keeps_the_usual_form(salon, team):
    bart = _service(name="Bart", duration_minutes=20)
    assert "sh-sentence" not in _visit(salon, bart, "embed=1")


def test_price_list_design_keeps_its_own_steps(salon, team):
    bart = _service(name="Bart", duration_minutes=20)
    salon.site_config["design"]["layout"] = "salon_preise"
    html = _visit(salon, bart)
    assert "sh-sentence" not in html and "Welche Uhrzeit?" in html and "sp-masters" in html
    assert "sh-card" not in _services_page(salon)


def test_dial_is_a_drawing_of_the_same_times():
    times = [{"start": _aware(_day(1), 9)}, {"start": _aware(_day(1), 12), "selected": True}]
    dial = today_free.dial(times)
    assert [(m["x"], m["y"], bool(m["selected"])) for m in dial["marks"]] == [
        (14.0, 100.0, False),
        (100.0, 14.0, True),
    ]
    assert today_free.dial([]) is None


def test_service_that_does_not_fit_today_names_its_own_day(salon, team):
    """Общий день почти занят: короткая услуга — на него, длинная — на свой ближайший."""
    _service(name="Bart", duration_minutes=20)
    lang = _service(name="Komplett", duration_minutes=60)
    for man in team:
        _rule(man, _day(3), "14:00", "16:00", 10)
        _busy(man, _aware(_day(1), 9, 20), 160)
    html = _services_page(salon)
    card = html[html.index(f'id="sh-c-{lang.pk}"') :]
    assert f"{_day(3).day}.{_day(3).month}." in card[:120]
    assert "14:00" in card[: card.index("</ul>")]
    assert html.count("sh-card-day") == 1


def _card(html, name):
    return next(c for c in html.split('<li class="sh-card">')[1:] if f">{name}</a>" in c)


def test_card_price_is_for_the_day_of_its_buttons(salon, team):
    """Сегодня мест нет, с завтра сезон: карточка называет цену, которую спишет запись."""
    bart = _service(name="Bart", duration_minutes=20, price_cents=1900)
    bart.season_rates.create(start_date=_day(1), end_date=_day(30), price_cents=2500)
    html = _services_page(salon)
    assert "25 €" in _card(html, "Bart") and "19 €" not in _card(html, "Bart")
    assert "25 €" in _visit(salon, bart, f"tag={_day(1)}&slot={_slot(9)}")


def test_card_with_a_shorter_variant_promises_only_times_that_open(salon, team):
    """Ссылка карточки открывает саму услугу (60 мин) — и времена считаны на 60, не на 30."""
    cut = _service(name="Schnitt", duration_minutes=60, price_cents=4000)
    cut.variants.create(name="Kurz", price_delta_cents=-1000, duration_delta_minutes=-30)
    cut.variants.create(name="Lang", price_delta_cents=1500, duration_delta_minutes=15)
    for man in team:
        _busy(man, _aware(_day(1), 9, 30), 60)
    html = _services_page(salon)
    card = _card(html, "Schnitt")
    assert "<strong>60</strong>" in html and "30–75 Min." in card and "30 €" in card
    assert "ab" in card or "from" in card
    slots = re.findall(r'href="[^"]*\?([^"]*slot=[^"]*)" class="sh-chip"', card)
    assert slots
    for query in slots:
        assert "nicht mehr frei" not in _visit(salon, cut, query.replace("&amp;", "&"))


def test_filter_links_of_the_services_page_keep_the_way_in(salon, team):
    _service(name="Bart", duration_minutes=20)
    html = _services_page(salon, "?q=Bart&embed=1&ch=portal&cl=x")
    back = re.search(r'<div class="sp-pills">\s*<a href="([^"]*)"', html).group(1)
    assert "embed=1" in back and "ch=portal" in back and "q=" not in back


def test_chosen_master_stays_in_the_sentence(salon, team):
    """Время занято — мастер всё равно назван; к другой услуге он идёт, если делает её."""
    bart = _service(name="Bart", duration_minutes=20)
    both = _service(name="Maschine", duration_minutes=20)
    other = _service(name="Muster", duration_minutes=20)
    other.resources.add(team[0])
    emil = team[1]
    _busy(emil, _aware(_day(1), 9), 20)
    html = _visit(salon, bart, f"tag={_day(1)}&slot={_slot(9)}&resource={emil.pk}")
    word = html[html.index('id="sh-w-master"') :]
    assert "<span>Emil</span>" in word[: word.index("</summary>")]
    links = dict(
        (pk, href)
        for href, pk in re.findall(
            r'href="(/termin/leistung/([0-9a-f-]+)/[^"]*)" class="sh-service"', html
        )
    )
    assert f"resource={emil.pk}" in links[str(both.pk)]
    assert "resource=" not in links[str(other.pk)] and "nicht bei Emil" in html
    # «auch um 09:20» — только если свободен именно он
    html = _visit(salon, bart, f"tag={_day(1)}&slot={_slot(9, 20)}&resource={emil.pk}")
    assert "auch um 09:20" in html


def test_barber_demo_stands_in_this_design():
    """FB-34.50.7: демо «Kurz & Gut» — свой адрес, три мастера, шесть услуг, без чужих отзывов."""
    from apps.tenants import demo_kits

    tenant = TenantFactory(business_type="friseur")
    assert demo_kits.apply_kit(tenant, "barber")
    tenant.refresh_from_db()
    assert sitetemplates.layout_of(tenant.site_config) == "salon_heute"
    assert Resource.objects.filter(is_active=True).count() == 3
    html = _services_page(tenant)
    assert re.findall(r"<strong>(\d+)</strong> Minuten", html) == ["20", "30", "50"]
    assert "Balayage" not in html and "bartoel" not in html
    keys = [kit.subdomain or key for key, kit in demo_kits.KITS.items()]
    assert keys.count("barber") == 1


def test_time_comes_before_the_photo_on_the_service_page(salon, team):
    bart = _service(name="Bart", duration_minutes=20, image=[{"url": "/static/x.webp"}])
    html = _get(public_views.service_detail, salon, "/t/", bart.pk).content.decode()
    assert html.count('class="sp-media"') == 1
    assert html.index('data-sp-part="besuch"') < html.index('class="sp-media"')

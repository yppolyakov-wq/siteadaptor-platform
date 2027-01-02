"""FB-34.50.10: устройство «Auszeit» — вход через время: ступени, главная и список."""

import re
from datetime import timedelta
from html import unescape
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone, translation

from apps.booking import public_views as booking_views
from apps.booking import salon_time
from apps.booking.models import (
    AvailabilityRule,
    Resource,
    Service,
    ServiceSeasonRate,
    ServiceVariant,
)
from apps.booking.tests.test_services import _rule, _service
from apps.core.models import Extra
from apps.promotions import public_views
from apps.tenants import sitetemplates
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

KEY = "salon_auszeit"


@pytest.fixture(autouse=True)
def _env(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    settings.NEXT_FREE_CACHE_TTL = 0
    with translation.override("de"):
        yield


def _day(n):
    return timezone.localdate() + timedelta(days=n)


@pytest.fixture
def doris():
    r = Resource.objects.create(name="Doris", type="staff")
    _rule(r, _day(1), "10:00", "14:00")
    return r


@pytest.fixture
def salon(doris):
    tenant = TenantFactory(business_type="friseur", contact_phone="0171 3920027")
    tenant.save()
    sitetemplates.apply_bundle(tenant, KEY)
    return Tenant.objects.get(pk=tenant.pk)


@pytest.fixture
def menu():
    """Три ступени: 30, 45–60 и 90 минут."""
    return [
        _service(name="Kurz frisch", duration_minutes=30, price_cents=3900),
        _service(name="Honig", duration_minutes=60, price_cents=7800),
        _service(name="Rücken", duration_minutes=45, price_cents=6900),
        _service(name="Lange Pause", duration_minutes=90, price_cents=11800),
    ]


def _get(view, tenant, path="/", query="", **kwargs):
    request = RequestFactory().get(path + query)
    SessionMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=False)
    request.tenant = tenant
    return view(request, **kwargs)


def _html(response):
    return re.sub(r"<(script|style).*?</\1>", "", response.content.decode(), flags=re.S)


def _home(tenant, query=""):
    return _html(_get(public_views.storefront_home, tenant, "/", query))


def _list(tenant, query=""):
    return _html(_get(booking_views.termin_index, tenant, "/termin/", query))


def _names(html):
    return re.findall(r"<h3><a[^>]*>([^<]+)</a></h3>", html)


def test_design_brings_its_layout_and_theme(salon):
    assert salon.site_config["design"] == {"look": KEY, "bundle": KEY, "layout": KEY}


@pytest.mark.parametrize(
    "minutes,step", [(20, "kurz"), (30, "kurz"), (45, "mittel"), (60, "mittel"), (75, "lang")]
)
def test_other_lengths_fall_into_a_step(minutes, step):
    assert salon_time.step_of(minutes) == step


def test_circles_show_the_hour():
    assert salon_time.circles(30) == [50]
    assert salon_time.circles(60) == [100]
    assert salon_time.circles(90) == [100, 50]
    assert len(salon_time.circles(600)) == salon_time.MAX_CIRCLES


def test_home_starts_with_an_hour_and_real_minutes(salon, menu):
    html = _home(salon)
    steps = html.split('class="sa-steps"')[1].split("</ul>")[0]
    assert "45–60" in steps and "ab 69 €" in steps and "39 €" in steps
    assert steps.count('aria-current="true"') == 1
    assert _names(html) == ["Honig", "Rücken"]
    assert "Weniger Zeit?" in html and "Lieber länger?" in html
    assert "Alle 4 Behandlungen" in html


def test_home_shows_what_fits_into_the_asked_time(salon, menu):
    html = _home(salon, "?zeit=lang")
    assert _names(html) == ["Lange Pause"] and "Das passt in 90 Minuten" in html
    assert "Lieber länger?" not in html
    assert _names(_home(salon, "?zeit=<script>")) == ["Honig", "Rücken"]


def test_cached_home_promises_no_times(salon, menu):
    """Главная лежит в кэше: время приходит отдельным запросом, без него остаётся «Zeit wählen»."""
    html = _home(salon)
    assert "10:00" not in html and "Zeit wählen" in html
    fresh = _get(booking_views.wer_frei, salon, "/termin/frei/").content.decode()
    box = fresh.split(f'data-frei="s-{menu[1].pk}"')[1].split("</div></div>")[0]
    assert "morgen" in box and "10:00" in box and "slot=" in box


def test_no_times_when_booking_is_closed(salon, menu, monkeypatch):
    monkeypatch.setattr(booking_views.readiness, "sell_allowed", lambda *a, **k: False)
    fresh = _get(booking_views.wer_frei, salon, "/termin/frei/").content.decode()
    assert "10:00" not in fresh
    html = _list(salon)
    assert "Honig" in html and "10:00" not in html


def test_list_fills_rows_and_keeps_every_service(salon, menu):
    rows = [{"step": s, "n": n} for n, s in enumerate(("lang", "lang", "kurz", "mittel", "kurz"))]
    assert [r["n"] for r in salon_time._packed(rows)] == [0, 2, 1, 4, 3]
    assert sorted(_names(_list(salon))) == ["Honig", "Kurz frisch", "Lange Pause", "Rücken"]


def test_list_filter_by_time(salon, menu):
    html = _list(salon, "?zeit=mittel")
    assert _names(html) == ["Honig", "Rücken"]
    assert 'aria-current="true"' in html.split('class="sa-filter"')[1].split("</ul>")[0]
    assert len(_names(_list(salon, "?zeit=quatsch"))) == 4


def test_price_belongs_to_the_named_day(salon, menu):
    """Цена карточки — на день показанного времени, а не на сегодня."""
    ServiceSeasonRate.objects.create(
        service=menu[1], start_date=_day(1), end_date=_day(5), price_cents=9900
    )
    card = _list(salon).split("Honig</a>")[1].split("</li>")[0]
    assert "99 €" in card and "78 €" not in card


def test_variants_say_from(salon, menu):
    ServiceVariant.objects.create(
        service=menu[0], name="Mit Maske", price_delta_cents=1000, duration_delta_minutes=10
    )
    card = _list(salon).split("Kurz frisch</a>")[1].split("</li>")[0]
    assert "39 €" in card and "<small>ab</small>" in card


def test_gift_is_offered_only_when_it_can_be_bought(salon, menu, monkeypatch):
    assert "/gutschein/" not in _home(salon) and "/gutschein/" not in _list(salon)
    from apps.loyalty import public_views as loyalty_views

    monkeypatch.setattr(loyalty_views, "gift_purchase_active", lambda tenant: True)
    html = _home(salon)
    assert "Zum Verschenken" in html and "Zeit kann man verschenken" in html
    assert "Zum Verschenken" in _list(salon)


def test_home_without_services_stays_usual(salon):
    html = _home(salon)
    assert "sa-steps" not in html and "sa-passt" not in html


def test_other_salon_designs_are_untouched(salon, menu):
    sitetemplates.apply_bundle(salon, "salon_preise")
    other = Tenant.objects.get(pk=salon.pk)
    assert "sa-steps" not in _home(other) and "sa-grid" not in _list(other)
    fresh = _get(booking_views.wer_frei, other, "/termin/frei/").content.decode()
    assert 'data-frei="s-' not in fresh


def test_time_demo_stands_in_this_design():
    from apps.tenants import demo_kits

    tenant = TenantFactory(business_type="friseur")
    assert demo_kits.apply_kit(tenant, "feineweile")
    tenant.refresh_from_db()
    assert sitetemplates.layout_of(tenant.site_config) == KEY
    names = _names(_list(tenant))
    assert len(names) == 9 and "Honig und Wärme" in names
    assert "Milan" not in _home(tenant) and "Münster" not in _home(tenant)
    keys = [kit.subdomain or key for key, kit in demo_kits.KITS.items()]
    assert keys.count("feineweile") == 1
    # фото — только с записью об источнике
    sources = open("static/demo/photos/SOURCES.md", encoding="utf-8").read()
    kit = demo_kits.KITS["feineweile"]
    for photo in {s[4] for s in kit.services if len(s) > 4 and s[4]}:
        assert f"`{photo}.webp`" in sources, photo


def test_menu_opens_the_same_steps(salon, menu):
    """На странице услуг нет разделов-якорей: меню ведёт на отбор по времени и на сами услуги."""
    html = render_to_string(
        "storefront/salon_preise/_menue.html",
        {"price_menu": salon_time.menu(salon), "storefront_layout": KEY, "s": {"label": "x"}},
    )
    assert "?zeit=kurz" in html and "#preise-" not in html and "/gutschein/" not in html
    assert html.count('class="sa-row"') == 4 and 'data-frei="menu-next"' in html
    fresh = _get(booking_views.wer_frei, salon, "/termin/frei/").content.decode()
    assert "Als Nächstes frei" in fresh.split('data-frei="menu-next"')[1].split("</div>")[0]


def test_steps_lead_to_the_list_when_home_has_no_services_block(salon, menu):
    assert 'href="?zeit=lang#sa-passt"' in _home(salon)
    config = salon.site_config
    for row in config["sections"]:
        if row["key"] == "services":
            row["enabled"] = False
    salon.site_config = config
    salon.save()
    html = _home(Tenant.objects.get(pk=salon.pk))
    assert 'href="/termin/?zeit=lang"' in html


def test_cached_home_keeps_no_foreign_portal_mark(salon, menu):
    """Метка из Referer одного гостя не попадает на страницу, которую кэш отдаёт всем."""
    request = RequestFactory().get("/", HTTP_REFERER="http://testserver/termin/?ch=portal&cl=5")
    SessionMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=False)
    request.tenant = salon
    assert "ch=portal" not in _html(public_views.storefront_home(request))


def test_list_keeps_portal_mark_and_embed(salon, menu):
    links = re.findall(r'href="([^"]*zeit=lang[^"]*)"', _list(salon, "?embed=1&ch=portal&cl=5"))
    assert links and all("embed=1" in x and "ch=portal" in x for x in links)


def test_requests_and_prices_per_person(salon, menu):
    Service.objects.filter(pk=menu[0].pk).update(pricing_mode="per_person")
    _service(name="Brautkopf", duration_minutes=60, primary_action="request")
    salon.is_module_active = lambda name: name in ("booking", "jobs")
    step = _home(salon).split('class="sa-steps"')[1].split("?zeit=kurz")[1].split("</a>")[0]
    assert "39 € pro Person" in step
    html = _list(salon)
    assert "Brautkopf" not in _names(html) and "Auf Anfrage" in html


def test_number_of_queries_does_not_grow(salon, menu):
    def count(view, path):
        with CaptureQueriesContext(connection) as seen:
            _get(view, salon, path)
        return len(seen)

    pages = (
        (public_views.storefront_home, "/"),
        (booking_views.termin_index, "/termin/"),
        (booking_views.wer_frei, "/termin/frei/"),
    )
    for view, path in pages:
        count(view, path)
    before = [count(*p) for p in pages]
    for n in range(8):
        _service(name=f"Noch {n}", duration_minutes=30 + n * 10, price_cents=3000 + n)
    assert [count(*p) for p in pages] == before


def _detail(tenant, service, query=""):
    return _html(_get(booking_views.service_detail, tenant, "/x/", query, pk=service.pk))


def _book(tenant, service, query=""):
    return _html(_get(booking_views.service_slots, tenant, "/x/", query, pk=service.pk))


def _links(html, css):
    found = re.findall(r"<a [^>]*>", html)
    return [unescape(re.search(r'href="([^"]*)"', a)[1]) for a in found if css in a]


def test_service_page_names_times_it_opens(salon, menu, doris):
    """«Für mich»: первое время ближайших дней — подпись и ссылка из одного значения."""
    _rule(doris, _day(2), "11:00", "14:00")
    html = _detail(salon, menu[1])
    links = _links(html, 'class="sa-time"')
    assert [x.split("slot=")[1][11:13] for x in links[:2]] == ["10", "11"]
    page = _html(
        _get(booking_views.service_slots, salon, "/x/", "?" + links[1].split("?")[1], pk=menu[1].pk)
    )
    chosen = page.split('name="start" value="')[1].split('"')[0]
    assert chosen.startswith(f"{_day(2).isoformat()}T11:00")


def test_other_day_price_is_named(salon, menu, doris):
    _rule(doris, _day(2), "11:00", "14:00")
    ServiceSeasonRate.objects.create(
        service=menu[1], start_date=_day(2), end_date=_day(2), price_cents=9900
    )
    times = _detail(salon, menu[1]).split('class="sa-times"')[1].split("</ul>")[0]
    assert times.count("99 €") == 1 and "78 €" not in times


def test_axis_shows_each_free_hour_and_all_times(salon, menu):
    html = _book(salon, menu[0])
    axis = html.split('class="sa-line"')[1].split("</ul>")[0]
    assert re.findall(r">(\d\d:\d\d)<", axis) == ["10:00", "11:00", "12:00", "13:00"]
    assert "Alle Zeiten am" in html and "10:30" in html.split("Alle Zeiten am")[1]
    half = next(x for x in _links(html, 'id="sp-t-1130"'))
    again = _book(salon, menu[0], "?" + half.split("?")[1])
    axis = again.split('class="sa-line"')[1].split("</ul>")[0]
    assert re.search(r'aria-current="true"[^>]*>11:30<', axis) and "11:00" not in axis


def test_booking_page_switches_service_of_the_same_length(salon, menu):
    html = _book(salon, menu[1])
    offers = html.split('class="sa-offers"')[1].split("</ul>")[0]
    assert "Honig" in offers and "Rücken" in offers and "Kurz frisch" not in offers
    assert str(menu[2].pk) in offers and "data-sp-whole" in offers
    other = _book(salon, menu[1], "?zeit=kurz").split('class="sa-offers"')[1].split("</ul>")[0]
    assert "Kurz frisch" in other and "Honig" not in other
    # форма по-прежнему бронирует открытую услугу
    assert f"/{menu[1].pk}/" in re.search(r'<form id="buybox-form"[^>]*', html)[0]


def test_taken_time_is_said_and_nothing_is_submitted(salon, menu):
    slot = f"{_day(1).isoformat()}T03:00:00+01:00"
    html = _book(salon, menu[1], "?" + urlencode({"slot": slot, "tag": _day(1).isoformat()}))
    assert "Diese Uhrzeit ist nicht mehr frei" in html and 'name="start"' not in html


def test_booking_page_without_times(salon, menu, doris):
    AvailabilityRule.objects.filter(resource=doris).delete()
    html = _book(salon, menu[1])
    assert "sa-axis" not in html and "Online ist gerade kein Termin frei" in html
    assert "sa-time" not in _detail(salon, menu[1])


def test_gift_side_follows_the_sale_of_vouchers(salon, menu, monkeypatch):
    assert "/gutschein/" not in _detail(salon, menu[1])
    from apps.loyalty import public_views as loyalty_views

    monkeypatch.setattr(loyalty_views, "gift_purchase_active", lambda tenant: True)
    assert "/gutschein/?betrag=78" in _detail(salon, menu[1])
    page = _html(_get(loyalty_views.gutschein_index, salon, "/gutschein/", "?betrag=78"))
    assert 'value="78"' in page and "Wem schenken Sie Zeit?" in page
    for wrong in ("9", "2001", "-50", "²", "78.5", "x"):
        page = _html(
            _get(
                loyalty_views.gutschein_index,
                salon,
                "/gutschein/",
                "?" + urlencode({"betrag": wrong}),
            )
        )
        assert 'required value="100"' in page, wrong


def test_other_time_total_counts_people_extras_and_promo(salon, menu, doris, monkeypatch):
    """Сумма у другого времени — тот же итог, что покажет страница по ссылке."""
    from apps.promotions import price_layer

    _rule(doris, _day(2), "11:00", "14:00")
    Service.objects.filter(pk=menu[1].pk).update(pricing_mode="per_person")
    menu[1].refresh_from_db()
    extra = Extra.objects.create(label="Tee", price_cents=500, scope="booking")
    first = _day(1)
    promo = SimpleNamespace(title_text="Früh")

    def hit(service, start, resource_pk=None, promos=None):
        return (promo, 6000) if timezone.localtime(start).date() == first else None

    monkeypatch.setattr(price_layer, "promo_for_service", hit)
    query = f"?personen=2&extra={extra.pk}"
    html = _detail(salon, menu[1], query)
    times = html.split('class="sa-times"')[1].split("</ul>")[0]
    assert "161 €" in times and "125 €" not in times  # 2 × 78 + 5; выбранное: 2 × 60 + 5
    link = next(x for x in _links(times, 'class="sa-time"') if _day(2).isoformat() in x)
    assert "161 €" in _book(salon, menu[1], "?" + link.split("?")[1])


def test_home_times_are_not_hidden_behind_the_menu():
    """Скрипт ждёт первый `data-frei` не из меню: узел в закрытой панели его бы остановил."""
    from pathlib import Path

    for path in Path("templates/storefront").rglob("_menue*.html"):
        for key in re.findall(r'data-frei="([^"]*)"', path.read_text()):
            assert key.startswith("menu"), (str(path), key)


def test_gift_amount_follows_the_length(salon, menu, monkeypatch):
    from apps.loyalty import public_views as loyalty_views

    monkeypatch.setattr(loyalty_views, "gift_purchase_active", lambda tenant: True)
    lang = ServiceVariant.objects.create(
        service=menu[1], name={"de": "Lang"}, price_delta_cents=2000, duration_delta_minutes=30
    )
    html = _detail(salon, menu[1], f"?variante={lang.pk}")
    assert "?betrag=98" in html.split('data-sp-part="geschenk"')[1]
    ServiceVariant.objects.filter(pk=lang.pk).update(price_delta_cents=2050)
    assert "?betrag=" not in _detail(salon, menu[1], f"?variante={lang.pk}")


# FB-34.50.12: одна услуга — несколько длин, тема «Massage»


@pytest.fixture
def massage(menu):
    """60 минут — сама услуга, 30 и 90 — варианты с разницей в цене и времени."""
    back = menu[1]
    for n, (name, cents, minutes) in enumerate(
        [("30 Min.", -3000, -30), ("60 Min.", 0, 0), ("90 Min.", 3000, 30)]
    ):
        ServiceVariant.objects.create(
            service=back,
            name=name,
            price_delta_cents=cents,
            duration_delta_minutes=minutes,
            sort_order=n,
        )
    return back


def _variant(service, name):
    return ServiceVariant.objects.get(service=service, name=name)


def test_service_with_lengths_stands_in_every_step(salon, massage):
    steps = {s["key"]: s["rows"] for s in salon_time.home(salon)["steps"]}
    found = {key: next(r for r in rows if r["service"] == massage) for key, rows in steps.items()}
    assert {k: (r["minutes"], r["cents"]) for k, r in found.items()} == {
        "kurz": (30, 4800),
        "mittel": (60, 7800),
        "lang": (90, 10800),
    }
    assert str(_variant(massage, "90 Min.").pk) in found["lang"]["query"]


def test_time_is_promised_only_for_the_length_it_was_counted_for(salon, massage):
    home = _home(salon)
    assert f'data-frei="s-{massage.pk}"' in home
    long = _home(salon, "?zeit=lang")
    assert "Honig" in long and f'data-frei="s-{massage.pk}"' not in long
    fresh = _get(booking_views.wer_frei, salon, "/termin/frei/").content.decode()
    part = fresh.split(f'data-frei="s-{massage.pk}"')[1].split("</div>")[0]
    assert "78 €" in part and "ab" not in re.sub(r"<[^>]*>", " ", part).split()
    assert str(_variant(massage, "60 Min.").pk) in part


def test_list_puts_prices_of_all_lengths_side_by_side(salon, massage):
    html = _list(salon)
    card = next(c for c in html.split('class="sa-card sa-wide')[1:] if "Honig" in c)
    assert [x in card for x in ("48 €", "78 €", "108 €")] == [True] * 3
    for name in ("30 Min.", "60 Min.", "90 Min."):
        assert str(_variant(massage, name).pk) in card
    for step in ("kurz", "mittel", "lang"):
        assert "Honig" in _names(_list(salon, f"?zeit={step}"))


def test_names_that_are_not_minutes_stay_names(salon, menu):
    """«Langhaar» минутами не подписать: у услуги прежний «ab» и список вариантов."""
    ServiceVariant.objects.create(
        service=menu[1], name="Langhaar", price_delta_cents=2000, duration_delta_minutes=30
    )
    assert salon_time.durations(menu[1], _day(1)) == []
    assert "sa-wide" not in _list(salon)
    assert "Langhaar" in _detail(salon, menu[1])


def test_length_is_chosen_on_both_pages(salon, massage):
    long = _variant(massage, "90 Min.")
    html = _detail(salon, massage, f"?variante={long.pk}")
    me = html.split('data-sp-part="besuch"')[1].split("</section>")[0]
    assert re.search(r'aria-current="true"[^>]*>.*?<strong>90</strong>', me, re.S)
    assert "108 €" in me and "sp-v-1" not in html
    page = _book(salon, massage, f"?variante={long.pk}")
    assert 'id="sa-lang"' in page and "108 €" in page
    assert str(long.pk) in re.search(r'<input[^>]*name="variante"[^>]*>', page)[0]


def test_few_services_with_lengths_are_offered_all(salon, massage, menu):
    """Длина выбрана рядом — услуги не отбираем: иначе у короткой не найти длинную."""
    short = _variant(massage, "30 Min.")
    html = _book(salon, massage, f"?variante={short.pk}")
    offers = html.split('class="sa-offers"')[1].split("</ul>")[0]
    assert all(s.name in offers for s in menu) and "48 €" in offers
    assert 'class="sa-filter"' not in html


def test_massage_is_a_theme_of_the_same_pages():
    from apps.tenants import demo_kits

    look = next(f for f in sitetemplates.LOOK_FAMILIES if f["key"] == "salon_massage")
    assert look["layout"] == KEY and "salon_massage" not in sitetemplates.SALON_LAYOUTS
    kit = demo_kits.KITS["handwarm"]
    assert (kit.look, kit.bundle) == ("salon_massage", KEY)
    texts = [x for s in kit.services for x in s[:4]] + [x for row in kit.faq for x in row]
    texts += [kit.hero_title, kit.hero_text, kit.about_title, kit.about_text]
    texts += [e[0] for e in kit.extras] + [str(r) for r in kit.resources]
    words = " ".join(str(x) for x in texts).lower()
    assert not re.search(r"heil|schmerz|therap|lindert|hilft|verspann", words)


def test_list_with_lengths_has_no_lonely_short_card(salon, massage, menu):
    html = _list(salon)
    assert html.count("sa-card sa-wide") == len(menu) and "sa-card sa-kurz" not in html


def test_chosen_length_is_named_once(salon, massage):
    page = _book(salon, massage, f"?variante={_variant(massage, '30 Min.').pk}")
    assert "30 Min., 30" not in re.sub(r"\s+", " ", re.sub(r"<[^>]*>", "", page))


def test_length_with_more_words_keeps_its_name(salon, menu):
    ServiceVariant.objects.create(
        service=menu[1], name="90 Min. mit Öl", price_delta_cents=2000, duration_delta_minutes=30
    )
    assert salon_time.durations(menu[1], _day(1)) == []
    assert "90 Min. mit Öl" in _detail(salon, menu[1])


def test_length_prices_say_person_and_season(salon, massage):
    Service.objects.filter(pk=massage.pk).update(pricing_mode="per_person")
    ServiceSeasonRate.objects.create(
        service=massage, label="Ostern", start_date=_day(1), end_date=_day(1), price_cents=9900
    )
    card = next(c for c in _list(salon).split('class="sa-card sa-wide')[1:] if "Honig" in c)
    tiles = card.split('class="sa-steps')[1].split("</ul>")[0]
    assert tiles.count("pro Person") == 3 and card.count("Ostern") == 1
    for link in _links(tiles, 'class="sa-step"'):
        assert f"tag={_day(1).isoformat()}" in link


def test_free_time_names_its_minutes(salon, massage):
    """Две длины в одной ступени: время посчитано для 60 минут — так и сказано."""
    ServiceVariant.objects.filter(service=massage, name="30 Min.").update(
        name="45 Min.", duration_delta_minutes=-15
    )
    fresh = _get(booking_views.wer_frei, salon, "/termin/frei/").content.decode()
    part = fresh.split(f'data-frei="s-{massage.pk}"')[1].split("</div>")[0]
    assert "60 Min." in re.sub(r"\s+", " ", part)
    assert "Min." in fresh.split('data-frei="menu-next"')[1].split("</p>")[0]


def test_step_of_another_length_is_not_marked_as_chosen(salon, massage, menu):
    """Услуг много — стоит отбор: своя услуга в чужой ступени ещё не выбрана."""
    for n in range(salon_time.ALL_OFFERS):
        _service(name=f"Noch {n}", duration_minutes=90, price_cents=9000)
    html = _book(salon, massage, "?zeit=lang")
    offers = html.split('class="sa-offers"')[1].split("</ul>")[0]
    assert "108 €" in offers and "aria-current" not in offers
    assert all("zeit=" not in x for x in _links(html, 'id="sa-l-'))

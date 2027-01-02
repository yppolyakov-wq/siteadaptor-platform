"""FB-34.50.2: страница услуг устройства «Preisliste» — прайс по разделам и «Ihr Besuch».

Показанное = списываемое: цена и минуты берутся у `pricing`, как в `service_book`."""

import re
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory
from django.utils import timezone, translation

from apps.booking import public_views
from apps.booking.models import Booking, ServiceSeasonRate
from apps.booking.tests.test_e44b_variants_s2 import _book_post, _variant
from apps.booking.tests.test_services import _aware, _resource, _rule, _service
from apps.collections.models import Collection
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db
KEY = "salon_preise"


@pytest.fixture(autouse=True)
def _env(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    with translation.override("de"):
        yield


def _html(params=None, *, config=None, layout=KEY, **tenant):
    request = RequestFactory().get("/termin/", params or {})
    SessionMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=False)
    request.tenant = TenantFactory.build(
        schema_name="salon",
        business_type="friseur",
        site_config={"design": {"layout": layout}, **(config or {})},
        **tenant,
    )
    resp = public_views.termin_index(request)
    return resp.content.decode()


def _row(html, service):
    """Строка услуги текстом: «Schneiden 60 Min. 52 € …»."""
    part = re.search(rf'<li [^>]*id="l-{service.pk}">(.*?)</li>', html, re.S).group(1)
    return " ".join(re.sub(r"<[^>]+>", " ", part).split())


def _visit(html):
    part = re.search(r"<section class=\"sp-visit\".*?</section>", html, re.S).group(0)
    return part, " ".join(re.sub(r"<[^>]+>", " ", part).split())


def _collection(name, *services, order=0, **kw):
    c = Collection.objects.create(name=name, slug=name.lower(), sort_order=order, **kw)
    for s in services:
        s.collections.add(c)
    return c


def _season(service, *, start=None, end=None, price=5000, label="Feiertage"):
    start = start or timezone.localdate()
    return ServiceSeasonRate.objects.create(
        service=service,
        label=label,
        start_date=start,
        end_date=end or start,
        price_cents=price,
    )


def _href(html, id_):
    tag = re.search(rf'<a [^>]*id="{id_}"[^>]*>', html).group(0)
    return re.search(r'href="([^"]*)"', tag).group(1).replace("&amp;", "&")


def test_other_sites_keep_the_old_page():
    _service(name="Schneiden", price_cents=5200)
    assert "sp-page" not in _html(layout="")
    assert "sp-page" in _html()
    # другой вид списка, выбранный владельцем, сильнее прайса дизайна
    assert "sp-page" not in _html(config={"service_index_layout": {"preset": "cols2"}})
    assert "sp-page" in _html(config={"service_index_layout": {"preset": "preisliste"}})


def test_every_service_once_under_its_collection():
    cut, color, both, alone = (_service(name=n) for n in ("Cut", "Color", "Both", "Alone"))
    _collection("Schneiden", cut, both, order=1)
    _collection("Farbe", color, both, order=2, description="Bitte 48 Stunden vorher.")
    _collection("Alt", alone, order=0, is_active=False)
    html = _html()
    titles = re.findall(r'sp-section-title"[^>]*>([^<]+)<', html)
    assert titles == ["Schneiden", "Farbe", "Weitere Leistungen"]
    for s in (cut, color, both, alone):
        assert html.count(f'id="l-{s.pk}"') == 1
    assert "Bitte 48 Stunden vorher." in html
    # подборка из адреса: услуга стоит в ней, а не в своей первой
    html = _html({"kollektion": "farbe"})
    assert re.findall(r'sp-section-title"[^>]*>([^<]+)<', html) == ["Farbe"]
    assert f'id="l-{both.pk}"' in html and f'id="l-{cut.pk}"' not in html


def test_rows_without_collections_get_one_plain_section():
    _service(name="Cut")
    assert re.findall(r'sp-section-title"[^>]*>([^<]+)<', _html()) == ["Leistungen"]


def test_shared_length_switches_every_price():
    cut = _service(name="Cut", price_cents=4200, duration_minutes=45)
    dry = _service(name="Dry", price_cents=2900, duration_minutes=30)
    beard = _service(name="Beard", price_cents=1600, duration_minutes=20)
    for s in (cut, dry):
        _variant(s, "Kurz", order=0)
        _variant(s, "Lang", price=1000, minutes=15, order=1)
    html = _html()
    assert "Standard" not in html  # «Kurz» без доплаты — это и есть сама услуга
    assert re.findall(r'id="sp-l-\d+"[^>]*>([^<]+)<', html) == ["Kurz", "Lang"]
    assert "45 Min. 42 €" in _row(html, cut)
    html = _html({"laenge": "lang"})
    assert "60 Min. 52 €" in _row(html, cut)
    assert "45 Min. 39 €" in _row(html, dry)
    assert "20 Min. 16 €" in _row(html, beard)  # такой длины нет — обычная цена


def test_length_needs_two_services_and_unknown_length_is_ignored():
    cut = _service(name="Cut", price_cents=4200, duration_minutes=45)
    _service(name="Dry")
    _variant(cut, "Lang", price=1000, minutes=15)
    html = _html({"laenge": "lang"})
    assert "sp-l-1" not in html
    assert "45–60 Min. from 42 €" in _row(html, cut) or "45–60 Min. ab 42 €" in _row(html, cut)


def test_standard_stays_when_no_variant_is_free_of_charge():
    a, b = _service(name="A", price_cents=1000), _service(name="B", price_cents=2000)
    for s in (a, b):
        _variant(s, "Lang", price=500)
    html = _html()
    assert re.findall(r'id="sp-l-\d+"[^>]*>([^<]+)<', html) == ["Standard", "Lang"]


def test_visit_leads_to_the_time_with_the_shown_variant():
    cut = _service(name="Cut", price_cents=4200, duration_minutes=45)
    dry = _service(name="Dry", price_cents=2900)
    _variant(dry, "Lang", price=1, order=1)
    lang = _variant(cut, "Lang", price=1050, minutes=15, order=1)
    part, text = _visit(_html({"leistung": str(cut.pk), "laenge": "lang"}))
    assert "52,50 €" in text and "60 Minuten" in text
    assert f"/termin/leistung/{cut.pk}/" in part or f"{cut.pk}" in part
    assert f"variante={lang.pk}" in part
    # ничего не выбрано: подсказка вместо пустой коробки, кнопки нет
    part, text = _visit(_html())
    assert "sp-button" not in part and "Plus" in text


def test_own_variants_are_chosen_in_the_visit():
    mass = _service(name="Massage", price_cents=6000, duration_minutes=60)
    lang = _variant(mass, "90 Minuten", price=2500, minutes=30)
    html = _html({"leistung": str(mass.pk)})
    part, text = _visit(html)
    assert "Standard" in text and "90 Minuten" in text and "variante=" in part
    part, text = _visit(_html({"leistung": str(mass.pk), "variante": str(lang.pk)}))
    assert "90 Minuten 85 €" in text
    assert f"variante={lang.pk}" in part


def test_price_of_the_day_and_its_season():
    today = timezone.localdate()
    cut = _service(name="Cut", price_cents=4200)
    _season(
        cut, start=today - timedelta(days=9), end=today - timedelta(days=1), price=1, label="Alt"
    )
    _season(cut)
    html = _html({"leistung": str(cut.pk)})
    assert "50 €" in _row(html, cut) and "Feiertage" in _row(html, cut)
    assert "Feiertage" in _visit(html)[1]


def test_request_service_has_no_plus_and_zero_is_not_a_price(monkeypatch):
    monkeypatch.setattr(
        "apps.tenants.models.Tenant.is_module_active", lambda self, key: True, raising=True
    )
    ask = _service(name="Perücke", price_cents=0, primary_action="request")
    free = _service(name="Beratung", price_cents=0)
    html = _html({"leistung": str(ask.pk)})
    assert f"sp-a-{ask.pk}" not in html
    assert "betreff=Per%C3%BCcke" in html
    assert "Preis auf Anfrage" in _row(html, ask)
    assert "sp-button" not in _visit(html)[0]
    assert "€" not in _row(html, free) and "Preis auf Anfrage" not in _row(html, free)


def test_price_per_person_says_so():
    s = _service(name="Kurs", price_cents=3500, pricing_mode="per_person")
    html = _html({"leistung": str(s.pk)})
    assert "pro Person" in _row(html, s)
    assert "pro Person" in _visit(html)[1] and "Wie viele Personen" in html


def test_choice_keeps_search_embed_and_attribution():
    cut = _service(name="Cut")
    _service(name="Dry")
    html = _html({"q": "Cut", "embed": "1", "ch": "portal", "box": "1"})
    href = _href(html, f"sp-a-{cut.pk}")
    for bit in ("q=Cut", "embed=1", "ch=portal", f"leistung={cut.pk}"):
        assert bit in href
    assert "box=" not in href
    assert "Dry" not in html
    # выбранная услуга видна и тогда, когда поиск показывает другое
    assert "Cut" in _visit(_html({"q": "Dry", "leistung": str(cut.pk)}))[1]
    # полная страница: снять поиск можно
    html = _html({"q": "nichts-dergleichen"})
    assert "sp-pill-on" in html and "sp-row" not in html
    assert re.search(r'data-pb-main>.*?<p class="sp-muted">', html, re.S)  # «ничего не нашлось»


def test_fragment_is_the_same_list_without_the_page():
    cut = _service(name="Cut")
    part = _html({"box": "1", "leistung": str(cut.pk)})
    assert "<html" not in part and part.count("sp-visit-title") == 1
    assert f'id="l-{cut.pk}"' in part


def test_garbage_in_the_address_shows_the_plain_list():
    cut = _service(name="Cut", price_cents=4200)
    for bad in ({"leistung": "x'"}, {"leistung": "0" * 32}, {"variante": "1"}, {"laenge": "<b>"}):
        html = _html(bad)
        assert "42 €" in _row(html, cut) and "sp-button" not in _visit(html)[0]
    assert "<b>" not in _html({"laenge": "<b>", "leistung": str(cut.pk)})


def test_owner_title_sort_and_passes_survive():
    from apps.booking.models import PassPlan

    _service(name="Aaa", price_cents=100)
    _service(name="Bbb", price_cents=900)
    PassPlan.objects.create(label="10er", price_cents=1)
    html = _html({"sort": "price_desc"})
    assert html.index("Bbb</a>") < html.index("Aaa</a>")
    assert "/karten/" in html
    html = _html(config={"page_titles": {"services": {"title": "Was wir machen"}}})
    assert re.search(r'sp-title"[^>]*>Was wir machen<', html)
    # отобранная страница для поисковика — та же чистая
    canonical = re.search(r'rel="canonical" href="([^"]+)"', _html({"laenge": "lang"})).group(1)
    assert canonical.endswith("/termin/")


def test_similar_lengths_stay_apart():
    """«< 10 cm» и «> 10 cm» — разные цены: ключ в адресе их не склеивает."""
    a, b = _service(name="A", price_cents=1000), _service(name="B", price_cents=2000)
    for s in (a, b):
        _variant(s, "< 10 cm", price=100, order=1)
        _variant(s, "> 10 cm", price=900, order=2)
    html = _html()
    assert len(re.findall(r'id="sp-l-\d+"', html)) == 3
    far = parse_qs(_href(html, "sp-l-3")[1:])
    assert "19 €" in _row(_html({k: v[0] for k, v in far.items()}), a)


def test_shown_price_and_minutes_are_what_the_booking_writes():
    """Ссылка «Termin wählen» ведёт к записи с ТОЙ ЖЕ ценой и длиной, что стояли в прайсе."""
    day = timezone.localdate() + timedelta(days=7)
    resource = _resource(type="staff")
    _rule(resource, day, "09:00", "18:00", slot=30)
    cut = _service(name="Cut", price_cents=4200, duration_minutes=45)
    dry = _service(name="Dry", price_cents=2900)
    for s in (cut, dry):
        _variant(s, "Kurz", order=0)
        _variant(s, "Lang", price=1050, minutes=15, order=1)
    _variant(cut, "Sehr lang", price=2000, minutes=45, order=2)
    own = cut.variants.get(name="Sehr lang")
    for hour, params, cents, minutes in (
        (9, {}, 4200, 45),
        (11, {"laenge": "lang"}, 5250, 60),
        (13, {"laenge": "lang", "variante": str(own.pk)}, 6200, 90),
    ):
        part, text = _visit(_html({"leistung": str(cut.pk), **params}))
        euro = f"{cents / 100:.2f}".replace(".", ",").replace(",00", "")
        assert f"{minutes} Minuten {euro} €" in text
        query = parse_qs(re.search(r'\?([^"]*)" class="sp-button', part).group(1))
        _book_post(cut, _aware(day, hour), **{k: v[0] for k, v in query.items()})
        booking = Booking.objects.latest("created_at")
        assert booking.total_cents == cents
        assert (booking.end - booking.start).total_seconds() == minutes * 60


def test_unlabelled_season_says_the_price_is_for_today():
    cut = _service(name="Cut", price_cents=4200)
    _season(cut, label="")
    html = _html({"leistung": str(cut.pk)})
    assert "Preis für heute" in _row(html, cut) and "Preis für heute" in _visit(html)[1]


def test_embedded_page_gets_the_design_and_keeps_the_origin():
    cut = _service(name="Cut")
    html = _html({"embed": "1", "ch": "portal"})
    assert f'<body class="text-gray-900 antialiased" data-sf-layout="{KEY}">' in html
    detail = re.search(r'href="([^"]*)" class="sp-name"', html).group(1)
    assert str(cut.pk) in detail and "embed=1" in detail and "ch=portal" in detail
    # без выбранной длины и встройки адрес чистый
    assert re.search(r'href="[^"?]*" class="sp-name"', _html())


def test_untranslated_name_is_marked_for_screen_readers():
    cut = _service(name="Schneiden", name_i18n={})
    with translation.override("ru"):
        html = _html()
    assert re.search(rf'id="l-{cut.pk}".*?sp-name" lang="de">Schneiden<', html, re.S)


def test_queries_do_not_grow_with_the_list():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    def fill(n, tag):
        for i in range(n):
            s = _service(name=f"{tag}{i}")
            _variant(s, "Lang", price=100)
            _collection(f"{tag}c{i}", s)
            _season(s)
        return s

    def count(params):
        with CaptureQueriesContext(connection) as seen:
            _html(params)
        return len(seen)

    _rule(_resource(), timezone.localdate() + timedelta(days=1))
    picked = fill(2, "a")
    pages = ({}, {"leistung": str(picked.pk)}, {"kollektion": "ac1"}, {"q": "a", "box": "1"})
    _html()  # прогрев
    few = [count(p) for p in pages]
    fill(6, "b")
    # подборки, сезоны и варианты — пачкой; число запросов от числа услуг не зависит
    assert [count(p) for p in pages] == few
    # выбранная услуга — из той же выдачи; сверху только её расклад времени
    # (мастера, правила, области, закрытые дни, брони, акции) — от списка не зависит
    assert few[1] - few[0] <= 9

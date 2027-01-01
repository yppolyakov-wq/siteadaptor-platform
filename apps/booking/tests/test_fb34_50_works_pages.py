"""FB-34.50.13: устройство «Arbeiten» — вход через фото: главная, работы по видам, страница и запись."""

import re
from types import SimpleNamespace

import pytest
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection
from django.http import Http404
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone, translation

from apps.booking import public_views as views
from apps.booking import salon_works
from apps.booking.models import Booking, Resource, ServiceVariant, Work
from apps.booking.tests.test_services import _rule, _service
from apps.collections.models import Collection
from apps.promotions import public_views
from apps.tenants import menu, sitetemplates
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

KEY = "salon_arbeiten"


@pytest.fixture(autouse=True)
def _env(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    settings.NEXT_FREE_CACHE_TTL = 0
    with translation.override("de"):
        yield


@pytest.fixture
def fenja():
    r = Resource.objects.create(name="Fenja", type="staff")
    for n in (1, 2, 3):
        _rule(r, timezone.localdate() + timezone.timedelta(days=n), "09:00", "19:00")
    return r


@pytest.fixture
def salon(fenja):
    tenant = TenantFactory(business_type="friseur", contact_phone="0171 3920081")
    sitetemplates.apply_bundle(tenant, KEY)
    return Tenant.objects.get(pk=tenant.pk)


def _work(title, service, **extra):
    data = {"photo": {"url": f"/static/{title}.webp"}, "consent": "no_person", **extra}
    return Work.objects.create(title=title, service=service, **data)


@pytest.fixture
def shop(fenja):
    """Ombré в трёх длинах (на фото — долгая), стрижка с фото и чёлка без фото."""
    ombre = _service(name="Ombré", duration_minutes=180, price_cents=14900)
    cut = _service(name="Schnitt", duration_minutes=60, price_cents=5600)
    fringe = _service(name="Pony", duration_minutes=15, price_cents=900)
    make = ServiceVariant.objects.create
    make(service=ombre, name="Schulterlang", price_delta_cents=-2100, duration_delta_minutes=-30)
    make(service=ombre, name="Lang", sort_order=1)
    waist = make(
        service=ombre,
        name="Bis zur Taille",
        price_delta_cents=2300,
        duration_delta_minutes=30,
        sort_order=2,
    )
    farbe = Collection.objects.create(name="Farbe", slug="farbe", sort_order=1)
    schneiden = Collection.objects.create(name="Schneiden", slug="schneiden", sort_order=2)
    farbe.services.add(ombre)
    schneiden.services.add(cut, fringe)
    kupfer = _work("Kupfer", ombre, variant=waist, with_variant=True, resource=fenja, sort_order=1)
    bob = _work("Bob", cut, sort_order=2, text="Auf eine Länge.")
    return SimpleNamespace(ombre=ombre, cut=cut, fringe=fringe, waist=waist, kupfer=kupfer, bob=bob)


def _get(view, tenant, path="/", query="", **kwargs):
    request = RequestFactory().get(path + query)
    SessionMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=False)
    request.tenant = tenant
    return view(request, **kwargs)


def _html(response):
    return re.sub(r"<(script|style).*?</\1>", "", response.content.decode(), flags=re.S)


def _home(tenant):
    return _html(_get(public_views.storefront_home, tenant))


def _list(tenant, query=""):
    return _html(_get(views.arbeiten, tenant, "/arbeiten/", query))


def _one(tenant, work, query=""):
    return _html(_get(views.arbeit, tenant, "/x/", query, pk=work.pk))


def _slots(tenant, service, query=""):
    return _html(_get(views.service_slots, tenant, "/x/", query, pk=service.pk))


def _titles(html):
    return re.findall(r"<h3><a[^>]*/arbeiten/[^>]*>([^<]+)</a></h3>", html)


def test_design_brings_its_layout_and_theme(salon):
    assert salon.site_config["design"] == {"look": KEY, "bundle": KEY, "layout": KEY}


def test_home_points_at_pictures_with_time_and_price_of_the_picture(salon, shop):
    html = _home(salon)
    assert _titles(html) == ["Kupfer", "Bob"]
    # на фото — длина до талии: её минуты и цена, а не цена услуги
    assert "210 Min. · 172 €" in html and "60 Min. · 56 €" in html
    assert "?art=farbe" in html and "?art=schneiden" in html
    assert html.count(f'data-frei="w-{shop.bob.pk}"') == 1


def test_home_without_works_keeps_the_usual_blocks(salon, shop):
    Work.objects.all().delete()
    html = _home(salon)
    assert "sw-start" not in html and "sw-wish" not in html and "Ombré" in html


def test_time_arrives_after_the_cached_home(salon, shop):
    assert "frei ab" not in _home(salon)
    fresh = _get(views.wer_frei, salon, "/termin/frei/").content.decode()
    # час досылаем работе обычной длины; другой длине его не обещаем
    assert "frei ab" in fresh.split(f'data-frei="w-{shop.bob.pk}"')[1].split("</div>")[0]
    assert f'data-frei="w-{shop.kupfer.pk}"' not in fresh


def test_list_groups_by_kind_and_names_services_without_a_picture(salon, shop):
    html = _list(salon)
    assert _titles(html) == ["Kupfer", "Bob"]
    assert "Pony" in html.split("Dafür gibt es kein Bild")[1]
    html = _list(salon, "?art=schneiden")
    assert _titles(html) == ["Bob"] and "Dafür gibt es kein Bild" not in html
    assert html.count('aria-current="true"') == 1
    assert _titles(_list(salon, "?art=gibtsnicht")) == ["Kupfer", "Bob"]


def test_work_page_offers_every_length_and_keeps_the_picture(salon, shop):
    html = _one(salon, shop.kupfer)
    assert "von Fenja gemacht" in html and "wie im Bild" in html
    lengths = html.split('class="sw-lengths"')[1].split("</ul>")[0]
    assert re.findall(r"<strong>([^<]+)</strong>", lengths) == ["128 €", "149 €", "172 €"]
    links = re.findall(r'href="(/termin/leistung/[^"]+)"', html)
    assert links and all(f"arbeit={shop.kupfer.pk}" in x for x in links)
    assert f"variante={shop.waist.pk}" in html.split('class="sw-go"')[1]
    assert _titles(html) == ["Bob"]  # похожие


def test_portal_mark_travels_along(salon, shop):
    for html in (_list(salon, "?ch=portal&cl=5"), _one(salon, shop.kupfer, "?ch=portal&cl=5")):
        links = re.findall(r'href="(/arbeiten/[^"]*|/termin/leistung/[^"]*)"', html)
        ours = [x for x in links if str(shop.bob.pk) in x or "arbeit=" in x]
        assert ours and all("ch=portal" in x for x in ours), ours


@pytest.mark.parametrize("change", ["hidden", "service_off", "variant_off", "deleted"])
def test_withdrawn_work_is_gone_everywhere(salon, shop, change):
    work = shop.kupfer
    if change == "hidden":
        Work.objects.filter(pk=work.pk).update(is_active=False)
    elif change == "service_off":
        type(shop.ombre).objects.filter(pk=shop.ombre.pk).update(is_active=False)
    elif change == "variant_off":
        ServiceVariant.objects.filter(pk=shop.waist.pk).update(is_active=False)
    else:
        work.delete()
    with pytest.raises(Http404):
        _one(salon, work)
    assert "Kupfer" not in _list(salon) + _home(salon)
    if change != "service_off":
        assert "Kupfer" not in _slots(salon, shop.ombre, f"?arbeit={work.pk}")


def test_gone_master_is_not_named(salon, shop, fenja):
    Resource.objects.filter(pk=fenja.pk).update(is_active=False)
    html = _one(salon, shop.kupfer)
    assert "Fenja" not in html and "Kupfer" in html


def test_pages_exist_only_in_this_design(salon, shop):
    sitetemplates.apply_bundle(salon, "salon_preise")
    other = Tenant.objects.get(pk=salon.pk)
    for view, kwargs in ((views.arbeiten, {}), (views.arbeit, {"pk": shop.bob.pk})):
        with pytest.raises(Http404):
            _get(view, other, **kwargs)
    assert "sw-" not in _home(other)
    assert "Bob" not in _slots(other, shop.cut, f"?arbeit={shop.bob.pk}")
    assert not menu._content_probe(other, "works")


def test_menu_entry_follows_the_page(salon, shop):
    assert menu._content_probe(salon, "works")
    html = render_to_string(
        "storefront/salon_preise/_menue.html",
        {"price_menu": salon_works.menu(salon), "storefront_layout": KEY, "s": {"label": "x"}},
    )
    assert html.count("sw-menu-row") == 2 and 'alt="Kupfer"' in html
    Work.objects.all().delete()
    assert not menu._content_probe(salon, "works")
    with pytest.raises(Http404):
        _list(salon)


def test_booking_shows_the_picture_and_says_so_in_the_note(salon, shop):
    html = _slots(salon, shop.cut, f"?arbeit={shop.bob.pk}")
    assert "So soll es werden" in html and "Wann haben Sie 60 Minuten?" in html
    assert "Wie im Bild „Bob“." in html.split('name="note"')[1].split("</textarea>")[0]
    gaps = html.split('class="sw-gaps"')[1].split("</ul>")[0]
    assert gaps.count("<li>") == salon_works.GAPS and gaps.count('aria-current="true"') == 1
    assert "bis 10:00" in gaps and f"arbeit={shop.bob.pk}" in gaps


@pytest.mark.parametrize("raw", ["", "x", "00000000-0000-0000-0000-000000000000", "foreign"])
def test_booking_ignores_a_foreign_picture(salon, shop, raw):
    raw = str(shop.kupfer.pk) if raw == "foreign" else raw
    html = _slots(salon, shop.cut, f"?arbeit={raw}")
    assert "So soll es werden" not in html and "Wann möchten Sie kommen?" in html


def _send(salon, service, **data):
    request = RequestFactory().post("/x/", data)
    SessionMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=False)
    request.tenant = salon
    request._messages = FallbackStorage(request)
    return views.service_book(request, service.pk)


def test_note_reaches_the_booking_and_survives_a_refusal(salon, shop):
    html = _slots(salon, shop.cut, f"?arbeit={shop.bob.pk}")
    start = re.search(r'name="start" value="([^"]+)"', html).group(1)
    work = re.search(r'name="arbeit" value="([^"]+)"', html).group(1)
    sent = {"start": start, "arbeit": work, "note": "Wie im Bild „Bob“. Etwas kürzer."}
    refused = _html(_send(salon, shop.cut, **sent, name=""))
    assert "So soll es werden" in refused and "Etwas kürzer." in refused
    assert refused.count("Wie im Bild „Bob“.") == 1
    # страница после отказа стоит на адресе отправки: ссылки промежутков ведут на страницу записи
    links = (
        re.findall(r'id="sw-g-', refused),
        re.findall(r'href="([^"]+)" data-sp-go[^>]*id="sw-g-', refused),
    )
    assert links[0] and all(x.startswith(f"/termin/leistung/{shop.cut.pk}/?") for x in links[1])
    assert len(links[0]) == len(links[1])
    _send(salon, shop.cut, **sent, name="Katrin", phone="0151 5550762", email="k@example.com")
    assert Booking.objects.get().note == "Wie im Bild „Bob“. Etwas kürzer."


def test_cleared_note_stays_cleared(salon, shop):
    html = _slots(salon, shop.cut, f"?arbeit={shop.bob.pk}")
    start = re.search(r'name="start" value="([^"]+)"', html).group(1)
    refused = _html(_send(salon, shop.cut, start=start, arbeit=shop.bob.pk, note="", name=""))
    assert "Wie im Bild" not in refused.split('name="note"')[1].split("</textarea>")[0]


def test_own_photo_is_offered_only_where_the_form_takes_one(salon, shop, monkeypatch):
    from apps.core import form_spec

    monkeypatch.setattr(type(salon), "is_module_active", lambda self, key: key != "jobs")
    assert "Foto schicken" not in _home(salon)
    monkeypatch.setattr(type(salon), "is_module_active", lambda self, key: True)
    assert "Foto schicken" in _home(salon)
    monkeypatch.setattr(form_spec, "mode_of", lambda *a, **k: form_spec.OFF)
    assert "Foto schicken" not in _home(salon)


def test_queries_do_not_grow_with_works(salon, shop):
    def count(view, path):
        with CaptureQueriesContext(connection) as seen:
            _get(view, salon, path)
        return len(seen)

    pages = [(public_views.storefront_home, "/"), (views.arbeiten, "/arbeiten/")]
    pages.append((views.wer_frei, "/termin/frei/"))
    for page in pages:
        count(*page)
    before = [count(*p) for p in pages]
    for n in range(8):
        _work(f"Noch {n}", shop.cut, sort_order=10 + n)
    assert [count(*p) for p in pages] == before


@pytest.mark.parametrize(("key", "count"), [("schopf", 10), ("haarnadel", 4), ("zehnerlei", 6)])
def test_works_demo_stands_in_this_design(key, count):
    from apps.tenants import demo_kits

    tenant = TenantFactory(business_type="friseur")
    assert demo_kits.apply_kit(tenant, key)
    tenant.refresh_from_db()
    assert sitetemplates.layout_of(tenant.site_config) == KEY
    assert len(_titles(_list(tenant))) == count
    # от демо-салона «friseur» (Milan, Münster) ничего не осталось
    home = _home(tenant)
    assert "Milan" not in home and ("Münster" in home) == (key == "zehnerlei")
    # согласия ничьего у нас нет: на снимках демо человека не узнать, источник записан
    assert set(Work.objects.values_list("consent", flat=True)) == {"no_person"}
    sources = open("static/demo/photos/SOURCES.md", encoding="utf-8").read()
    for work in demo_kits.KITS[key].works:
        assert f"`{work[2]}.webp`" in sources, work[2]


@pytest.mark.parametrize(
    ("kit", "look"), [("haarnadel", "salon_braut"), ("zehnerlei", "salon_naegel")]
)
def test_theme_brings_only_colours_and_type(kit, look):
    """FB-34.50.14: у темы нет своего устройства — страницы одни на все три."""
    from apps.tenants import demo_kits

    family = next(f for f in sitetemplates.LOOK_FAMILIES if f["key"] == look)
    assert family["layout"] == KEY and look not in sitetemplates.SALON_LAYOUTS
    assert (demo_kits.KITS[kit].look, demo_kits.KITS[kit].bundle) == (look, KEY)
    tenant = TenantFactory(business_type="friseur")
    demo_kits.apply_kit(tenant, kit)
    tenant.refresh_from_db()
    # виджет на чужом сайте берёт цвета той же темы, что и сайт
    for query in ("", "?embed=1"):
        response = _get(views.termin_index, tenant, "/termin/", query)
        assert f'data-sf-look="{look}" ' in response.content.decode(), query


def test_bride_books_trial_and_wedding_day_one_by_one():
    """FB-34.50.14: пары записей нет — проба и день свадьбы стоят рядом, каждый со своей ценой."""
    from apps.tenants import demo_kits

    tenant = TenantFactory(business_type="friseur")
    demo_kits.apply_kit(tenant, "haarnadel")
    tenant.refresh_from_db()
    html = _one(tenant, Work.objects.get(title="Hoher Knoten mit Blüten"))
    lengths = html.split('class="sw-lengths"')[1].split("</ul>")[0]
    assert [x in lengths for x in ("Probe", "85 €", "Hochzeitstag", "125 €")] == [True] * 4


def test_service_named_like_the_work_is_not_written_twice(salon, shop):
    Work.objects.filter(pk=shop.bob.pk).update(title="Schnitt")
    Work.objects.filter(pk=shop.kupfer.pk).update(title="Ombré")
    html = _list(salon)
    facts = {t: html.split(f">{t}</a></h3>")[1].split("</p>")[0] for t in ("Schnitt", "Ombré")}
    assert "Schnitt" not in facts["Schnitt"] and "60 Min." in facts["Schnitt"]
    # длина с фото остаётся, пустой строки над минутами нет
    assert "Ombré" not in facts["Ombré"] and "Bis zur Taille" in facts["Ombré"]
    assert "<br>" not in facts["Schnitt"] and "<br>" in facts["Ombré"]
    page = _one(salon, Work.objects.get(title="Ombré"))
    assert "Ombré: Ombré" not in page


@pytest.mark.parametrize("shared", [False, True])
def test_work_without_a_length_says_from_and_names_none(salon, shop, shared):
    """Владелец длину не назвал: «ab» по всем, хоть длины общие у двух услуг, хоть нет."""
    if shared:
        ServiceVariant.objects.create(service=shop.cut, name="Lang")
        ServiceVariant.objects.create(service=shop.cut, name="Schulterlang", sort_order=1)
    Work.objects.filter(pk=shop.kupfer.pk).update(variant=None, with_variant=False)
    for html in (_list(salon), _one(salon, shop.kupfer)):
        facts = html.split('class="sw-facts"')[1].split("</p>")[0]
        assert "150–210 Min." in facts and "ab 128 €" in facts and "Lang" not in facts
    assert salon_works.menu(salon)["arbeiten"][0]["many"] is True
    # без длины запись открывается на обычной — её время и обещаем
    assert "frei ab" in _list(salon).split(">Kupfer</a></h3>")[1].split("</article>")[0]


def test_time_beside_the_name_belongs_to_that_person(salon, shop, fenja):
    carla = Resource.objects.create(name="Carla", type="staff")
    _rule(carla, timezone.localdate() + timezone.timedelta(days=1), "07:00", "19:00")
    Work.objects.filter(pk=shop.bob.pk).update(resource=fenja)
    by = _one(salon, shop.bob).split('class="sw-by"')[1].split("</section>")[0]
    assert "von Fenja gemacht" in by and "morgen 09:00" in by and "07:00" not in by
    assert f"resource={fenja.pk}" in _one(salon, shop.bob).split('class="sw-go"')[1]
    shop.cut.resources.set([carla])  # Фенья эту услугу не ведёт: имя есть, время — отдельно
    html = _one(salon, shop.bob)
    by = html.split('class="sw-by"')[1].split("</section>")[0]
    assert "von Fenja gemacht" in by and "frei ab" not in by
    assert (
        "morgen 07:00" in html
        and "resource=" not in html.split('class="sw-go"')[1].split("</a>")[0]
    )


def test_link_to_a_work_beyond_the_limit_still_opens(salon, shop, monkeypatch):
    monkeypatch.setattr(salon_works, "MAX_WORKS", 1)
    assert _titles(_list(salon)) == ["Kupfer"]
    assert "Bob" in _one(salon, shop.bob)


def test_menu_editor_offers_works_only_in_this_design(salon, shop):
    def offered(tenant):
        return "works" in {p["value"] for p in menu.target_sets(tenant)["pages"]}

    assert offered(salon)
    assert not offered(TenantFactory(business_type="baeckerei"))


def test_home_brings_the_time_without_its_services_block(salon, shop):
    config = salon.site_config
    for row in config["sections"]:
        row["enabled"] = row["key"] == "hero"
    salon.site_config = config
    salon.save()
    raw = _get(public_views.storefront_home, Tenant.objects.get(pk=salon.pk)).content.decode()
    assert "sw-start" in raw and "spFrei" in raw


def test_removing_the_demo_takes_its_works_and_leaves_the_owners():
    from apps.tenants import demo, demo_kits

    tenant = TenantFactory(business_type="friseur")
    assert demo_kits.apply_kit(tenant, "schopf")
    tenant.refresh_from_db()
    own = _work("Eigene", Work.objects.first().service)
    demo.clear_demo(tenant)
    assert list(Work.objects.values_list("pk", flat=True)) == [own.pk]

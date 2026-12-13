"""FB-33 стопка 23, срез 23b (3.11, ответ владельца №8 = A): «Wo zeigen» одного баннера —
два новых вида мест.

- «Katalog» (`katalog:<код>`) — страница-листинг витрины целиком (/sortiment/, /termin/,
  /unterkunft/, /veranstaltung/, /touren/, /aktionen/) — только при активном модуле; один
  листинг на сайте — подпись просто «Katalog» и одна плитка без второго шага;
- «Seite» (`seite:<slug>`) — своя опубликованная страница `ContentPage` (системные
  «Über uns»/«Versand» — тоже ContentPage).

Проверка — тот же путь `banners.place_labels(strict=True)`; слайдер не трогаем (Л46).
"""

import re

import pytest
from django.template import Context, Template
from django.test import RequestFactory

from apps.core import banners, content_pages
from apps.core.models import Banner, ContentPage
from apps.core.tests.test_fb27_r2_draft import Browser, owner_user
from apps.core.tests.test_fb33_e9_cancel_anchor import said
from apps.core.tests.test_fb33_m3_window_before import _panel
from apps.core.tests.test_m21_6_content_pages import _req
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _shop_tenant(extra_off=()):
    """online_shop по умолчанию: листинги «Sortiment» и «Aktionen»."""
    from apps.core.modules import default_disabled_for

    return TenantFactory(
        business_type="online_shop",
        disabled_modules=[*default_disabled_for("online_shop"), *extra_off],
    )


def _one_listing_tenant():
    return _shop_tenant(extra_off=("promotions",))


def _page(slug="ueber-uns", title="Über uns", published=True):
    return ContentPage.objects.create(slug=slug, title=title, is_published=published)


def _banner(title="Herbst", show_on=()):
    b = banners.create({"title": title, "image": {"url": "/media/hero/a.jpg"}})
    if show_on:
        Banner.objects.filter(pk=b.pk).update(show_on=list(show_on))
        b.refresh_from_db()
    return b


# ───────────── данные: виды, подписи, поиск ─────────────


def test_both_new_kinds_are_offered():
    tenant = _shop_tenant()
    _page()
    kinds = {k["key"]: k for k in banners.place_kinds(tenant=tenant)}
    assert kinds["katalog"]["label"] == "Katalog"
    assert kinds["seite"]["label"] == "Seite"
    assert "katalog" in banners.SHOW_ON_TYPES and "seite" in banners.SHOW_ON_TYPES


def test_labels_name_the_listing_and_the_page():
    tenant = _shop_tenant()
    _page()
    labels = banners.place_labels(
        ["katalog:products", "katalog:promos", "seite:ueber-uns"], strict=True, tenant=tenant
    )
    assert labels == {
        "katalog:products": "Katalog: Sortiment",
        "katalog:promos": "Katalog: Aktionen",
        "seite:ueber-uns": "Seite: Über uns",
    }


def test_single_listing_is_just_katalog_and_one_step():
    tenant = _one_listing_tenant()
    assert banners.place_labels(["katalog:products"], tenant=tenant) == {
        "katalog:products": "Katalog"
    }
    kind = next(k for k in banners.place_kinds(tenant=tenant) if k["key"] == "katalog")
    assert kind["only"] == "katalog:products"
    several = next(k for k in banners.place_kinds(tenant=_shop_tenant()) if k["key"] == "katalog")
    assert not several.get("only")


def test_inactive_module_and_unpublished_page_silently_disappear():
    tenant = _shop_tenant()
    _page("entwurf", "Entwurf", published=False)
    labels = banners.place_labels(
        ["katalog:services", "katalog:stays", "seite:entwurf", "seite:weg"], tenant=tenant
    )
    assert labels == {}
    assert not banners.place_search("", kind="seite", tenant=tenant)


@pytest.mark.parametrize(
    "value",
    ["katalog:", "katalog:unknown", "seite:", "seite:../x", "seite:a/b", "seite:" + "a" * 200],
)
def test_garbage_keys_are_rejected(value):
    tenant = _shop_tenant()
    assert banners._place_ok(value) is False
    assert banners.place_labels([value], tenant=tenant) == {}


def test_search_lists_pages_and_listings_by_kind():
    tenant = _shop_tenant()
    _page()
    _page("agb-info", "Liefergebiet")
    seite = banners.place_search("", kind="seite", tenant=tenant)
    assert [g["label"] for g in seite] == ["Seite"]
    assert {i["value"] for i in seite[0]["items"]} == {"seite:ueber-uns", "seite:agb-info"}
    found = banners.place_search("liefer", kind="seite", tenant=tenant)
    assert [i["value"] for i in found[0]["items"]] == ["seite:agb-info"]
    katalog = banners.place_search("", exclude=["katalog:promos"], kind="katalog", tenant=tenant)
    assert katalog[0]["items"] == [{"value": "katalog:products", "label": "Sortiment"}]


def test_place_key_of_the_new_kinds():
    page = _page()
    assert banners.place_key("seite", page) == "seite:ueber-uns"
    assert banners.place_key("seite", "versand") == "seite:versand"
    assert banners.place_key("katalog", "products") == "katalog:products"
    assert banners.place_key("katalog", "nope") == ""


# ───────────── адрес страницы сменился / страницу удалили ─────────────


def test_page_slug_rename_moves_the_place():
    page = _page("liefer", "Lieferung")
    b = _banner(show_on=["seite:liefer", "category:x"])
    content_pages.save_page(page, title="Lieferung", slug="lieferung", body="", is_published=True)
    b.refresh_from_db()
    assert b.show_on == ["seite:lieferung", "category:x"]


def test_deleting_a_page_frees_its_place():
    from apps.core import content_page_views

    tenant = _shop_tenant()
    page = _page("liefer", "Lieferung")
    b = _banner(show_on=["seite:liefer"])
    req = _req(method="post", user=owner_user(), tenant=tenant)
    content_page_views.page_delete(req, pk=page.pk)
    assert not ContentPage.objects.filter(pk=page.pk).exists()
    b.refresh_from_db()
    assert b.show_on == []


# ───────────── витрина ─────────────


def _tag(kind, obj, tenant=None):
    request = RequestFactory().get("/")
    request.tenant = tenant or TenantFactory.build()
    tpl = Template("{% load siteui %}{% place_banners kind obj %}")
    return tpl.render(Context({"request": request, "kind": kind, "obj": obj}))


def test_tag_shows_listing_and_page_banners_only_there():
    page = _page()
    _banner("Im Katalog", show_on=["katalog:products"])
    _banner("Auf der Seite", show_on=["seite:ueber-uns"])
    assert "Im Katalog" in _tag("katalog", "products")
    assert "Im Katalog" not in _tag("katalog", "promos")
    assert "Auf der Seite" in _tag("seite", page)
    assert "Auf der Seite" in _tag("seite", "ueber-uns")
    assert _tag("seite", "versand").strip() == ""


def _storefront_req(path, tenant):
    from django.contrib.messages.middleware import MessageMiddleware
    from django.contrib.sessions.middleware import SessionMiddleware

    request = RequestFactory().get(path)
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = tenant
    return request


def test_catalog_banner_on_the_listing_root_not_on_a_category():
    from apps.catalog.tests.factories import CategoryFactory
    from apps.promotions import public_views

    tenant = TenantFactory.build(name="Laden")
    CategoryFactory(slug="tee", name={"de": "Tee"})
    _banner("Katalog-Banner", show_on=["katalog:products"])
    root = public_views.product_list(_storefront_req("/sortiment/", tenant)).content.decode()
    assert "Katalog-Banner" in root
    cat = public_views.product_list(_storefront_req("/sortiment/tee/", tenant), slug="tee")
    assert "Katalog-Banner" not in cat.content.decode()
    promos = public_views.promotion_list(_storefront_req("/aktionen/", tenant)).content.decode()
    assert "Katalog-Banner" not in promos


def test_page_banner_on_its_content_page_and_on_about():
    from apps.core import content_page_views
    from apps.promotions import public_views

    tenant = TenantFactory.build(name="Laden")
    _page("liefer", "Lieferung")
    _page("ueber-uns", "Über uns")
    _banner("Seiten-Banner", show_on=["seite:liefer"])
    _banner("Wir-Banner", show_on=["seite:ueber-uns"])
    own = content_page_views.storefront_page(_storefront_req("/liefer/", tenant), slug="liefer")
    html = own.content.decode()
    assert "Seiten-Banner" in html and "Wir-Banner" not in html
    about = public_views.about_page(_storefront_req("/ueber-uns/", tenant)).content.decode()
    assert "Wir-Banner" in about and "Seiten-Banner" not in about


def test_listing_templates_place_the_catalog_banner():
    import pathlib

    for name, code in (
        ("products.html", "products"),
        ("service_index.html", "services"),
        ("booking_index.html", "services"),
        ("stay_index.html", "stays"),
        ("event_index.html", "events"),
        ("tour_index.html", "tours"),
        ("promotions_list.html", "promos"),
    ):
        text = pathlib.Path("templates/storefront", name).read_text()
        assert f'{{% place_banners "katalog" "{code}" %}}' in text, name
    for name, call in (
        ("content_page.html", '{% place_banners "seite" page %}'),
        ("about.html", '{% place_banners "seite" "ueber-uns" %}'),
        ("shipping_info.html", '{% place_banners "seite" "versand" %}'),
    ):
        assert call in pathlib.Path("templates/storefront", name).read_text(), name


# ───────────── окно «Wo zeigen» ─────────────


def _shop(pick, extra_off=()):
    tenant = _shop_tenant(extra_off)
    blocks = [{"key": "banner", "id": "bn1", "enabled": True, "data": {"pick": [str(pick)]}}]
    tenant.site_config = {"sections": [{"key": "hero"}], "page_blocks": {"info": blocks}}
    tenant.save()
    return tenant


def _raw(b, code="text"):
    from apps.core import aufbau_draft

    return (b.session.get(aufbau_draft.SESSION_KEY) or {}).get(code)


def test_window_kind_tiles_are_links_with_current():
    a = _banner("A")
    _page()
    b = Browser(_shop(a.pk))
    html = _panel(b.get("?seite=text&block=bn1&wo_art=seite"))
    tiles = re.findall(r"<a [^>]*data-schema-place-kind=\"(\w+)\"[^>]*>", html)
    assert "katalog" in tiles and "seite" in tiles
    current = re.findall(
        r"<a [^>]*data-schema-place-kind=\"(\w+)\"[^>]*aria-current=\"true\"", html
    )
    assert current == ["seite"]
    assert re.search(r'href="\?[^"]*wo_art=katalog[^"]*#schema-tab-places"', html)
    # выбранный вид — список его страниц без поиска; группа — fieldset с legend
    assert re.search(r"<fieldset[^>]*>\s*<legend[^>]*>Seite</legend>", html)
    assert 'value="seite:ueber-uns"' in html


def test_window_unknown_kind_is_ignored():
    a = _banner("A")
    b = Browser(_shop(a.pk))
    html = _panel(b.get("?seite=text&block=bn1&wo_art=zzz"))
    assert (
        'aria-current="true"'
        not in html.split("data-schema-places-kinds", 1)[-1].split("</ul>", 1)[0]
    )
    assert 'name="wo_add"' not in html


def test_window_adds_a_page_and_chip_names_it():
    a = _banner("A")
    _page()
    b = Browser(_shop(a.pk))
    b.post(seite="text", op="places", ref="bn1", value="add", wo_add="seite:ueber-uns")
    assert _raw(b)["show_on"] == {str(a.pk): ["seite:ueber-uns"]}
    html = _panel(b.get("?seite=text&block=bn1"))
    assert "Seite: Über uns" in html
    assert 'aria-label="Seite: Über uns entfernen"' in html
    # повтор — ничего не меняется
    b.post(seite="text", op="places", ref="bn1", value="add", wo_add="seite:ueber-uns")
    assert _raw(b)["show_on"] == {str(a.pk): ["seite:ueber-uns"]}


def test_window_adds_a_listing_by_kind():
    a = _banner("A")
    b = Browser(_shop(a.pk))
    html = _panel(b.get("?seite=text&block=bn1&wo_art=katalog"))
    assert re.search(r"<fieldset[^>]*>\s*<legend[^>]*>Katalog</legend>", html)
    assert 'value="katalog:products"' in html and 'value="katalog:promos"' in html
    b.post(seite="text", op="places", ref="bn1", value="add", wo_add="katalog:promos")
    html = _panel(b.get("?seite=text&block=bn1"))
    assert "Katalog: Aktionen" in html


def test_window_single_listing_is_one_post_tile():
    a = _banner("A")
    b = Browser(_shop(a.pk, extra_off=("promotions",)))
    html = _panel(b.get("?seite=text&block=bn1"))
    form = re.search(
        r"<form method=\"post\"[^>]*data-schema-place-only[^>]*>.*?</form>", html, re.S
    )
    assert form, "одна плитка «Katalog» — POST-кнопка без второго шага"
    assert 'name="wo_add" value="katalog:products"' in form.group(0)
    assert re.search(
        r'<button[^>]*name="value" value="add"[^>]*>\s*Katalog\s*</button>', form.group(0)
    )
    b.post(seite="text", op="places", ref="bn1", value="add", wo_add="katalog:products")
    assert _raw(b)["show_on"] == {str(a.pk): ["katalog:products"]}
    assert ">Katalog<" in _panel(b.get("?seite=text&block=bn1"))


def test_window_refuses_unpublished_page_and_inactive_listing():
    """IDOR: черновая страница и листинг выключенного модуля — отказ `banner_place`."""
    a = _banner("A")
    _page("entwurf", "Entwurf", published=False)
    b = Browser(_shop(a.pk))
    for value in ("seite:entwurf", "katalog:services", "katalog:unknown", "seite:../x"):
        _resp, msgs = b.post(seite="text", op="places", ref="bn1", value="add", wo_add=value)
        assert msgs and "nicht öffentlich" in msgs[0], value
    assert _raw(b) is None


def test_window_chip_of_a_gone_page_says_not_available():
    a = _banner("A", show_on=["seite:weg", "katalog:services"])
    b = Browser(_shop(a.pk))
    html = _panel(b.get("?seite=text&block=bn1"))
    assert html.count("Nicht mehr verfügbar") >= 2


def test_window_remove_then_abbrechen_restores():
    a = _banner("A", show_on=["seite:ueber-uns"])
    _page()
    b = Browser(_shop(a.pk))
    page = b.get("?seite=text&block=bn1")
    token = re.search(r'name="wopen" value="([A-Za-z0-9_-]+)"', _panel(page)).group(1)
    b.post(seite="text", op="places", ref="bn1", value="del:seite:ueber-uns", wopen=token)
    assert _raw(b)["show_on"] == {str(a.pk): []}
    _resp, msgs = said(*b.post(seite="text", op="revert", ref="bn1", wopen=token))
    assert msgs == ["Änderungen an diesem Block zurückgenommen."]
    a.refresh_from_db()
    assert a.show_on == ["seite:ueber-uns"]
    assert "Seite: Über uns" in _panel(b.get("?seite=text&block=bn1"))


def test_window_save_writes_new_places():
    a = _banner("A")
    _page()
    b = Browser(_shop(a.pk))
    b.post(seite="text", op="places", ref="bn1", value="add", wo_add="seite:ueber-uns")
    b.post(seite="text", op="places", ref="bn1", value="add", wo_add="katalog:products")
    _resp, msgs = b.post(seite="text", op="save")
    assert msgs == ["Gespeichert."]
    a.refresh_from_db()
    assert a.show_on == ["seite:ueber-uns", "katalog:products"]


# ───────────── ревью 23b ─────────────

_REVIEW = pytest.mark.xfail(strict=True, reason="ревью 23b — правка следующим коммитом")


@_REVIEW
def test_rename_place_locks_banner_rows():
    """DB MEDIUM: чтение-правка-запись `show_on` — под `select_for_update`."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    _banner(show_on=["seite:alt"])
    with CaptureQueriesContext(connection) as ctx:
        assert banners.rename_place("seite:alt", "seite:neu") == 1
    assert any("FOR UPDATE" in q["sql"] for q in ctx.captured_queries)


@_REVIEW
def test_page_rename_rolls_back_when_the_banner_step_fails():
    """Сбой шага баннеров не оставляет `seite:<старый>` молча: адрес страницы не меняется,
    владелец видит ошибку."""
    from unittest import mock

    from django.db import DatabaseError

    page = _page("liefer", "Lieferung")
    b = _banner(show_on=["seite:liefer"])
    with (
        mock.patch.object(banners, "rename_place", side_effect=DatabaseError("x")),
        pytest.raises(content_pages.PageError),
    ):
        content_pages.save_page(
            page, title="Lieferung", slug="lieferung", body="", is_published=True
        )
    assert ContentPage.objects.get(pk=page.pk).slug == "liefer"
    b.refresh_from_db()
    assert b.show_on == ["seite:liefer"]


@_REVIEW
def test_page_delete_keeps_the_page_when_the_banner_step_fails():
    from unittest import mock

    from django.contrib.messages import get_messages
    from django.db import DatabaseError

    from apps.core import content_page_views

    tenant = _shop_tenant()
    page = _page("liefer", "Lieferung")
    _banner(show_on=["seite:liefer"])
    req = _req(method="post", user=owner_user(), tenant=tenant)
    with mock.patch.object(banners, "rename_place", side_effect=DatabaseError("x")):
        content_page_views.page_delete(req, pk=page.pk)
    assert ContentPage.objects.filter(pk=page.pk).exists()
    levels = [m.level_tag for m in get_messages(req)]
    assert levels == ["error"]


@_REVIEW
def test_unpublished_about_page_shows_no_page_banner():
    """django MEDIUM: витрина — то же правило, что `place_labels` (только опубликованная)."""
    from apps.promotions import public_views

    tenant = TenantFactory.build(name="Laden")
    _page("ueber-uns", "Über uns", published=False)
    _banner("Wir-Banner", show_on=["seite:ueber-uns"])
    about = public_views.about_page(_storefront_req("/ueber-uns/", tenant)).content.decode()
    assert "Wir-Banner" not in about


@_REVIEW
def test_shipping_page_banner_needs_a_published_page():
    import pathlib

    text = pathlib.Path("templates/storefront/shipping_info.html").read_text()
    assert '{% if seite_page %}{% place_banners "seite" "versand" %}{% endif %}' in text


@_REVIEW
def test_window_alle_tile_undoes_the_kind():
    a = _banner("A")
    _page()
    b = Browser(_shop(a.pk))
    html = _panel(b.get("?seite=text&block=bn1"))
    alle = re.search(r"<a [^>]*data-schema-place-kind=\"\"[^>]*>\s*Alle\s*</a>", html)
    assert alle and 'aria-current="true"' in alle.group(0)
    assert "wo_art" not in alle.group(0)
    html = _panel(b.get("?seite=text&block=bn1&wo_art=seite"))
    alle = re.search(r"<a [^>]*data-schema-place-kind=\"\"[^>]*>", html)
    assert alle and "aria-current" not in alle.group(0)
    assert re.search(r'<span aria-hidden="true">＋</span>\s*Ort hinzufügen', html)


@_REVIEW
def test_window_single_listing_tile_reads_as_add():
    a = _banner("A")
    b = Browser(_shop(a.pk, extra_off=("promotions",)))
    html = _panel(b.get("?seite=text&block=bn1"))
    assert re.search(
        r'<button[^>]*data-schema-place-kind-add[^>]*><span aria-hidden="true">＋</span>'
        r"\s*Katalog</button>",
        html,
    )


@_REVIEW
def test_window_results_get_the_focus_anchor():
    a = _banner("A")
    _page()
    b = Browser(_shop(a.pk))
    html = _panel(b.get("?seite=text&block=bn1&wo_art=seite"))
    assert re.search(r'id="schema-tab-places-results"[^>]*tabindex="-1"', html)
    assert re.search(r'href="\?[^"]*wo_art=katalog[^"]*#schema-tab-places-results"', html)
    assert 'action="#schema-tab-places-results"' in html


@_REVIEW
def test_places_panel_reads_listings_once_and_no_kinds_when_full():
    from unittest import mock

    a = _banner("A", show_on=["katalog:products"])
    b = Browser(_shop(a.pk))
    with mock.patch.object(banners, "_listings", wraps=banners._listings) as spy:
        b.get("?seite=text&block=bn1&wo_art=katalog&wo=kat")
    # окно (подписи библиотеки) + панель «Wo zeigen» — по разу
    assert spy.call_count <= 2
    full = [f"category:x{i}" for i in range(banners.SHOW_ON_MAX)]
    Banner.objects.filter(pk=a.pk).update(show_on=full)
    with mock.patch.object(banners, "place_kinds", wraps=banners.place_kinds) as kinds:
        b.get("?seite=text&block=bn1")
    assert not kinds.called


def test_listing_places_url_names_resolve():
    """LOW: url-name `LISTING_PLACES` — живые маршруты витрины (замок от опечатки)."""
    from django.urls import reverse

    for code, (url_name, _module) in banners.LISTING_PLACES.items():
        assert reverse(url_name), code

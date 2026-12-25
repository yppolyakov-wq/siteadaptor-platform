"""FB-34.20.1: устройство страниц (`design.layout`) и тема (`design.look`) — раздельно.

Устройство объявляет сборка и пишет только её выбор; тема его не трогает; сайт без ключа
рисуется как раньше (план `docs/fb34-restaurant-a-plan-2026-12-25.md` §2)."""

import re
from types import SimpleNamespace

import pytest
from django.contrib.messages import get_messages
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory

from apps.core import design_page
from apps.promotions import public_views
from apps.tenants import demo_kits, siteconfig, sitetemplates
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _restaurant(**kw):
    return TenantFactory(business_type="restaurant", **kw)


def _design(tenant):
    return Tenant.objects.get(pk=tenant.pk).site_config.get("design")


def _req(path, tenant, method="get", data=None, session=None):
    request = getattr(RequestFactory(), method)(path, data or {})
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.session.update(session or {})
    request.user = SimpleNamespace(is_authenticated=True)
    request.tenant = tenant
    return request


def _home(tenant, query="", session=None):
    return public_views.storefront_home(_req("/" + query, tenant, session=session)).content.decode()


def _add_theme(monkeypatch, key="testthema", layout="speisekarte"):
    """Вторая тема того же устройства (в реестре она появится у «Lieferung»)."""
    fam = {**sitetemplates.get_look_family("speisekarte"), "key": key, "accent": "#112233"}
    fam["layout"] = layout
    monkeypatch.setattr(sitetemplates, "LOOK_FAMILIES", [*sitetemplates.LOOK_FAMILIES, fam])
    monkeypatch.setitem(sitetemplates._FAMILY_BY_KEY, key, fam)


# ── хранение ──────────────────────────────────────────────────────────────────


def test_normalize_keeps_a_known_layout_and_drops_the_rest():
    def layout(value):
        return (siteconfig.normalize({"design": {"look": "klar", "layout": value}})["design"]).get(
            "layout"
        )

    assert layout("speisekarte") == "speisekarte"
    for junk in ("junk", "", None, 5, ["speisekarte"], {"a": 1}, "katalog"):
        assert layout(junk) is None, junk
    assert siteconfig.normalize({"design": {"layout": "speisekarte"}})["design"] == {
        "layout": "speisekarte"
    }
    assert "design" not in siteconfig.normalize({"design": {"layout": "junk"}})


def test_layouts_come_from_the_bundles_only():
    declared = {b["layout"] for b in sitetemplates.BUNDLES if b.get("layout")}
    assert sitetemplates.layout_keys() == declared and "speisekarte" in declared
    for fam in sitetemplates.LOOK_FAMILIES:
        assert fam.get("layout", "speisekarte") in declared, fam["key"]
    # сборка устройства красится темой, которая под это устройство предложена
    for b in sitetemplates.BUNDLES:
        if b.get("layout"):
            assert sitetemplates.look_fits(sitetemplates.get_look_family(b["look"]), b["layout"])


# ── кто пишет ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("rebuild", [True, False])
def test_choosing_a_design_writes_and_clears_the_layout(rebuild):
    tenant = _restaurant()
    assert sitetemplates.apply_bundle(tenant, "speisekarte", rebuild_home=rebuild)
    assert _design(tenant) == {
        "look": "speisekarte",
        "bundle": "speisekarte",
        "layout": "speisekarte",
    }
    once = Tenant.objects.get(pk=tenant.pk).site_config
    sitetemplates.apply_bundle(tenant, "speisekarte", rebuild_home=rebuild)
    assert Tenant.objects.get(pk=tenant.pk).site_config == once
    sitetemplates.apply_bundle(tenant, "deal_neon", rebuild_home=rebuild)
    assert _design(tenant) == {"look": "neon", "bundle": "deal_neon"}


def test_theme_keeps_the_layout(monkeypatch):
    _add_theme(monkeypatch)
    tenant = _restaurant()
    sitetemplates.apply_bundle(tenant, "speisekarte")
    sections = Tenant.objects.get(pk=tenant.pk).site_config["sections"]
    for look in ("testthema", "klar"):
        sitetemplates.apply_look(tenant, look)
        assert _design(tenant) == {
            "look": look,
            "bundle": "speisekarte",
            "layout": "speisekarte",
        }
        assert Tenant.objects.get(pk=tenant.pk).site_config["sections"] == sections
    assert Tenant.objects.get(pk=tenant.pk).primary_color == sitetemplates.look_accent(
        "restaurant", "klar"
    )
    plain = _restaurant()
    sitetemplates.apply_look(plain, "warm")
    assert _design(plain) == {"look": "warm"}


def test_own_accent_of_a_theme_needs_no_palette_row(monkeypatch):
    _add_theme(monkeypatch)
    for business_type in ("restaurant", "bakery", "unbekannt"):
        assert sitetemplates.look_accent(business_type, "testthema") == "#112233"
    size = len(sitetemplates.ARCHETYPE_LOOK_ACCENTS["restaurant"])
    for at, family in enumerate(sitetemplates.LOOK_FAMILIES):
        assert family.get("accent") or at < size, family["key"]
        for business_type, _label in Tenant.BUSINESS_TYPES:
            accent = sitetemplates.look_accent(business_type, family["key"])
            assert re.fullmatch(r"#[0-9a-f]{6}", accent), (business_type, family["key"])


def test_demo_kit_carries_the_layout_of_its_bundle(monkeypatch):
    from dataclasses import replace

    kit = replace(demo_kits.KITS["restaurant"], look="speisekarte", bundle="speisekarte")
    monkeypatch.setitem(demo_kits.KITS, "restaurant", kit)
    tenant = _restaurant(schema_name="public")
    assert demo_kits.apply_kit(tenant, "restaurant") is True
    assert _design(tenant) == {
        "look": "speisekarte",
        "bundle": "speisekarte",
        "layout": "speisekarte",
    }


def test_demo_kit_keeps_its_own_theme_over_the_theme_of_the_bundle():
    """Тема кита главнее темы сборки — демо не перекрашиваются; устройства у них нет."""
    key, kit = next(
        (key, kit)
        for key, kit in demo_kits.KITS.items()
        if kit.look and kit.bundle and sitetemplates.get_bundle(kit.bundle)["look"] != kit.look
    )
    tenant = TenantFactory(business_type=kit.business_type, schema_name="public")
    assert demo_kits.apply_kit(tenant, key) is True
    assert _design(tenant) == {"look": kit.look, "bundle": kit.bundle}


# ── показ ────────────────────────────────────────────────────────────────────


def test_body_names_the_layout_only_when_it_is_set():
    tenant = _restaurant()
    assert "data-sf-layout" not in _home(tenant)
    assert ' data-sf-layout="speisekarte"' in _home(tenant, "?preview=1&bundle=speisekarte")
    sitetemplates.apply_bundle(tenant, "speisekarte")
    tenant.refresh_from_db()
    html = _home(tenant)
    assert ' data-sf-layout="speisekarte"' in html and ' data-sf-look="speisekarte"' in html


def test_preview_equals_applying():
    """Предпросмотр темы сохраняет устройство, предпросмотр обычной сборки его снимает."""
    tenant = _restaurant()
    sitetemplates.apply_bundle(tenant, "speisekarte")
    tenant.refresh_from_db()
    html = _home(tenant, "?preview=1&look=klar")
    assert ' data-sf-layout="speisekarte"' in html and ' data-sf-look="klar"' in html
    assert "data-sf-layout" not in _home(tenant, "?preview=1&look=neon&bundle=deal_neon")
    assert _design(tenant)["layout"] == "speisekarte"  # предпросмотр ничего не пишет


def test_explicit_theme_of_a_preview_stays_with_a_new_layout():
    tenant = _restaurant()
    html = _home(tenant, "?preview=1&look=warm&bundle=speisekarte")
    assert ' data-sf-layout="speisekarte"' in html and ' data-sf-look="warm"' in html


@pytest.mark.parametrize("look", ["klar", "warm"])
def test_theme_leaves_header_and_banner_of_the_layout_alone(look):
    """Шапка и баннер — часть устройства: тема красит, предпросмотр показывает то же."""
    tenant = _restaurant()
    sitetemplates.apply_bundle(tenant, "speisekarte")
    tenant.refresh_from_db()
    before = siteconfig.normalize(tenant.site_config)
    preview = _home(tenant, f"?preview=1&look={look}")
    assert "data-sf-menu-row" in preview
    sitetemplates.apply_look(tenant, look)
    tenant.refresh_from_db()
    after = siteconfig.normalize(tenant.site_config)
    assert (after["nav"], after["hero_style"]) == (before["nav"], before["hero_style"])
    assert after["font"] == sitetemplates.get_look_family(look)["font"]
    assert "data-sf-menu-row" in _home(tenant)
    # без устройства тема, как и раньше, приносит свою шапку
    plain = _restaurant()
    sitetemplates.apply_look(plain, look)
    family = sitetemplates.get_look_family(look)
    assert Tenant.objects.get(pk=plain.pk).site_config["nav"]["style"] == family["nav_style"]


def test_theme_of_another_layout_is_refused_everywhere():
    tenant = _restaurant()
    before = Tenant.objects.get(pk=tenant.pk).site_config
    assert sitetemplates.apply_look(tenant, "speisekarte") is False
    assert "data-sf-look" not in _home(tenant, "?preview=1&look=speisekarte")
    assert Tenant.objects.get(pk=tenant.pk).site_config == before
    sitetemplates.apply_bundle(tenant, "speisekarte")
    tenant.refresh_from_db()
    assert sitetemplates.apply_look(tenant, "katalog") is False
    assert ' data-sf-look="speisekarte"' in _home(tenant, "?preview=1&look=katalog")
    html = _home(tenant, "?preview=1&look=katalog&bundle=speisekarte")
    assert ' data-sf-look="speisekarte"' in html


def test_site_template_takes_the_layout_off():
    tenant = _restaurant()
    sitetemplates.apply_bundle(tenant, "speisekarte")
    assert sitetemplates.apply_template(tenant, "gastro")
    assert _design(tenant) is None
    # без устройства ключ `design` шаблон не трогает — как раньше
    sitetemplates.apply_bundle(tenant, "deal_neon")
    sitetemplates.apply_template(tenant, "gastro")
    assert _design(tenant) == {"look": "neon", "bundle": "deal_neon"}


def test_demo_switch_shows_the_layout_without_writing():
    from apps.core import demo_switch

    tenant = _restaurant(slug=demo_kits.KITS["restaurant"].subdomain or "restaurant")
    assert demo_switch.is_demo_tenant(tenant)
    html = _home(tenant, session={demo_switch.SESSION_KEY: "speisekarte"})
    assert ' data-sf-layout="speisekarte"' in html
    assert "layout" not in (_design(tenant) or {})


# ── экран «Design» ───────────────────────────────────────────────────────────


def _keys(looks):
    return [lk["key"] for lk in looks]


def test_themes_are_offered_under_their_layout(monkeypatch):
    _add_theme(monkeypatch)
    plain = _keys(sitetemplates.looks_for("restaurant"))
    assert "speisekarte" not in plain and "testthema" not in plain and "katalog" in plain
    inside = _keys(sitetemplates.looks_for("restaurant", "speisekarte"))
    # свои темы устройства — первыми; «Katalog» сам включает свои страницы и не смешивается
    assert inside[:2] == ["speisekarte", "testthema"]
    assert "katalog" not in inside and "klar" in inside


def _post(tenant, **data):
    request = _req("/dashboard/design/", tenant, "post", data)
    design_page.design_view(request)
    return [str(m) for m in get_messages(request)]


def test_design_screen_refuses_a_theme_of_another_layout():
    tenant = _restaurant()
    before = Tenant.objects.get(pk=tenant.pk).site_config
    assert _post(tenant, look="speisekarte") == ["Dieses Design gibt es nicht."]
    assert Tenant.objects.get(pk=tenant.pk).site_config == before
    sitetemplates.apply_bundle(tenant, "speisekarte")
    tenant.refresh_from_db()
    before = Tenant.objects.get(pk=tenant.pk).site_config
    assert _post(tenant, look="katalog") == ["Dieses Design gibt es nicht."]
    assert Tenant.objects.get(pk=tenant.pk).site_config == before
    assert _post(tenant, look="warm") == ["Design übernommen."]
    assert _design(tenant)["layout"] == "speisekarte"


def test_wizard_ignores_a_theme_of_another_layout():
    from apps.core import setup_steps

    tenant = _restaurant()
    before = Tenant.objects.get(pk=tenant.pk).site_config
    request = _req(
        "/dashboard/setup/", tenant, "post", {"look": "speisekarte", "template": "gastro"}
    )
    setup_steps._post_template(request)
    assert [str(m) for m in get_messages(request)] == ["Dieses Design gibt es nicht."]
    assert Tenant.objects.get(pk=tenant.pk).site_config == before


def test_confirmation_names_the_new_page_structure_and_cancel_writes_nothing():
    tenant = _restaurant()
    before = Tenant.objects.get(pk=tenant.pk).site_config

    def row(key):
        rows = design_page.design_changes(tenant, key)
        return next((r for r in rows if r["label"] == "Aufbau der Seiten"), None)

    assert row("speisekarte") == {
        "label": "Aufbau der Seiten",
        "old": "Standard",
        "new": "Speisekarte",
        "swatch": False,
    }
    assert row("deal_neon") is None
    body = design_page.design_view(
        _req("/dashboard/design/?confirm=speisekarte", tenant)
    ).content.decode()
    assert "data-design-confirm" in body and "Aufbau der Seiten" in body
    assert Tenant.objects.get(pk=tenant.pk).site_config == before
    sitetemplates.apply_bundle(tenant, "speisekarte")
    tenant.refresh_from_db()
    assert row("speisekarte") is None
    assert row("deal_neon")["new"] == "Standard"


def _wizard(tenant, **data):
    from apps.core import setup_steps

    request = _req("/dashboard/setup/", tenant, "post", data)
    return setup_steps._post_template(request), [str(m) for m in get_messages(request)]


def test_wizard_keeps_a_chosen_design_when_nothing_is_picked():
    """«Weiter» на слайде «Stil» без выбора не снимает дизайн: ни один шаблон не отмечен."""
    from django.template.loader import render_to_string

    from apps.core import setup_steps

    tenant = _restaurant()

    def checked():
        request = _req("/dashboard/setup/", tenant)
        ctx = {"step": "stil", **setup_steps._ctx_template(request)}
        return render_to_string("tenant/setup/_step_stil.html", ctx, request).count(" checked ")

    assert checked() == 1  # новый сайт: первый шаблон предложен, как прежде
    sitetemplates.apply_bundle(tenant, "speisekarte")
    tenant.refresh_from_db()
    assert checked() == 0
    before = Tenant.objects.get(pk=tenant.pk).site_config
    assert _wizard(tenant) == (None, [])
    assert Tenant.objects.get(pk=tenant.pk).site_config == before


@pytest.mark.parametrize("name", ["bundle", "look", "template"])
def test_wizard_stays_on_the_slide_when_the_choice_is_refused(name):
    tenant = _restaurant()
    before = Tenant.objects.get(pk=tenant.pk).site_config
    data = {"template": "gastro", name: "gibt-es-nicht"}
    assert _wizard(tenant, **data) == (False, ["Dieses Design gibt es nicht."])
    assert _wizard(tenant, **data, action="live") == (False, [])  # превью сообщения не копит
    assert Tenant.objects.get(pk=tenant.pk).site_config == before


def test_site_template_keeps_a_theme_that_fits_without_the_layout():
    tenant = _restaurant()
    sitetemplates.apply_bundle(tenant, "speisekarte")
    sitetemplates.apply_look(tenant, "warm")
    sitetemplates.apply_template(tenant, "gastro")
    assert _design(tenant) == {"look": "warm"}


def test_every_demo_kit_pairs_a_fitting_theme_and_layout():
    for key, kit in demo_kits.KITS.items():
        bundle = sitetemplates.get_bundle(kit.bundle) if kit.bundle else None
        look = kit.look or (bundle or {}).get("look")
        if look:
            layout = (bundle or {}).get("layout", "")
            assert sitetemplates.look_fits(sitetemplates.get_look_family(look), layout), key


def test_stale_layout_key_is_no_layout():
    assert sitetemplates.layout_of({"design": {"layout": "gibt-es-nicht"}}) == ""
    assert sitetemplates.layout_of({"design": {"layout": ["x"]}}) == ""


def test_both_screens_pass_the_layout_to_the_theme_list():
    """Ревью .1: устройство в список тем передают сами экраны, а не только функция."""
    from apps.core import setup_steps

    def offered(tenant):
        html = design_page.design_view(
            _req("/dashboard/design/?tab=fertig&alle=1", tenant)
        ).content.decode()
        wizard = _keys(setup_steps._ctx_template(_req("/dashboard/setup/", tenant))["looks"])
        return html, wizard

    tenant = _restaurant()
    html, wizard = offered(tenant)
    assert (
        'type="hidden" name="look" value="speisekarte"' not in html and "speisekarte" not in wizard
    )
    sitetemplates.apply_bundle(tenant, "speisekarte")
    tenant.refresh_from_db()
    html, wizard = offered(tenant)
    assert 'type="hidden" name="look" value="speisekarte"' in html and wizard[0] == "speisekarte"
    assert 'type="hidden" name="look" value="katalog"' not in html and "katalog" not in wizard


def test_theme_is_checked_against_the_stored_layout():
    """Ревью .1: соседняя вкладка сменила устройство — решает строка в базе, не старый объект."""
    stale = _restaurant()
    sitetemplates.apply_bundle(Tenant.objects.get(pk=stale.pk), "speisekarte")
    assert stale.site_config.get("design") is None
    assert sitetemplates.apply_look(stale, "katalog") is False
    assert _design(Tenant.objects.get(pk=stale.pk))["look"] == "speisekarte"


def test_speisekarte_look_survives_apply_and_normalize():
    tenant = _restaurant()
    sitetemplates.apply_bundle(tenant, "speisekarte")
    tenant.refresh_from_db()
    cfg = siteconfig.normalize(tenant.site_config)
    look = sitetemplates.get_look_family("speisekarte")
    for part in ("site_defaults", "typography"):
        for key, value in (look.get(part) or {}).items():
            assert cfg[part].get(key) == value, (part, key)


@pytest.mark.parametrize("key", ["katalog", "klassik", "theke"])
def test_looks_with_their_own_pages_stay_away_from_the_menu_card(key):
    """Стык с `main`: темы, которые сами включают свои страницы, под «Speisekarte» не встают —
    ни в списке, ни в предпросмотре."""
    from types import SimpleNamespace

    from apps.core import demo_switch

    assert not sitetemplates.look_fits(sitetemplates.get_look_family(key), "speisekarte")
    assert sitetemplates.look_fits(sitetemplates.get_look_family(key), "")

    def seen(design):
        return demo_switch.overlay_look(
            SimpleNamespace(
                GET={"preview": "1", "look": key},
                session={},
                tenant=SimpleNamespace(site_config={"design": design}, is_demo=False),
            )
        )

    assert seen({"layout": "speisekarte", "look": "speisekarte"}) == ""
    assert seen({}) == key

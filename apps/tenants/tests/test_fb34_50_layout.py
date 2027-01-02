"""FB-34.50.1: устройство «Preisliste» салона — своя сборка и тема поверх `design.layout`.

Общие правила ключа держит `test_fb34_20_layout.py`; здесь — только запись салона."""

from types import SimpleNamespace

import pytest
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory

from apps.promotions import public_views
from apps.tenants import siteconfig, sitetemplates
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

KEY = "salon_preise"


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _salon(**kw):
    return TenantFactory(business_type="friseur", **kw)


def _home(tenant, query=""):
    request = RequestFactory().get("/" + query)
    SessionMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=True)
    request.tenant = tenant
    return public_views.storefront_home(request).content.decode()


def test_salon_design_writes_its_layout_and_theme():
    tenant = _salon()
    assert sitetemplates.apply_bundle(tenant, KEY)
    fresh = Tenant.objects.get(pk=tenant.pk)
    assert fresh.site_config["design"] == {"look": KEY, "bundle": KEY, "layout": KEY}
    assert fresh.primary_color == sitetemplates.get_look_family(KEY)["accent"]
    assert siteconfig.normalize(fresh.site_config)["design"]["layout"] == KEY


def test_salon_theme_survives_normalize():
    tenant = _salon()
    sitetemplates.apply_bundle(tenant, KEY)
    cfg = siteconfig.normalize(Tenant.objects.get(pk=tenant.pk).site_config)
    family = sitetemplates.get_look_family(KEY)
    assert cfg["font"] == family["font"]
    for part in ("site_defaults", "typography"):
        for key, value in family[part].items():
            assert cfg[part].get(key) == value, (part, key)


def test_salon_home_keeps_owner_blocks_and_ends_with_contact():
    """Включено всё, что бывает: чужое салону уходит, своё владельца остаётся, контакты — последние."""
    tenant = _salon()
    rows = [{"key": key, "enabled": True} for key, *_rest in siteconfig.SECTIONS]
    Tenant.objects.filter(pk=tenant.pk).update(site_config={"sections": rows})
    tenant.refresh_from_db()

    def shown(cfg):
        return [r["key"] for r in cfg["sections"] if r["enabled"]]

    expected = ["hero", "services", "team", "about", "anfrage", "blog", "faq", "cta", "contact"]
    preview = sitetemplates.apply_preview_bundle(siteconfig.normalize(tenant.site_config), KEY)
    assert shown(preview) == expected
    sitetemplates.apply_bundle(tenant, KEY)
    tenant.refresh_from_db()
    assert shown(siteconfig.normalize(tenant.site_config)) == expected


def test_salon_design_is_offered_to_salons_only():
    def offered(kind):
        return [b["key"] for b in sitetemplates.bundles_for(kind)]

    assert KEY in offered("friseur")
    assert KEY not in offered("bakery")
    # тема — только под своим устройством, в том числе не под чужим
    for layout, visible in (("", False), ("speisekarte", False), (KEY, True)):
        keys = [f["key"] for f in sitetemplates.looks_for("friseur", layout)]
        assert (KEY in keys) is visible, layout


def test_layout_config_follows_the_preview():
    tenant = _salon()
    cfg = siteconfig.normalize(tenant.site_config)

    def layout(query):
        request = RequestFactory().get("/termin/" + query)
        request.tenant = tenant
        return sitetemplates.layout_of(sitetemplates.layout_config(request, cfg))

    assert layout("") == ""
    assert layout(f"?bundle={KEY}") == ""  # без preview=1 чужой адрес страницу не меняет
    assert layout(f"?preview=1&bundle={KEY}") == KEY
    # на сайте с устройством предпросмотр обычного дизайна его снимает
    cfg = siteconfig.normalize({**cfg, "design": {"layout": KEY}})
    assert layout("") == KEY
    assert layout("?preview=1&bundle=deal_neon") == ""


def test_body_carries_the_layout_only_after_the_choice():
    tenant = _salon()
    assert "data-sf-layout" not in _home(tenant)
    assert f' data-sf-layout="{KEY}"' in _home(tenant, f"?preview=1&bundle={KEY}")
    sitetemplates.apply_bundle(tenant, KEY)
    tenant.refresh_from_db()
    assert f' data-sf-layout="{KEY}"' in _home(tenant)


def test_list_view_of_the_salon_leaves_with_its_design():
    """Прайс услуг приносит дизайн — другой дизайн получает прежние карточки, а не чужой прайс."""
    tenant = _salon()
    for rebuild in (True, False):
        sitetemplates.apply_bundle(tenant, KEY, rebuild_home=rebuild)
        tenant.refresh_from_db()
        assert tenant.site_config["service_index_layout"]["preset"] == "preisliste"
        preview = sitetemplates.apply_preview_bundle(
            siteconfig.normalize(tenant.site_config), "fokus"
        )
        assert "service_index_layout" not in preview
        sitetemplates.apply_bundle(tenant, "fokus", rebuild_home=rebuild)
        tenant.refresh_from_db()
        assert "service_index_layout" not in tenant.site_config
    # выбранный владельцем вид другой сборкой не снимается
    tenant.site_config = {**tenant.site_config, "service_index_layout": {"preset": "cols3"}}
    tenant.save()
    sitetemplates.apply_bundle(tenant, "fokus")
    tenant.refresh_from_db()
    assert tenant.site_config["service_index_layout"]["preset"] == "cols3"


def test_salon_theme_leaves_cards_to_the_dark_theme():
    """Жёсткий белый фон карточки (`--sf-bg`) в тёмной теме прятал светлый текст акций."""
    assert "card_bg" not in sitetemplates.get_look_family(KEY)["site_defaults"]

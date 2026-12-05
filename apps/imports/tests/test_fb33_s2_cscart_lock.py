"""FB-33 стопка 20, срез S2 (19-cscart-lock): `apply_design` пишет `site_config` под
блокировкой `Tenant` — правка, сделанная другим писателем во время переноса (сеть картинок
идёт долго), не теряется."""

import pytest

from apps.imports import cscart
from apps.imports.tests.test_cscart import _jpeg, _logo_png, _site_with_home


@pytest.mark.django_db
def test_apply_design_keeps_concurrent_site_config_edit():
    from apps.tenants.models import Tenant
    from apps.tenants.tests.factories import TenantFactory

    site = _site_with_home()
    tenant = TenantFactory(schema_name="public")
    tenant.site_config, tenant.logo_url = {}, ""
    tenant.save(update_fields=["site_config", "logo_url"])
    edited = []

    def fetch_image(url):
        if not edited:  # другой писатель (кабинет) сохраняет настройку посреди переноса
            fresh = Tenant.objects.get(pk=tenant.pk)
            fresh.site_config = {**(fresh.site_config or {}), "about_text": "Von nebenan"}
            fresh.save(update_fields=["site_config"])
            edited.append(url)
        return _logo_png() if "logos" in url else _jpeg()

    cscart.apply_design(tenant, site, fetch_image=fetch_image)
    assert edited
    stored = Tenant.objects.get(pk=tenant.pk).site_config
    assert stored.get("about_text") == "Von nebenan"
    assert stored.get("heroes")  # и сам перенос записан
    assert tenant.site_config == stored  # объект в памяти — то, что в базе


@pytest.mark.django_db
def test_apply_design_keeps_concurrent_page_block_edit_on_other_host():
    """Ревью S2: `page_blocks` сливается по хостам — перенос меняет «Über uns» (`info`:
    текст «Versand» уходит на свою страницу), а правка владельца на другом хосте, сохранённая
    посреди переноса, остаётся."""
    from apps.tenants.models import Tenant
    from apps.tenants.tests.factories import TenantFactory

    site = _site_with_home()
    legacy = {
        "key": "text",
        "enabled": True,
        "data": {
            "title": "Versand",
            "body": cscart.strip_dangling(cscart.html_to_text(site.pages["versand"])),
        },
    }
    own = {"key": "text", "id": "own", "data": {"title": "Eigen", "body": "Mein Text"}}
    tenant = TenantFactory(schema_name="public")
    tenant.site_config, tenant.logo_url = {"page_blocks": {"info": [legacy, own]}}, ""
    tenant.save(update_fields=["site_config", "logo_url"])
    host = "seite:impressum-alt"
    mine = {"key": "text", "id": "nebenan", "data": {"title": "Nebenan", "body": "Neu"}}
    edited = []

    def fetch_image(url):
        if not edited:  # владелец сохраняет блоки своей страницы посреди переноса
            fresh = Tenant.objects.get(pk=tenant.pk)
            cfg = dict(fresh.site_config or {})
            cfg["page_blocks"] = {**(cfg.get("page_blocks") or {}), host: [mine]}
            fresh.site_config = cfg
            fresh.save(update_fields=["site_config"])
            edited.append(url)
        return _logo_png() if "logos" in url else _jpeg()

    cscart.apply_design(tenant, site, fetch_image=fetch_image)
    assert edited
    blocks = Tenant.objects.get(pk=tenant.pk).site_config["page_blocks"]
    assert [b.get("id") for b in blocks.get(host) or []] == ["nebenan"]
    bodies = [(b.get("data") or {}).get("body") for b in blocks["info"]]
    assert legacy["data"]["body"] not in bodies and "Mein Text" in bodies  # перенос записан

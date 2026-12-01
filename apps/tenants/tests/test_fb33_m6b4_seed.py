"""FB-33 M6b4 «сидеры» (план M6 §7.6, §11, замок §15 №104): кит превращает хосты своих
категорий, акций и групп в структуры объектов писателем (`candidate(legacy=True)` →
`write_system(caller="seed")`) и убирает их из конфига — новых старых хостов сидер не
создаёт (§4.4 №1); демо-переводы блоков хоста едут в копию; `SEEDER_VERSION` поднят."""

import pytest

from apps.catalog.models import Category
from apps.core import object_structure as os_
from apps.tenants import demo_i18n, demo_kits
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

_XFAIL = pytest.mark.xfail(strict=True, reason="M6b4: кит пишет структуры — следующий коммит")

TEXT = {"title": "Willkommen im Laden", "body": "Frisch jeden Tag."}


def _kit(monkeypatch):
    kit = demo_kits.DemoKit(
        key="t_m6b4",
        label="M6b4 Test",
        business_type="retail",
        accent="#16a34a",
        hero_image_kw="shop",
        hero_title="Laden",
        hero_text="Test",
        about_title="Über",
        about_text="x",
        seed_records=True,
        enabled_locales=["de", "en"],
        categories=[
            ("Kiste", "kiste", [demo_kits._p("Keks", "2.00", "", "vegan")]),
            ("Andere", "andere", [demo_kits._p("Brot", "3.00", "", "vegan")]),
        ],
        page_blocks={"catalog:kiste": [("text", dict(TEXT))]},
    )
    monkeypatch.setitem(demo_kits.KITS, kit.key, kit)
    monkeypatch.setitem(
        demo_i18n._MAPS,
        "en",
        {**demo_i18n._map("en"), TEXT["title"]: "Welcome to the shop"},
    )
    return kit


def _structure_hosts(cfg) -> list:
    hosts = [h for h in (cfg.get("page_blocks") or {}) if os_.is_structure_host(h)]
    for layer in (cfg.get("i18n") or {}).values():
        pb = layer.get("page_blocks") if isinstance(layer, dict) else None
        hosts += [h for h in (pb or {}) if os_.is_structure_host(h)]
    return hosts


@_XFAIL
def test_m6_seed_kit_categories_in_structure(monkeypatch):
    kit = _kit(monkeypatch)
    tenant = TenantFactory(schema_name="public", slug="m6b4", name="K", business_type="retail")
    assert demo_kits.apply_kit(tenant, kit.key) is True
    tenant.refresh_from_db()
    assert _structure_hosts(tenant.site_config) == [], "кит не создаёт старых хостов"
    cat = Category.objects.get(slug="kiste")
    assert cat.structure.get("src") == "seed"
    assert os_.state_of(cat) == os_.STATE_OWN
    rows = {r.get("id"): r for r in cat.structure["rows"] if r.get("id")}
    assert rows["pb-kit-1"]["key"] == "text"
    assert rows["pb-kit-1"]["data"]["title"] == TEXT["title"]
    # категория без своих блоков кита наследует общую структуру
    other = Category.objects.get(slug="andere")
    assert other.structure == {"v": 1}
    # витрина читает копию через одну точку чтения
    page = os_.page(tenant.site_config, "category", cat)
    assert "pb-kit-1" in page.own_ids


@_XFAIL
def test_m6_seed_real_kit_hosts_in_structure():
    """Настоящий кит со своим хостом категории (pranasy: «catalog:catering»)."""
    tenant = TenantFactory(schema_name="public", slug="m6b4p", name="P", business_type="restaurant")
    assert demo_kits.apply_kit(tenant, "pranasy") is True
    tenant.refresh_from_db()
    assert _structure_hosts(tenant.site_config) == []
    cat = Category.objects.get(slug="catering")
    assert cat.structure.get("src") == "seed"
    keys = [r.get("key") for r in cat.structure["rows"]]
    assert "anfrage_ref" in keys


@_XFAIL
def test_m6_seeder_version_bumped():
    from apps.tenants import demo_fingerprint

    assert demo_fingerprint.SEEDER_VERSION >= 25


@_XFAIL
def test_m6_demo_i18n_block_translations_in_copy(monkeypatch):
    kit = _kit(monkeypatch)
    tenant = TenantFactory(schema_name="public", slug="m6b4i", name="K", business_type="retail")
    assert demo_kits.apply_kit(tenant, kit.key) is True
    cat = Category.objects.get(slug="kiste")
    tr = cat.structure["i18n"]["en"]["pb-kit-1"]["data"]
    assert tr["title"] == "Welcome to the shop"

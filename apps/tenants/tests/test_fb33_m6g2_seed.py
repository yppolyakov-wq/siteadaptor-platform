"""FB-33 стопка 19 M6g2 «сидеры» (план `docs/fb33-stack19-plan-2026-12-02.md` §4.1 M6g2,
§4.8 G4): киты с Kombi, блогом, учителем и своими страницами переводят хосты кита в
структуры так же, как прежние виды (`candidate(legacy=True)` → `write_system(caller="seed")`);
посеянная страница со своим хостом `seite:<slug>` не оставляет остатка переноса
(`structure_migration.residue_schema` по посеянному тенанту пуст); `SEEDER_VERSION` 27.
Образец — `test_fb33_m6b4_seed.py`."""

import pytest

from apps.core import object_structure as os_
from apps.core import structure_migration
from apps.tenants import demo_i18n, demo_kits, siteconfig
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


TEXT = {"title": "Über den Hof", "body": "Seit 1890 in Familienhand."}
SLUG = "ueber-den-hof"


def _page(slug=SLUG):
    from apps.core.models import ContentPage

    return ContentPage.objects.create(
        slug=slug, title="Über den Hof", body="<p>Haupttext</p>", is_published=True
    )


def _kit(monkeypatch, page_blocks):
    kit = demo_kits.DemoKit(
        key="t_m6g2",
        label="M6g2 Test",
        business_type="retail",
        accent="#16a34a",
        hero_image_kw="shop",
        hero_title="Laden",
        hero_text="Test",
        about_title="Über",
        about_text="x",
        seed_records=True,
        enabled_locales=["de", "en"],
        categories=[("Kiste", "kiste", [demo_kits._p("Keks", "2.00", "", "vegan")])],
        page_blocks=page_blocks,
    )
    monkeypatch.setitem(demo_kits.KITS, kit.key, kit)
    monkeypatch.setitem(
        demo_i18n._MAPS, "en", {**demo_i18n._map("en"), TEXT["title"]: "About the farm"}
    )
    return kit


def _seite_hosts(cfg) -> list:
    hosts = [h for h in (cfg.get("page_blocks") or {}) if siteconfig.is_content_page_host(h)]
    for layer in (cfg.get("i18n") or {}).values():
        pb = layer.get("page_blocks") if isinstance(layer, dict) else None
        hosts += [h for h in (pb or {}) if siteconfig.is_content_page_host(h)]
    return hosts


@pytest.mark.xfail(strict=True, reason="M6g2: хосты seite: кита — в структуры, до кода")
def test_m6g2_seed_seite_host_in_structure(monkeypatch):
    """Свой хост `seite:<slug>` кита — своя копия страницы писателем (src `seed`), демо-перевод
    блока — в копии; хоста в конфиге (и в его переводах) нет; остаток переноса пуст (G4)."""
    page = _page()
    kit = _kit(monkeypatch, {f"seite:{SLUG}": [("text", dict(TEXT))]})
    tenant = TenantFactory(schema_name="public", slug="m6g2", name="K", business_type="retail")
    assert demo_kits.apply_kit(tenant, kit.key) is True
    tenant.refresh_from_db()
    page.refresh_from_db()
    assert _seite_hosts(tenant.site_config) == [], "кит не оставляет хостов seite:"
    assert page.structure.get("src") == "seed"
    assert os_.state_of(page) == os_.STATE_OWN
    rows = {r.get("id"): r for r in page.structure["rows"] if r.get("id")}
    assert rows["pb-kit-1"]["data"]["title"] == TEXT["title"]
    assert page.structure["i18n"]["en"]["pb-kit-1"]["data"]["title"] == "About the farm"
    assert structure_migration.residue_schema(tenant).residue == []


@pytest.mark.xfail(strict=True, reason="M6g2: хосты seite: кита — в структуры, до кода")
def test_m6g2_seed_dead_seite_host_dropped(monkeypatch):
    """Хост `seite:<slug>` без страницы — мёртвые данные: снимается, как хосты прежних видов."""
    kit = _kit(monkeypatch, {"seite:gibt-es-nicht": [("text", dict(TEXT))]})
    tenant = TenantFactory(schema_name="public", slug="m6g2d", name="K", business_type="retail")
    assert demo_kits.apply_kit(tenant, kit.key) is True
    tenant.refresh_from_db()
    assert _seite_hosts(tenant.site_config) == []
    assert structure_migration.residue_schema(tenant).residue == []


def test_m6g2_seed_system_seite_host_kept(monkeypatch):
    """Системный слаг («Über uns» и т. п.) — не объект вида `text`: сидер его хост не трогает
    (как и перенос, R11)."""
    system = sorted(os_.text_system_slugs())
    if not system:
        pytest.skip("нет системных слагов без своей страницы")
    host = f"seite:{system[0]}"
    kit = _kit(monkeypatch, {host: [("text", dict(TEXT))]})
    tenant = TenantFactory(schema_name="public", slug="m6g2s", name="K", business_type="retail")
    assert demo_kits.apply_kit(tenant, kit.key) is True
    tenant.refresh_from_db()
    assert host in (tenant.site_config.get("page_blocks") or {})


@pytest.mark.parametrize("key", ["pranasy", "hotel"])
def test_m6g2_real_kits_new_kinds_no_residue(key):
    """Настоящие киты с Kombi и учителями (pranasy) и блогом (hotel): объекты новых видов
    рождаются «наследует» или своими, остатка переноса нет."""
    from apps.catalog.models import Combo
    from apps.events.models import BlogPost, Teacher

    tenant = TenantFactory(
        schema_name="public", slug=f"m6g2{key}", name="P", business_type="restaurant"
    )
    assert demo_kits.apply_kit(tenant, key) is True
    tenant.refresh_from_db()
    seeded = [*Combo.objects.all(), *Teacher.objects.all(), *BlogPost.objects.all()]
    assert seeded, "кит сеет объекты новых видов"
    assert all(os_.state_of(o) != os_.STATE_LEGACY for o in seeded)
    assert structure_migration.residue_schema(tenant).residue == []


@pytest.mark.xfail(strict=True, reason="M6g2: SEEDER_VERSION 27 — до кода")
def test_m6g2_seeder_version_27():
    from apps.tenants import demo_fingerprint

    assert demo_fingerprint.SEEDER_VERSION >= 27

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


def test_m6_seeder_version_bumped():
    from apps.tenants import demo_fingerprint

    assert demo_fingerprint.SEEDER_VERSION >= 25


def test_m6_demo_i18n_block_translations_in_copy(monkeypatch):
    kit = _kit(monkeypatch)
    tenant = TenantFactory(schema_name="public", slug="m6b4i", name="K", business_type="retail")
    assert demo_kits.apply_kit(tenant, kit.key) is True
    cat = Category.objects.get(slug="kiste")
    tr = cat.structure["i18n"]["en"]["pb-kit-1"]["data"]
    assert tr["title"] == "Welcome to the shop"


# ── ревью M6b4: H1–H3, M2, M3 ──────────────────────────────────────────────────


def _row(bid: str, title: str) -> dict:
    return {"key": "text", "id": bid, "enabled": True, "data": {"title": title, "body": "x"}}


def _own_rows(cfg, kind, obj) -> list:
    """Что показывает страница из своей копии: (id, key, data) своих блоков."""
    page = os_.page(cfg, kind, obj)
    return [(r["id"], r["key"], r["data"]) for r in page.rows if r.get("id") in page.own_ids]


def _shown(blocks) -> list:
    return [(b["id"], b["key"], b["data"]) for b in blocks]


@pytest.mark.xfail(strict=True, reason="H1: языки кита выставляются после записи копий")
def test_m6_seed_kit_locales_before_structures(monkeypatch):
    """Кит с языками сверх текущих у тенанта: переводы блока хоста едут в копию на все языки
    кита, `write_system` не падает `SchemaError: i18n`."""
    import dataclasses

    kit = dataclasses.replace(_kit(monkeypatch), enabled_locales=["de", "en", "ru"])
    monkeypatch.setitem(demo_kits.KITS, kit.key, kit)
    monkeypatch.setitem(
        demo_i18n._MAPS,
        "ru",
        {**demo_i18n._map("ru"), TEXT["title"]: "Добро пожаловать"},
    )
    tenant = TenantFactory(
        schema_name="public",
        slug="m6b4l",
        name="K",
        business_type="retail",
        enabled_locales=["de"],
    )
    assert demo_kits.apply_kit(tenant, kit.key) is True
    cat = Category.objects.get(slug="kiste")
    tr = cat.structure["i18n"]
    assert tr["en"]["pb-kit-1"]["data"]["title"] == "Welcome to the shop"
    assert tr["ru"]["pb-kit-1"]["data"]["title"] == "Добро пожаловать"


@pytest.mark.xfail(strict=True, reason="H2: исключение писателя роняет посев кита")
def test_m6_seed_writer_error_skips_host(monkeypatch, caplog):
    """Ошибка писателя на одном хосте: остальные записаны, пропущенный остаётся в конфиге
    (страница не теряется), посев не падает, в журнале — хост и причина."""
    from apps.core.site_schema import SchemaError

    tenant = TenantFactory(schema_name="public", slug="m6b4e", name="K", business_type="retail")
    a = Category.objects.create(name="A", slug="m6a")
    b = Category.objects.create(name="B", slug="m6b")
    c = Category.objects.create(name="C", slug="m6c")
    cfg = {
        "page_blocks": {
            "catalog:m6a": [_row("pb-a", "A")],
            "catalog:m6b": [_row("pb-b", "B")],
            "catalog:m6c": [_row("pb-c", "C")],
        }
    }
    real = os_.write_system

    def flaky(r, body, **kw):
        if r.key == b.pk:
            raise SchemaError("i18n")
        return real(r, body, **kw)

    monkeypatch.setattr(os_, "write_system", flaky)
    out = demo_kits._hosts_to_structures(tenant, cfg, "t")
    assert set(out["page_blocks"]) == {"catalog:m6b"}
    assert out["page_blocks"]["catalog:m6b"] == cfg["page_blocks"]["catalog:m6b"]
    for cat in (a, c):
        cat.refresh_from_db()
        assert cat.structure.get("src") == "seed"
    b.refresh_from_db()
    assert b.structure.get("src") != "seed"
    assert "catalog:m6b" in caplog.text


@pytest.mark.xfail(strict=True, reason="M2: при исключении tenant.site_config остаётся чужим")
def test_m6_seed_site_config_untouched_on_error(monkeypatch):
    tenant = TenantFactory(schema_name="public", slug="m6b4m", name="K", business_type="retail")
    Category.objects.create(name="A", slug="m6m")
    before = tenant.site_config
    cfg = {"page_blocks": {"catalog:m6m": [_row("pb-m", "M")]}}

    def boom(*a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(os_, "write_system", boom)
    with pytest.raises(RuntimeError):
        demo_kits._hosts_to_structures(tenant, cfg, "t")
    assert tenant.site_config == before


@pytest.mark.xfail(strict=True, reason="H3: хост встроенной группы снимается как «без объекта»")
def test_m6_seed_builtin_group_host_moved():
    """Хост встроенной группы (`sys:reservation`) — тем же правилом, что читатель
    (`ref_for_code`): переносится в структуру её страницы, не снимается."""
    from apps.promotions.models import PromoGroupPage
    from apps.promotions.tests.factories import PromotionFactory
    from apps.tenants import siteconfig

    tenant = TenantFactory(schema_name="public", slug="m6b4g", name="K", business_type="retail")
    PromotionFactory(promo_type="reservation", status="active", group="")
    host = siteconfig.promo_group_host("sys:reservation")
    blocks = [_row("pb-g", "Gruppe")]
    out = demo_kits._hosts_to_structures(tenant, {"page_blocks": {host: blocks}}, "t")
    assert host not in out["page_blocks"]
    row = PromoGroupPage.objects.get(key="sys:reservation")
    assert row.structure.get("src") == "seed"
    assert _own_rows(out, "promo_group", row) == _shown(blocks)


def test_m6_seed_promo_hosts_copy_equals_display():
    """M3: своя группа акций (`promo_group:<md5>`) и акция (`promo:<hex>`) — копия показывает
    ровно то, что показывал старый хост."""
    from apps.promotions.models import PromoGroupPage
    from apps.promotions.tests.factories import PromotionFactory
    from apps.tenants import siteconfig

    tenant = TenantFactory(schema_name="public", slug="m6b4o", name="K", business_type="retail")
    promo = PromotionFactory(group="Sommer")
    g_host = siteconfig.promo_group_host("Sommer")
    p_host = os_.object_host("promo", promo)
    g_blocks, p_blocks = [_row("pb-sg", "Sommer")], [_row("pb-p1", "Aktion")]
    cfg = {"page_blocks": {g_host: g_blocks, p_host: p_blocks}}
    out = demo_kits._hosts_to_structures(tenant, cfg, "t")
    assert not {g_host, p_host} & set(out["page_blocks"])
    group = PromoGroupPage.objects.get(key="Sommer")
    promo.refresh_from_db()
    assert group.structure.get("src") == "seed"
    assert promo.structure.get("src") == "seed"
    assert _own_rows(out, "promo_group", group) == _shown(g_blocks)
    assert _own_rows(out, "promo", promo) == _shown(p_blocks)

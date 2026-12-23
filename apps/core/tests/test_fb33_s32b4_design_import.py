"""FB-33 32b4: шаблоны, Look, сборки, настройки дизайна и демо — от свежей строки (`config_write`).

Запрос держит старый конфиг, в базе уже лежит запись соседней вкладки — целы оба. Применение дизайна —
ровно одна запись. Импорт (`apps/imports`) — вторая половина среза, 32b4б.
"""

from copy import deepcopy
from unittest import mock

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.catalog.models import Category, Product
from apps.core import design_page
from apps.core.tests.test_fb33_s30d_photo_writers import _req
from apps.core.tests.test_fb33_s32b3_apps import _includes
from apps.core.tests.test_fb33_s32b_config_write import _at, _raw, _stale, _tree
from apps.tenants import demo, siteconfig, sitetemplates
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db

BUNDLE = "fokus"
LOOK = sitetemplates.LOOK_FAMILIES[0]["key"]
TEMPLATE = sitetemplates.TEMPLATES[0]
NODE = {"type": "page", "target": "about", "label": "Wir", "enabled": True}
MENU = {"menus.top.items": [NODE]}
SETTINGS = {
    "font": "serif",
    "accent": "#123456",
    "sd_page_width_present": "1",
    "sd_page_width": "wide",
}


@pytest.fixture(autouse=True)
def _env(settings, tmp_path):
    settings.ROOT_URLCONF = "config.urls_tenant"
    settings.MEDIA_ROOT = str(tmp_path)


BASE = {"about_text": "Alt", "hero_title": "Titel"}

#: имя → (писатель, свежие соседи — в том числе внутри ключа писателя, что писатель обязан записать)
WRITERS = {
    "template": (
        lambda t: sitetemplates.apply_template(t, TEMPLATE["key"]),
        {**MENU, "i18n.ru.about_text": "Новый", "site_defaults.logo_size": "l"},
        {"hero_style": TEMPLATE["hero_style"]},
    ),
    "look": (
        lambda t: sitetemplates.apply_look(t, LOOK),
        {**MENU, "design.bundle": BUNDLE, "nav.cta": True, "site_defaults.logo_size": "l"},
        {"design.look": LOOK},
    ),
    "bundle": (
        lambda t: sitetemplates.apply_bundle(t, BUNDLE),
        {**MENU, "site_defaults.logo_size": "l"},
        {"design.bundle": BUNDLE},
    ),
    "bundle-skin": (  # без перестройки главной: шапка остаётся СВЕЖЕЙ, а не из запроса
        lambda t: sitetemplates.apply_bundle(t, BUNDLE, rebuild_home=False),
        {**MENU, "menus.top.style": "centered", "nav.style": "centered"},
        {"design.bundle": BUNDLE},
    ),
    "settings": (
        lambda t: design_page._save_design_settings(_req("/x/", SETTINGS, t)),
        {**MENU, "site_defaults.logo_size": "l", "typography.weight_head": "700"},
        {"font": "serif", "site_defaults.page_width": "wide"},
    ),
    "demo-load": (demo.load_demo, {**MENU, "i18n.ru.about_text": "Новый"}, {}),
}
DESIGN = [n for n in WRITERS if n != "demo-load"]


def _fresh(neighbours) -> dict:
    cfg = siteconfig.normalize({**deepcopy(BASE), "about_text": "Neu"})
    for key, node in _tree(deepcopy(neighbours)).items():
        have = cfg.get(key)
        if isinstance(have, dict):
            node = {
                **have,
                **{
                    k: {**have[k], **v}
                    if isinstance(v, dict) and isinstance(have.get(k), dict)
                    else v
                    for k, v in node.items()
                },
            }
        cfg[key] = node
    return siteconfig.normalize(cfg)


def _site(fresh, **kw) -> Tenant:
    kw = {
        "business_type": "bakery",
        "enabled_locales": ["de", "ru"],
        "default_locale": "de",
        "primary_color": "#111111",
        **kw,
    }
    return _stale(siteconfig.normalize(deepcopy(BASE)), fresh, **kw)


def _tenant_updates(ctx) -> list[str]:
    return [
        q["sql"] for q in ctx.captured_queries if q["sql"].startswith('UPDATE "tenants_tenant"')
    ]


@pytest.mark.parametrize("name", WRITERS)
def test_s32b4_writer_keeps_a_parallel_write(name):
    run, neighbours, written = WRITERS[name]
    fresh = _fresh(neighbours)
    for path, value in neighbours.items():
        assert _includes(_at(fresh, path), value), f"normalize выбросил соседа {path}"
    tenant = _site(fresh)
    with CaptureQueriesContext(connection) as ctx:
        run(tenant)
    cfg = _raw(tenant)
    assert cfg != fresh, "писатель ничего не записал"
    assert cfg["about_text"] == "Neu", "чужой ключ"
    for path in neighbours:
        assert _includes(_at(cfg, path), _at(fresh, path)), f"свежий сосед {path}"
    for path, value in written.items():
        assert _at(cfg, path) == value, path
    assert tenant.site_config == cfg, "запрос дальше видит записанное"
    assert len(_tenant_updates(ctx)) == 1, "одно применение — одна запись"
    sqls = [q["sql"] for q in ctx.captured_queries]
    write = next(i for i, s in enumerate(sqls) if s.startswith('UPDATE "tenants_tenant"'))
    reads = [i for i, s in enumerate(sqls) if s.startswith("SELECT") and '"site_config"' in s]
    assert reads and "FOR NO KEY UPDATE" in sqls[reads[0]] and reads[0] < write


@pytest.mark.parametrize("name", WRITERS)
def test_s32b4_failed_write_leaves_the_request_object(name):
    tenant = _site(_fresh(WRITERS[name][1]))
    before = (deepcopy(tenant.site_config), tenant.primary_color)
    stored = _raw(tenant)
    with mock.patch.object(Tenant, "save", side_effect=RuntimeError("db")):
        with pytest.raises(RuntimeError):
            WRITERS[name][0](tenant)
    assert (tenant.site_config, tenant.primary_color) == before
    assert _raw(tenant) == stored
    assert not Product.objects.exists(), "демо откатывается целиком"


def test_s32b4_colour_goes_with_the_same_write():
    tenant = _site(_fresh({}))
    with CaptureQueriesContext(connection) as ctx:
        design_page._save_design_settings(_req("/x/", SETTINGS, tenant))
    (write,) = _tenant_updates(ctx)
    assert '"primary_color"' in write and '"site_config"' in write
    assert tenant.primary_color == "#123456"
    assert Tenant.objects.get(pk=tenant.pk).primary_color == "#123456"


def test_s32b4_colour_is_compared_with_the_stored_one():
    """Соседняя вкладка сменила цвет; эта форма цвета не несёт — свежий цвет цел. А присланный цвет,
    равный старому из запроса, — всё равно выбор владельца."""
    tenant = _site(_fresh({}))
    Tenant.objects.filter(pk=tenant.pk).update(primary_color="#222222")
    design_page._save_design_settings(_req("/x/", {"font": "serif"}, tenant))
    assert Tenant.objects.get(pk=tenant.pk).primary_color == "#222222"
    design_page._save_design_settings(_req("/x/", {"accent": "#111111"}, tenant))
    assert Tenant.objects.get(pk=tenant.pk).primary_color == "#111111"


def test_s32b4_look_takes_the_stored_business_type():
    """Тип сменили в соседней вкладке: акцент Look'а — по нему, а не по типу из запроса."""
    tenant = _site(_fresh({}))
    other = next(
        t
        for t in ("hotel", "werkstatt", "friseur", "clothing", "restaurant")
        if sitetemplates.look_accent(t, LOOK) != sitetemplates.look_accent("bakery", LOOK)
    )
    Tenant.objects.filter(pk=tenant.pk).update(business_type=other)
    sitetemplates.apply_look(tenant, LOOK)
    assert tenant.primary_color == sitetemplates.look_accent(other, LOOK)


@pytest.mark.parametrize(
    "run",
    [
        lambda t: sitetemplates.apply_template(t, "?"),
        lambda t: sitetemplates.apply_look(t, "?"),
        lambda t: sitetemplates.apply_bundle(t, "?"),
        demo.clear_demo,
    ],
)
def test_s32b4_nothing_to_do_writes_nothing(run):
    tenant = _site(_fresh({}))
    with CaptureQueriesContext(connection) as ctx:
        assert run(tenant) is False
    assert not _tenant_updates(ctx)


@pytest.mark.parametrize("rebuild", [True, False])
def test_s32b4_design_result_writes_nothing_and_copies_the_dict(rebuild):
    tenant = _site(_fresh({}))
    before = deepcopy(tenant.site_config)
    with CaptureQueriesContext(connection) as ctx:
        config, colour = design_page.design_result(tenant, BUNDLE, rebuild)
        assert design_page.design_result(tenant, "?", rebuild) is None
    assert not _tenant_updates(ctx) and not any("FOR " in q["sql"] for q in ctx.captured_queries)
    assert (tenant.site_config, tenant.primary_color) == (before, "#111111")
    assert config["design"]["bundle"] == BUNDLE
    # то, что обещано панелью, и записывается
    Tenant.objects.filter(pk=tenant.pk).update(site_config=before)
    sitetemplates.apply_bundle(tenant, BUNDLE, rebuild_home=rebuild)
    assert (siteconfig.normalize(tenant.site_config), tenant.primary_color) == (config, colour)


# --- демо живого бизнеса --------------------------------------------------------------------


def _with_demo(**changes) -> tuple[Tenant, dict]:
    """Демо загружено; запрос держит его, а в базе — ещё и правка соседней вкладки."""
    tenant = _site(siteconfig.normalize(deepcopy(BASE)))
    assert demo.load_demo(tenant)
    fresh = {**deepcopy(tenant.site_config), "about_text": "Neu", **changes}
    Tenant.objects.filter(pk=tenant.pk).update(site_config=fresh)
    return tenant, fresh


def test_s32b4_clear_demo_keeps_a_parallel_write():
    tenant, fresh = _with_demo(hero_text="Eigener Text")
    assert fresh["demo"]["_cfg"]["hero_text"] != "Eigener Text"
    with CaptureQueriesContext(connection) as ctx:
        assert demo.clear_demo(tenant) is True
    cfg = _raw(tenant)
    assert "demo" not in cfg and not Product.objects.filter(metadata__demo=True).exists()
    assert cfg["about_text"] == "Neu"
    assert cfg["hero_text"] == "Eigener Text", "правку соседней вкладки откат демо не трогает"
    assert cfg["hero_image"] == "" and cfg["gallery"] == [], "поставленное демо снято"
    assert tenant.site_config == cfg and len(_tenant_updates(ctx)) == 1


def test_s32b4_clear_demo_deletes_before_the_lock():
    tenant, _fresh_cfg = _with_demo()
    with CaptureQueriesContext(connection) as ctx:
        demo.clear_demo(tenant)
    sqls = [q["sql"] for q in ctx.captured_queries]
    lock = next(i for i, s in enumerate(sqls) if "FOR NO KEY UPDATE" in s and '"site_config"' in s)
    deletes = [
        i for i, s in enumerate(sqls) if s.startswith("DELETE") or '"catalog_' in s.split("SET")[0]
    ]
    assert deletes and max(deletes) < lock


def test_s32b4_clear_demo_leaves_the_demo_of_another_tab():
    """Пока шло удаление, соседняя вкладка убрала это демо и загрузила новое: его ссылки снимать
    нельзя — объекты остались бы без записи о них."""
    tenant, fresh = _with_demo()
    newer = {
        **fresh,
        "demo": {**fresh["demo"], "products": ["00000000-0000-0000-0000-000000000001"]},
    }
    Tenant.objects.filter(pk=tenant.pk).update(site_config=newer)
    demo.clear_demo(tenant)
    assert _raw(tenant) == newer


def test_s32b4_clear_demo_twice_is_quiet():
    tenant, fresh = _with_demo()
    gone = {k: v for k, v in fresh.items() if k != "demo"}
    Tenant.objects.filter(pk=tenant.pk).update(site_config=gone)
    assert demo.clear_demo(tenant) is True
    assert _raw(tenant) == gone


def test_s32b4_load_demo_does_not_replace_the_demo_of_another_tab():
    """Двойной клик «Demo laden»: второй запрос не видел первого — его объекты откатываются, ссылки
    первого целы."""
    first = siteconfig.normalize({**deepcopy(BASE), "demo": {"events": ["1"]}})
    tenant = _site(first)
    assert demo.load_demo(tenant) is False
    assert _raw(tenant) == first
    assert not Product.objects.exists() and not Category.objects.exists()

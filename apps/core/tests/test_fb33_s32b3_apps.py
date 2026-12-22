"""FB-33 32b3: писатели `site_config` вне `core/views.py` — от свежей строки (`config_write`).

Мастер настройки, медиатека (alt), время самовывоза, типы акций, удобства номера, состояние мастера.
Запрос держит старый конфиг, в базе уже лежит запись соседней вкладки — целы оба.
"""

from copy import deepcopy
from types import SimpleNamespace
from unittest import mock

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.catalog.tests.test_images import _png
from apps.core import media_registry, setup_steps
from apps.core.tests.test_fb33_s30d_photo_writers import _req
from apps.core.tests.test_fb33_s32b_config_write import _at, _raw, _stale, _tree
from apps.tenants import onboarding, siteconfig
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db

ALT = {"de": "Brot"}
FOTO = {"path": "g/a.jpg", "url": "/media/g/a.jpg", "alt": {}}
FOTO2 = {"path": "g/b.jpg", "url": "/media/g/b.jpg", "alt": {}}
NODE = {"type": "page", "target": "about", "label": "Wir", "enabled": True}


@pytest.fixture(autouse=True)
def _env(settings, tmp_path):
    settings.ROOT_URLCONF = "config.urls_tenant"
    settings.MEDIA_ROOT = str(tmp_path)


def _post(func, data):
    return lambda t: func(_req("/x/", data, t))


def _promo_types(t):
    from apps.promotions import views

    assert views.promo_type_save(_req("/x/", {"card:brot": "preis"}, t)).status_code == 302


def _pickup(t):
    from apps.orders.views import save_pickup_slots

    save_pickup_slots(t, _req("/x/", {"pickup_slots_on": "1", "pickup_slots_step": "30"}, t))


def _amenities(t):
    from apps.stays import settings_actions

    settings_actions.card_amenities(_req("/x/", {"card_amenity": "wifi"}, t))


BASE = {
    "about_text": "Alt",
    "gallery": [FOTO],
    "onboarding": {"v": 2, "step": "company", "done": [], "skipped": [], "completed": False},
}
_RU = {"i18n.ru.about_text": "Новый"}

#: имя → (писатель, свежие соседи внутри того же ключа, что писатель обязан записать)
WRITERS = {
    "business-type": (
        lambda t: setup_steps.apply_business_type(t, "werkstatt"),
        {"form_fields.checkout": {"labels": {"note": "Wunsch"}}},
        {},
    ),
    "hero": (
        lambda t: setup_steps.save_hero(
            _req("/x/", {"hero_title": "Hallo", "hero_title__ru": "Привет"}, t), t
        ),
        _RU,
        {"hero_title": "Hallo", "i18n.ru.hero_title": "Привет"},
    ),
    "menu": (
        _post(setup_steps._post_menu, {"nav_style": "centered"}),
        {"menus.top.items": [NODE]},
        {"menus.top.style": "centered", "nav.style": "centered"},
    ),
    "category": (
        _post(setup_steps._post_category, {"catalog_preset": "cols2"}),
        {},
        {"catalog_layout.preset": "cols2"},
    ),
    "about": (
        _post(setup_steps._post_about, {"about_title": "Wir", "about_title__ru": "Мы"}),
        _RU,
        {"about_title": "Wir", "i18n.ru.about_title": "Мы"},
    ),
    "detail": (
        _post(setup_steps._post_detail, {"card_style": "weich"}),
        {"site_defaults.card_slider": "on"},
        {"site_defaults.card_radius": 16},
    ),
    "alt": (
        lambda t: media_registry.write_back_alt(FOTO["path"], ALT, t),
        {"gallery": [FOTO, FOTO2]},
        {},
    ),
    "pickup-slots": (_pickup, {}, {"pickup_slots.step": 30}),
    "promo-types": (
        _promo_types,
        {"promo_groups.kuchen": {"card": "regal"}},
        {"promo_groups.brot": {"card": "preis"}},
    ),
    "amenities": (_amenities, {}, {"stay_card_amenities": ["wifi"]}),
    "wizard-advance": (
        onboarding.advance,
        {"onboarding.done": ["start", "stil"], "onboarding.skipped": ["texts"]},
        {},
    ),
    "wizard-goto": (
        lambda t: onboarding.goto(t, "stil"),
        {"onboarding.done": ["company"]},
        {"onboarding.step": "stil"},
    ),
    "wizard-leave": (onboarding.leave, {"onboarding.done": ["stil"]}, {}),
    "wizard-start": (onboarding.touch_start, {"onboarding.done": ["stil"]}, {}),
}


def _fresh(neighbours) -> dict:
    cfg = {**deepcopy(BASE), "about_text": "Neu"}
    for key, node in _tree(deepcopy(neighbours)).items():
        cfg[key] = {**cfg[key], **node} if isinstance(cfg.get(key), dict) else node
    return siteconfig.normalize(cfg)


def _site(name, fresh=None) -> Tenant:
    return _stale(
        siteconfig.normalize(deepcopy(BASE)),
        fresh if fresh is not None else _fresh(WRITERS[name][1]),
        business_type="bakery",
        enabled_locales=["de", "ru"],
        default_locale="de",
    )


def _includes(actual, expected) -> bool:
    """Соседи на месте: у списков — каждый прежний пункт, у словарей — каждый прежний ключ."""
    if isinstance(expected, list):
        return all(any(_includes(a, e) for a in actual) for e in expected)
    if isinstance(expected, dict):
        return all(k in actual and _includes(actual[k], v) for k, v in expected.items())
    return actual == expected


@pytest.mark.parametrize("name", WRITERS)
def test_s32b3_writer_keeps_a_parallel_write(name):
    run, neighbours, written = WRITERS[name]
    fresh = _fresh(neighbours)
    tenant = _site(name, fresh)
    with CaptureQueriesContext(connection) as ctx:
        run(tenant)
    cfg = _raw(tenant)
    assert cfg != fresh, "писатель ничего не записал"
    assert cfg["about_text"] == "Neu", "чужой ключ"
    for path in neighbours:
        want = _at(fresh, path)
        if name == "alt":  # свой alt меняется у одного фото, соседнее фото цело
            want = [{**want[0], "alt": ALT}, want[1]]
        assert _includes(_at(cfg, path), want), f"свежий сосед {path}"
    for path, value in written.items():
        assert _at(cfg, path) == value, path
    assert tenant.site_config == cfg, "запрос дальше видит записанное"
    sqls = [q["sql"] for q in ctx.captured_queries]
    write = next(i for i, s in enumerate(sqls) if s.startswith('UPDATE "tenants_tenant"'))
    reads = [i for i, s in enumerate(sqls) if s.startswith("SELECT") and '"site_config"' in s]
    assert reads and "FOR NO KEY UPDATE" in sqls[reads[0]] and reads[0] < write


@pytest.mark.parametrize("name", WRITERS)
def test_s32b3_failed_write_leaves_the_request_object(name):
    tenant = _site(name)
    before = (deepcopy(tenant.site_config), tenant.business_type, list(tenant.disabled_modules))
    stored = _raw(tenant)
    with mock.patch.object(Tenant, "save", side_effect=RuntimeError("db")):
        with pytest.raises(RuntimeError):
            WRITERS[name][0](tenant)
    assert (tenant.site_config, tenant.business_type, tenant.disabled_modules) == before
    assert _raw(tenant) == stored


#: писатель → свежая строка, в которой менять уже нечего (в запросе — старая)
NOTHING = {
    "menu": (_post(setup_steps._post_menu, {}), {}),
    "category": (_post(setup_steps._post_category, {"catalog_preset": "?"}), {}),
    "alt": (WRITERS["alt"][0], {"gallery": [FOTO2]}),
    "start": (onboarding.touch_start, {"onboarding.times": {"start": "2026-12-01T10:00:00+00:00"}}),
    "goto": (lambda t: onboarding.goto(t, "stil"), {"onboarding.step": "stil"}),
    "leave": (onboarding.leave, {"onboarding.skipped": ["company"]}),
    "leave-done": (onboarding.leave, {"onboarding.completed": True}),
}


@pytest.mark.parametrize("name", NOTHING)
def test_s32b3_nothing_to_change_writes_nothing(name):
    run, neighbours = NOTHING[name]
    tenant = _site("", _fresh(neighbours))
    with CaptureQueriesContext(connection) as ctx:
        run(tenant)
    assert not [q for q in ctx.captured_queries if q["sql"].startswith("UPDATE")]


def test_s32b3_same_type_from_the_other_tab_keeps_its_modules():
    """Соседняя вкладка уже сменила тип и настроила модули — повтор того же типа их не сбрасывает."""
    tenant = _site("business-type")
    Tenant.objects.filter(pk=tenant.pk).update(business_type="werkstatt", disabled_modules=["crm"])
    setup_steps.apply_business_type(tenant, "werkstatt")
    row = Tenant.objects.get(pk=tenant.pk)
    assert (row.business_type, row.disabled_modules) == ("werkstatt", ["crm"])
    # дальше по запросу (demo_start: демо и следующий шаг) — то, что в базе
    assert (tenant.business_type, tenant.disabled_modules) == ("werkstatt", ["crm"])
    assert tenant.site_config == row.site_config


def test_s32b3_hero_upload_goes_before_the_lock():
    tenant = _site("hero")
    req = _req("/x/", {"hero_title": "Hallo"}, tenant)
    req.FILES["hero_image"] = _png()
    from apps.catalog import images

    real, inside = images.save_product_image, []

    def spy(*a, **kw):
        inside.append(any("FOR " in q["sql"] for q in ctx.captured_queries))
        return real(*a, **kw)

    with CaptureQueriesContext(connection) as ctx:
        with mock.patch.object(images, "save_product_image", spy):
            setup_steps.save_hero(req, tenant)
    assert inside == [False], "файл загружен до блокировки строки"
    cfg = _raw(tenant)
    assert cfg["hero_image"].startswith("/media/hero/")
    assert (cfg["hero_title"], cfg["about_text"]) == ("Hallo", "Neu")


def test_s32b3_alt_locks_the_business_before_other_rows():
    """Порядок блокировок: бизнес первым, товары — после."""
    from apps.catalog.models import Product

    Product.objects.create(name={"de": "Brot"}, base_price="3.00", images=[dict(FOTO)])
    tenant = _site("alt")
    with CaptureQueriesContext(connection) as ctx:
        assert media_registry.write_back_alt(FOTO["path"], ALT, tenant) == 2
    sqls = [q["sql"] for q in ctx.captured_queries]
    product = next(i for i, s in enumerate(sqls) if s.startswith('UPDATE "catalog_product"'))
    lock = next(i for i, s in enumerate(sqls) if "FOR NO KEY UPDATE" in s)
    assert lock < product


def test_s32b3_double_submit_does_not_skip_a_step():
    """Два «Weiter» с одного шага: второй запрос держит старое состояние — следующий шаг не
    помечается пройденным."""
    tenant = _site("wizard-advance", siteconfig.normalize(deepcopy(BASE)))
    second = Tenant.objects.get(pk=tenant.pk)
    first = onboarding.advance(tenant)
    again = onboarding.advance(second)
    assert first["step"] == again["step"] != "company"
    assert _raw(tenant)["onboarding"]["done"] == ["company"]


def test_s32b3_completed_in_the_other_tab_is_not_lowered():
    tenant = _site("", _fresh({"onboarding.completed": True, "onboarding.step": "done"}))
    onboarding.goto(tenant, "stil")
    assert _raw(tenant)["onboarding"]["completed"] is True


def test_s32b3_wizard_works_without_a_database_row():
    """Объект без `pk` — запись в него самого (панель дизайна, тесты)."""
    obj = SimpleNamespace(pk=None, site_config=deepcopy(BASE))
    onboarding.save_state(obj, {"v": 2, "step": "stil", "completed": False})
    assert obj.site_config["onboarding"]["step"] == "stil"

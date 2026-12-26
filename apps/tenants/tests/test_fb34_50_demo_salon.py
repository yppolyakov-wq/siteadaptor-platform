"""FB-34.50.5: демо «Salon Schöngut» собрано под дизайн «Preisliste» — без пустых мест."""

import pytest

from apps.booking import price_menu
from apps.booking.models import Resource, Service
from apps.collections.models import Collection
from apps.core.models import Extra
from apps.tenants import demo_i18n, demo_kits, sitetemplates
from apps.tenants.demo_i18n_measure import measure
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def salon():
    tenant = TenantFactory(schema_name="public", slug="fr", name="FR", business_type="friseur")
    assert demo_kits.apply_kit(tenant, "friseur") is True
    tenant.refresh_from_db()
    return tenant


def test_salon_uses_the_price_list_design(salon):
    assert sitetemplates.layout_of(salon.site_config) == "salon_preise"
    assert salon.primary_color == "#3450c6"
    lengths = price_menu.lengths(salon)
    assert [x["name"] for x in lengths] == ["Kurz", "Mittel", "Lang"] and lengths[0]["plain"]


def test_every_service_has_a_section_with_text_and_photo(salon):
    grouped = {s.pk for c in Collection.objects.all() for s in c.services.all()}
    assert grouped == set(Service.objects.values_list("pk", flat=True)) and len(grouped) == 16
    for col in Collection.objects.all():
        assert col.description and col.images
        assert set(demo_i18n_locales()) <= set(col.description_i18n)


def demo_i18n_locales():
    return ("en", "tr", "ru", "uk")


def test_team_is_bookable_and_extras_add_time(salon):
    linked = {m["name"]: m.get("resource") for m in salon.site_config["team"]}
    assert linked == {r.name: str(r.pk) for r in Resource.objects.all()}
    saturday = {r.end_time.hour for m in Resource.objects.all() for r in m.rules.filter(weekday=5)}
    assert saturday == {15}
    assert Extra.objects.get(label="Pflegekur").minutes == 15


def test_all_texts_are_translated():
    _per, routed, gap, _skip = measure("friseur")
    assert not gap
    for loc in demo_i18n_locales():
        assert [t for t in routed if not demo_i18n.t(t, loc)] == []
        for text in ("Kurz", "Mittel", "Lang"):
            assert demo_i18n.t(text, loc)


def test_menu_labels_and_service_texts_have_translations(salon):
    from apps.tenants.menu import _MENU_LABEL_ANCHORS

    # подписи меню переводит каталог — каждая должна быть в нём объявлена
    menus = salon.site_config["menus"]
    labels = {n["label"] for side in ("top", "bottom") for n in menus[side]["items"]}
    assert labels - {"Team", "Produkte"} <= {str(a) for a in _MENU_LABEL_ANCHORS}
    first = Service.objects.get(name="Waschen, schneiden, föhnen")
    assert {"en", "tr", "ru", "uk"} <= set(first.description_i18n)


def test_tenth_cut_is_free_and_passes_are_bound(salon):
    from apps.booking.models import PassPlan
    from apps.loyalty.models import LoyaltyProgram

    # «jeder zehnte Schnitt»: девять штампов, бесплатна десятая
    assert LoyaltyProgram.objects.get().stamps_required == 9
    assert all(plan.service_id for plan in PassPlan.objects.all())


def test_new_kit_field_does_not_reseed_other_demos():
    """Пустое новое поле кита не меняет отпечаток: иначе `--changed` пересоздал бы все демо."""
    from apps.tenants import demo_fingerprint

    changed = [
        key
        for key, kit in demo_kits.KITS.items()
        if "link_team" in demo_fingerprint._payload(kit) and not kit.link_team
    ]
    assert not changed
    assert demo_fingerprint._payload(demo_kits.KITS["friseur"])["link_team"] is True


def test_choosing_the_design_drops_tiles_of_the_previous_one():
    from apps.core import quick_links_migration as qlm
    from apps.tenants import siteconfig

    cfg = siteconfig.normalize({"sections": [{"key": "hero", "enabled": True}]})
    cfg, _ = qlm.place(cfg, "gastro", replace=True)
    assert any(s.get("id") == qlm.QUICK_LINKS_ID for s in cfg["sections"])
    out = sitetemplates.apply_preview_bundle(cfg, "salon_preise")
    ids = {s.get("id") for s in out["sections"]}
    assert not ids & {qlm.QUICK_LINKS_ID, qlm.SERVICES_LIST_ID}

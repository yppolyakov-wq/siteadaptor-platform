"""FB-33 M6b4.1 (план M6 §7.6, §8.1 Р3-D8, §4.2, §7.2a №1): после посева кита с группами акций
`migrate_object_structures --residue` чист. Находка повторной репетиции выката: пересеянный
кит писал копии групп (`src="seed"`, без `lh`), а их вид в списке `promo_groups[key]` оставался —
вечный `no_lh`; группы с записью `promo_groups` без своего хоста оставались без строки
`PromoGroupPage` и читались старым путём (остаток `legacy`) до следующего переноса.

Сценарий «старый посев → перенос → пересев» в тесте не собрать: старый посев — прежний код
кита; конечное состояние пересева проверяет посев на чистом тенанте (пересев = удаление
схемы и посев заново)."""

import pytest

from apps.core import object_structure as os_
from apps.core import structure_migration as sm
from apps.promotions.models import PromoGroupPage
from apps.tenants import demo_kits
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

KITS = [("aktionsmarkt", "grocery"), ("outlet", "retail")]


def _seed(key: str, btype: str):
    tenant = TenantFactory(
        schema_name="public", slug=f"m641{key[:4]}", name="K", business_type=btype
    )
    assert demo_kits.apply_kit(tenant, key) is True
    tenant.refresh_from_db()
    return tenant


@pytest.mark.parametrize(("key", "btype"), KITS)
def test_m6_seed_kit_groups_leave_no_residue(key, btype):
    tenant = _seed(key, btype)
    got = sm.residue_schema(tenant).residue
    assert not [x for x in got if x[0] == "promo_group"], got
    assert not got, got


def test_m6_seed_kit_groups_with_entry_not_read_legacy():
    """aktionsmarkt: группы с кодом шаблона в спеке кита (у «Wochenangebote» — без своего
    хоста) не читаются старым путём; у групп со страницей `v` кода шаблона в записи нет, вид
    типа (`card`, `layout`) остаётся. `sys:mystery` несёт только вид типа — старых данных нет."""
    from apps.promotions import promo_types

    spec = demo_kits.KITS["aktionsmarkt"].config_patch["promo_groups"]
    tenant = _seed("aktionsmarkt", "grocery")
    live = {k for k, _l in os_._live_groups()}
    keys = sorted(k for k in spec if k in live and promo_types.settings_for(spec, k).get("style"))
    assert "Wochenangebote" in keys
    pages = {p.key: p for p in PromoGroupPage.objects.filter(key__in=keys)}
    legacy = [k for k in keys if k not in pages or os_.state_of(pages[k]) == os_.STATE_LEGACY]
    assert not legacy, legacy
    entries = tenant.site_config.get("promo_groups") or {}
    assert not [k for k in keys if promo_types.settings_for(entries, k).get("style")]
    assert promo_types.settings_for(entries, "Räumung").get("card") == "ring"
    assert promo_types.settings_for(entries, "sys:mystery") == {"card": "deal"}
